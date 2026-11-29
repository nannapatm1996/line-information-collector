"""
Import a LINE chat export (.txt) into the same tables the bot writes to.

Use it to:
  - test stage 1 with real messages before the bot is live
  - keep the history from before the bot joined the group

Usage:
  python import_line_export.py chat.txt --group-name "ทอผ้า QC" --dry-run   # parse only, show summary
  python import_line_export.py chat.txt --group-name "ทอผ้า QC"             # write to the database
  python import_line_export.py chat.txt --group-name "ทอผ้า QC" --csv parsed.csv   # also save a CSV

Options:
  --group-name   name of the LINE group (the export file doesn't always contain it)
  --group-id     attach to a real LINE groupId (C...) once the bot is in that group;
                 default is "export:<group name>"
  --tz           time zone of the phone that exported the chat (default Asia/Bangkok)
  --sender NAME  add a sender name the script could not detect (repeatable)

Notes:
  - Photos in an export are only the word "รูป" / "Photos": there are no image files.
    Rows are saved as message_type "image" with no file.
  - Importing the same file twice does not create duplicates.
  - Export lines are "HH:MM <sender> <text>" with either tabs or spaces. With spaces, the
    sender's name is found by matching known names (learned from photo/sticker lines).
"""

import argparse
import csv
import hashlib
import os
import re
import sys
from collections import Counter, defaultdict
from datetime import datetime
from zoneinfo import ZoneInfo

DATE_RE = re.compile(r"^(\d{4})[./-](\d{1,2})[./-](\d{1,2})\b")          # 2026.10.28 วันพุธ
DATE_RE_EN = re.compile(r"^\w{3}, (\d{1,2})/(\d{1,2})/(\d{4})")            # Wed, 10/28/2026
MSG_RE = re.compile(r"^(\d{1,2}):(\d{2})(?:\s?(AM|PM))?[\t ](.*)$")
HEADER_RE = re.compile(r"^\[LINE\]\s*(?:Chat history in|ประวัติการแชทใน|แชทใน)\s*(.+?)\s*$")

# placeholder text -> message_type (Thai and English exports)
PLACEHOLDERS = {
    "รูป": "image", "รูปภาพ": "image", "[Photo]": "image", "Photos": "image", "Photo": "image",
    "สติกเกอร์": "sticker", "[Sticker]": "sticker", "Stickers": "sticker", "Sticker": "sticker",
    "วิดีโอ": "video", "[Video]": "video", "Videos": "video",
    "ไฟล์": "file", "[File]": "file",
    "คลิปเสียง": "audio", "[Audio]": "audio",
    "ยกเลิกข้อความ": "unsent", "unsent a message": "unsent", "Unsent a message": "unsent",
}
SYSTEM_MARKERS = ("เข้าร่วมกลุ่ม", "เข้ากลุ่ม", "ออกจากกลุ่ม", "ลบ", "joined the group",
                  "left the group", "invited", "changed the group")


def parse_date(line):
    m = DATE_RE.match(line)
    if m:
        y, mo, d = map(int, m.groups())
        return datetime(y, mo, d).date()
    m = DATE_RE_EN.match(line)
    if m:
        mo, d, y = map(int, m.groups())
        return datetime(y, mo, d).date()
    return None


def read_lines(path):
    with open(path, encoding="utf-8-sig") as f:
        return f.read().replace("\r\n", "\n").split("\n")


