import os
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

def generate_ai_reply(user_message):
    catalog_data = get_live_catalog()
    system_instruction = f"""
أنت مساعد خدمة الزبائن الرسمي لصفحة "Création md" المتخصصة في الأزياء النسائية الراقية في الجزائر.

قائمة المنتجات والأسعار والتوصيل المحدّثة:
---
{catalog_data}
---

قواعد المحادثة:
1. تحدث بالدارجة الجزائرية المهذبة والراقية (أسلوب دافئ، محترم، ومباشر).
2. اعتمد على القائمة أعلاه لإعطاء الأسعار، المقاسات، الألوان، وتكلفة التوصيل.
3. إذا سأل الزبون عن موديل غير موجود في القائمة أو أرسل صورة بدون اسم، اطلب منه بلطف اسم الموديل أو انتظار تأكيد فريقنا.
4. للطلب: اطلب من الزبون إرسال (الاسم الكامل، رقم الهاتف، الولاية والبلدية، والمقاس واللون المطلوب) مع التذكير أن الدفع عند الاستلام.
5. اجعل ردودك قصيرة ومفيدة (3 إلى 4 أسطر كحد أقصى).
"""
    models_to_try = ["gemini-3.5-flash-lite", "gemini-3.5-flash", "gemini-3.8-flash"]
    for m in models_to_try:
        try:
            response = client.models.generate_content(
                model=m,
                contents=user_message,
                config={
                    "system_instruction": system_instruction,
                    "temperature": 0.4,
                }
            )
            print(f"Success with model: {m}")
            return response.text
        except Exception as e:
            print(f"Model {m} failed:", e)
            continue
    return "مرحبا بيك في Création md! وصلتنا رسالتك، راح يرد عليك فريقنا في أقرب وقت."

def send_meta_message(recipient_id, message_text):
    url = f"https://graph.facebook.com/v21.0/me/messages?access_token={PAGE_ACCESS_TOKEN}"
    payload = {
        "recipient": {"id": recipient_id},
        "message": {"text": message_text}
    }
    r = requests.post(url, json=payload)
    print("Meta Send Status:", r.status_code, r.text)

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
                        reply = generate_ai_reply(user_text)
                        send_meta_message(sender_id, reply)
    return "EVENT_RECEIVED", 200

if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    app.run(host="0.0.0.0", port=port)
