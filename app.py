import os
import csv
import io
import json
import time
import threading
import requests
from flask import Flask, request

app = Flask(__name__)

VERIFY_TOKEN = os.environ.get("VERIFY_TOKEN", "creation_md_2026")
PAGE_ACCESS_TOKEN = os.environ.get("PAGE_ACCESS_TOKEN")
SHEET_CSV_URL = os.environ.get("SHEET_CSV_URL")
STATE_WEBAPP_URL = os.environ.get("STATE_WEBAPP_URL")

SESSION_TIMEOUT = 86400  # 24 ساعة بالثواني (24 * 60 * 60)
STATE_FILE = os.environ.get("STATE_FILE", "greeted_users.json")

_cached_rows = []
_last_fetch_time = 0
_local_last_greeted = {}
_processed_mids = []
_lock = threading.Lock()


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

    # إذا لم تمر 24 ساعة كاملة من آخر إرسال، لا ترسل ولا تغير الوقت
    if last_greeted > 0 and elapsed < SESSION_TIMEOUT:
        remaining_hours = round((SESSION_TIMEOUT - elapsed) / 3600, 1)
        print(f"Skipping {sender_id}: still within 24h ({remaining_hours}h left)")
        return False

    # نحجز الوقت مباشرة قبل بدء الإرسال باش ما يدخلش طلب ثاني في نفس الثانية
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
        except Exception as e:
            print("Sheet Fetch Error:", e)
    return _cached_rows


def send_meta_payload(recipient_id, message_obj):
    url = f"https://graph.facebook.com/v21.0/me/messages?access_token={PAGE_ACCESS_TOKEN}"
    payload = {"recipient": {"id": recipient_id}, "message": message_obj}
    try:
        requests.post(url, json=payload, timeout=10)
    except Exception as e:
        print("Send Error:", e)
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

    for img in all_images:
        send_meta_payload(
            recipient_id,
            {"attachment": {"type": "image", "payload": {"url": img, "is_reusable": True}}},
        )

    closing_message = (
        "Black friday promo 🔥 قطيفة ثقيلة ماشي لي تشرب لمقاسات مل m حتا 5 xl "
        "كل مودال واش فيه ماتحرجوناش برك كمية محدودة ❌ لطاي كل مودال واش فيه الله غالب"
    )
    send_meta_payload(recipient_id, {"text": closing_message})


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

                    sender_id = str(messaging_event["sender"]["id"])
                    if should_send_welcome(sender_id):
                        threading.Thread(
                            target=send_first_reply_only, args=(sender_id,), daemon=True
                        ).start()

    return "EVENT_RECEIVED", 200


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    app.run(host="0.0.0.0", port=port)