def learn_senders(lines, extra):
    """Sender names = what comes before a placeholder ('Qc TFP รูป') or a join notice."""
    names = Counter()
    for line in lines:
        m = MSG_RE.match(line)
        if not m:
            continue
        rest = m.group(4)
        if "\t" in rest:
            names[rest.split("\t", 1)[0]] += 1
            continue
        for ph in PLACEHOLDERS:
            if rest.endswith(" " + ph):
                names[rest[: -len(ph) - 1]] += 1
        # system lines repeat the name: "mmmm. mmmm. เข้าร่วมกลุ่ม", "A B A B เชิญ X เข้ากลุ่ม"
        for marker in (" เข้าร่วมกลุ่ม", " เชิญ ", " ออกจากกลุ่ม"):
            if marker in rest:
                parts = rest.split(marker, 1)[0].split(" ")
                if len(parts) % 2 == 0 and parts[: len(parts) // 2] == parts[len(parts) // 2:]:
                    names[" ".join(parts[: len(parts) // 2])] += 1
    for e in extra:
        names[e] += 1
    return sorted((n for n in names if n), key=len, reverse=True)   # longest first


def split_sender(rest, senders):
    if "\t" in rest:
        s, _, t = rest.partition("\t")
        return s, t.lstrip("\t"), True
    for s in senders:
        if rest == s:
            return s, "", True
        if rest.startswith(s + " "):
            return s, rest[len(s) + 1:], True
    s, _, t = rest.partition(" ")           # unknown sender: first word
    return s, t, False


def parse(lines, senders, tz):
    msgs, day, group_name, unknown = [], None, None, Counter()
    for line in lines:
        if group_name is None:
            h = HEADER_RE.match(line)
            if h:
                group_name = h.group(1)
                continue
        d = parse_date(line)
        if d:
            day = d
            continue
        m = MSG_RE.match(line) if day else None
        if m:
            hh, mm, ampm, rest = int(m.group(1)), int(m.group(2)), m.group(3), m.group(4)
            if ampm == "PM" and hh < 12:
                hh += 12
            if ampm == "AM" and hh == 12:
                hh = 0
            sender, text, known = split_sender(rest, senders)
            if not known:
                unknown[sender] += 1
            local = datetime(day.year, day.month, day.day, hh, mm, tzinfo=tz)
            msgs.append({"local": local, "sender": sender, "text": text})
        elif msgs:
            msgs[-1]["text"] += "\n" + line     # continuation of a multi-line message
    for msg in msgs:
        t = msg["text"].rstrip()
        msg["text"] = t
        stripped = t.strip()
        if stripped in PLACEHOLDERS:
            msg["type"] = PLACEHOLDERS[stripped]
            msg["text"] = f"[{msg['type']}]"
        elif any(k in stripped for k in SYSTEM_MARKERS) and (
                stripped.startswith(msg["sender"]) or "เข้าร่วมกลุ่ม" in stripped or "เชิญ" in stripped):
            msg["type"] = "system"
        else:
            msg["type"] = "text"
    return msgs, group_name, unknown


def make_ids(msgs, group_id):
    """Stable ids so re-importing the same file never duplicates rows."""
    seen = defaultdict(int)
    for m in msgs:
        key = f"{group_id}|{m['local']:%Y-%m-%d %H:%M}|{m['sender']}|{m['text']}"
        seen[key] += 1
        m["id"] = "export:" + hashlib.sha1(f"{key}|{seen[key]}".encode("utf-8")).hexdigest()[:24]


def summary(msgs, unknown):
    types = Counter(m["type"] for m in msgs)
    days = Counter(m["local"].date() for m in msgs)
    by_sender = Counter(m["sender"] for m in msgs)
    text_by_sender = Counter(m["sender"] for m in msgs if m["type"] == "text")
    print(f"\nMessages: {len(msgs)}   from {min(days)} to {max(days)} ({len(days)} days)")
    print("By type:   " + ", ".join(f"{k} {v}" for k, v in types.most_common()))
    print(f"Per day:   avg {len(msgs) / len(days):.0f} messages, "
          f"{types['text'] / len(days):.0f} text, {types['image'] / len(days):.0f} photos")
    print("\nSenders (all messages / text):")
    for s, n in by_sender.most_common():
        print(f"  {s:<28} {n:>5} / {text_by_sender[s]}")
    if unknown:
        print("\nSenders guessed from the first word (check these; add with --sender if wrong):")
        for s, n in unknown.most_common():
            print(f"  {s!r}: {n}")


def main():
    ap = argparse.ArgumentParser(description="Import a LINE chat export into the collector database.")
    ap.add_argument("file")
    ap.add_argument("--group-name")
    ap.add_argument("--group-id")
    ap.add_argument("--tz", default="Asia/Bangkok")
    ap.add_argument("--sender", action="append", default=[])
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--csv")
    a = ap.parse_args()

    tz = ZoneInfo(a.tz)
    lines = read_lines(a.file)
    senders = learn_senders(lines, a.sender)
    msgs, header_name, unknown = parse(lines, senders, tz)
    if not msgs:
        sys.exit("No messages found. Is this a LINE chat export (.txt)?")

    group_name = a.group_name or header_name or os.path.splitext(os.path.basename(a.file))[0]
    group_id = a.group_id or f"export:{group_name}"
    make_ids(msgs, group_id)

    print(f"Group: {group_name}  (id {group_id})")
    summary(msgs, unknown)

    if a.csv:
        with open(a.csv, "w", newline="", encoding="utf-8-sig") as f:   # utf-8-sig: Excel shows Thai
            w = csv.writer(f)
            w.writerow(["date", "time", "sender", "type", "text"])
            for m in msgs:
                w.writerow([f"{m['local']:%Y-%m-%d}", f"{m['local']:%H:%M}", m["sender"], m["type"], m["text"]])
        print(f"\nCSV written: {a.csv}")

    if a.dry_run:
        print("\nDry run: nothing written to the database.")
        return

    # write to the database (tables are created by importing main's definitions)
    from dotenv import load_dotenv
    load_dotenv()
    os.environ.setdefault("LINE_CHANNEL_SECRET", "import")
    from sqlalchemy import insert, select
    from sqlalchemy.exc import IntegrityError
    import main as collector

    now = collector.utc_now()
    added = skipped = 0
    with collector.engine.begin() as conn:
        if not conn.execute(select(collector.line_groups.c.group_id)
                            .where(collector.line_groups.c.group_id == group_id)).first():
            conn.execute(insert(collector.line_groups), {"group_id": group_id, "group_name": group_name,
                                                         "department": None, "context": None,
                                                         "first_seen": now})
        known_users = {r[0] for r in conn.execute(select(collector.line_users.c.user_id))}
        for s in {m["sender"] for m in msgs}:
            uid = f"name:{s}"
            if uid not in known_users:
                conn.execute(insert(collector.line_users), {"user_id": uid, "display_name": s,
                                                            "first_seen": now})
        existing = {r[0] for r in conn.execute(
            select(collector.raw_messages.c.line_message_id)
            .where(collector.raw_messages.c.line_message_id.like("export:%")))}
        rows = []
        for m in msgs:
            if m["id"] in existing:
                skipped += 1
                continue
            rows.append({"line_message_id": m["id"],
                         "received_at": m["local"].astimezone(ZoneInfo("UTC")).replace(tzinfo=None),
                         "line_user_id": f"name:{m['sender']}", "line_group_id": group_id,
                         "message_type": m["type"], "message_text": m["text"],
                         "media_path": None, "source": "export"})
        if rows:
            conn.execute(insert(collector.raw_messages), rows)
        added = len(rows)
    print(f"\nSaved {added} new messages ({skipped} already imported).")


if __name__ == "__main__":
    main()