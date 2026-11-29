import os
import re
import csv
import io
import json
import time
import requests
from flask import Flask, request
from google import genai
from google.genai import types

app = Flask(__name__)

VERIFY_TOKEN = os.environ.get("VERIFY_TOKEN", "creation_md_2026")
PAGE_ACCESS_TOKEN = os.environ.get("PAGE_ACCESS_TOKEN")
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY")
SHEET_CSV_URL = os.environ.get("SHEET_CSV_URL")
RULES_CSV_URL = os.environ.get("RULES_CSV_URL")
ORDERS_WEBHOOK_URL = os.environ.get("ORDERS_WEBHOOK_URL")

client = genai.Client(api_key=GEMINI_API_KEY)

_cached_rows = []
_last_fetch_time = 0
_cached_rules = ""
_last_rules_time = 0
_last_seen = {}
_chat_histories = {}
_recorded_orders = set()

SESSION_TIMEOUT = 86400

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
        except Exception as e:
            print("Sheet Fetch Error:", e)
    return _cached_rows

def get_learned_rules():
    global _cached_rules, _last_rules_time
    now = time.time()
    if RULES_CSV_URL and (now - _last_rules_time > 60 or not _cached_rules):
        try:
            res = requests.get(RULES_CSV_URL, timeout=5)
            res.encoding = "utf-8"
            if res.status_code == 200:
                _cached_rules = res.text
                _last_rules_time = now
        except Exception as e:
            print("Rules Fetch Error:", e)
    return _cached_rules

def post_to_apps_script(payload_data):
    if not ORDERS_WEBHOOK_URL:
        return
    try:
        r = requests.post(ORDERS_WEBHOOK_URL, json=payload_data, timeout=10, allow_redirects=True)
        print("Webhook Post Status:", r.status_code, r.text[:150])
    except Exception as e:
        print("Webhook Post Error:", e)

def send_meta_payload(recipient_id, message_obj):
    url = f"https://graph.facebook.com/v21.0/me/messages?access_token={PAGE_ACCESS_TOKEN}"
    payload = {"recipient": {"id": recipient_id}, "message": message_obj}
    r = requests.post(url, json=payload)
    print("Meta Send Status:", r.status_code)
    time.sleep(0.35)

def send_images_list(recipient_id, image_urls):
    for img in image_urls:
        if img.startswith("http"):
            send_meta_payload(recipient_id, {
                "attachment": {"type": "image", "payload": {"url": img, "is_reusable": True}}
            })

def download_image_part(url):
    try:
        r = requests.get(url, timeout=8)
        if r.status_code == 200:
            mime = r.headers.get("Content-Type", "image/jpeg").split(";")[0]
            return types.Part.from_bytes(data=r.content, mime_type=mime)
    except Exception as e:
        print("Image Download Error:", e)
    return None

def identify_model_from_user_image(user_img_part, rows):
    prompt_parts = [
        "أنت خبير أزياء. قارن صورة الزبونة الأولى بصور مخزوننا وحدد اسم الموديل واللون بدقة (ركز على التطريز على الصدر واللون):",
        user_img_part
    ]
    seen_models = set()
    for row in rows:
        m_name = (row.get("اسم الموديل") or "").strip()
        color = (row.get("الألوان") or "").strip()
        img_url = (row.get("رابط الصورة") or "").strip()
        if m_name and img_url.startswith("http"):
            key = f"{m_name}_{color}"
            if key not in seen_models and len(seen_models) < 12:
                part = download_image_part(img_url)
                if part:
                    seen_models.add(key)
                    prompt_parts.append(f"موديل {m_name} ({color}):")
                    prompt_parts.append(part)

    prompt_parts.append("أعطِ اسم الموديل واللون فقط في 5 كلمات كحد أقصى.")
    try:
        res = client.models.generate_content(
            model="gemini-3.5-flash",
            contents=prompt_parts,
            config={"temperature": 0.1}
        )
        return res.text.strip()
    except Exception as e:
        print("Vision Match Error:", e)
        return "موديل من الكتالوج"

