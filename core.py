"""
core.py - the order / booking / callback engine of the business bot.

It knows nothing about Telegram, WhatsApp or websites. A channel calls:
    reply = handle_message(channel, user_id, text)

Upgrade notes:
  * Prices, hours, location and phone now come from business_profile.json (the
    same file the AI and the FAQ use), so there is one place to edit them.
  * Everything personal (names, phone numbers, booking details, the saved
    conversation state) is encrypted before it reaches the database.
  * Customers are stored under an anonymous key, never a raw id.
  * It works on SQLite (laptop) and Postgres (Render) through db.py.

Test it without Telegram:  python core.py
"""

from __future__ import annotations

import json
import re
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import datetime

import db
import vault
from faq_store import Catalog, load_catalog

_catalog_override: ContextVar[Catalog | None] = ContextVar("catalog_override", default=None)


@contextmanager
def catalog_context(catalog: Catalog):
    token = _catalog_override.set(catalog)
    try:
        yield
    finally:
        _catalog_override.reset(token)

# Only used if business_profile.json has no menu at all.
LEGACY_BUSINESS = {
    "name": "Demo Business",
    "currency": "KES",
    "hours": "Mon-Sat: 8:00AM-7:00PM\nSunday: Closed",
    "location": "Moi Avenue, Nairobi (opposite the main bus stop)",
    "phone": "0700 000 000",
    "menu": {"Service A": 500, "Service B": 1000, "Service C": 1500},
    "how_we_work": (
        "1. Choose what you want from our menu.\n"
        "2. Place an order or book an appointment right here in the chat.\n"
        "3. We confirm with you by phone or message.\n"
        "4. Pay on delivery or at the shop (M-Pesa accepted)."
    ),
}


def business() -> dict:
    """Business facts for the numbered menu, read from business_profile.json."""
    pub = (_catalog_override.get() or load_catalog()).public or {}
    menu: dict[str, int] = {}
    for item in pub.get("menu") or []:
        if isinstance(item, dict) and item.get("name") and item.get("price") is not None:
            try:
                menu[str(item["name"])] = int(round(float(item["price"])))
            except (TypeError, ValueError):
                continue
    if not menu:
        return LEGACY_BUSINESS

    loc = pub.get("location") or {}
    contact = pub.get("contact") or {}
    steps = [str(s) for s in (pub.get("how_we_work") or []) if str(s).strip()]
    how = "\n".join(f"{i}. {s}" for i, s in enumerate(steps, 1)) or LEGACY_BUSINESS["how_we_work"]
    return {
        "name": str(pub.get("name") or LEGACY_BUSINESS["name"]),
        "currency": str(pub.get("currency") or "KES"),
        "hours": str((pub.get("hours") or {}).get("summary") or LEGACY_BUSINESS["hours"]),
        "location": ", ".join(b for b in (loc.get("address", ""), loc.get("landmark", "")) if b)
        or LEGACY_BUSINESS["location"],
        "phone": str(contact.get("phone") or LEGACY_BUSINESS["phone"]),
        "menu": menu,
        "how_we_work": how + "\n\nQuestions? Choose 'Request a callback' and we'll call you.",
    }


@dataclass
class Reply:
    text: str                    # what we send to the customer
    owner_alert: str = None      # what to tell the owner (new order, booking...)
    alert_kind: str = None       # "order" | "booking" | "callback"


# ---------- DATABASE ----------
def now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M")


def init_db() -> None:
    db.init()


def _k(channel: str, user_id: object) -> str:
    return vault.user_key(channel, user_id)


# Columns that hold personal data, per table. Encrypted on write, decrypted on read.
_ENCRYPTED = {
    "customers": ("name", "phone"),
    "orders": ("name", "phone"),
    "appointments": ("request", "name", "phone"),
    "callbacks": ("name", "phone"),
}


def recent(table: str, limit: int = 50) -> list[dict]:
    """Used by the admin page. Only allows our own table names."""
    if table not in _ENCRYPTED:
        return []
    rows = db.query(f"SELECT * FROM {table} ORDER BY id DESC LIMIT ?", (int(limit),))
    for row in rows:
        for column in _ENCRYPTED[table]:
            row[column] = vault.dec(row.get(column))
    return rows


# ---------- SESSION (where each customer is in the chat) ----------
def get_session(channel, user_id):
    rows = db.query(
        "SELECT state, data FROM sessions WHERE channel=? AND user_key=?",
        (channel, _k(channel, user_id)),
    )
    if rows:
        try:
            return rows[0]["state"], json.loads(vault.dec(rows[0]["data"]) or "{}")
        except ValueError:
            pass
    return "menu", {}


def set_session(channel, user_id, state, data):
    db.execute(
        "INSERT INTO sessions (channel, user_key, state, data) VALUES (?,?,?,?) "
        "ON CONFLICT (channel, user_key) DO UPDATE SET state=excluded.state, data=excluded.data",
        (channel, _k(channel, user_id), state, vault.enc(json.dumps(data))),
    )


# ---------- CUSTOMERS (the bot remembers them) ----------
def get_customer(channel, user_id):
    rows = db.query(
        "SELECT * FROM customers WHERE channel=? AND user_key=?",
        (channel, _k(channel, user_id)),
    )
    if not rows:
        return None
    row = rows[0]
    row["name"] = vault.dec(row.get("name"))
    row["phone"] = vault.dec(row.get("phone"))
    return row


