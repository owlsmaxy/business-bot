"""matcher.py - Layer 1: the offline answer engine.

Everything here runs on this computer. No network, no account, no cost. It is
the layer that must carry the bot most of the time.

A message is scored against every FAQ entry on two signals:

  keyword hits  - the entry's keywords appear in the message as whole words
                  (so "hi" never matches inside "this")
  pattern ratio - how close the whole message is to any of the entry's example
                  sentences, measured with rapidfuzz, which is typo tolerant

The two are added together and the best entry wins - but only if it clears
MIN_SCORE. Below that the bot asks a clarifying question instead of guessing,
because a wrong confident answer is worse than a question.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

from rapidfuzz import fuzz

import intents
from faq_store import Catalog, FaqEntry
from text_norm import normalise, tokens

log = logging.getLogger(__name__)

# Scoring knobs. Tuned against tests/test_matcher.py - change with care.
KEYWORD_WEIGHT = 16.0     # points per matching keyword (phrases count once)
MAX_KEYWORD_HITS = 4      # more than this is not increasingly convincing
PATTERN_WEIGHT = 0.55     # pattern ratio (0-100) scaled to 0-55
MIN_SCORE = 52.0          # below this we ask instead of answering

# When the customer has essentially typed one of our example sentences, that
# beats a loose single keyword hit elsewhere ("mnadeliver wapi" is a delivery
# question even though the word "wapi/where" also appears in our location entry).
PATTERN_EXACT_THRESHOLD = 95.0
PATTERN_EXACT_BONUS = 25.0


@dataclass(frozen=True)
class MatchResult:
    """Why the bot chose a particular answer. Kept for logs and the dashboard."""

    entry: FaqEntry
    score: float
    keyword_hits: tuple[str, ...]
    pattern_ratio: float

    @property
    def intent(self) -> str:
        return self.entry.intent

    @property
    def answer(self) -> str:
        return self.entry.answer


def _keyword_hits(entry: FaqEntry, normalised: str, word_list: list[str]) -> tuple[str, ...]:
    """Whole-word/phrase containment test for every keyword in the entry."""
    padded = f" {normalised} "
    hits: list[str] = []
    for keyword in entry.norm_keywords:
        if not keyword:
            continue
        if " " in keyword:
            if f" {keyword} " in padded:
                hits.append(keyword)
        elif keyword in word_list:
            hits.append(keyword)
    return tuple(hits)


def _best_pattern_ratio(entry: FaqEntry, normalised: str) -> float:
    """The closest any example sentence comes to what the customer typed."""
    if not entry.norm_patterns:
        return 0.0
    best = 0.0
    for pattern in entry.norm_patterns:
        # token_set_ratio copes with extra words ("hey, what are your opening
        # hours today?"), WRatio copes with typos and word order.
        ratio = max(
            fuzz.WRatio(normalised, pattern),
            fuzz.token_set_ratio(normalised, pattern),
        )
        if ratio > best:
            best = ratio
    return best


def score_entry(entry: FaqEntry, normalised: str, word_list: list[str]) -> MatchResult:
    hits = _keyword_hits(entry, normalised, word_list)
    ratio = _best_pattern_ratio(entry, normalised)

    keyword_score = min(len(hits), MAX_KEYWORD_HITS) * KEYWORD_WEIGHT
    pattern_score = ratio * PATTERN_WEIGHT
    score = keyword_score + pattern_score

    # An almost-exact match to one of our own example sentences is the
    # strongest signal available - stronger than a lone keyword hit.
    if ratio >= PATTERN_EXACT_THRESHOLD:
        score += PATTERN_EXACT_BONUS

    return MatchResult(
        entry=entry,
        score=score,
        keyword_hits=hits,
        pattern_ratio=ratio,
    )


class Matcher:
    """Scores messages against a catalog. Cheap to build, safe to reuse."""

    def __init__(self, catalog: Catalog) -> None:
        self.catalog = catalog

    def match(self, text: str) -> MatchResult | None:
        """Best entry for this message, or None when nothing is convincing."""
        results = self.top_matches(text, limit=10)
        convincing = [
            r for r in results
            if r.score >= MIN_SCORE and (r.keyword_hits or r.pattern_ratio >= 88)
        ]
        if not convincing:
            return None

        # Anything a human must handle (complaint, trust, refund, payment...)
        # outranks brochure/greeting matches when its keywords hit.
        handoffs = [
            r for r in convincing
            if intents.is_handoff(r.intent) and r.keyword_hits
        ]
        if handoffs:
            return min(handoffs, key=lambda r: (intents.rank(r.intent), -r.score))
        return convincing[0]

    def top_matches(self, text: str, limit: int = 5) -> list[MatchResult]:
        """Ranked matches, best first. Used by tests and the owner dashboard."""
        normalised = normalise(text)
        if not normalised:
            return []
        word_list = tokens(normalised)

        scored = [
            score_entry(entry, normalised, word_list)
            for entry in self.catalog.entries
        ]
        scored.sort(key=lambda r: r.score, reverse=True)
        return scored[:limit]

    def intent_scores(self, text: str) -> dict[str, float]:
        """Best score per intent - lets the engine see competing topics."""
        best: dict[str, float] = {}
        for result in self.top_matches(text, limit=len(self.catalog.entries) or 1):
            current = best.get(result.intent)
            if current is None or result.score > current:
                best[result.intent] = result.score
        return best
