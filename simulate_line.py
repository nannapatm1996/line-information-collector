"""
Pretend to be LINE: send signed test messages to your running webhook.
No LINE account, group, or tunnel needed. Text only: photos can only be
tested with real LINE, because the bot downloads them from LINE's servers.

1. Start the app (in another terminal):
     python -m uvicorn main:app --host 127.0.0.1 --port 8000
2. Run:
     python simulate_line.py                      -> sends the sample messages below
     python simulate_line.py "เครื่องทอ 3 ผ้าขาด 20 เมตร"   -> sends your own message
     python simulate_line.py --file messages.txt  -> one message per line
     add  --group Cweaving  to pretend the messages come from a specific
     department group (default: Csandbox). Then set that group's department
     in the line_groups table and send again.
"""
import base64
import hashlib
import hmac
import json
import os
import sys
import time

import requests
from dotenv import load_dotenv

load_dotenv()
URL = os.getenv("SIM_WEBHOOK_URL", "http://127.0.0.1:8000/webhook")
SECRET = os.environ["LINE_CHANNEL_SECRET"]

SAMPLES = [
    "เครื่องทอ 5 กะดึก ผ้าขาด 30 เมตร",
    "เคลือบ 2 หยุด 45 นาที มอเตอร์ร้อน",
    "ตัดผ้า เสียหน่อย",
    "กินข้าวกันยัง",
    "Loom 12 night shift: 8 kg yarn waste",
]

args = sys.argv[1:]
group_id = "Csandbox"
if "--group" in args:
    i = args.index("--group"); group_id = args[i + 1]; del args[i:i + 2]

if len(args) > 1 and args[0] == "--file":
    with open(args[1], encoding="utf-8") as f:
        messages = [l.strip() for l in f if l.strip()]
elif args:
    messages = args
else:
    messages = SAMPLES

for i, text in enumerate(messages, 1):
    body = json.dumps({"destination": "Usim", "events": [{
        "type": "message",
        "timestamp": int(time.time() * 1000),
        "replyToken": "sim",
        "source": {"type": "group", "groupId": group_id, "userId": "Usandbox"},
        "message": {"type": "text", "id": f"sim{time.time_ns()}{i}", "text": text},
    }]}, ensure_ascii=False).encode("utf-8")
    sig = base64.b64encode(hmac.new(SECRET.encode(), body, hashlib.sha256).digest()).decode()
    r = requests.post(URL, data=body, timeout=60,
                      headers={"Content-Type": "application/json", "x-line-signature": sig})
    print(f"{r.status_code}  {text}")
