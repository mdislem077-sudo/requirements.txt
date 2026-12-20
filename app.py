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
GEMINI_MODEL = os.environ.get("GEMINI_MODEL", "gemini-2.5-flash")

SESSION_TIMEOUT = 86400  # 24 ساعة بالثواني
STATE_FILE = os.environ.get("STATE_FILE", "greeted_users.json")
CLOSING_MESSAGE = "مرحبا بك يشرفنا التعامل معكم"
VALID_STATUSES = {"متوفر", "نقد"}

_cached_rows = []
_last_fetch_time = 0
_local_last_greeted = {}
_processed_mids = []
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
        print(f"Skipping {sender_id}: still within 24h ({remaining_hours}h left)")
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


def get_images_for_ad(ad_id):
    if not ad_id:
        return []

    rows = get_catalog_rows()
    matched = []
    for row in rows:
        status = (row.get("الحالة") or "").strip()
        img_url = (row.get("رابط الصورة") or "").strip()
        if status not in VALID_STATUSES or not img_url.startswith("http"):
            continue

        ad_ids_raw = str(row.get("ad_ids") or "")
        ad_ids_list = [x.strip() for x in ad_ids_raw.split(",") if x.strip()]
        if ad_id in ad_ids_list:
            matched.append(img_url)
    return matched


def build_catalog_summary(ad_id=None):
    rows = get_catalog_rows()
    models = {}
    for row in rows:
        status = (row.get("الحالة") or "").strip()
        if status not in VALID_STATUSES:
            continue
        if ad_id:
            ad_ids_raw = str(row.get("ad_ids") or "")
            ad_ids_list = [x.strip() for x in ad_ids_raw.split(",") if x.strip()]
            if ad_id not in ad_ids_list:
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


def generate_ai_reply(user_text, ad_id=None):
    if not _gemini_client:
        return CLOSING_MESSAGE

    catalog = build_catalog_summary(ad_id=ad_id) or build_catalog_summary()
    prompt = (
        "أنت بائعة لطيفة ومحترفة لمتجر création md في الجزائر لبيع الجبب النسائية.\n"
        "أجيبي الزبونة بالدارجة الجزائرية الواضحة وبأسلوب مختصر ومباشر (3 إلى 5 أسطر كحد أقصى).\n"
        "اعتمدي فقط على هذه المنتجات المتوفرة:\n"
        f"{catalog}\n\n"
        "معلومات مهمة:\n"
        "- التوصيل متوفر لجميع الولايات الـ 58 والدفع عند الاستلام.\n"
        "- إذا أرادت الزبونة الطلب، اطلبي منها: الاسم الكامل، الولاية والبلدية، رقم الهاتف، اسم الموديل والمقاس واللون.\n"
        f"رسالة الزبونة: {user_text or 'استفسار عن الموديل'}"
    )
    try:
        resp = _gemini_client.models.generate_content(
            model=GEMINI_MODEL,
            contents=prompt,
        )
        text = (resp.text or "").strip()
        return text or CLOSING_MESSAGE
    except Exception as e:
        print("Gemini Reply Error:", e)
        return CLOSING_MESSAGE


def send_first_reply_only(recipient_id, ad_id, user_text=""):
    images = get_images_for_ad(ad_id)
    for img in images:
        send_meta_payload(
            recipient_id,
            {"attachment": {"type": "image", "payload": {"url": img, "is_reusable": True}}},
            delay=0.6,
        )

    reply_text = generate_ai_reply(user_text, ad_id=ad_id)
    send_meta_payload(recipient_id, {"text": reply_text}, delay=0.2)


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
                        if should_send_welcome(sender_id):
                            threading.Thread(
                                target=send_first_reply_only,
                                args=(sender_id, ad_id, user_text),
                                daemon=True,
                            ).start()
                    elif _gemini_client and user_text:
                        threading.Thread(
                            target=send_meta_payload,
                            args=(sender_id, {"text": generate_ai_reply(user_text)}),
                            daemon=True,
                        ).start()

    return "EVENT_RECEIVED", 200


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    app.run(host="0.0.0.0", port=port)
