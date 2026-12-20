"""alerts.py - tells the owner when a human is needed.

Fires for: new orders, bookings and callback requests; complaints; refund,
payment and "is this a scam" questions; "let me speak to the owner"; and
questions the bot could not answer.

Every alert is ALWAYS saved (encrypted) and shows on the admin dashboard.
On top of that it is pushed to whichever of these you have set up:

  telegram   a message from your bot to your own Telegram id (free)
  whatsapp   a Twilio WhatsApp message to your number (needs a Twilio account)
  email      any SMTP server, e.g. a Gmail App Password (free)

Delivery runs in a background thread, so a slow email server never makes a
customer wait. One failed channel never stops the others.

Order/booking/callback alerts and complaints-style alerts go to every channel
("high"). "I could not answer that" alerts ("low") go to the dashboard and
Telegram only, so the owner's WhatsApp and inbox are not flooded.
"""

from __future__ import annotations

import logging
import smtplib
import threading
import time
from datetime import datetime
from email.message import EmailMessage

import requests

import db
import vault
from config import Settings, settings as default_settings

log = logging.getLogger(__name__)

TIMEOUT = 10
THROTTLE_SECONDS = 120
# Orders, bookings and callbacks are never throttled: each one is real.
_NEVER_THROTTLE = {"order", "booking", "callback"}
_last_sent: dict[tuple[str, str], float] = {}
_throttle_lock = threading.Lock()

LABELS = {
    "order": "NEW ORDER", "booking": "NEW BOOKING", "callback": "CALLBACK REQUEST",
    "complaint": "COMPLAINT", "human": "CUSTOMER WANTS A PERSON", "refund": "REFUND / RETURN",
    "payment": "PAYMENT QUESTION", "trust": "CUSTOMER ASKING IF WE ARE LEGIT",
    "cancel_booking": "CANCELLATION", "unknown": "QUESTION THE BOT COULD NOT ANSWER",
}


def channels_configured(cfg: Settings | None = None) -> dict[str, bool]:
    cfg = cfg or default_settings
    return {
        "dashboard": True,
        "telegram": bool(cfg.telegram_bot_token and cfg.owner_id),
        "whatsapp": bool(
            cfg.twilio_account_sid and cfg.twilio_auth_token
            and cfg.twilio_whatsapp_from and cfg.owner_whatsapp_to
        ),
        "email": bool(cfg.smtp_host and cfg.smtp_user and cfg.smtp_password and cfg.owner_email),
    }


# ---------- senders (each raises on failure) ----------
def _send_telegram(cfg: Settings, body: str) -> None:
    url = f"https://api.telegram.org/bot{cfg.telegram_bot_token}/sendMessage"
    resp = requests.post(url, json={"chat_id": cfg.owner_id, "text": body[:4000]}, timeout=TIMEOUT)
    if not resp.ok:
        # 403 here usually means you never pressed Start in your own bot.
        raise RuntimeError(f"http {resp.status_code}")


def _whatsapp_number(raw: str) -> str:
    digits = raw.replace("whatsapp:", "").strip()
    return "whatsapp:" + (digits if digits.startswith("+") else "+" + digits.lstrip("+"))


def _send_whatsapp(cfg: Settings, body: str) -> None:
    url = f"https://api.twilio.com/2010-04-01/Accounts/{cfg.twilio_account_sid}/Messages.json"
    resp = requests.post(
        url,
        data={
            "From": _whatsapp_number(cfg.twilio_whatsapp_from),
            "To": _whatsapp_number(cfg.owner_whatsapp_to),
            "Body": body[:1500],
        },
        auth=(cfg.twilio_account_sid, cfg.twilio_auth_token),
        timeout=TIMEOUT,
    )
    if not resp.ok:
        raise RuntimeError(f"http {resp.status_code}")


def _send_email(cfg: Settings, subject: str, body: str) -> None:
    msg = EmailMessage()
    msg["Subject"] = subject[:150]
    msg["From"] = cfg.smtp_user
    msg["To"] = cfg.owner_email
    msg.set_content(body)
    if cfg.smtp_port == 465:
        with smtplib.SMTP_SSL(cfg.smtp_host, cfg.smtp_port, timeout=TIMEOUT) as smtp:
            smtp.login(cfg.smtp_user, cfg.smtp_password)
            smtp.send_message(msg)
    else:
        with smtplib.SMTP(cfg.smtp_host, cfg.smtp_port, timeout=TIMEOUT) as smtp:
            smtp.starttls()
            smtp.login(cfg.smtp_user, cfg.smtp_password)
            smtp.send_message(msg)


