import os
import re
import csv
import io
import json
import time
import requests
from flask import Flask, request
from google import genai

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
        print("ERROR: ORDERS_WEBHOOK_URL missing")
        return
    try:
        r = requests.post(ORDERS_WEBHOOK_URL, json=payload_data, timeout=10, allow_redirects=True)
        print("Webhook Post Status:", r.status_code, r.text[:200])
    except Exception as e:
        print("Webhook Post Error:", e)

def send_meta_payload(recipient_id, message_obj):
    url = f"https://graph.facebook.com/v21.0/me/messages?access_token={PAGE_ACCESS_TOKEN}"
    payload = {"recipient": {"id": recipient_id}, "message": message_obj}
    r = requests.post(url, json=payload)
    print("Meta Send Status:", r.status_code)
    time.sleep(0.35)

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
        send_meta_payload(recipient_id, {"text": "مرحبا بيك في Création md! كيفاش نقدر نعاونك اليوم؟"})
        return

    lines = ["مرحبا بيك في Création md! هادو هما الموديلات الأساسية المتوفرة عندنا حالياً:\n"]
    for m_name, info in models.items():
        colors_str = "، ".join(info["colors"])
        lines.append(f"✨ *{m_name}*\n💰 السعر: {info['price']} دج\n📏 المقاسات: {info['sizes']}\n🎨 الألوان المتوفرة: {colors_str}\n")

    lines.append("👇 راني بعثتلك صور كامل الألوان المتوفرة. قوليلي أي موديل ولون عجبك باش نثبتولك الطلبية (وإذا تحبي تشوفي موديلات أخرى ثانوية عندنا قوليلي)!")
    welcome_text = "\n".join(lines)
    send_meta_payload(recipient_id, {"text": welcome_text})

    for img in all_images:
        send_meta_payload(recipient_id, {
            "attachment": {"type": "image", "payload": {"url": img, "is_reusable": True}}
        })

    _chat_histories[recipient_id] = [{"user": "سلام", "bot": welcome_text}]
    _recorded_orders.discard(recipient_id)

def check_and_extract_order(sender_id, conversation_text, catalog_summary):
    if sender_id in _recorded_orders:
        return
    extract_prompt = (
        "استخرج معلومات الطلبية من المحادثة التالية لمتجر Création md.\n"
        "الشرط الأساسي لتسجيل الطلبية هو وجود: الاسم، رقم الهاتف، والولاية أو العنوان.\n"
        "باقي المعلومات (الموديل، اللون، المقاس، السعر) استنتجها من سياق المحادثة والمخزون، وإذا لم يحدد الزبون أحدها اكتب 'غير محدد'.\n"
        "المخزون:\n" + catalog_summary + "\n"
        "المحادثة:\n" + conversation_text + "\n"
        "أعد كائن JSON فقط بهذا الشكل:\n"
        '{"ready": true, "type": "order", "name": "...", "phone": "...", "address": "...", "model": "...", "color": "...", "size": "...", "price": "..."}\n'
        'وإذا لم يعطِ الزبون رقم الهاتف أو الاسم أو الولاية بعد أعد: {"ready": false}'
    )
    try:
        res = client.models.generate_content(
            model="gemini-3.5-flash-lite",
            contents=extract_prompt,
            config={"temperature": 0.0, "response_mime_type": "application/json"}
        )
        print("Order Check Result:", res.text)
        data = json.loads(res.text)
        if data.get("ready") is True and data.get("phone"):
            _recorded_orders.add(sender_id)
            post_to_apps_script(data)
    except Exception as e:
        print("Order Extraction Error:", e)

def generate_text_only_reply(sender_id, user_message):
    rows = get_catalog_rows()
    learned_rules = get_learned_rules()
    catalog_summary = ""
    for row in rows:
        if (row.get("الحالة") or "").strip() == "متوفر":
            catalog_summary += f"- {row.get('اسم الموديل')} | السعر: {row.get('السعر')} | المقاسات: {row.get('المقاسات')} | اللون: {row.get('الألوان')} | التصنيف: {row.get('التصنيف')}\n"

    history = _chat_histories.get(sender_id, [])
    conversation_text = ""
    for turn in history[-8:]:
        conversation_text += f"الزبون: {turn['user']}\nالبوت: {turn['bot']}\n"

    system_instruction = (
        "أنت مستشار مبيعات محترف لصفحة Création md للأزياء النسائية في الجزائر.\n"
        "تحدث بالدارجة الجزائرية المهذبة والمقنعة (بدون إرسال أي روابط أو صور).\n"
        "المخزون المتوفر:\n" + catalog_summary + "\n"
        "قواعد البيع المكتسبة:\n" + learned_rules + "\n"
        "القواعد:\n"
        "1. الزبون استلم صور الموديلات الأساسية؛ لا ترسل أي روابط صور.\n"
        "2. إذا طلب الزبون الموديلات الثانوية اذكر له أسماء وأسعار ومقاسات وألوان الموديلات التي تصنيفها ثانوي فقط.\n"
        "3. لإتمام الطلبية اطلب (الاسم الكامل، رقم الهاتف، الولاية والبلدية، الموديل، اللون، المقاس).\n"
        "4. عند اكتمال المعلومات أكد له تثبيت الطلبية مع الدفع عند الاستلام.\n"
        '5. إذا لاحظت قاعدة بيعية جديدة مهمة أضف في آخر سطر: [LESSON:{"type":"lesson","lesson":"نص القاعدة"}]'
    )

    prompt_to_send = f"سجل المحادثة:\n{conversation_text}\nرسالة الزبون الجديدة: {user_message}"

    for m in ["gemini-3.5-flash-lite", "gemini-3.5-flash", "gemini-3.8-flash"]:
        try:
            response = client.models.generate_content(
                model=m,
                contents=prompt_to_send,
                config={"system_instruction": system_instruction, "temperature": 0.3}
            )
            raw_reply = response.text

            lesson_match = re.search(r'\[LESSON:(\{.*?\})\]', raw_reply, re.DOTALL)
            if lesson_match:
                try:
                    post_to_apps_script(json.loads(lesson_match.group(1)))
                except Exception as e:
                    print("Lesson JSON Error:", e)

            clean_reply = re.sub(r'\[LESSON:\{.*?\}\]', '', raw_reply, flags=re.DOTALL).strip()
            history.append({"user": user_message, "bot": clean_reply})
            _chat_histories[sender_id] = history[-10:]

            full_convo = conversation_text + f"الزبون: {user_message}\nالبوت: {clean_reply}\n"
            check_and_extract_order(sender_id, full_convo, catalog_summary)
            return clean_reply
        except Exception as e:
            print(f"Model {m} failed:", e)
            continue
    return "مرحبا بيك! تقدر تبعثلنا الاسم ورقم الهاتف والولاية والمقاس باش نثبتولك الطلبية."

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
                if messaging_event.get("message") and not messaging_event["message"].get("is_echo"):
                    sender_id = messaging_event["sender"]["id"]
                    user_text = messaging_event["message"].get("text")
                    if user_text:
                        last_time = _last_seen.get(sender_id, 0)
                        _last_seen[sender_id] = now

                        if (now - last_time) > SESSION_TIMEOUT:
                            send_initial_catalog_with_all_images(sender_id)
                        else:
                            reply = generate_text_only_reply(sender_id, user_text)
                            send_meta_payload(sender_id, {"text": reply})
    return "EVENT_RECEIVED", 200

if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    app.run(host="0.0.0.0", port=port)
