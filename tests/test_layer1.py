"""Layer 1 tests: normalisation and matching, in English, Swahili and Sheng."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from faq_store import load_catalog            # noqa: E402
from matcher import Matcher, MIN_SCORE        # noqa: E402
from text_norm import looks_swahili, normalise  # noqa: E402


class TestNormalise(unittest.TestCase):
    def test_lowercases_and_strips_punctuation(self):
        self.assertEqual(normalise("HELLO!!"), "hello")

    def test_expands_short_forms(self):
        self.assertEqual(normalise("hw much"), "how much")
        self.assertEqual(normalise("plz"), "please")

    def test_fixes_common_price_typo(self):
        self.assertEqual(normalise("prize"), "price")

    def test_keeps_swahili_price_word_as_price(self):
        # "bei" is mapped so the English price entry can also answer Swahili.
        self.assertIn("price", normalise("bei ni ngapi"))

    def test_plain_no_is_not_rewritten(self):
        self.assertEqual(normalise("no"), "no")

    def test_empty_and_punctuation_only(self):
        self.assertEqual(normalise(""), "")
        self.assertEqual(normalise("!!! ???"), "")

    def test_drops_accents(self):
        self.assertEqual(normalise("Café"), "cafe")


class TestLanguageGuess(unittest.TestCase):
    def test_swahili_question(self):
        self.assertTrue(looks_swahili("mnafungua saa ngapi"))

    def test_sheng_greeting(self):
        self.assertTrue(looks_swahili("mambo vipi"))

    def test_english_stays_english(self):
        self.assertFalse(looks_swahili("what are your opening hours"))

    def test_mixed_is_treated_as_swahili(self):
        self.assertTrue(looks_swahili("naweza kulipa kwa mpesa"))


class TestMatching(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.matcher = Matcher(load_catalog(force=True))

    CASES = [
        ("hi", "greeting"),
        ("hello there", "greeting"),
        ("habari yako", "greeting"),
        ("mambo vipi", "greeting"),
        ("how much is service a", "prices"),
        ("what are your prices", "prices"),
        ("price?", "prices"),
        ("bei ni ngapi", "prices"),
        ("mnauza ngapi", "prices"),
        ("how much do you charge for service c", "prices"),
        ("hw much is service b", "prices"),
        ("what is the cost of service b", "prices"),
        ("when do you open", "hours"),
        ("what are your opening hours", "hours"),
        ("mnafungua saa ngapi", "hours"),
        ("are you open on sunday", "hours"),
        ("are you open now", "hours"),
        ("where are you located", "location"),
        ("mko wapi", "location"),
        ("what is your address", "location"),
        ("do you deliver", "delivery"),
        ("which areas do you deliver to", "delivery"),
        ("mnadeliver wapi", "delivery"),
        ("how do i pay", "payment"),
        ("can i pay with mpesa", "payment"),
        ("what is your till number", "payment"),
        ("do i need to pay a deposit", "payment"),
        ("i want to order", "order"),
        ("nataka kuoda", "order"),
        ("i want to book an appointment", "appointment"),
        ("naweza kubook", "appointment"),
        ("can i get a refund", "refund"),
        ("nataka pesa zangu", "refund"),
        ("is this business legit", "trust"),
        ("are you a scam", "trust"),
        ("hii si utapeli", "trust"),
        ("how do i contact you", "contact"),
        ("what is your phone number", "contact"),
        ("i want to complain", "complaint"),
        ("your service was bad", "complaint"),
        ("i want to talk to a human", "human"),
        ("nataka kuongea na mtu", "human"),
        ("tell me about your business", "about"),
        ("do you offer a warranty", "warranty"),
        ("can i get a receipt", "receipt"),
        ("can you give me a discount", "discount"),
        ("is there parking", "location"),
        ("thank you", "thanks"),
        ("asante sana", "thanks"),
        ("unazungumza kiswahili", "language"),
        ("hw much 4 service b", "prices"),
        ("wat are your opening hours", "hours"),
        ("were are you located", "location"),
        ("do u deliver to westlands", "delivery"),
        ("nataka kujua bei", "prices"),
        ("mna delivery", "delivery"),
    ]

    def test_all_realistic_phrasings_match(self):
        for text, expected in self.CASES:
            with self.subTest(text=text):
                result = self.matcher.match(text)
                self.assertIsNotNone(result, f"no match for {text!r}")
                self.assertEqual(result.intent, expected, f"{text!r} -> {result.intent}")
                self.assertGreaterEqual(result.score, MIN_SCORE)

    def test_nonsense_is_not_answered(self):
        for text in ("asdkjhasd qweqwe", "zzzz qqqq", "lorem ipsum dolor"):
            with self.subTest(text=text):
                self.assertIsNone(self.matcher.match(text))

    def test_off_topic_is_not_answered(self):
        # A job enquiry has nothing to do with our FAQ - it must reach a human.
        self.assertIsNone(self.matcher.match("do you have a job for my brother"))

    def test_empty_message_never_matches(self):
        self.assertIsNone(self.matcher.match(""))
        self.assertIsNone(self.matcher.match("   "))

    def test_hi_does_not_match_inside_another_word(self):
        # "this" contains "hi" - the word-boundary check must stop a false hit.
        result = self.matcher.match("this is a thing")
        self.assertIsNone(result)

    def test_fuzzy_survives_typos(self):
        result = self.matcher.match("what are your opneing hours")
        self.assertIsNotNone(result)
        self.assertEqual(result.intent, "hours")


if __name__ == "__main__":
    unittest.main()
