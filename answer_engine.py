"""answer_engine.py - decides which layer answers, and in what order.

This is the only function a channel (website, WhatsApp, Telegram) needs:

    result = engine.answer(text, user_key="web:abc123")
    send(result.text)

The order is deliberate:

  1. A confident local match is answered LOCALLY. It is instant, free, and the
     text is the owner's own words. There is no reason to ask an AI something
     we already know.
  2. Money, complaints, refunds, "is this a scam", cancellations and requests
     for a human NEVER go to the AI, even when the local match is weak. A wrong
     answer there costs real money or trust, so the approved text is used and
     the owner is told.
  3. Only a weak or missing match escalates to the free AI, and only when it is
     switched on, a key is present, and the daily caps allow it.
  4. If the AI is off, capped, slow, or wrong, the customer still gets an
     answer - the local best guess if we have one, otherwise a clarifying
     question plus an offer to pass the message to the owner.
"""

from __future__ import annotations

import logging
from collections import deque
from dataclasses import dataclass

import intents
from ai_gemini import AiResult, GeminiClient
from faq_store import Catalog, load_catalog
from matcher import Matcher, MatchResult
from quota import Quota, get_quota
from text_norm import looks_swahili, normalise

log = logging.getLogger(__name__)

# Above this score a local answer is trusted enough that the AI adds nothing.
LOCAL_CONFIDENT = 70.0

# How many recent messages to remember per customer for AI context.
MAX_HISTORY = 6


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


class AnswerEngine:
    """Layer 1 first, Layer 2 only when it is needed and allowed."""

    def __init__(
        self,
        catalog: Catalog | None = None,
        ai: GeminiClient | None = None,
        quota: Quota | None = None,
    ) -> None:
        self._catalog = catalog
        self._matcher: Matcher | None = Matcher(catalog) if catalog else None
        self.ai = ai or GeminiClient()
        self.quota = quota or get_quota()
        self._history: dict[str, deque[str]] = {}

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
        bucket = self._history.setdefault(user_key, deque(maxlen=MAX_HISTORY))
        bucket.append(f"Customer: {message}")
        bucket.append(f"Us: {reply}")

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
        match = self.matcher.match(text)

        # --- 1. confident local answer -------------------------------
        if match and match.score >= LOCAL_CONFIDENT:
            result = self._from_local(match, swahili)
            self._remember(user_key, text, result.text)
            return result

        # --- 2. topics that must never be improvised by an AI --------
        intent = match.intent if match else "unknown"
        if intents.is_handoff(intent):
            result = self._from_local(match, swahili, force_owner=True)
            self._remember(user_key, text, result.text)
            return result

        # --- 3. escalate to the free AI, if allowed ------------------
        if self.ai.available() and not intents.is_small_talk(intent):
            result = self._try_ai(text, user_key, swahili)
            if result is not None:
                self._remember(user_key, text, result.text)
                return result

        # --- 4. fall back to whatever local answer we have -----------
        if match:
            result = self._from_local(match, swahili)
        else:
            result = self._clarify(swahili)
        self._remember(user_key, text, result.text)
        return result

    # ---------- building blocks ----------
    def _from_local(
        self,
        match: MatchResult | None,
        swahili: bool,
        force_owner: bool = False,
    ) -> Answer:
        if match is None:
            return self._clarify(swahili)

        wants_owner = force_owner or intents.is_handoff(match.intent)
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

    def _try_ai(self, text: str, user_key: str, swahili: bool) -> Answer | None:
        """One attempt. Returns None when the caller should fall back."""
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

        return Answer(
            text=str(result.text),
            intent="ai_answer",
            layer="ai",
            confidence=0.0,
            needs_owner=False,
            note=f"ai:{self.ai.config.gemini_model}",
        )

    def _clarify(self, swahili: bool) -> Answer:
        language = "sw" if swahili else "en"
        text = intents.CLARIFY[language] + intents.HANDOFF_NOTE[language]
        return Answer(
            text=text,
            intent="unknown",
            layer="clarify",
            confidence=0.0,
            needs_owner=True,
            note="no_confident_match",
        )
