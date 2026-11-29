"""
LINE collector, stage 1: LINE -> database. No AI, no reports.

What it does:
  - receives every message LINE pushes to /webhook (signature checked)
  - registers each LINE group the first time it is seen (one group = one department)
  - remembers who posted (LINE display name, looked up once per person)
  - saves every message as it was sent: text, photo, sticker, file, ...
  - downloads photos right away (LINE only keeps content for a limited time),
    optionally shrinking them (IMAGE_MAX_SIDE), and records each file's size
  - ignores LINE's re-deliveries, so a message is never saved twice

Run:  python -m uvicorn main:app --host 127.0.0.1 --port 8000
Then expose /webhook over HTTPS (Tailscale Funnel or Cloudflare Tunnel) and set
https://<your-host>/webhook as the webhook URL in the LINE Developers console.

Works with SQL Server, PostgreSQL or SQLite (set DATABASE_URL in .env).
"""

import base64
import hashlib
import hmac
import json
import os
from datetime import datetime, timezone

import requests
from dotenv import load_dotenv
from fastapi import FastAPI, Header, HTTPException, Request
from sqlalchemy import (Column, DateTime, Integer, MetaData, Table, Unicode, UnicodeText,
                        create_engine, insert, select)
from sqlalchemy.exc import IntegrityError

load_dotenv()

CHANNEL_SECRET = os.environ["LINE_CHANNEL_SECRET"]
CHANNEL_TOKEN = os.getenv("LINE_CHANNEL_ACCESS_TOKEN", "")  # needed for photos and names
DATABASE_URL = os.environ["DATABASE_URL"]
IMAGE_DIR = os.getenv("IMAGE_DIR", "images")
# Optional shrink-on-save. Empty or 0 = keep photos exactly as LINE sends them (default).
IMAGE_MAX_SIDE = int(os.getenv("IMAGE_MAX_SIDE") or 0)      # e.g. 1600 -> longest side at most 1600 px
IMAGE_QUALITY = int(os.getenv("IMAGE_QUALITY") or 80)       # JPEG quality when shrinking
LINE_API = "https://api.line.me/v2/bot"
LINE_DATA_API = "https://api-data.line.me/v2/bot"

engine = create_engine(DATABASE_URL, pool_pre_ping=True)
app = FastAPI()


# ---------- database ----------
# SQLAlchemy types, so the same code works on SQL Server, PostgreSQL and SQLite.
# Unicode/UnicodeText become NVARCHAR on SQL Server, so Thai text is stored correctly.
# All times are stored in UTC.

meta = MetaData()

line_groups = Table(
    "line_groups", meta,
    Column("group_id", Unicode(64), primary_key=True),   # LINE groupId (starts with C)
    Column("group_name", Unicode(200)),                  # filled automatically from LINE
    Column("department", Unicode(100)),                  # YOU fill this in, e.g. เครื่องทอ
    Column("context", UnicodeText),                      # for the AI step later; leave empty
    Column("first_seen", DateTime),
)

line_users = Table(
    "line_users", meta,
    Column("user_id", Unicode(64), primary_key=True),    # LINE userId (starts with U)
    Column("display_name", Unicode(200)),                # LINE display name at first message
    Column("first_seen", DateTime),
)

raw_messages = Table(
    "line_raw_messages", meta,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("line_message_id", Unicode(64), unique=True),  # LINE's own id; stops duplicates
    Column("received_at", DateTime, nullable=False),      # when it was sent (UTC)
    Column("line_user_id", Unicode(64)),
    Column("line_group_id", Unicode(64)),
    Column("message_type", Unicode(20), nullable=False),  # text / image / sticker / file / ...
    Column("message_text", UnicodeText, nullable=False),  # the text, or e.g. "[image]"
    Column("media_path", Unicode(500)),                   # saved photo file, if any
    Column("media_bytes", Integer),                       # size of the saved photo, for storage tracking
    Column("source", Unicode(20), default="webhook"),     # webhook (live) or export (imported .txt)
)

meta.create_all(engine)


def utc_now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


# ---------- LINE helpers ----------

def line_get(url: str, timeout=10):
    """GET from the LINE API with the channel token. Returns the response or None."""
    if not CHANNEL_TOKEN:
        return None
    try:
        r = requests.get(url, headers={"Authorization": f"Bearer {CHANNEL_TOKEN}"}, timeout=timeout)
        return r if r.ok else None
    except requests.RequestException as e:
        print(f"LINE API call failed: {url} {e!r}")
        return None


def verify_signature(body: bytes, signature: str) -> bool:
    digest = hmac.new(CHANNEL_SECRET.encode(), body, hashlib.sha256).digest()
    return hmac.compare_digest(base64.b64encode(digest).decode(), signature or "")


