"""text_norm.py - turns a raw customer message into something matchable.

Customers type in English, Swahili, Sheng, or a mix of all three, with typos,
short forms ("hw much"), and no punctuation. This module does the cheap,
deterministic clean-up so the matcher only has to deal with meaning:

    normalise("Hw Much 4 Service B??")  ->  "how much 4 service b"

It also guesses whether the customer is writing Swahili, so the bot can reply
in the same language when it has to ask a question.
"""

from __future__ import annotations

import re
import unicodedata

# Whole-word replacements applied before matching. Keys are what people type,
# values are the canonical word the FAQ entries use.
SHORTHAND: dict[str, str] = {
    # English short forms and common typos
    "u": "you",
    "ur": "your",
    "wat": "what",
    "wats": "what is",
    "hw": "how",
    "hwu": "how",
    "plz": "please",
    "pls": "please",
    "thx": "thanks",
    "tnx": "thanks",
    "prize": "price",
    "prise": "price",
    "nmbr": "number",
    "loc": "location",
    "locatn": "location",
    "del": "delivery",
    "dlvry": "delivery",
    "opng": "opening",
    "hrs": "hours",
    "tym": "time",
    "ava": "available",
    "ordr": "order",
    "bok": "book",
    "apt": "appointment",
    # Sheng / Swahili markers mapped to English so English entries can also hit
    "doo": "money",
    "chapaa": "money",
    "munde": "money",
    "poa": "fine",
    "sawa": "okay",
    "ndio": "yes",
    "ndiyo": "yes",
    "hapana": "no",
    "tafadhali": "please",
    "tafadhal": "please",
    "nini": "what",
    "vipi": "how",
    "wapi": "where",
    "lini": "when",
    "ngapi": "how much",
    "bei": "price",
    "pesa": "money",
    "duka": "shop",
    "kazi": "work",
    "leo": "today",
    "kesho": "tomorrow",
    "jioni": "evening",
    "asubuhi": "morning",
}

# Swahili function words: seeing two or more is a strong signal.
SWAHILI_MARKERS = {
    "na", "ya", "wa", "kwa", "ni", "au", "lakini", "hii", "hilo", "yako",
    "yenu", "zetu", "wetu", "mimi", "wewe", "nyinyi", "sisi", "yangu",
    "gani", "vipi", "wapi", "lini", "ngapi", "nini", "kuna", "hana",
    "nataka", "naweza", "mnauza", "mnatoa", "mnafanya", "mko", "tuko",
    "asante", "karibu", "tafadhali", "habari", "mambo", "pole", "sana",
    "kufungua", "kufunga", "malipo", "usafirishaji", "mahali", "pesa",
    "mnafungua", "mnafunga", "saa",
}

_WORD_RE = re.compile(r"[a-z0-9]+")
_MULTI_SPACE_RE = re.compile(r"\s+")

# Longest phrases first so "how much" is replaced before "how".
_ORDERED_SHORTHAND = sorted(SHORTHAND.items(), key=lambda kv: -len(kv[0]))


def _strip_accents(text: str) -> str:
    return "".join(
        char for char in unicodedata.normalize("NFD", text)
        if unicodedata.category(char) != "Mn"
    )


def normalise(text: str) -> str:
    """Lowercase, strip accents/punctuation, and expand short forms."""
    if not text:
        return ""
    cleaned = _strip_accents(str(text).lower())
    # Keep letters and digits, turn everything else into a space.
    cleaned = re.sub(r"[^a-z0-9\s]", " ", cleaned)
    cleaned = _MULTI_SPACE_RE.sub(" ", cleaned).strip()
    if not cleaned:
        return ""

    words = cleaned.split(" ")
    expanded: list[str] = []
    index = 0
    while index < len(words):
        matched = False
        for phrase, replacement in _ORDERED_SHORTHAND:
            size = phrase.count(" ") + 1
            if words[index:index + size] == phrase.split(" "):
                expanded.extend(replacement.split(" "))
                index += size
                matched = True
                break
        if not matched:
            expanded.append(words[index])
            index += 1
    return " ".join(expanded)


def tokens(normalised_text: str) -> list[str]:
    """Split an already-normalised string into words."""
    return _WORD_RE.findall(normalised_text)


def looks_swahili(text: str) -> bool:
    """True when the message reads as Swahili/Sheng rather than English."""
    normalised = normalise(text)
    words = set(tokens(normalised))
    hits = words & SWAHILI_MARKERS
    # Two markers, or one marker plus "ngapi/vipi/wapi", is enough.
    if len(hits) >= 2:
        return True
    return bool(hits) and len(words) <= 3


def join_fields(*parts: str | None) -> str:
    """Helper for building a searchable string out of optional fields."""
    return " ".join(p for p in parts if p).strip()
