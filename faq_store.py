"""faq_store.py - loads and validates the two editable data files.

The privacy boundary lives here. A customer-facing or AI-facing caller can only
ever get `.public` - the `private` block of business_profile.json is never
copied out of this module, so no endpoint or prompt can accidentally leak it.

The files are re-read when their timestamp changes, so the owner can edit
faq.json while the bot is running and see the change on the next message.
"""

from __future__ import annotations

import json
import logging
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from config import settings
from text_norm import normalise

log = logging.getLogger(__name__)

CATALOG_LOCK = threading.Lock()


@dataclass(frozen=True)
class FaqEntry:
    """One editable question/answer pair."""

    id: str
    intent: str
    lang: str
    answer: str
    keywords: tuple[str, ...] = ()
    patterns: tuple[str, ...] = ()
    # Pre-normalised copies, so we never normalise the same string twice.
    norm_keywords: tuple[str, ...] = ()
    norm_patterns: tuple[str, ...] = ()

    @property
    def searchable(self) -> str:
        """Everything about this entry, as one normalised string."""
        return " ".join((self.id, *self.norm_keywords, *self.norm_patterns))


@dataclass(frozen=True)
class Catalog:
    """The whole editable knowledge base: questions plus public business facts."""

    entries: tuple[FaqEntry, ...] = ()
    public: dict[str, Any] = field(default_factory=dict)

    def by_intent(self, intent: str) -> tuple[FaqEntry, ...]:
        return tuple(e for e in self.entries if e.intent == intent)

    def best_answer_for(self, intent: str, prefer_lang: str = "en") -> str | None:
        """Approved answer text for an intent, preferring the customer's language."""
        candidates = self.by_intent(intent)
        if not candidates:
            return None
        for entry in candidates:
            if entry.lang == prefer_lang:
                return entry.answer
        return candidates[0].answer

    @property
    def name(self) -> str:
        return str(self.public.get("name", "our business"))

    @property
    def currency(self) -> str:
        return str(self.public.get("currency", "KES"))

    @property
    def personality(self) -> str:
        """Configured bot tone for this business (defaults to professional)."""
        raw = str(self.public.get("personality", "professional")).strip().lower()
        return raw if raw in ("professional", "playful", "friendly") else "professional"

    def menu_lines(self) -> list[str]:
        lines: list[str] = []
        for item in self.public.get("menu", []) or []:
            if not isinstance(item, dict):
                continue
            name = item.get("name")
            price = item.get("price")
            if name and price is not None:
                lines.append(f"- {name}: {self.currency} {price}")
        return lines

    def public_facts(self) -> str:
        """A compact, readable dump of the PUBLIC facts only.

        This is the exact text handed to the free AI. Nothing from the
        `private` block can appear here because only `self.public` is read.
        """
        p = self.public
        parts: list[str] = [f"Business: {p.get('name', '')}"]

        if p.get("about"):
            parts.append(f"About: {p['about']}")

        hours = p.get("hours") or {}
        if isinstance(hours, dict) and hours.get("summary"):
            parts.append(f"Opening hours: {hours['summary']}")

        loc = p.get("location") or {}
        if isinstance(loc, dict):
            bits = [loc.get("address", ""), loc.get("landmark", "")]
            joined = ", ".join(b for b in bits if b)
            if joined:
                parts.append(f"Location: {joined}")

        contact = p.get("contact") or {}
        if isinstance(contact, dict) and contact.get("phone"):
            parts.append(f"Phone: {contact['phone']}")

        menu = self.menu_lines()
        if menu:
            # Include public item descriptions so AI can answer detailed service questions.
            desc_lines: list[str] = []
            for item in self.public.get("menu", []) or []:
                if not isinstance(item, dict):
                    continue
                name = item.get("name")
                price = item.get("price")
                desc = item.get("description")
                if name and price is not None:
                    line = f"- {name}: {self.currency} {price}"
                    if desc:
                        line += f" ({desc})"
                    desc_lines.append(line)
            parts.append("Menu and prices:\n" + "\n".join(desc_lines or menu))

        payments = p.get("payments") or {}
        if isinstance(payments, dict):
            accepted = payments.get("accepted") or []
            if accepted:
                parts.append("Payment accepted: " + ", ".join(map(str, accepted)))
            if payments.get("note"):
                parts.append(f"Payment note: {payments['note']}")

        delivery = p.get("delivery") or {}
        if isinstance(delivery, dict) and delivery.get("available"):
            areas = delivery.get("areas") or []
            parts.append(
                "Delivery: available"
                + (f" to {', '.join(map(str, areas))}" if areas else "")
                + (f". Fee: {delivery['fee']}" if delivery.get("fee") else "")
                + (f". Time: {delivery['time']}" if delivery.get("time") else "")
                + (f". Pickup: {delivery['pickup']}" if delivery.get("pickup") else "")
            )

        booking = p.get("booking") or {}
        if isinstance(booking, dict) and booking.get("how"):
            booking_line = f"Booking: {booking['how']}"
            if booking.get("lead_time"):
                booking_line += f" Lead time: {booking['lead_time']}."
            if booking.get("cancellation"):
                booking_line += f" Cancellation: {booking['cancellation']}."
            parts.append(booking_line)

        policies = p.get("policies") or {}
        if isinstance(policies, dict):
            for key in ("refunds", "returns", "warranty"):
                if policies.get(key):
                    parts.append(f"{key.title()} policy: {policies[key]}")

        trust = p.get("trust") or {}
        if isinstance(trust, dict):
            reg = trust.get("registered_name")
            since = trust.get("registered_since")
            if reg:
                parts.append(
                    f"Registered business: {reg}" + (f" (since {since})" if since else "")
                )
            if trust.get("note"):
                parts.append(f"Trust note: {trust['note']}")

        contact = p.get("contact") or {}
        if isinstance(contact, dict):
            if contact.get("whatsapp"):
                parts.append(f"WhatsApp: {contact['whatsapp']}")
            if contact.get("email"):
                parts.append(f"Public email: {contact['email']}")

        return "\n".join(parts)


