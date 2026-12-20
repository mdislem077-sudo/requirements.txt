import os
import csv
import io
import json
import time
import threading
import requests
from flask import Flask, request

try:
    from google import genai
except Exception:
    genai = None

app = Flask(__name__)

VERIFY_TOKEN = os.environ.get("VERIFY_TOKEN", "creation_md_2026")
PAGE_ACCESS_TOKEN = os.environ.get("PAGE_ACCESS_TOKEN")
SHEET_CSV_URL = os.environ.get("SHEET_CSV_URL")
STATE_WEBAPP_URL = os.environ.get("STATE_WEBAPP_URL")
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY")
GEMINI_MODEL = os.environ.get("GEMINI_MODEL", "gemini-3.5-flash-lite")

SESSION_TIMEOUT = 86400  # 24 ساعة بالثواني
STATE_FILE = os.environ.get("STATE_FILE", "greeted_users.json")
CLOSING_MESSAGE = "مرحبا بك يشرفنا التعامل معكم"
VALID_STATUSES = {"متوفر", "نقد"}

_cached_rows = []
_last_fetch_time = 0
_local_last_greeted = {}
_processed_mids = []
_chat_histories = {}  # sender_id -> list of recent turns
_user_last_ad = {}    # sender_id -> last ad_id
_lock = threading.Lock()
_gemini_client = genai.Client(api_key=GEMINI_API_KEY) if (genai and GEMINI_API_KEY) else None


def load_local_state():
    global _local_last_greeted
    try:
        if os.path.exists(STATE_FILE):
            with open(STATE_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, dict):
                    _local_last_greeted = {
                        str(k): float(v) for k, v in data.items()
                    }
    except Exception as e:
        print("Local State Load Error:", e)


def save_local_state():
    try:
        with open(STATE_FILE, "w", encoding="utf-8") as f:
            json.dump(_local_last_greeted, f)
    except Exception as e:
        print("Local State Save Error:", e)


def get_last_greeted(sender_id):
    sender_id = str(sender_id).strip()
    with _lock:
        local_ts = float(_local_last_greeted.get(sender_id, 0) or 0)

    remote_ts = 0.0
    if STATE_WEBAPP_URL:
        try:
            res = requests.get(
                STATE_WEBAPP_URL,
                params={"sender_id": sender_id},
                timeout=6,
            )
            if res.status_code == 200:
                payload = res.json()
                remote_ts = float(payload.get("last_greeted") or 0)
        except Exception as e:
            print("State Read Error:", e)

    best_ts = max(local_ts, remote_ts)
    if best_ts > local_ts:
        with _lock:
            _local_last_greeted[sender_id] = best_ts
            save_local_state()
    return best_ts


def record_greeted_now(sender_id, ts):
    sender_id = str(sender_id).strip()
    with _lock:
        _local_last_greeted[sender_id] = float(ts)
        save_local_state()

    if STATE_WEBAPP_URL:
        try:
            requests.post(
                STATE_WEBAPP_URL,
                json={"sender_id": sender_id, "last_greeted": float(ts)},
                timeout=6,
            )
        except Exception as e:
            print("State Write Error:", e)


def should_send_welcome(sender_id):
    now = time.time()
    last_greeted = get_last_greeted(sender_id)
    elapsed = now - last_greeted

    if last_greeted > 0 and elapsed < SESSION_TIMEOUT:
        remaining_hours = round((SESSION_TIMEOUT - elapsed) / 3600, 1)
        print(f"Skipping welcome {sender_id}: still within 24h ({remaining_hours}h left)")
        return False

    record_greeted_now(sender_id, now)
    return True


def get_catalog_rows():
    global _cached_rows, _last_fetch_time
    now = time.time()
    if SHEET_CSV_URL and (now - _last_fetch_time > 60 or not _cached_rows):
        try:
            res = requests.get(SHEET_CSV_URL, timeout=5)
            res.encoding = "utf-8"
            if res.status_code == 200:
                reader = csv.DictReader(io.StringIO(res.text))
                _cached_rows = list(reader)
                _last_fetch_time = now
            else:
                print(f"Sheet Fetch HTTP {res.status_code}")
        except Exception as e:
            print("Sheet Fetch Error:", e)
    return _cached_rows


def send_meta_payload(recipient_id, message_obj, delay=0.6):
    url = f"https://graph.facebook.com/v21.0/me/messages?access_token={PAGE_ACCESS_TOKEN}"
    payload = {"recipient": {"id": recipient_id}, "message": message_obj}
    try:
        res = requests.post(url, json=payload, timeout=10)
        if res.status_code >= 400:
            print(f"Meta Send Error {res.status_code}: {res.text}")
    except Exception as e:
        print("Send Error:", e)
    time.sleep(delay)


