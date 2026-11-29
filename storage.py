"""Secure storage for Maxi (Telegram bot).
Install:  pip install cryptography python-dotenv
Make a key once:  python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
Put in a file named .env (never upload it to GitHub):
    BOT_TOKEN=your_botfather_token
    MAXI_DB_KEY=the_key_you_generated
    OWNER_ID=your_telegram_numeric_id
Add these two lines to .gitignore:  .env   and   maxi.db
"""
import os, sqlite3, time
from collections import defaultdict, deque
from cryptography.fernet import Fernet
from dotenv import load_dotenv

load_dotenv()
_f = Fernet(os.environ["MAXI_DB_KEY"])
OWNER_ID = int(os.environ.get("OWNER_ID", "0"))

_db = sqlite3.connect("maxi.db", check_same_thread=False)
_db.execute("CREATE TABLE IF NOT EXISTS chats(id INTEGER PRIMARY KEY, uid INTEGER, ts REAL, msg BLOB)")
_db.execute("CREATE INDEX IF NOT EXISTS i_uid ON chats(uid)")
_db.execute("CREATE TABLE IF NOT EXISTS profiles(uid INTEGER PRIMARY KEY, data BLOB)")
_db.commit()
try: os.chmod("maxi.db", 0o600)   # only you can read the file (Linux/Mac)
except OSError: pass

def _enc(s): return _f.encrypt(s.encode())
def _dec(b): return _f.decrypt(b).decode()

def save_msg(uid, text):
    _db.execute("INSERT INTO chats(uid,ts,msg) VALUES(?,?,?)", (uid, time.time(), _enc(text[:2000])))
    _db.commit()

def history(uid, n=20):
    rows = _db.execute("SELECT msg FROM chats WHERE uid=? ORDER BY id DESC LIMIT ?", (uid, n)).fetchall()
    return [_dec(r[0]) for r in reversed(rows)]

def save_profile(uid, text):
    _db.execute("INSERT OR REPLACE INTO profiles(uid,data) VALUES(?,?)", (uid, _enc(text[:1000])))
    _db.commit()

def get_profile(uid):
    r = _db.execute("SELECT data FROM profiles WHERE uid=?", (uid,)).fetchone()
    return _dec(r[0]) if r else None

def forget(uid):  # for a /forget command: deletes everything about that user
    _db.execute("DELETE FROM chats WHERE uid=?", (uid,))
    _db.execute("DELETE FROM profiles WHERE uid=?", (uid,))
    _db.commit()

def is_owner(uid): return uid == OWNER_ID

_hits = defaultdict(lambda: deque(maxlen=6))
def too_fast(uid, limit=5, window=10):  # stops spam: max 5 messages per 10 seconds
    now = time.time(); q = _hits[uid]; q.append(now)
    return len(q) > limit and now - q[0] < window