def send_initial_catalog_with_all_images(recipient_id):
    rows = get_catalog_rows()
    models = {}
    all_images = []

    for row in rows:
        name = (row.get("اسم الموديل") or "").strip()
        price = (row.get("السعر") or "").strip()
        sizes = (row.get("المقاسات") or "").strip()
        color = (row.get("الألوان") or "").strip()
        category = (row.get("التصنيف") or "").strip()
        status = (row.get("الحالة") or "").strip()
        img_url = (row.get("رابط الصورة") or "").strip()

        if status == "متوفر" and "اساسي" in category.replace("أ", "ا"):
            if name not in models:
                models[name] = {"price": price, "sizes": sizes, "colors": []}
            if color:
                models[name]["colors"].append(color)
            if img_url.startswith("http"):
                all_images.append(img_url)

    if not models:
        return

    lines = ["مرحبا بيك في Création md ✨ هادو موديلاتنا الأساسية المتوفرة:\n"]
    for m_name, info in models.items():
        colors_str = "، ".join(info["colors"])
        lines.append(f"👗 *{m_name}* — {info['price']} دج\n📏 المقاسات: {info['sizes']} | 🎨 الألوان: {colors_str}\n")

    lines.append("👇 شوفي الصور وقوليلي أي موديل عجبك؟")
    welcome_text = "\n".join(lines)
    send_meta_payload(recipient_id, {"text": welcome_text})
    send_images_list(recipient_id, all_images)

    _chat_histories[recipient_id] = [{"user": "بداية المحادثة", "bot": welcome_text}]
    _recorded_orders.discard(recipient_id)

def check_and_extract_order(sender_id, conversation_text, catalog_summary):
    if sender_id in _recorded_orders:
        return
    extract_prompt = (
        "استخرج بيانات الطلبية من المحادثة لمتجر Création md.\n"
        "الشرط الإلزامي للتسجيل: وجود الاسم + رقم الهاتف + الولاية أو العنوان.\n"
        "الموديل واللون والمقاس والسعر استنتجها من سياق المحادثة والمخزون (وإذا نُسي أحدها اكتب 'غير محدد').\n"
        "المخزون:\n" + catalog_summary + "\n"
        "المحادثة:\n" + conversation_text + "\n"
        'أعد JSON فقط: {"ready": true, "type": "order", "name": "...", "phone": "...", "address": "...", "model": "...", "color": "...", "size": "...", "price": "..."}\n'
        'أو إذا نقص الهاتف/الاسم/الولاية: {"ready": false}'
    )
    try:
        res = client.models.generate_content(
            model="gemini-3.5-flash-lite",
            contents=extract_prompt,
            config={"temperature": 0.0, "response_mime_type": "application/json"}
        )
        data = json.loads(res.text)
        if data.get("ready") is True and data.get("phone"):
            _recorded_orders.add(sender_id)
            post_to_apps_script(data)
    except Exception as e:
        print("Order Extraction Error:", e)