def ensure_group(group_id):
    """Register a LINE group the first time it is seen."""
    if not group_id:
        return
    with engine.begin() as conn:
        if conn.execute(select(line_groups.c.group_id)
                        .where(line_groups.c.group_id == group_id)).first():
            return
        r = line_get(f"{LINE_API}/group/{group_id}/summary")
        name = r.json().get("groupName") if r else None
        conn.execute(insert(line_groups), {"group_id": group_id, "group_name": name,
                                           "department": None, "context": None,
                                           "first_seen": utc_now()})
    print(f"New LINE group: {group_id} ({name}). Set its department in line_groups.")


def ensure_user(user_id, group_id):
    """Remember a sender's display name the first time they post."""
    if not user_id:
        return
    with engine.begin() as conn:
        if conn.execute(select(line_users.c.user_id)
                        .where(line_users.c.user_id == user_id)).first():
            return
        url = (f"{LINE_API}/group/{group_id}/member/{user_id}" if group_id
               else f"{LINE_API}/profile/{user_id}")
        r = line_get(url)
        name = r.json().get("displayName") if r else None
        conn.execute(insert(line_users), {"user_id": user_id, "display_name": name,
                                          "first_seen": utc_now()})


def shrink(data: bytes):
    """Resize and recompress a photo if IMAGE_MAX_SIDE is set. Returns (bytes, ext) or None."""
    try:
        from io import BytesIO
        from PIL import Image, ImageOps
        img = ImageOps.exif_transpose(Image.open(BytesIO(data)))
        if max(img.size) <= IMAGE_MAX_SIDE and len(data) < 400_000:
            return None                       # already small: keep the original
        img.thumbnail((IMAGE_MAX_SIDE, IMAGE_MAX_SIDE))
        out = BytesIO()
        img.convert("RGB").save(out, "JPEG", quality=IMAGE_QUALITY, optimize=True)
        small = out.getvalue()
        return (small, ".jpg") if len(small) < len(data) else None
    except Exception as e:                    # never lose a photo because shrinking failed
        print(f"Shrink skipped: {e!r}")
        return None


def download_image(message_id: str, group_id, sent_at: datetime):
    """Save a photo from LINE to IMAGE_DIR/<YYYY-MM>/<DD>/. Returns (path, bytes) or (None, None)."""
    r = line_get(f"{LINE_DATA_API}/message/{message_id}/content", timeout=30)
    if r is None:
        print(f"Photo {message_id} not downloaded (check LINE_CHANNEL_ACCESS_TOKEN)")
        return None, None
    data = r.content
    ext = {"image/png": ".png", "image/gif": ".gif"}.get(r.headers.get("Content-Type", ""), ".jpg")
    if IMAGE_MAX_SIDE and ext != ".gif":
        small = shrink(data)
        if small:
            data, ext = small
    folder = os.path.join(IMAGE_DIR, sent_at.strftime("%Y-%m"), sent_at.strftime("%d"))
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, f"{group_id or 'direct'}_{message_id}{ext}")
    with open(path, "wb") as f:
        f.write(data)
    return path, len(data)


def save_message(row: dict) -> bool:
    """Insert one message. Returns False if LINE already delivered it before."""
    try:
        with engine.begin() as conn:
            conn.execute(insert(raw_messages), row)
        return True
    except IntegrityError:
        return False  # same line_message_id: a re-delivery, already saved


def already_saved(message_id: str) -> bool:
    with engine.connect() as conn:
        return conn.execute(select(raw_messages.c.id)
                            .where(raw_messages.c.line_message_id == message_id)).first() is not None


# ---------- webhook ----------

@app.post("/webhook")
async def webhook(request: Request, x_line_signature: str = Header(None)):
    body = await request.body()
    if not verify_signature(body, x_line_signature):
        raise HTTPException(status_code=400, detail="bad signature")

    for event in json.loads(body).get("events", []):
        src = event.get("source", {})
        group_id, user_id = src.get("groupId"), src.get("userId")

        if event.get("type") == "join":             # bot was added to a group
            ensure_group(group_id)
            continue
        if event.get("type") != "message":
            continue

        msg = event["message"]
        mid, mtype = msg.get("id"), msg.get("type")
        if mid and already_saved(mid):              # LINE re-sent it; skip
            continue

        sent_at = datetime.fromtimestamp(event["timestamp"] / 1000, tz=timezone.utc).replace(tzinfo=None)
        ensure_group(group_id)
        ensure_user(user_id, group_id)

        media_path = media_bytes = None
        if mtype == "text":
            text = msg.get("text", "")
        elif mtype == "image":
            text = "[image]"
            if msg.get("contentProvider", {}).get("type", "line") == "line":
                media_path, media_bytes = download_image(mid, group_id, sent_at)
        elif mtype == "sticker":
            text = "[sticker]"
        elif mtype == "file":
            text = f"[file] {msg.get('fileName', '')}".strip()
        else:
            text = f"[{mtype}]"                     # video, audio, location: noted, not downloaded

        save_message({"line_message_id": mid, "received_at": sent_at,
                      "line_user_id": user_id, "line_group_id": group_id,
                      "message_type": mtype, "message_text": text, "media_path": media_path,
                      "media_bytes": media_bytes, "source": "webhook"})

    return {"ok": True}


@app.get("/health")
def health():
    return {"status": "ok"}
