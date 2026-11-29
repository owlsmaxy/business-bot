"""
core.py - the brain of the business bot
It knows nothing about Telegram, WhatsApp or websites. Any channel just calls:
    reply = handle_message(channel, user_id, text)

and sends reply.text back to the customer. Everything is saved in a SQLite
file (business.db): customers, orders, appointments, callback requests and
where each customer is in the conversation (so the bot survives restarts).

Test it without Telegram:  python core.py
"""

import json
import re
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime

DB_FILE = "business.db"


# ---------- EDIT THIS FOR EACH BUSINESS ----------
BUSINESS = {
    "name": "Demo Business",
    "hours": "Mon-Sat: 8:00AM-7:00PM\nSunday: Closed",
    "location": "Moi Avenue, Nairobi (opposite the main bus stop)",
    "phone": "0700 000 000",
    "menu": {  # item prices in KES
        "Service A": 500,
        "Service B": 1000,
        "Service C": 1500,
    },
    "how_we_work": (
        "1. Choose what you want from our menu.\n"
        "2. Place an order or book an appointment right here in the chat.\n"
        "3. We confirm with you by phone or message.\n"
        "4. Pay on delivery or at the shop (M-Pesa accepted).\n\n"
        "Questions? Choose 'Request a callback' and we'll call you."
    ),
}
# --------------------------------------------------


@dataclass
class Reply:
    text: str                # what we send to the customer
    owner_alert: str = None  # what to tell the owner (new order, booking...)


# ---------- DATABASE ----------
def now():
    return datetime.now().strftime("%Y-%m-%d %H:%M")


def execute(sql, params=()):
    with closing(sqlite3.connect(DB_FILE)) as conn:
        cur = conn.execute(sql, params)
        conn.commit()
        return cur.lastrowid


def query(sql, params=()):
    with closing(sqlite3.connect(DB_FILE)) as conn:
        conn.row_factory = sqlite3.Row
        return [dict(row) for row in conn.execute(sql, params).fetchall()]


