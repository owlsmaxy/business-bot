"""answer_engine.py - decides which layer answers, and in what order.

This is the only function a channel (website, WhatsApp, Telegram) needs:

    result = engine.answer(text, user_key="web:abc123")
    send(result.text)

(In the full app use router.respond(), which also runs the order/booking
flows, saves chat history and alerts the owner.)

The order is deliberate and matches the code below:

  1. Prompt-injection attempts get a fixed refusal. Nothing reaches the AI.
  2. Money, complaints, refunds, "is this a scam", cancellations and requests
     for a human NEVER go to the AI. The approved text is used and the owner
     is flagged (needs_owner=True).
  3. Small talk (hello, thanks) is answered locally with varied greetings, so
     it never spends free AI quota. Set AI_SMALL_TALK=true to change that.
  4. Everything else goes to the free AI first, when it is switched on, has a
     key, and the daily caps allow it.
  5. If the AI is off, capped, slow or wrong, Layer 1 answers: the best FAQ
     match, otherwise a clarifying question plus an offer to ask the owner.
"""

from __future__ import annotations

import logging
import random
import threading
from collections import OrderedDict, deque
from dataclasses import dataclass

import intents
from ai_gemini import (
    AiResult,
    _BaseAiClient,
    build_ai_client,
    filter_ai_output,
    is_prompt_injection,
)
from faq_store import Catalog, load_catalog
from matcher import Matcher, MatchResult
from quota import Quota, get_quota
from text_norm import looks_swahili, normalise

log = logging.getLogger(__name__)

# Above this score a local answer is trusted enough that the AI adds nothing.
LOCAL_CONFIDENT = 70.0

# How many recent messages to remember per customer for AI context.
MAX_HISTORY = 6

# Remember at most this many customers in memory (oldest are dropped first).
MAX_TRACKED_USERS = 1000


@dataclass(frozen=True)
class Answer:
    """Everything a channel needs, plus why it was chosen."""

    text: str
    intent: str = "unknown"
    layer: str = "local"          # local | ai | clarify | handoff
    confidence: float = 0.0
    needs_owner: bool = False
    entry_id: str | None = None
    note: str | None = None       # internal reason, for logs / the dashboard

    @property
    def used_ai(self) -> bool:
        return self.layer == "ai"


# Natural greeting variations keyed by (personality, lang) so "hello" never feels stuck.
_GREETINGS: dict[str, dict[str, tuple[str, ...]]] = {
    "professional": {
        "en": (
            "Hello, welcome to {name}. How may I assist you today?",
            "Good day! Thank you for contacting {name}. How can I help?",
            "Hello! Welcome to {name}. Ask about our services, prices, hours, or bookings.",
        ),
        "sw": (
            "Habari, karibu {name}. Ninawezaje kukusaidia leo?",
            "Hujambo! Asante kwa kuwasiliana na {name}. Unahitaji msaada gani?",
            "Karibu {name}. Uliza kuhusu bei, saa za kazi, oda au miadi.",
        ),
    },
    "playful": {
        "en": (
            "Mambo! Welcome to {name} — what can we sort out for you today?",
            "Karibu {name}! Looking for prices, hours, or an order? Niambie!",
            "Sasa! Good to have you at {name}. Ask me anything, tuko hapa kukusaidia!",
        ),
        "sw": (
            "Mambo vipi! Karibu sana {name} — nikusaidieje leo?",
            "Poa sana! Karibu {name}, uliza kuhusu bei, oda au booking bila wasiwasi!",
            "Sasa! Uko {name} — niambie unahitaji nini leo!",
        ),
    },
    "friendly": {
        "en": (
            "Hey there! Welcome to {name}. How can I help you today?",
            "Hi! Good to hear from you at {name}. Looking for prices, hours, or an order?",
            "Welcome to {name}! Ask me anything about our services, location, or bookings.",
        ),
        "sw": (
            "Habari! Karibu {name}. Nikusaidieje leo?",
            "Karibu sana {name}! Uliza kuhusu bei, saa za kazi, mahali tulipo au oda.",
            "Hujambo! Asante kwa kuwasiliana na {name}. Unahitaji huduma gani leo?",
        ),
    },
}