def remember_customer(channel, user_id):
    stamp = now()
    db.execute(
        "INSERT INTO customers (channel, user_key, name, phone, first_seen, last_seen) "
        "VALUES (?,?,?,?,?,?) "
        "ON CONFLICT (channel, user_key) DO UPDATE SET last_seen=excluded.last_seen",
        (channel, _k(channel, user_id), "", "", stamp, stamp),
    )


def save_details(channel, user_id, name, phone):
    db.execute(
        "UPDATE customers SET name=?, phone=? WHERE channel=? AND user_key=?",
        (vault.enc(name), vault.enc(phone), channel, _k(channel, user_id)),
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
        greeting = f"Welcome to {business()['name']}!"
    return (
        greeting + "\nReply with a number:\n"
        "1) Prices\n2) Opening hours\n3) Location\n4) How we work\n"
        "5) Place an order\n6) Book an appointment\n"
        "7) Request a callback\n8) My orders and bookings"
    )


def prices_text():
    b = business()
    lines = [f"- {item}: {b['currency']} {price}" for item, price in b["menu"].items()]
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
    return name[:80], phone


def history_text(channel, user_id):
    args = (channel, _k(channel, user_id))
    orders = db.query(
        "SELECT * FROM orders WHERE channel=? AND user_key=? ORDER BY id DESC LIMIT 5", args
    )
    bookings = db.query(
        "SELECT * FROM appointments WHERE channel=? AND user_key=? ORDER BY id DESC LIMIT 5", args
    )
    if not orders and not bookings:
        return "You have no orders or bookings yet."
    cur = business()["currency"]
    lines = []
    if orders:
        lines.append("Your recent orders:")
        for o in orders:
            lines.append(f"#{o['id']} {o['qty']} x {o['item']} ({cur} {o['total']}) - {o['status']}")
    if bookings:
        lines.append("\nYour recent bookings:")
        for b in bookings:
            lines.append(f"#{b['id']} {vault.dec(b['request'])} - {b['status']}")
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
    key = _k(channel, user_id)
    who = f"{name}, {phone} ({channel})"
    b = business()
    enc_name, enc_phone = vault.enc(name), vault.enc(phone)

    if kind == "order":
        item, qty = data["item"], data["qty"]
        total = b["menu"][item] * qty
        rid = db.execute(
            "INSERT INTO orders (channel, user_key, item, qty, total, name, phone, status, created) "
            "VALUES (?,?,?,?,?,?,?,?,?)",
            (channel, key, item, qty, total, enc_name, enc_phone, "new", now()),
            returning_id=True,
        )
        text = (f"Thank you, {name}! Order #{rid} received: {qty} x {item} "
                f"= {b['currency']} {total}. We will contact you on {phone}.")
        alert = f"NEW ORDER #{rid}\n{qty} x {item} = {b['currency']} {total}\nCustomer: {who}"
        alert_kind = "order"
    elif kind == "booking":
        rid = db.execute(
            "INSERT INTO appointments (channel, user_key, request, name, phone, status, created) "
            "VALUES (?,?,?,?,?,?,?)",
            (channel, key, vault.enc(data["request"]), enc_name, enc_phone, "new", now()),
            returning_id=True,
        )
        text = f"Thank you, {name}! Booking #{rid} received. We will confirm shortly on {phone}."
        alert = f"NEW BOOKING #{rid}\n{data['request']}\nCustomer: {who}"
        alert_kind = "booking"
    else:
        rid = db.execute(
            "INSERT INTO callbacks (channel, user_key, name, phone, status, created) "
            "VALUES (?,?,?,?,?,?)",
            (channel, key, enc_name, enc_phone, "new", now()),
            returning_id=True,
        )
        text = f"Thanks, {name}! We will call you back on {phone} as soon as we can."
        alert = f"CALLBACK REQUEST #{rid}\nCustomer: {who}"
        alert_kind = "callback"

    set_session(channel, user_id, "menu", {})
    return Reply(text + MORE, alert, alert_kind)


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
    b = business()
    items = list(b["menu"].keys())

    if state == "menu":
        choice = ALIASES.get(lower, lower)
        if choice == "1":
            return Reply(prices_text() + MORE)
        if choice == "2":
            return Reply("Opening hours:\n" + b["hours"] + MORE)
        if choice == "3":
            return Reply(f"Find us at:\n{b['location']}\nPhone: {b['phone']}" + MORE)
        if choice == "4":
            return Reply("How we work:\n" + b["how_we_work"] + MORE)
        if choice == "5":
            lines = [f"{i}) {name} - {b['currency']} {b['menu'][name]}" for i, name in enumerate(items, 1)]
            set_session(channel, user_id, "pick_item", {"kind": "order"})
            return Reply("What would you like to order? Reply with the number:\n" + "\n".join(lines))
        if choice == "6":
            set_session(channel, user_id, "book_when", {"kind": "booking"})
            return Reply(f"Which service, and what day and time?\nExample: {items[0]}, Friday 3PM")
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
        data["request"] = text[:300]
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