def init_db():
    with closing(sqlite3.connect(DB_FILE)) as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS sessions (
                channel TEXT, user_id TEXT, state TEXT, data TEXT,
                PRIMARY KEY (channel, user_id)
            );
            CREATE TABLE IF NOT EXISTS customers (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                channel TEXT, user_id TEXT, name TEXT, phone TEXT,
                first_seen TEXT, last_seen TEXT,
                UNIQUE (channel, user_id)
            );
            CREATE TABLE IF NOT EXISTS orders (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                channel TEXT, user_id TEXT, item TEXT, qty INTEGER,
                total INTEGER, name TEXT, phone TEXT, status TEXT, created TEXT
            );
            CREATE TABLE IF NOT EXISTS appointments (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                channel TEXT, user_id TEXT, request TEXT, name TEXT,
                phone TEXT, status TEXT, created TEXT
            );
            CREATE TABLE IF NOT EXISTS callbacks (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                channel TEXT, user_id TEXT, name TEXT, phone TEXT,
                status TEXT, created TEXT
            );
            """
        )
        conn.commit()


def recent(table, limit=50):
    """Used by the admin page. Only allows our own table names."""
    if table not in ("orders", "appointments", "callbacks", "customers"):
        return []
    return query(f"SELECT * FROM {table} ORDER BY id DESC LIMIT ?", (limit,))


# ---------- SESSION (where each customer is in the chat) ----------
def get_session(channel, user_id):
    rows = query(
        "SELECT state, data FROM sessions WHERE channel=? AND user_id=?",
        (channel, user_id),
    )
    if rows:
        return rows[0]["state"], json.loads(rows[0]["data"])
    return "menu", {}


def set_session(channel, user_id, state, data):
    execute(
        "INSERT OR REPLACE INTO sessions (channel, user_id, state, data) VALUES (?,?,?,?)",
        (channel, user_id, state, json.dumps(data)),
    )


# ---------- CUSTOMERS (the bot remembers them) ----------
def get_customer(channel, user_id):
    rows = query(
        "SELECT * FROM customers WHERE channel=? AND user_id=?", (channel, user_id)
    )
    return rows[0] if rows else None


def remember_customer(channel, user_id):
    if get_customer(channel, user_id):
        execute(
            "UPDATE customers SET last_seen=? WHERE channel=? AND user_id=?",
            (now(), channel, user_id),
        )
    else:
        execute(
            "INSERT INTO customers (channel, user_id, name, phone, first_seen, last_seen) "
            "VALUES (?,?,?,?,?,?)",
            (channel, user_id, "", "", now(), now()),
        )


def save_details(channel, user_id, name, phone):
    execute(
        "UPDATE customers SET name=?, phone=? WHERE channel=? AND user_id=?",
        (name, phone, channel, user_id),
    )


# ---------- TEXT HELPERS ----------
MORE = "\n\nReply MENU for more options."
RESET_WORDS = {"menu", "hi", "hello", "hey", "start", "/start", "/menu", "cancel", "/cancel"}
ALIASES = {
    "price": "1", "prices": "1",
    "hours": "2", "time": "2",
    "location": "3", "where": "3",
    "how": "4",
    "order": "5",
    "book": "6", "booking": "6", "appointment": "6",
    "callback": "7", "call": "7",
    "history": "8",
}
PHONE_RE = re.compile(r"(\+?\d[\d\s\-]{7,}\d)")


def menu_text(channel, user_id):
    customer = get_customer(channel, user_id)
    if customer and customer["name"]:
        greeting = f"Welcome back, {customer['name']}!"
    else:
        greeting = f"Welcome to {BUSINESS['name']}!"
    return (
        greeting + "\nReply with a number:\n"
        "1) Prices\n2) Opening hours\n3) Location\n4) How we work\n"
        "5) Place an order\n6) Book an appointment\n"
        "7) Request a callback\n8) My orders and bookings"
    )


def prices_text():
    lines = [f"- {item}: KES {price}" for item, price in BUSINESS["menu"].items()]
    return "Our prices:\n" + "\n".join(lines)


def parse_details(text):
    """Pull a name and phone number out of a message. None if either is missing."""
    match = PHONE_RE.search(text)
    if not match:
        return None
    phone = re.sub(r"[\s\-]", "", match.group(1))
    name = (text[: match.start()] + " " + text[match.end():]).strip(" ,.-")
    if not name:
        return None
    return name, phone


def history_text(channel, user_id):
    args = (channel, user_id)
    orders = query(
        "SELECT * FROM orders WHERE channel=? AND user_id=? ORDER BY id DESC LIMIT 5", args
    )
    bookings = query(
        "SELECT * FROM appointments WHERE channel=? AND user_id=? ORDER BY id DESC LIMIT 5", args
    )
    if not orders and not bookings:
        return "You have no orders or bookings yet."
    lines = []
    if orders:
        lines.append("Your recent orders:")
        for o in orders:
            lines.append(f"#{o['id']} {o['qty']} x {o['item']} (KES {o['total']}) - {o['status']}")
    if bookings:
        lines.append("\nYour recent bookings:")
        for b in bookings:
            lines.append(f"#{b['id']} {b['request']} - {b['status']}")
    return "\n".join(lines)


# ---------- ASKING FOR DETAILS ----------
def ask_details(channel, user_id, data):
    """Ask for name and phone, or offer the saved ones."""
    customer = get_customer(channel, user_id)
    if customer and customer["name"] and customer["phone"]:
        data["saved"] = {"name": customer["name"], "phone": customer["phone"]}
        set_session(channel, user_id, "confirm_saved", data)
        return Reply(
            f"Use your saved details ({customer['name']}, {customer['phone']})?\n"
            "Reply YES, or type a new name and phone number."
        )
    set_session(channel, user_id, "details", data)
    return Reply("Please send your name and phone number.\nExample: Jane Wanjiku 0712345678")


def finish(channel, user_id, data, name, phone):
    """Save the order/booking/callback and tell the owner."""
    save_details(channel, user_id, name, phone)
    kind = data["kind"]
    who = f"{name}, {phone} ({channel})"

    if kind == "order":
        item, qty = data["item"], data["qty"]
        total = BUSINESS["menu"][item] * qty
        rid = execute(
            "INSERT INTO orders (channel, user_id, item, qty, total, name, phone, status, created) "
            "VALUES (?,?,?,?,?,?,?,?,?)",
            (channel, user_id, item, qty, total, name, phone, "new", now()),
        )
        text = (f"Thank you, {name}! Order #{rid} received: {qty} x {item} "
                f"= KES {total}. We will contact you on {phone}.")
        alert = f"NEW ORDER #{rid}\n{qty} x {item} = KES {total}\nCustomer: {who}"
    elif kind == "booking":
        rid = execute(
            "INSERT INTO appointments (channel, user_id, request, name, phone, status, created) "
            "VALUES (?,?,?,?,?,?,?)",
            (channel, user_id, data["request"], name, phone, "new", now()),
        )
        text = f"Thank you, {name}! Booking #{rid} received. We will confirm shortly on {phone}."
        alert = f"NEW BOOKING #{rid}\n{data['request']}\nCustomer: {who}"
    else:
        rid = execute(
            "INSERT INTO callbacks (channel, user_id, name, phone, status, created) "
            "VALUES (?,?,?,?,?,?)",
            (channel, user_id, name, phone, "new", now()),
        )
        text = f"Thanks, {name}! We will call you back on {phone} as soon as we can."
        alert = f"CALLBACK REQUEST #{rid}\nCustomer: {who}"

    set_session(channel, user_id, "menu", {})
    return Reply(text + MORE, alert)


# ---------- THE MAIN FUNCTION ----------
def handle_message(channel, user_id, text):
    text = (text or "").strip()
    lower = text.lower()
    user_id = str(user_id)
    remember_customer(channel, user_id)

    # Typing MENU / HI / CANCEL always goes back to the start
    if lower in RESET_WORDS:
        set_session(channel, user_id, "menu", {})
        return Reply(menu_text(channel, user_id))

    state, data = get_session(channel, user_id)
    items = list(BUSINESS["menu"].keys())

    if state == "menu":
        choice = ALIASES.get(lower, lower)
        if choice == "1":
            return Reply(prices_text() + MORE)
        if choice == "2":
            return Reply("Opening hours:\n" + BUSINESS["hours"] + MORE)
        if choice == "3":
            return Reply(f"Find us at:\n{BUSINESS['location']}\nPhone: {BUSINESS['phone']}" + MORE)
        if choice == "4":
            return Reply("How we work:\n" + BUSINESS["how_we_work"] + MORE)
        if choice == "5":
            lines = [f"{i}) {name} - KES {BUSINESS['menu'][name]}" for i, name in enumerate(items, 1)]
            set_session(channel, user_id, "pick_item", {"kind": "order"})
            return Reply("What would you like to order? Reply with the number:\n" + "\n".join(lines))
        if choice == "6":
            set_session(channel, user_id, "book_when", {"kind": "booking"})
            return Reply("Which service, and what day and time?\nExample: Service A, Friday 3PM")
        if choice == "7":
            return ask_details(channel, user_id, {"kind": "callback"})
        if choice == "8":
            return Reply(history_text(channel, user_id) + MORE)
        return Reply("Sorry, I did not understand that.\n\n" + menu_text(channel, user_id))

    if state == "pick_item":
        if text.isdigit() and 1 <= int(text) <= len(items):
            data["item"] = items[int(text) - 1]
            set_session(channel, user_id, "qty", data)
            return Reply(f"How many {data['item']} do you want? (type a number)")
        return Reply(f"Please reply with a number from 1 to {len(items)}, or MENU to cancel.")

    if state == "qty":
        if text.isdigit() and 1 <= int(text) <= 1000:
            data["qty"] = int(text)
            return ask_details(channel, user_id, data)
        return Reply("Please type a number, like 2.")

    if state == "book_when":
        if len(text) < 3:
            return Reply("Please tell me the service and the day/time.")
        data["request"] = text
        return ask_details(channel, user_id, data)

    if state == "confirm_saved":
        if lower in ("yes", "y"):
            saved = data["saved"]
            return finish(channel, user_id, data, saved["name"], saved["phone"])
        state = "details"  # they typed new details, so handle them below

    if state == "details":
        parsed = parse_details(text)
        if not parsed:
            return Reply("I need both your name and phone number.\nExample: Jane Wanjiku 0712345678")
        return finish(channel, user_id, data, parsed[0], parsed[1])

    # unknown state: start over
    set_session(channel, user_id, "menu", {})
    return Reply(menu_text(channel, user_id))


# ---------- TEST MODE: chat with the bot in the terminal ----------
if __name__ == "__main__":
    init_db()
    print("Test mode. Type messages like a customer. Press Ctrl+C to stop.")
    while True:
        try:
            message = input("You: ")
        except (EOFError, KeyboardInterrupt):
            break
        reply = handle_message("test", "tester", message)
        print("Bot:", reply.text)
        if reply.owner_alert:
            print("[OWNER ALERT]", reply.owner_alert)
