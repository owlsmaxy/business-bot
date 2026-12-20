"""Step 2 tests: per-business personality (professional, playful, friendly) & short replies."""

import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ai_gemini import GeminiClient, build_system_prompt, filter_ai_output  # noqa: E402
from answer_engine import AnswerEngine  # noqa: E402
from config import Settings  # noqa: E402
from faq_store import Catalog, load_catalog  # noqa: E402
from quota import Quota  # noqa: E402


def _ai_settings() -> Settings:
    base = Path(__file__).resolve().parent.parent
    return Settings(
        base_dir=base,
        business_profile_path=base / "business_profile.json",
        faq_path=base / "faq.json",
        use_free_ai=True,
        ai_provider="gemini",
        gemini_api_key="test-key",
        gemini_model="gemini-2.5-flash-lite",
        groq_api_key="",
        groq_model="llama-3.3-70b-versatile",
        ai_user_daily_cap=10,
        ai_global_daily_cap=50,
        ai_timeout_seconds=10.0,
        ai_history_turns=4,
        voice_enabled=True,
        vosk_model_path=base / "models/vosk-model-small-en-us-0.15",
        ffmpeg_path="ffmpeg",
        admin_key="",
        owner_id=0,
    )


class TestStep2Personality(unittest.TestCase):
    def test_default_personality_from_business_profile_is_professional(self):
        cat = load_catalog(force=True)
        self.assertEqual(cat.personality, "professional")

    def test_invalid_or_missing_personality_falls_back_to_professional(self):
        self.assertEqual(Catalog(public={}).personality, "professional")
        self.assertEqual(Catalog(public={"personality": "rude"}).personality, "professional")
        self.assertEqual(Catalog(public={"personality": "PLAYFUL"}).personality, "playful")
        self.assertEqual(Catalog(public={"personality": "friendly"}).personality, "friendly")

    def test_system_prompt_reflects_personality_and_short_length(self):
        pro = build_system_prompt("professional")
        play = build_system_prompt("playful")
        friend = build_system_prompt("friendly")

        self.assertIn("professional", pro.lower())
        self.assertIn("under 55 words", pro.lower())
        self.assertIn("swahili", play.lower())
        self.assertIn("karibu", play.lower())
        self.assertIn("warm", friend.lower())

    def test_gemini_request_uses_catalog_personality(self):
        base_cat = load_catalog(force=True)
        playful_pub = dict(base_cat.public, personality="playful")
        playful_cat = Catalog(entries=base_cat.entries, public=playful_pub)

        client = GeminiClient(_ai_settings())
        fake_resp = MagicMock(status_code=200)
        fake_resp.json.return_value = {
            "candidates": [{"content": {"parts": [{"text": "Mambo! Karibu Demo Business!"}]}}]
        }
        with patch("ai_gemini.requests.post", return_value=fake_resp) as post_mock:
            res = client.ask("hello", playful_cat)
        self.assertTrue(res.ok)
        sent_payload = post_mock.call_args.kwargs["json"]
        sys_text = sent_payload["systemInstruction"]["parts"][0]["text"]
        self.assertIn("playful", sys_text.lower())
        self.assertEqual(sent_payload["generationConfig"]["maxOutputTokens"], 160)

    def test_ai_output_trims_at_last_complete_sentence(self):
        cat = load_catalog(force=True)
        long_reply = "First sentence is short enough. " + "word " * 50 + "Second sentence is too long."
        trimmed = filter_ai_output(long_reply, cat)
        self.assertEqual(trimmed, "First sentence is short enough.")
        self.assertIsNotNone(filter_ai_output("A concise reply is fine.", cat))

    def test_configured_reply_limit_is_used(self):
        cat = load_catalog(force=True)
        cfg = replace(_ai_settings(), ai_max_reply_words=4)
        reply = filter_ai_output("One two three four. This sentence is removed.", cat, cfg.ai_max_reply_words)
        self.assertEqual(reply, "One two three four.")

    def test_local_greetings_adapt_to_personality(self):
        base_cat = load_catalog(force=True)
        ai_off = MagicMock()
        ai_off.available.return_value = False

        with tempfile.TemporaryDirectory() as tmp:
            q = Quota(Path(tmp) / "u.db")

            pro_eng = AnswerEngine(catalog=base_cat, ai=ai_off, quota=q)
            p1 = pro_eng.answer("hello", "u1").text
            p2 = pro_eng.answer("hello", "u1").text
            self.assertNotEqual(p1, p2)

            play_cat = Catalog(entries=base_cat.entries, public=dict(base_cat.public, personality="playful"))
            play_eng = AnswerEngine(catalog=play_cat, ai=ai_off, quota=q)
            g_play = play_eng.answer("hello", "u2").text
            self.assertTrue(
                any(w in g_play.lower() for w in ("mambo", "karibu", "sasa", "niambie", "tuko")),
                g_play,
            )


if __name__ == "__main__":
    unittest.main()
