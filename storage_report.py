"""
How much space the collector is using, and how fast it grows.
Usage:  python storage_report.py          -> last 14 days
        python storage_report.py 30       -> last 30 days
"""
import os
import shutil
import sys
from collections import defaultdict
from datetime import datetime, timedelta

from dotenv import load_dotenv
from sqlalchemy import create_engine, text

load_dotenv()
engine = create_engine(os.environ["DATABASE_URL"])
IMAGE_DIR = os.getenv("IMAGE_DIR", "images")
OFFSET = timedelta(hours=int(os.getenv("SHOW_UTC_OFFSET", "7")))
days = int(sys.argv[1]) if len(sys.argv) > 1 else 14
since = datetime.utcnow() - timedelta(days=days)


def mb(n):
    return f"{(n or 0) / 1_048_576:,.1f} MB"


def gb(n):
    n = n or 0
    return f"{n / 1_073_741_824:,.1f} GB" if n >= 1_073_741_824 else mb(n)


with engine.connect() as c:
    rows = c.execute(text("""
        SELECT m.received_at, COALESCE(g.department, g.group_name, m.line_group_id) AS grp,
               m.message_type, m.media_bytes
        FROM line_raw_messages m
        LEFT JOIN line_groups g ON g.group_id = m.line_group_id
        WHERE m.source = 'webhook' AND m.received_at >= :since"""), {"since": since}).fetchall()
    total_msgs = c.execute(text("SELECT COUNT(*) FROM line_raw_messages")).scalar()

per_day = defaultdict(lambda: [0, 0, 0])          # messages, photos, bytes
per_group = defaultdict(lambda: [0, 0])           # photos, bytes
for r in rows:
    t = r.received_at if isinstance(r.received_at, datetime) else datetime.fromisoformat(str(r.received_at))
    d = (t + OFFSET).date()
    per_day[d][0] += 1
    if r.message_type == "image":
        per_day[d][1] += 1
        per_day[d][2] += r.media_bytes or 0
        per_group[r.grp][0] += 1
        per_group[r.grp][1] += r.media_bytes or 0

print(f"\nLive messages, last {days} days (imported history not counted)\n")
print(f"  {'day':<12}{'messages':>9}{'photos':>8}{'photo size':>13}")
for d in sorted(per_day):
    m, p, b = per_day[d]
    print(f"  {d!s:<12}{m:>9}{p:>8}{mb(b):>13}")

n_days = len(per_day)
if n_days:
    photos = sum(v[1] for v in per_day.values())
    size = sum(v[2] for v in per_day.values())
    avg_kb = size / photos / 1024 if photos else 0
    print(f"\n  Average per day: {photos / n_days:.0f} photos, {mb(size / n_days)}  "
          f"(average photo {avg_kb:.0f} KB)")
    print(f"  At this rate:    {gb(size / n_days * 30)} per month, {gb(size / n_days * 365)} per year")
    print("\n  Photos by group:")
    for g, (p, b) in sorted(per_group.items(), key=lambda x: -x[1][1]):
        print(f"    {str(g)[:30]:<30}{p:>7} photos {mb(b):>11}")
else:
    print("  No live messages yet.")

# what is actually on disk
on_disk = files = 0
for root, _, names in os.walk(IMAGE_DIR):
    for n in names:
        files += 1
        on_disk += os.path.getsize(os.path.join(root, n))
print(f"\nPhotos folder: {os.path.abspath(IMAGE_DIR)}")
print(f"  {files:,} files, {gb(on_disk)} on disk")
if os.path.exists(IMAGE_DIR):
    du = shutil.disk_usage(IMAGE_DIR)
    print(f"  Drive: {gb(du.free)} free of {gb(du.total)}")
    if n_days and size:
        years = du.free / (size / n_days * 365)
        print(f"  Free space lasts about {years:,.1f} years at the current rate")
print(f"\nMessages in the database (all, incl. imported): {total_msgs:,}\n")