class AnswerEngine:
    """AI-first open conversation with Layer 1 local FAQ as silent backup."""

    def __init__(
        self,
        catalog: Catalog | None = None,
        ai: _BaseAiClient | None = None,
        quota: Quota | None = None,
    ) -> None:
        self._catalog = catalog
        self._matcher: Matcher | None = Matcher(catalog) if catalog else None
        self.ai = ai or build_ai_client()
        self.quota = quota or get_quota()
        self._history: OrderedDict[str, deque[str]] = OrderedDict()
        self._lock = threading.Lock()
        self._last_greeting: dict[str, int] = {}

    # ---------- catalog ----------
    @property
    def catalog(self) -> Catalog:
        if self._catalog is None:
            self._catalog = load_catalog()
            self._matcher = Matcher(self._catalog)
        return self._catalog

    @property
    def matcher(self) -> Matcher:
        if self._matcher is None:
            self._matcher = Matcher(self.catalog)
        return self._matcher

    def refresh(self) -> None:
        """Re-read faq.json / business_profile.json (owner edited them)."""
        self._catalog = load_catalog(force=True)
        self._matcher = Matcher(self._catalog)

    # ---------- conversation memory (AI context only, never persisted) ----------
    def _remember(self, user_key: str, message: str, reply: str) -> None:
        with self._lock:
            bucket = self._history.get(user_key)
            if bucket is None:
                bucket = deque(maxlen=MAX_HISTORY)
                self._history[user_key] = bucket
                while len(self._history) > MAX_TRACKED_USERS:
                    self._history.popitem(last=False)
            else:
                self._history.move_to_end(user_key)
            bucket.append(f"Customer: {message}")
            bucket.append(f"Us: {reply}")

    def seed_history(self, user_key: str, lines: list[str]) -> None:
        """Load earlier lines (from saved chat history) after a restart."""
        with self._lock:
            if user_key in self._history or not lines:
                return
            self._history[user_key] = deque(lines[-MAX_HISTORY:], maxlen=MAX_HISTORY)
            while len(self._history) > MAX_TRACKED_USERS:
                self._history.popitem(last=False)

    def history_for(self, user_key: str) -> list[str]:
        return list(self._history.get(user_key, ()))

    def forget(self, user_key: str) -> None:
        self._history.pop(user_key, None)

    # ---------- the main entry point ----------
    def answer(self, message: str, user_key: str = "anonymous") -> Answer:
        text = (message or "").strip()
        if not text:
            return Answer(text=intents.CLARIFY["en"], layer="clarify", note="empty")

        swahili = looks_swahili(text)

        # --- 1. prompt-injection guard (never forward to AI) ----------
        if is_prompt_injection(text):
            refusal = (
                "Samahani, naweza kusaidia tu na taarifa za wazi za biashara kama bei, "
                "saa za kazi, mahali tulipo, oda na miadi."
                if swahili
                else "I can only help with public business information like our prices, "
                "opening hours, location, orders, and appointments."
            )
            result = Answer(
                text=refusal,
                intent="safety_refusal",
                layer="local",
                confidence=100.0,
                needs_owner=False,
                note="prompt_injection_blocked",
            )
            self._remember(user_key, text, result.text)
            return result

        match = self.matcher.match(text)
        intent = match.intent if match else "unknown"

        # --- 2. topics that must never be improvised by an AI --------
        if intents.is_handoff(intent):
            result = self._from_local(match, swahili, force_owner=True)
            self._remember(user_key, text, result.text)
            return result

        # --- 2b. small talk is answered locally (saves free AI quota) -----
        small_talk_ai = getattr(getattr(self.ai, "config", None), "ai_small_talk", False)
        if match is not None and intents.is_small_talk(intent) and not small_talk_ai:
            result = self._from_local(match, swahili, user_key=user_key)
            self._remember(user_key, text, result.text)
            return result

        # --- 3. Layer 2 AI first for natural open conversation -------
        # When USE_FREE_AI=true and a key + quota exist, AI handles greetings and
        # open questions warmly; Layer 1 stays ready as the silent backup below.
        if self.ai.available():
            result = self._try_ai(text, user_key, swahili, intent_hint=intent)
            if result is not None:
                self._remember(user_key, text, result.text)
                return result

        # --- 4. Layer 1 backup (FAQ match, or admit & offer owner) ---
        if match:
            result = self._from_local(match, swahili, user_key=user_key)
        else:
            result = self._clarify(swahili)
        self._remember(user_key, text, result.text)
        return result

    # ---------- building blocks ----------
    def _warm_greeting(self, swahili: bool, user_key: str) -> str:
        """Pick a warm greeting matching the business personality without repeating."""
        tone_map = _GREETINGS.get(self.catalog.personality, _GREETINGS["professional"])
        pool = tone_map["sw" if swahili else "en"]
        if len(self._last_greeting) > MAX_TRACKED_USERS:
            self._last_greeting.clear()
        last = self._last_greeting.get(user_key, -1)
        choices = [i for i in range(len(pool)) if i != last]
        pick = random.choice(choices)
        self._last_greeting[user_key] = pick
        return pool[pick].format(name=self.catalog.name)

    def _from_local(
        self,
        match: MatchResult | None,
        swahili: bool,
        force_owner: bool = False,
        user_key: str = "anonymous",
    ) -> Answer:
        if match is None:
            return self._clarify(swahili)

        wants_owner = force_owner or intents.is_handoff(match.intent)
        if match.intent == "trust":
            text = self._trust_answer(swahili)
        elif match.intent == "greeting" and not wants_owner:
            text = self._warm_greeting(swahili, user_key)
        else:
            text = match.answer
        if wants_owner:
            note = intents.HANDOFF_NOTE["sw" if swahili else "en"]
            if note.strip() not in text:
                text = text + note
            return Answer(
                text=text,
                intent=match.intent,
                layer="handoff",
                confidence=match.score,
                needs_owner=True,
                entry_id=match.entry.id,
            )
        return Answer(
            text=text,
            intent=match.intent,
            layer="local",
            confidence=match.score,
            needs_owner=False,
            entry_id=match.entry.id,
        )

    def _trust_answer(self, swahili: bool) -> str:
        """Build an honest trust reply using ONLY the public business profile."""
        pub = self.catalog.public
        trust = pub.get("trust") or {}
        loc = pub.get("location") or {}
        hours = pub.get("hours") or {}
        contact = pub.get("contact") or {}

        reg_name = trust.get("registered_name") or pub.get("name") or "Our business"
        since = trust.get("registered_since")
        address = ", ".join(b for b in (loc.get("address", ""), loc.get("landmark", "")) if b)
        hours_summary = hours.get("summary", "")
        phone = contact.get("phone", "")
        email = contact.get("email", "")
        trust_note = trust.get("note", "")

        if swahili:
            parts = [
                f"Swali zuri. {reg_name}"
                + (f" imesajiliwa tangu {since}." if since else ".")
            ]
            if address:
                parts.append(f"Mahali tulipo: {address}.")
            if hours_summary:
                parts.append(f"Saa za kazi: {hours_summary}.")
            contact_bits = [b for b in (phone, email) if b]
            if contact_bits:
                parts.append(f"Mawasiliano rasmi: {', '.join(contact_bits)}.")
            if trust_note:
                parts.append(str(trust_note))
            parts.append("Je, ungependa nikuunganishe na mmiliki ili akuthibitishie?")
            return " ".join(parts)

        parts = [
            f"Fair question. {reg_name}"
            + (f" has been registered since {since}." if since else ".")
        ]
        if address:
            parts.append(f"Location: {address}.")
        if hours_summary:
            parts.append(f"Opening hours: {hours_summary}.")
        contact_bits = [b for b in (phone, email) if b]
        if contact_bits:
            parts.append(f"Public contact: {', '.join(contact_bits)}.")
        if trust_note:
            parts.append(str(trust_note))
        parts.append("Would you like me to connect you with the owner to confirm?")
        return " ".join(parts)

    def _try_ai(
        self,
        text: str,
        user_key: str,
        swahili: bool,
        intent_hint: str = "ai_answer",
    ) -> Answer | None:
        """One attempt. Returns None when the caller should fall back silently."""
        decision = self.quota.reserve(user_key)
        if not decision.allowed:
            log.info("AI skipped: %s (user %s/%s, day %s/%s)",
                     decision.reason, decision.user_used, decision.user_cap,
                     decision.global_used, decision.global_cap)
            return None

        result: AiResult = self.ai.ask(text, self.catalog, self.history_for(user_key))
        if not result.ok:
            # The call produced nothing, so give the slot back.
            self.quota.release(user_key)
            return None

        safe_text = filter_ai_output(
            str(result.text), self.catalog, self.ai.config.ai_max_reply_words
        )
        if safe_text is None:
            log.warning("AI output discarded by filter - falling back to Layer 1")
            return None

        return Answer(
            text=safe_text,
            intent=intent_hint if intent_hint != "unknown" else "ai_answer",
            layer="ai",
            confidence=0.0,
            needs_owner=False,
            note=f"ai:{self.ai.config.active_ai_model}",
        )

    def _clarify(self, swahili: bool) -> Answer:
        language = "sw" if swahili else "en"
        menu_items = self.catalog.menu_lines()
        general = ""
        if menu_items:
            prefix = "Huduma zetu za kawaida ni: " if swahili else "What we normally offer: "
            general = "\n\n" + prefix + "; ".join(line.lstrip("- ") for line in menu_items)
        text = intents.CLARIFY[language] + general + intents.HANDOFF_NOTE[language]
        return Answer(
            text=text,
            intent="unknown",
            layer="clarify",
            confidence=0.0,
            needs_owner=True,
            note="no_confident_match",
        )