def _read_json(path: Path) -> dict[str, Any] | None:
    try:
        with path.open("r", encoding="utf-8") as handle:
            data = json.load(handle)
    except FileNotFoundError:
        log.error("Missing data file: %s", path)
        return None
    except json.JSONDecodeError as exc:
        log.error("%s is not valid JSON (line %s): %s", path.name, exc.lineno, exc.msg)
        return None
    if not isinstance(data, dict):
        log.error("%s must contain a JSON object at the top level", path.name)
        return None
    return data


def _parse_entry(raw: Any, index: int) -> FaqEntry | None:
    if not isinstance(raw, dict):
        log.warning("faq entry %s is not an object - skipped", index)
        return None

    answer = str(raw.get("answer", "")).strip()
    if not answer:
        log.warning("faq entry %s has no answer - skipped", raw.get("id", index))
        return None

    entry_id = str(raw.get("id") or f"entry_{index}")
    intent = str(raw.get("intent") or "unknown").strip().lower()
    lang = str(raw.get("lang") or "en").strip().lower()[:2] or "en"

    keywords = tuple(
        normalise(str(k)) for k in (raw.get("keywords") or []) if str(k).strip()
    )
    patterns = tuple(
        normalise(str(p)) for p in (raw.get("patterns") or []) if str(p).strip()
    )

    return FaqEntry(
        id=entry_id,
        intent=intent,
        lang=lang,
        answer=answer,
        keywords=tuple(str(k) for k in (raw.get("keywords") or [])),
        patterns=tuple(str(p) for p in (raw.get("patterns") or [])),
        norm_keywords=tuple(k for k in keywords if k),
        norm_patterns=tuple(p for p in patterns if p),
    )


def _build_catalog(faq_path: Path, profile_path: Path) -> Catalog:
    entries: list[FaqEntry] = []
    faq_data = _read_json(faq_path)
    if faq_data:
        raw_entries = faq_data.get("entries")
        if not isinstance(raw_entries, list):
            log.error("%s must contain an 'entries' list", faq_path.name)
            raw_entries = []
        for index, raw in enumerate(raw_entries):
            entry = _parse_entry(raw, index)
            if entry is not None:
                entries.append(entry)

    public: dict[str, Any] = {}
    profile_data = _read_json(profile_path)
    if profile_data:
        section = profile_data.get("public")
        if isinstance(section, dict):
            public = section
        else:
            log.error("%s has no 'public' section - customers will see no facts",
                      profile_path.name)

    # Guard the boundary: refuse to start with private data mis-filed as public.
    forbidden = {
        "owner_phone", "internal_notes", "cost_prices", "owner_name",
        "home_address", "bank_details", "mpesa_pin", "staff_info",
        "api_key", "password", "pin",
    }
    leaked = forbidden & set(public)
    if leaked:
        log.error(
            "PRIVACY: %s contains private keys inside 'public' (%s). "
            "They have been removed from the public facts.",
            profile_path.name,
            ", ".join(sorted(leaked)),
        )
        for key in leaked:
            public.pop(key, None)

    return Catalog(entries=tuple(entries), public=dict(public))


@dataclass
class _CacheSlot:
    stamp: tuple[float, int] | None = None
    catalog: Catalog | None = None


_CACHE: dict[str, _CacheSlot] = {}


def _stamp(path: Path) -> tuple[float, int]:
    try:
        stat = path.stat()
    except FileNotFoundError:
        return (0.0, 0)
    return (stat.st_mtime, stat.st_size)


def load_catalog(
    faq_path: Path | None = None,
    profile_path: Path | None = None,
    force: bool = False,
) -> Catalog:
    """Return the current catalog, re-reading the files only when they change."""
    faq_path = faq_path or settings.faq_path
    profile_path = profile_path or settings.business_profile_path
    key = f"{faq_path}|{profile_path}"
    stamp = (_stamp(faq_path)[0] + _stamp(profile_path)[0],
             _stamp(faq_path)[1] + _stamp(profile_path)[1])

    with CATALOG_LOCK:
        slot = _CACHE.setdefault(key, _CacheSlot())
        if force or slot.catalog is None or slot.stamp != stamp:
            slot.catalog = _build_catalog(faq_path, profile_path)
            slot.stamp = stamp
        return slot.catalog
