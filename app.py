import os
import csv
import io
import time
import threading
import requests
from flask import Flask, request

app = Flask(__name__)

VERIFY_TOKEN = os.environ.get("VERIFY_TOKEN", "creation_md_2026")
PAGE_ACCESS_TOKEN = os.environ.get("PAGE_ACCESS_TOKEN")
SHEET_CSV_URL = os.environ.get("SHEET_CSV_URL")

_cached_rows = []
_last_fetch_time = 0
_last_seen = {}
_processed_mids = []

SESSION_TIMEOUT = 86400  # 24 ساعة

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
    payload = {"recipient": {"id": recipient_id}, "message": message_obj}
    requests.post(url, json=payload)
    time.sleep(0.35)

def send_first_reply_only(recipient_id):
    rows = get_catalog_rows()
    all_images = []

    for row in rows:
        category = (row.get("التصنيف") or "").strip()
        status = (row.get("الحالة") or "").strip()
        img_url = (row.get("رابط الصورة") or "").strip()

        if status == "متوفر" and "اساسي" in category.replace("أ", "ا"):
            if img_url.startswith("http"):
                all_images.append(img_url)

    # 1. إرسال صور كامل الموديلات المتوفرة أولاً
    for img in all_images:
        send_meta_payload(recipient_id, {
            "attachment": {"type": "image", "payload": {"url": img, "is_reusable": True}}
        })

    # 2. إرسال رسالتك المخصصة بعد الصور
    closing_message = (
        "مرحبا بك ماعليك غير تخيري لمودال تاعك مواش بعثنالك لفوق او نتهلاو فيك "
        "الدفع عند الاستلام تفتحي طلبيتك او tverifyiha هدفنا اسعادكم ♥️ ورضاكم"
    )
    send_meta_payload(recipient_id, {"text": closing_message})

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
                    mid = msg.get("mid")
                    if mid:
                        if mid in _processed_mids:
                            continue
                        _processed_mids.append(mid)
                        if len(_processed_mids) > 500:
                            _processed_mids.pop(0)

                    sender_id = messaging_event["sender"]["id"]
                    last_time = _last_seen.get(sender_id, 0)
                    _last_seen[sender_id] = now

                    if (now - last_time) > SESSION_TIMEOUT:
                        threading.Thread(target=send_first_reply_only, args=(sender_id,)).start()

    return "EVENT_RECEIVED", 200

if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    app.run(host="0.0.0.0", port=port)
