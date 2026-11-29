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
        r = requests.post(ORDERS_WEBHOOK_URL, json=payload_data, timeout=8)
        print("Webhook Post Status:", r.status_code, r.text)
    except Exception as e:
        print("Webhook Post Error:", e)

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
    learned_rules = get_learned_rules()
    catalog_summary = ""
    for row in rows:
        if (row.get("الحالة") or "").strip() == "متوفر":
            catalog_summary += f"- {row.get('اسم الموديل')} | السعر: {row.get('السعر')} | المقاسات: {row.get('المقاسات')} | اللون: {row.get('الألوان')} | التصنيف: {row.get('التصنيف')}\n"

    history = _chat_histories.get(sender_id, [])
    conversation_text = ""
    for turn in history[-8:]:
        conversation_text += f"الزبون: {turn['user']}\nالبوت: {turn['bot']}\n"

    system_instruction = f"""
أنت مستشار مبيعات محترف لصفحة "Création md" للأزياء النسائية في الجزائر.
هدفك تحويل المحادثات إلى مبيعات حقيقية بأسلوب راقٍ ومقنع بالدارجة الجزائرية (بدون إرسال أي روابط أو صور).

المخزون المتوفر حالياً:
---
{catalog_summary}
---

الخبرات وقواعد البيع المكتسبة من المحادثات السابقة (طبّقها بذكاء):
---
{learned_rules}
---

استراتيجية البيع والتعلم الذاتي:
1. الزبون استلم بالفعل صور الموديلات الأساسية في بداية المحادثة؛ لا ترسل أي روابط صور أبداً.
2. إذا طلب الزبون رؤية الموديلات الثانوية، اذكر له أسماء وأسعار ومقاسات وألوان الموديلات التي تصنيفها "ثانوي" فقط.
3. عالج تردد الزبون بذكاء: أبرز جودة القماش والخياطة، الدفع عند الاستلام بعد المعاينة، واختم ردك بسؤال يقود للطلب (مثلاً: "نثبتلك اللون الفلاني؟").
4. **عند اكتمال معلومات الزبون (الاسم الكامل، رقم الهاتف، الولاية والبلدية، الموديل، اللون، المقاس):**
   - أكد له تثبيت الطلبية بالدارجة.
   - أضف في نهاية
