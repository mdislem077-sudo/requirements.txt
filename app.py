import os
import csv
import io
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

_cached_rows = []
_last_fetch_time = 0
_last_seen = {}
_chat_histories = {}

# مدة انتهاء الجلسة بالثواني (86400 ثانية = 24 ساعة)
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

def send_meta_payload(recipient_id, message_obj):
    url = f"https://graph.facebook.com/v21.0/me/messages?access_token={PAGE_ACCESS_TOKEN}"
    payload = {
        "recipient": {"id": recipient_id},
        "message": message_obj
    }
    r = requests.post(url, json=payload)
    print("Meta Send Status:", r.status_code, r.text)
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
                models[name] = {
                    "price": price,
                    "sizes": sizes,
                    "colors": []
                }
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
            "attachment": {
                "type": "image",
                "payload": {"url": img, "is_reusable": True}
            }
        })

    _chat_histories[recipient_id] = [
        {"user": "سلام", "bot": welcome_text + "\n[تم إرسال جميع صور الموديلات الأساسية للزبون]"}
    ]

def generate_text_only_reply(sender_id, user_message):
    rows = get_catalog_rows()
    catalog_summary = ""
    for row in rows:
        if (row.get("الحالة") or "").strip() == "متوفر":
            catalog_summary += f"- {row.get('اسم الموديل')} | السعر: {row.get('السعر')} | المقاسات: {row.get('المقاسات')} | اللون: {row.get('الألوان')} | التصنيف: {row.get('التصنيف')}\n"

    history = _chat_histories.get(sender_id, [])
    conversation_text = ""
    for turn in history[-8:]:
        conversation_text += f"الزبون: {turn['user']}\nالبوت: {turn['bot']}\n"

    system_instruction = f"""
أنت مساعد المبيعات الرسمي لصفحة "Création md" للأزياء النسائية في الجزائر.
مهمتك الآن هي التحدث بالدارجة الجزائرية المهذبة مع الزبون لإتمام طلبيته أو الإجابة عن أسئلته (بدون إرسال أي روابط أو صور).

المخزون المتوفر حالياً:
---
{catalog_summary}
---

قواعد المحادثة:
1. الزبون قد استلم بالفعل جميع صور الموديلات الأساسية في بداية المحادثة؛ لا ترسل أي روابط صور أو وسوم [IMG] أبداً.
2. إذا طلب الزبون رؤية الموديلات الثانوية، اذكر له أسماء وأسعار ومقاسات وألوان الموديلات التي تصنيفها "ثانوي" فقط.
3. لإتمام الطلبية: اطلب من الزبون بلطف إرسال (الاسم الكامل، رقم الهاتف، الولاية والبلدية، والمقاس واللون المطلوب).
4. عندما يعطيك الزبون معلوماته، لخّص له الطلبية كاملة مع السعر وأكد له أن التوصيل متوفر والدفع عند الاستلام.
5. اجعل ردودك قصيرة، دافئة، ومباشرة.
"""

    prompt_to_send = f"سجل المحادثة:\n{conversation_text}\nرسالة الزبون الجديدة: {user_message}"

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
    return "مرحبا بيك! تقدر تبعثلنا الاسم ورقم الهاتف والولاية والمقاس باش نثبتولك الطلبية."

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