def generate_reply(sender_id, user_message):
    rows = get_catalog_rows()
    learned_rules = get_learned_rules()
    catalog_summary = ""
    model_images_map = {}

    for row in rows:
        if (row.get("الحالة") or "").strip() == "متوفر":
            m_name = (row.get("اسم الموديل") or "").strip()
            img_url = (row.get("رابط الصورة") or "").strip()
            catalog_summary += f"- {m_name} | السعر: {row.get('السعر')} | المقاسات: {row.get('المقاسات')} | اللون: {row.get('الألوان')} | التصنيف: {row.get('التصنيف')}\n"
            if m_name and img_url.startswith("http"):
                model_images_map.setdefault(m_name.lower(), []).append(img_url)

    history = _chat_histories.get(sender_id, [])
    conversation_text = ""
    for turn in history[-10:]:
        conversation_text += f"الزبون: {turn['user']}\nالبوت: {turn['bot']}\n"

    system_instruction = (
        "أنت بائع محترف وذكي في صفحة Création md للأزياء النسائية في الجزائر.\n"
        "المخزون المتوفر:\n" + catalog_summary + "\n"
        "خبرات البيع المكتسبة:\n" + learned_rules + "\n"
        "قواعد الأسلوب الصارمة (التزم بها حرفياً):\n"
        "1. الاختصار الشديد: اجعل ردك قصيراً جداً (سطرين إلى 4 أسطر كحد أقصى). ممنوع الرسائل الطويلة أو المقدمات المكررة مثل 'أهلاً بك أختي الكريمة'.\n"
        "2. لا تكرر المعلومات: إذا ذكرت السعر أو الألوان في رسالة سابقة، لا تعد سردها مرة أخرى.\n"
        "3. خطوة واحدة في كل رسالة: لا تسأل 4 أسئلة معاً فتتعب الزبونة. اسأل سؤالاً واحداً فقط يقربها من الشراء (مثلاً: حدد الموديل واللون -> ثم اسأل عن المقاس -> ثم اطلب الاسم والهاتف والولاية دفعة واحدة).\n"
        "4. الصور: إذا أرسلت الزبونة صورة، النظام يخبرك بمطابقتها؛ أجبها مباشرة على سؤالها حول ذلك الموديل. وإذا طلبت رؤية صور موديل معين أضف في آخر سطر: [SEND_IMAGES:اسم الموديل بالإنجليزية]\n"
        "5. الإقناع: طمئنها بأن القماش رفيع، الدفع عند الاستلام بعد المعاينة، والتوصيل لباب الدار.\n"
        "6. عند إرسال الاسم والهاتف والولاية: أكد لها تثبيت الطلبية بكلمات دافئة ومختصرة.\n"
        '7. التعلم الذاتي: إذا اكتشفت قاعدة بيعية جديدة مهمة أضف في آخر سطر: [LESSON:{"type":"lesson","lesson":"نص القاعدة باختصار"}]'
    )

    prompt_to_send = f"سجل المحادثة:\n{conversation_text}\nرسالة الزبون الجديدة: {user_message}"

    for m in ["gemini-3.5-flash", "gemini-3.5-flash-lite", "gemini-3.8-flash"]:
        try:
            response = client.models.generate_content(
                model=m,
                contents=prompt_to_send,
                config={"system_instruction": system_instruction, "temperature": 0.25}
            )
            raw_reply = response.text

            lesson_match = re.search(r'\[LESSON:(\{.*?\})\]', raw_reply, re.DOTALL)
            if lesson_match:
                try:
                    post_to_apps_script(json.loads(lesson_match.group(1)))
                except Exception as e:
                    print("Lesson JSON Error:", e)

            images_to_send = []
            img_match = re.search(r'\[SEND_IMAGES:(.*?)\]', raw_reply)
            if img_match:
                req_model = img_match.group(1).strip().lower()
                for k, urls in model_images_map.items():
                    if req_model in k or k in req_model:
                        images_to_send.extend(urls)

            clean_reply = re.sub(r'\[(LESSON|SEND_IMAGES):.*?\]', '', raw_reply, flags=re.DOTALL).strip()
            history.append({"user": user_message, "bot": clean_reply})
            _chat_histories[sender_id] = history[-12:]

            full_convo = conversation_text + f"الزبون: {user_message}\nالبوت: {clean_reply}\n"
            check_and_extract_order(sender_id, full_convo, catalog_summary)
            return clean_reply, images_to_send
        except Exception as e:
            print(f"Model {m} failed:", e)
            continue
    return "مرحبا بيك! ابعثيلي برك الاسم، رقم الهاتف، والولاية والمقاس باش نثبتولك الطلبية.", []

@app.route("/webhook", methods=["GET"])
def verify_webhook():
    if request.args.get("hub.mode") == "subscribe" and request.args.get("hub.verify_token") == VERIFY_TOKEN:
        return request.args.get("hub.challenge"), 200
    return "Verification failed", 403

@app.route("/webhook", methods=["POST"])
def handle_messages():
    data = request.get_json()
    now = time.time()
    if data.get("object") in ["page", "instagram"]:
        for entry in data.get("entry", []):
            for messaging_event in entry.get("messaging", []):
                msg = messaging_event.get("message")
                if msg and not msg.get("is_echo"):
                    sender_id = messaging_event["sender"]["id"]
                    user_text = msg.get("text", "").strip()
                    attachments = msg.get("attachments", [])

                    image_urls = [
                        att["payload"]["url"]
                        for att in attachments
                        if att.get("type") == "image" and att.get("payload", {}).get("url")
                    ]

                    if not user_text and not image_urls:
                        continue

                    last_time = _last_seen.get(sender_id, 0)
                    _last_seen[sender_id] = now
                    is_first_message = (now - last_time) > SESSION_TIMEOUT

                    if is_first_message:
                        send_initial_catalog_with_all_images(sender_id)

                    combined_user_input = user_text
                    if image_urls:
                        rows = get_catalog_rows()
                        img_part = download_image_part(image_urls[0])
                        if img_part:
                            matched_desc = identify_model_from_user_image(img_part, rows)
                            combined_user_input = f"[الزبونة أرسلت صورة تطابق: {matched_desc}] {user_text}".strip()

                    if combined_user_input and (not is_first_message or image_urls or len(user_text) > 6):
                        reply, extra_images = generate_reply(sender_id, combined_user_input)
                        send_meta_payload(sender_id, {"text": reply})
                        if extra_images:
                            send_images_list(sender_id, extra_images)

    return "EVENT_RECEIVED", 200

if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    app.run(host="0.0.0.0", port=port)