def _deliver(alert_id: int | None, subject: str, body: str, priority: str, cfg: Settings) -> str:
    ready = channels_configured(cfg)
    plan = [("telegram", lambda: _send_telegram(cfg, body))]
    if priority == "high":
        plan += [
            ("whatsapp", lambda: _send_whatsapp(cfg, body)),
            ("email", lambda: _send_email(cfg, subject, body)),
        ]
    results: list[str] = []
    for name, send in plan:
        if not ready[name]:
            continue
        try:
            send()
            results.append(f"{name}:ok")
        except Exception as exc:  # noqa: BLE001 - never let one channel break the rest
            # Only the error TYPE is logged: request errors can contain the bot token in the URL.
            log.warning("owner alert via %s failed (%s)", name, type(exc).__name__)
            results.append(f"{name}:failed")
    summary = ", ".join(results) or "dashboard only"
    if alert_id is not None:
        try:
            db.execute("UPDATE alerts SET delivered=? WHERE id=?", (summary, alert_id))
        except Exception:  # noqa: BLE001
            log.warning("could not record alert delivery")
    return summary


def _throttled(kind: str, user_key: str) -> bool:
    if kind in _NEVER_THROTTLE:
        return False
    now = time.time()
    with _throttle_lock:
        if len(_last_sent) > 2000:
            for key in [k for k, t in _last_sent.items() if now - t > THROTTLE_SECONDS]:
                _last_sent.pop(key, None)
        last = _last_sent.get((kind, user_key))
        if last is not None and now - last < THROTTLE_SECONDS:
            return True
        _last_sent[(kind, user_key)] = now
        return False


def notify(
    kind: str,
    text: str,
    channel: str = "web",
    user_id: object = "",
    priority: str = "high",
    background: bool = True,
    cfg: Settings | None = None,
) -> int | None:
    """Save an alert and push it to the owner. Never raises."""
    cfg = cfg or default_settings
    try:
        key = vault.user_key(channel, user_id)
        if _throttled(kind, key):
            return None

        lines = [f"[{LABELS.get(kind, kind.upper())}] via {channel}", "", text.strip()]
        # Let the owner reach the customer: add contact details we already hold.
        try:
            import core  # local import: core imports a lot, alerts must stay light

            customer = core.get_customer(channel, user_id)
            if customer and (customer["name"] or customer["phone"]):
                lines += ["", f"On file: {customer['name']} {customer['phone']}".strip()]
        except Exception:  # noqa: BLE001
            pass
        if channel in ("whatsapp", "telegram") and user_id:
            lines += ["", f"{channel} id: {user_id}"]
        body = "\n".join(lines)

        alert_id = db.execute(
            "INSERT INTO alerts (created, kind, priority, channel, user_key, text, status, delivered) "
            "VALUES (?,?,?,?,?,?,?,?)",
            (datetime.now().strftime("%Y-%m-%d %H:%M:%S"), kind, priority, channel, key,
             vault.enc(body), "open", "pending"),
            returning_id=True,
        )
        subject = f"Maxi: {LABELS.get(kind, kind)}"
        if background:
            threading.Thread(
                target=_deliver, args=(alert_id, subject, body, priority, cfg), daemon=True
            ).start()
        else:
            _deliver(alert_id, subject, body, priority, cfg)
        return alert_id
    except Exception as exc:  # noqa: BLE001 - an alert problem must never break a chat
        log.error("owner alert failed: %s", type(exc).__name__)
        return None


# ---------- dashboard helpers ----------
def list_alerts(limit: int = 100) -> list[dict]:
    rows = db.query("SELECT * FROM alerts ORDER BY id DESC LIMIT ?", (int(limit),))
    for row in rows:
        row["text"] = vault.dec(row.get("text"))
    return rows


def mark_done(alert_id: int) -> None:
    db.execute("UPDATE alerts SET status='done' WHERE id=?", (int(alert_id),))


def open_count() -> int:
    rows = db.query("SELECT COUNT(*) AS n FROM alerts WHERE status='open'")
    return int(rows[0]["n"]) if rows else 0
