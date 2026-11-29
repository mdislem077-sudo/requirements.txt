import os
import re
import time
import requests
from flask import Flask, request
from google import genai

app = Flask(__name__)

VERIFY_TOKEN = os.environ.get("VERIFY_TOKEN", "creation_md_2026")
PAGE_ACCESS_TOKEN = os.environ.get("PAGE_ACCESS_TOKEN")
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY")
SHEET_CSV_URL = os.environ.get("SHEET_CSV_URL")

client = genai.Client(api_key=GEMINI_API_KEY)

_cached_catalog = ""
_last_fetch_time = 0
_chat_histories = {}

def get_live_catalog():
    global _cached_catalog, _last_fetch_time
    now = time.time()
    if SHEET_CSV_URL and (now - _last_fetch_time > 60 or not _cached_catalog):
        try:
            res = requests.get(SHEET_CSV_URL, timeout=5)
            res.encoding = "utf-8"
            if res.status_code == 200:
                _cached_catalog = res.text
                _last_fetch_time = now
        except Exception as e:
            print("Sheet Fetch Error:", e)
    return _cached_catalog

def generate_ai_reply(sender_id, user_message):
    catalog_data = get_live_catalog()
    
    history = _chat_histories.get(sender_id, [])
    is_first_message = len(history) == 0

    system_instruction = f"""
أنت مساعد المبيعات الرسمي لصفحة "Création md" للأزياء النسائية الراقية في الجزائر.

بيانات المخزون الحالية (اسم الموديل | السعر | المقاسات | الألوان | التصنيف | الحالة | رابط الصورة):
---
{catalog_data}
---

قواعد العمل الصارمة:
1. تجاهل تماماً أي سطر حالته "نفذ" أو غير "متوفر"، ولا تذكره ولا ترسل صورته أبداً.
2. في الرسالة الأولى للزبون (أو عندما يسأل عن الموديلات المتوفرة):
   - اعرض **كل الموديلات والألوان** التي تصنيفها "اساسي" وحالتها "متوفر" بالكامل دون اختصار أو الاكتفاء بلون واحد.
   - اكتب تفاصيل كل موديل (الاسم، السعر، المقاسات، وكل ألوانه المتوفرة).
   - لكل لون متوفر من هذه الموديلات الأساسية، ضع رابط صورته في سطر مستقل تحته مباشرة بصيغة: [IMG:الرابط_هنا] حتى تصل الزبون صور جميع الألوان المتوفرة.
   - في نهاية الرسالة، اسأله بلطف: "أي موديل ولون عجبك باش نثبتولك الطلبية؟ (وإذا تحبي تشوفي موديلات أخرى ثانوية عندنا قوليلي)".
3. إذا طلب الزبون رؤية الموديلات الثانوية أو المزيد:
   - اعرض له **جميع** الموديلات والألوان التي تصنيفها "ثانوي" وحالتها "متوفر" مع صور كل ألوانها بصيغة [IMG:الرابط_هنا].
4. إغلاق الطلبية ومتابعة الزبون:
   - رافق الزبون خطوة بخطوة حتى يختار الموديل واللون والمقاس.
   - اطلب منه إرسال معلومات التوصيل: (الاسم الكامل، رقم الهاتف، الولاية والبلدية، والمقاس واللون).
   - بعد أن يرسل الزبون معلوماته، لخّص له الطلبية (الموديل، اللون، المقاس، السعر الإجمالي، الاسم، الهاتف، العنوان) وأكد له أن الطلبية مسجلة وسيتم التواصل معه لتأكيد الإرسال، وأن الدفع عند الاستلام.
5. تحدث بالدارجة الجزائرية المهذبة والراقية، بأسلوب ودود ومقنع للبيع.
"""

    conversation_text = ""
    for turn in history[-8:]:
        conversation_text += f"الزبون: {turn['user']}\nالبوت: {turn['bot']}\n"
    
    if is_first_message:
        prompt_to_send = f"[هذه أول رسالة من الزبون، طبّق القاعدة رقم 2 واعرض كل الموديلات الأساسية مع صور جميع الألوان المتوفرة]\nالزبون: {user_message}"
    else:
        prompt_to_send = f"سجل المحادثة السابقة:\n{conversation_text}\nرسالة الزبون الجديدة: {user_message}"

    models_to_try = ["gemini-3.5-flash-lite", "gemini-3.5-flash", "gemini-3.8-flash"]
    for m in models_to_try:
        try:
            response = client.models.generate_content(
                model=m,
                contents=prompt_to_send,
                config={
                    "system_instruction": system_instruction,
                    "temperature": 0.3,
                }
            )
            reply_text = response.text
            history.append({"user": user_message, "bot": reply_text})
            _chat_histories[sender_id] = history[-10:]
            return reply_text
        except Exception as e:
            print(f"Model {m} failed:", e)
            continue
    return "مرحبا بيك في Création md! وصلتنا رسالتك، راح يرد عليك فريقنا في أقرب وقت."

def send_meta_payload(recipient_id, message_obj):
    url = f"https://graph.facebook.com/v21.0/me/messages?access_token={PAGE_ACCESS_TOKEN}"
    payload = {
        "recipient": {"id": recipient_id},
        "message": message_obj
    }
    r = requests.post(url, json=payload)
    print("Meta Send Status:", r.status_code, r.text)
    time.sleep(0.4)

def send_formatted_reply(recipient_id, raw_text):
    image_urls = re.findall(r'\[IMG:(https?://[^\]]+)\]', raw_text)
    clean_text = re.sub(r'\[IMG:https?://[^\]]+\]', '', raw_text).strip()
    
    if clean_text:
        send_meta_payload(recipient_id, {"text": clean_text})
        
    for img_url in image_urls:
        send_meta_payload(recipient_id, {
            "attachment": {
                "type": "image",
                "payload": {"url": img_url.strip(), "is_reusable": True}
            }
        })

@app.route("/webhook", methods=["GET"])
def verify_webhook():
    mode = request.args.get("hub.mode")
    token = request.args.get("hub.verify_token")
    challenge = request.args.get("hub.challenge")
    if mode == "subscribe" and token == VERIFY_TOKEN:
        return challenge, 200
    return "Verification failed", 403

@app.route("/webhook", methods=["POST"])
def handle_messages():
    data = request.get_json()
    if data.get("object") in ["page", "instagram"]:
        for entry in data.get("entry", []):
            for messaging_event in entry.get("messaging", []):
                if messaging_event.get("message") and not messaging_event["message"].get("is_echo"):
                    sender_id = messaging_event["sender"]["id"]
                    user_text = messaging_event["message"].get("text")
                    if user_text:
                        reply = generate_ai_reply(sender_id, user_text)
                        send_formatted_reply(sender_id, reply)
    return "EVENT_RECEIVED", 200

if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    app.run(host="0.0.0.0", port=port)
