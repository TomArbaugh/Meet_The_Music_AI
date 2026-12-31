"""Runs inside Phoenix's image (setup.sh): lists the recorded chats on stderr and writes a clean copy of the database to stdout.

VACUUM leaves out what was deleted, which would otherwise still be in the file."""
import json
import os
import sqlite3
import sys

SOURCE, COPY = "/data/phoenix.db", "/tmp/demo.db"
if not os.path.exists(SOURCE):
    sys.exit("No chats recorded yet: run deploy/phoenix/record.sh first.")
db = sqlite3.connect(SOURCE)
db.execute("VACUUM INTO ?", (COPY,))
db.close()

db = sqlite3.connect(COPY)
if db.execute("SELECT 1 FROM users WHERE auth_method != 'LOCAL' OR email NOT LIKE '%@localhost' LIMIT 1").fetchone():
    sys.exit("This database has people's accounts in it, so it isn't one to publish.")
chats = db.execute("SELECT s.name, s.start_time, s.attributes FROM spans s WHERE s.parent_id IS NULL ORDER BY s.start_time").fetchall()
if not chats:
    sys.exit("There are no chats left to publish.")
print(f"\n{len(chats)} to publish:", file=sys.stderr)
for name, when, attributes in chats:
    top = json.loads(attributes)
    asked = ((top.get("input") or {}).get("value") or (top.get("output") or {}).get("value") or "").replace("\n", " ")
    print(f"  {str(when)[:16]}  {name}  {asked[:110]}", file=sys.stderr)
db.close()
with open(COPY, "rb") as f:
    while block := f.read(1 << 20):
        sys.stdout.buffer.write(block)
