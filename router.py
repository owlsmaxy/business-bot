"""router.py - the one function every channel calls.

    routed = router.respond("web", user_id, "i want to book friday 3pm")
    send(routed.text)

It joins the two halves of Maxi that used to be separate:

  core.py          the step-by-step order / booking / callback flows
  answer_engine    the AI + FAQ brain that answers open questions

Rules, in order:
  1. If the customer is in the middle of a flow, or typed a menu number or
     keyword (1-8, MENU, CANCEL, "prices"...), core.py handles it.
  2. If they clearly want to order or book ("I want to book Friday"), the
     matching core flow starts.
  3. Everything else goes to the answer engine (AI first, FAQ as backup).
  4. Anything needing a human, and every finished order/booking/callback,
     alerts the owner.
Every message in and out is also saved (encrypted) as chat history.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass

import alerts
import businesses
import core
import intents
import storage
from answer_engine import AnswerEngine
from text_norm import looks_swahili

log = logging.getLogger(__name__)

# Typing these always goes to core.py (it resets / shows the menu).
CORE_WORDS = {"menu", "/menu", "start", "/start", "cancel", "/cancel"}
MENU_NUMBERS = {str(n) for n in range(1, 9)}
FLOW_START = {"order": "5", "appointment": "6"}
WANT_RE = re.compile(
    r"\b(want|wanna|need|would like|nataka|naomba|book|reserve|place|make|weka|niweke)\b", re.I
)
HINTS = {
    "order": {"en": "\n\nTo order right here in the chat, reply 5.",
              "sw": "\n\nKuagiza hapa hapa, jibu 5."},
    "appointment": {"en": "\n\nTo book right here in the chat, reply 6.",
                    "sw": "\n\nKuweka miadi hapa hapa, jibu 6."},
}
GREET_RE = re.compile(
    r"^\s*(hi+|hello+|hey+|hiya|yo+|sup|howdy|mambo|niaje|sasa|good\s*(morning|afternoon|evening|day))\b", re.I)
HOW_RE = re.compile(r"\bhow\s*(are|r)\s*(you|u)\b|\bwhat'?s\s*up\b|\bhow'?s\s*it\s*going\b", re.I)
WHO_RE = re.compile(r"\bwho\s*(are|r)\s*(you|u)\b|\byour\s*name\b|\bare\s*you\s*(a\s*)?(bot|human|real)\b", re.I)
SORRY = "Sorry, something went wrong on our side. Please try again in a moment."

_engine: AnswerEngine | None = None


def scoped_channel(channel: str, business_id: str | None = None) -> str:
    return f"{channel}:{business_id.strip().lower()}" if business_id else channel


def get_engine(business_id: str | None = None) -> AnswerEngine:
    global _engine
    if business_id:
        return businesses.registry.engine(business_id)
    if _engine is None:
        _engine = AnswerEngine()
    return _engine


def set_engine(engine: AnswerEngine | None) -> None:
    """Swap the shared engine (used by tests and when you reload settings)."""
    global _engine
    _engine = engine


@dataclass(frozen=True)
class Routed:
    text: str
    layer: str = "local"       # flow | local | ai | clarify | handoff | error
    intent: str = "unknown"
    needs_owner: bool = False


def respond(
    channel: str,
    user_id: object,
    message: str,
    engine: AnswerEngine | None = None,
    record_user: bool = True,
    business_id: str | None = None,
) -> Routed:
    """record_user=False is for the silent 'menu' the website sends on first load."""
    text = (message or "").strip()[:1000]
    user_id = str(user_id)
    storage_channel = scoped_channel(channel, business_id)
    selected_engine = engine or get_engine(business_id)
    if not text:
        return Routed(text="Please type a message.", layer="clarify")

    try:
        history = storage.history(storage_channel, user_id, 8)  # read BEFORE saving this message
    except Exception as exc:  # noqa: BLE001
        log.warning("history unavailable (%s)", type(exc).__name__)
        history = []
    if record_user:
        _safe_save(storage_channel, user_id, "user", text)

    try:
        with core.catalog_context(selected_engine.catalog):
            routed = _route(storage_channel, user_id, text, selected_engine, history)
    except Exception:  # noqa: BLE001
        log.exception("router failed")
        routed = Routed(text=SORRY, layer="error")

    _safe_save(storage_channel, user_id, "bot", routed.text)
    return routed


def _safe_save(channel: str, user_id: str, role: str, text: str) -> None:
    try:
        storage.save_msg(channel, user_id, role, text)
    except Exception as exc:  # noqa: BLE001 - history must never stop a reply
        log.warning("could not save chat message (%s)", type(exc).__name__)


def _via_core(channel: str, user_id: str, text: str) -> Routed:
    reply = core.handle_message(channel, user_id, text)
    if reply.owner_alert:
        alerts.notify(reply.alert_kind or "order", reply.owner_alert, channel, user_id, "high")
    return Routed(text=reply.text, layer="flow")


def _route(channel: str, user_id: str, text: str, engine: AnswerEngine, history: list) -> Routed:
    lower = text.lower()
    state, _ = core.get_session(channel, user_id)

    if state == "pick_item":                      # "2 cappuccino" / "cappuccino" instead of a number
        names = list(core.business()["menu"])
        for number, item in enumerate(names, 1):
            if item.lower().split(" (")[0] in lower:
                return _via_core(channel, user_id, str(number))
    if state != "menu" and lower not in CORE_WORDS:
        m = engine.matcher.match(text)
        needs_human = bool(m) and intents.is_handoff(m.intent)
        wrong_shape = state in ("pick_item", "qty") and not lower.isdigit()
        if needs_human or (wrong_shape and "?" in text):
            return _converse(channel, user_id, text, engine, history)   # answer it; the order stays open
    if (state != "menu" or lower in CORE_WORDS or lower in core.ALIASES
            or lower in MENU_NUMBERS):
        return _via_core(channel, user_id, text)

    return _converse(channel, user_id, text, engine, history)


def _converse(channel: str, user_id: str, text: str, engine: AnswerEngine, history: list) -> Routed:
    """Natural conversation: small talk, questions, and 'I want to order' requests."""
    key = f"{channel}:{user_id}"
    swahili = looks_swahili(text)
    name = engine.catalog.name

    # Friendly small talk first, so "hey bro" or "how are you" never gets a stiff refusal.
    if len(text.split()) <= 6:
        if HOW_RE.search(text):
            return Routed(f"Doing great, thanks for asking! I'm Maxi from {name}. What can I get you today?", "local", "greeting")
        if WHO_RE.search(text):
            return Routed(f"I'm Maxi, the virtual assistant for {name}. I can answer questions, take orders and book appointments. "
                          "For anything I can't handle, I pass you to the owner.", "local", "about")
        if GREET_RE.match(text):
            return Routed(engine._warm_greeting(swahili, key), "local", "greeting")

    match = engine.matcher.match(text)
    intent = match.intent if match else "unknown"
    if intent in FLOW_START and WANT_RE.search(text):
        return _via_core(channel, user_id, FLOW_START[intent])

    if not engine.history_for(key) and history:
        lines = [
            ("Customer: " if m["role"] == "user" else "Us: ") + m["text"][:300]
            for m in history[-6:]
        ]
        engine.seed_history(key, lines)

    answer = engine.answer(text, user_key=key)
    reply = answer.text
    if intent in HINTS and not answer.needs_owner:
        reply += HINTS[intent]["sw" if swahili else "en"]

    if answer.needs_owner:
        kind = answer.intent if intents.is_handoff(answer.intent) else "unknown"
        alerts.notify(
            kind,
            f'{intents.label(kind)}. Customer wrote:\n"{text}"',
            channel, user_id,
            priority="low" if kind == "unknown" else "high",
        )

    return Routed(text=reply, layer=answer.layer, intent=answer.intent,
                  needs_owner=answer.needs_owner)