def extract_ad_id(messaging_event):
    ref = messaging_event.get("referral")
    if not ref and messaging_event.get("postback"):
        ref = messaging_event["postback"].get("referral")
    if not ref and messaging_event.get("message"):
        ref = messaging_event["message"].get("referral")

    if isinstance(ref, dict):
        ad_id = ref.get("ad_id") or ref.get("ref")
        if ad_id:
            return str(ad_id).strip()
    return None


def get_model_info_for_ad(ad_id):
    if not ad_id:
        return [], "", "", ""

    rows = get_catalog_rows()
    matched_images = []
    model_name = ""
    price = ""
    sizes = ""

    for row in rows:
        status = (row.get("الحالة") or "").strip()
        img_url = (row.get("رابط الصورة") or "").strip()
        if status not in VALID_STATUSES or not img_url.startswith("http"):
            continue

        ad_ids_raw = str(row.get("ad_ids") or "")
        ad_ids_list = [x.strip() for x in ad_ids_raw.split(",") if x.strip()]
        if ad_id in ad_ids_list:
            matched_images.append(img_url)
            if not model_name:
                model_name = (row.get("اسم الموديل") or "").strip()
            if not price:
                price = (row.get("السعر") or "").strip()
            if not sizes:
                sizes = (row.get("المقاسات") or "").strip()

    return matched_images, model_name, price, sizes


def get_other_models_summary(current_model_name):
    rows = get_catalog_rows()
    seen = {}
    for row in rows:
        status = (row.get("الحالة") or "").strip()
        name = (row.get("اسم الموديل") or "").strip()
        price = (row.get("السعر") or "").strip()
        if status not in VALID_STATUSES or not name or name == current_model_name:
            continue
        if name not in seen:
            seen[name] = price
    parts = [f"{n} ({p} دج)" if p else n for n, p in seen.items()]
    return "، ".join(parts)


def build_full_catalog_text():
    rows = get_catalog_rows()
    models = {}
    for row in rows:
        status = (row.get("الحالة") or "").strip()
        if status not in VALID_STATUSES:
            continue
        name = (row.get("اسم الموديل") or "").strip()
        if not name:
            continue
        entry = models.setdefault(
            name,
            {
                "price": (row.get("السعر") or "").strip(),
                "sizes": (row.get("المقاسات") or "").strip(),
                "colors": [],
            },
        )
        color = (row.get("الألوان") or "").strip()
        if color and color not in entry["colors"]:
            entry["colors"].append(color)

    lines = []
    for name, info in models.items():
        colors_str = "، ".join(info["colors"])
        lines.append(
            f"- {name} | السعر: {info['price']} دج | المقاسات: {info['sizes']} | الألوان: {colors_str}"
        )
    return "\n".join(lines)


def build_closing_message(model_name, price, sizes):
    lines = [f"{CLOSING_MESSAGE} 🌸"]
    if model_name:
        lines.append(f"✨ الموديل: {model_name}")
    if price:
        lines.append(f"💰 السعر: {price} دج")
    if sizes:
        lines.append(f"📏 المقاسات المتوفرة: {sizes}")
    lines.append("🚚 التوصيل لـ 58 ولاية والدفع عند الاستلام ✅")
    lines.append("📦 حق فتح الطرد والمعاينة قبل الدفع + ضمان تبديل المقاس 🔄")
    lines.append("أي لون ومقاس حابة أختي؟ (وللطلب مباشرة أرسلي الاسم، الولاية، ورقم الهاتف)")
    other_models = get_other_models_summary(model_name)
    if other_models:
        lines.append(
            f"📌 تتوفر لدينا أيضًا موديلات أخرى: {other_models} — إذا أردتِ صور أي موديل منها أخبرينا باسمه 🌸"
        )
    return "\n".join(lines)


def append_chat_turn(sender_id, role, text):
    with _lock:
        hist = _chat_histories.setdefault(sender_id, [])
        hist.append(f"{role}: {text}")
        if len(hist) > 8:
            _chat_histories[sender_id] = hist[-8:]


def get_chat_history_text(sender_id):
    with _lock:
        return "\n".join(_chat_histories.get(sender_id, []))


