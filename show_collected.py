"""
Show what the bot has collected so far (no SQL tool needed).
Usage:  python show_collected.py        -> last 20 messages
        python show_collected.py 50     -> last 50
"""
import os
import sys
from datetime import datetime, timedelta

from dotenv import load_dotenv
from sqlalchemy import create_engine, text

load_dotenv()
engine = create_engine(os.environ["DATABASE_URL"])
n = int(sys.argv[1]) if len(sys.argv) > 1 else 20
OFFSET = timedelta(hours=int(os.getenv("SHOW_UTC_OFFSET", "7")))  # Thailand = UTC+7

with engine.connect() as c:
    groups = c.execute(text(
        "SELECT group_id, group_name, department FROM line_groups ORDER BY first_seen")).fetchall()
    total = c.execute(text("SELECT COUNT(*) FROM line_raw_messages")).scalar()
    by_type = c.execute(text(
        "SELECT message_type, COUNT(*) FROM line_raw_messages GROUP BY message_type")).fetchall()
    rows = c.execute(text("""
        SELECT m.received_at, m.line_group_id, g.group_name, g.department, u.display_name,
               m.message_type, m.message_text, m.media_path, m.source
        FROM line_raw_messages m
        LEFT JOIN line_groups g ON g.group_id = m.line_group_id
        LEFT JOIN line_users u ON u.user_id = m.line_user_id
        ORDER BY m.id DESC""")).fetchmany(n)

print(f"\nGroups the bot has joined: {len(groups)}")
for g in groups:
    print(f"  {g.group_name or g.group_id}  -> department: {g.department or 'NOT SET'}")

print(f"\nMessages saved: {total}  (" + ", ".join(f"{t}: {k}" for t, k in by_type) + ")")
print(f"Last {len(rows)}, newest first (local time):")
for r in rows:
    sent = r.received_at if isinstance(r.received_at, datetime) else datetime.fromisoformat(str(r.received_at))
    when = sent + OFFSET
    who = r.display_name or "?"
    where = r.department or r.group_name or r.line_group_id or "direct"
    body = r.message_text.replace("\n", " / ")
    if r.message_type == "image":
        if r.source == "export":
            body = "[photo] (imported from chat export: no file)"
        elif not r.media_path:
            body = "[photo] DOWNLOAD FAILED"
        else:
            body = f"[photo] {r.media_path}  " + ("✓" if os.path.exists(r.media_path) else "✗ file missing")
    print(f"  {when:%d/%m %H:%M}  {where[:14]:<14} {who[:14]:<14} {body}")
print()
