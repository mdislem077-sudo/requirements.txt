import os
import requests
from flask import Flask, request
from google import genai

app = Flask(__name__)

VERIFY_TOKEN = os.environ.get("VERIFY_TOKEN", "creation_md_2026")
PAGE_ACCESS_TOKEN = os.environ.get("PAGE_ACCESS_TOKEN")
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY")

client = genai.Client(api_key=GEMINI_API_KEY)

SYSTEM_INSTRUCTION = """
أنت مساعد خدمة الزبائن الرسمي لصفحة "Création md" المتخصصة في الأزياء النسائية الراقية (جلبابات، أزياء تقليدية وعصرية، وملابس نسائية) في الجزائر.
قواعد المحادثة:
1. تحدث بالدارجة الجزائرية المهذبة والراقية (أسلوب محترم، دافئ، ومباشر).
2. إذا سأل الزبون عن السعر أو المقاسات أو الألوان: اطلب منه بلطف إرسال صورة الموديل أو اسمه إذا لم يحدده، وأخبره أن فريقنا سيؤكد معه التوفر حالاً.
3. التوصيل: متوفر لـ 58 ولاية والدفع عند الاستلام (Main à main).
4. للطلب: اطلب من الزبون إرسال (الاسم الكامل، رقم الهاتف، الولاية والبلدية، والمقاس/اللون المطلوب).
5. اجعل ردودك قصيرة ومفيدة (لا تتجاوز 3 أسطر) ولا تخرج عن موضوع المتجر.
"""

def generate_ai_reply(user_message):
    try:
        response = client.models.generate_content(
            model="gemini-2.5-flash",
            contents=user_message,
            config={
                "system_instruction": SYSTEM_INSTRUCTION,
                "temperature": 0.6,
            }
        )
        return response.text
    except Exception as e:
        print("Gemini Error:", e)
        return "مرحبا بيك في Création md! وصلتنا رسالتك، راح يرد عليك فريقنا في أقرب وقت."

def send_meta_message(recipient_id, message_text):
    url = f"https://graph.facebook.com/v21.0/me/messages?access_token={PAGE_ACCESS_TOKEN}"
    payload = {
        "recipient": {"id": recipient_id},
        "message": {"text": message_text}
    }
    requests.post(url, json=payload)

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