def generate_darija_reply(sender_id, user_text):
    if not _gemini_client:
        return None

    with _lock:
        last_ad_id = _user_last_ad.get(sender_id)

    current_model = ""
    if last_ad_id:
        _, current_model, _, _ = get_model_info_for_ad(last_ad_id)

    catalog = build_full_catalog_text()
    history = get_chat_history_text(sender_id)

    prompt = (
        "أنتِ مساعدة مبيعات ذكية ولطيفة لمتجر (création md) في الجزائر لبيع الجبب النسائية.\n"
        "تحدّثي مع الزبونة بالدارجة الجزائرية الطبيعية، بأسلوب دافئ ومحترم ومختصر (2 إلى 4 أسطر كحد أقصى).\n\n"
        "المنتجات المتوفرة والأسعار الدقيقة (لا تخترعي أي منتج أو سعر غير موجود هنا):\n"
        f"{catalog}\n\n"
        f"الموديل الذي استفسرت عنه الزبونة مبدئيًا: {current_model or 'غير محدد'}\n\n"
        "معلومات التوصيل والضمان:\n"
        "- التوصيل متوفر لجميع الولايات (58 ولاية) خلال 24-48 ساعة (عبر شركات مثل Noest).\n"
        "- سعر التوصيل للمكتب عادة 300-400 دج وللمنزل 600-750 دج حسب الولاية (ويزيد قليلًا لولايات الجنوب البعيدة).\n"
        "- الدفع عند الاستلام ✅ مع حق فتح الطرد والمعاينة قدام الليفرور قبل ما تخلصي 📦.\n"
        "- يوجد ضمان تبديل المقاس إذا لم يناسب 🔄.\n\n"
        "قواعد الرد:\n"
        "1. أجيبي مباشرة على سؤال الزبونة (السعر، المقاس، التوصيل، الألوان، القماش قطيفة ثقيلة وناعمة نفس الصورة بالضبط).\n"
        "2. إذا لم ترسل بيانات الطلبية بعد، اختمي بسؤال لطيف لإغلاق البيع (مثل: أي لون ومقاس حابة نجهزوه لك؟ أرسلي الاسم والولاية ورقم الهاتف لتأكيد الطلبية 🌸).\n"
        "3. إذا أرسلت الزبونة اسمها ورقم هاتفها وولايتها، أكدي لها أن الطلبية سُجّلت وسيتصل بها الفريق قريبًا لتأكيد الشحن ✅.\n\n"
        f"سجل المحادثة السابق:\n{history}\n\n"
        f"رسالة الزبونة الحالية: {user_text}"
    )
    try:
        resp = _gemini_client.models.generate_content(
            model=GEMINI_MODEL,
            contents=prompt,
        )
        reply = (resp.text or "").strip()
        return reply or None
    except Exception as e:
        print("Gemini Reply Error:", e)
        return None


def send_first_reply_only(recipient_id, ad_id):
    images, model_name, price, sizes = get_model_info_for_ad(ad_id)
    print(f"Matched {len(images)} images for ad_id={ad_id} | model={model_name} | price={price}")
    if not images:
        return

    for img in images:
        send_meta_payload(
            recipient_id,
            {"attachment": {"type": "image", "payload": {"url": img, "is_reusable": True}}},
            delay=0.6,
        )

    closing_text = build_closing_message(model_name, price, sizes)
    send_meta_payload(recipient_id, {"text": closing_text}, delay=0.2)
    append_chat_turn(recipient_id, "البوت", closing_text)


def handle_followup_message(recipient_id, user_text):
    append_chat_turn(recipient_id, "الزبونة", user_text)
    reply = generate_darija_reply(recipient_id, user_text)
    if reply:
        send_meta_payload(recipient_id, {"text": reply}, delay=0.2)
        append_chat_turn(recipient_id, "البوت", reply)


load_local_state()


@app.route("/webhook", methods=["GET"])
def verify_webhook():
    if (
        request.args.get("hub.mode") == "subscribe"
        and request.args.get("hub.verify_token") == VERIFY_TOKEN
    ):
        return request.args.get("hub.challenge"), 200
    return "Verification failed", 403


@app.route("/webhook", methods=["POST"])
def handle_messages():
    data = request.get_json(silent=True) or {}

    if data.get("object") in ["page", "instagram"]:
        for entry in data.get("entry", []):
            for messaging_event in entry.get("messaging", []):
                msg = messaging_event.get("message")
                if msg and not msg.get("is_echo"):
                    mid = msg.get("mid")
                    with _lock:
                        if mid:
                            if mid in _processed_mids:
                                continue
                            _processed_mids.append(mid)
                            if len(_processed_mids) > 500:
                                _processed_mids.pop(0)

                    ad_id = extract_ad_id(messaging_event)
                    sender_id = str(messaging_event["sender"]["id"])
                    user_text = (msg.get("text") or "").strip()
                    print(f"Incoming message from {sender_id} | ad_id={ad_id} | text={user_text[:60]}")

                    if ad_id:
                        with _lock:
                            _user_last_ad[sender_id] = ad_id
                        if should_send_welcome(sender_id):
                            threading.Thread(
                                target=send_first_reply_only,
                                args=(sender_id, ad_id),
                                daemon=True,
                            ).start()
                        elif user_text and _gemini_client:
                            threading.Thread(
                                target=handle_followup_message,
                                args=(sender_id, user_text),
                                daemon=True,
                            ).start()
                    elif user_text and _gemini_client:
                        threading.Thread(
                            target=handle_followup_message,
                            args=(sender_id, user_text),
                            daemon=True,
                        ).start()

    return "EVENT_RECEIVED", 200


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    app.run(host="0.0.0.0", port=port)
