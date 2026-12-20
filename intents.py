"""intents.py - what the bot is allowed to think a message is about.

Keeping the intent list in one place means the matcher, the answer engine and
the owner dashboard all agree on the same vocabulary.

Two things matter here:

1. PRIORITY - when a message looks like several intents at once ("hi, is this
   a scam, and how much is service b"), the highest-priority one wins. Anything
   a human must handle outranks a brochure answer.
2. HANDOFF_INTENTS - these are never answered by the free AI, because getting
   them wrong costs the business money or trust.
"""

from __future__ import annotations

# Order matters: earlier = wins a tie.
PRIORITY: tuple[str, ...] = (
    "complaint",        # an unhappy customer always comes first
    "human",            # "let me speak to the owner"
    "cancel_booking",
    "trust",            # "is this a scam?" - must use the real, approved answer
    "payment",          # money questions must never be improvised
    "refund",
    "delivery",
    "appointment",
    "order",
    "prices",
    "hours",
    "location",
    "warranty",
    "receipt",
    "discount",
    "menu",
    "about",
    "contact",
    "language",
    "greeting",
    "thanks",
)

PRIORITY_INDEX: dict[str, int] = {name: i for i, name in enumerate(PRIORITY)}

# These must be answered from approved text or handed to the owner.
# The free AI never invents an answer for them.
HANDOFF_INTENTS: frozenset[str] = frozenset({
    "complaint",
    "human",
    "cancel_booking",
    "trust",
    "payment",
    "refund",
})

# Small talk that should not burn an AI call even when the AI is switched on.
SMALL_TALK_INTENTS: frozenset[str] = frozenset({
    "greeting",
    "thanks",
    "language",
})

INTENT_LABELS: dict[str, str] = {
    "about": "About the business",
    "appointment": "Booking an appointment",
    "cancel_booking": "Cancelling a booking",
    "complaint": "Complaint",
    "contact": "Contact details",
    "delivery": "Delivery",
    "discount": "Asking for a discount",
    "greeting": "Greeting",
    "hours": "Opening hours",
    "human": "Wants a person",
    "language": "Language question",
    "location": "Location",
    "menu": "What we offer",
    "order": "Placing an order",
    "payment": "Payment / M-Pesa",
    "prices": "Prices",
    "receipt": "Receipt / invoice",
    "refund": "Refund / returns",
    "thanks": "Thanks",
    "trust": "Is this business legit",
    "warranty": "Guarantee",
    "unknown": "Needs a human decision",
}

# Used when nothing matches well enough. The bot refuses to guess.
CLARIFY: dict[str, str] = {
    "en": (
        "I am not sure about that — I do not have that detail in our business info. "
        "I can pass your question to the owner, or I can help with prices, "
        "opening hours, location, delivery, payment, orders, or bookings."
    ),
    "sw": (
        "Sina uhakika kuhusu hilo — sina taarifa hiyo kwenye maelezo yetu. "
        "Naweza kumtumia mmiliki swali lako, au kukusaidia na bei, saa za kufungua, "
        "mahali tulipo, usafirishaji, malipo, oda, au miadi."
    ),
}

# Appended when the bot hands the message to the owner.
HANDOFF_NOTE: dict[str, str] = {
    "en": "\n\nI have noted this for the owner, who will get back to you.",
    "sw": "\n\nNimeandika hili kwa mmiliki, atakurudishia.",
}


def rank(intent: str) -> int:
    """Lower is more important. Unknown intents rank last."""
    return PRIORITY_INDEX.get(intent, len(PRIORITY))


def is_handoff(intent: str) -> bool:
    return intent in HANDOFF_INTENTS


def is_small_talk(intent: str) -> bool:
    return intent in SMALL_TALK_INTENTS


def label(intent: str) -> str:
    return INTENT_LABELS.get(intent, intent.replace("_", " ").title())
