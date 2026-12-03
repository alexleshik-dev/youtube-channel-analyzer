"""Промпт для обложки: берём готовый разбор, конкурента не копируем, второй раз из кэша."""
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from db import store  # noqa: E402
from web import thumbs  # noqa: E402

ANALYSIS = {"hits": [{"pattern": "крупный объект слева", "proof": "«Тест» 120 тыс"}],
            "flops": [], "fixes": [], "text_rules": ["3 слова"], "next_three": [], "limits": ""}
ANSWER = {"prompt": "A red car on a wet road, 16:9, empty space on the right",
          "negative": "text, logos, watermark", "zones": "справа под текст",
          "ru": "Красная машина на мокрой дороге.", "why": [["крупный объект", "машина в фокусе"]]}


class ThumbPromptTest(unittest.TestCase):
    def setUp(self):
        self.con = store.init(os.path.join(tempfile.mkdtemp(), "t.sqlite"))
        self._chat = thumbs.llm.chat
        self.calls = []

        def fake_chat(messages, model=None, timeout=180, json_mode=True):
            self.calls.append(messages)
            return json.dumps(ANSWER), {"total_tokens": 111}

        thumbs.llm.chat = fake_chat

    def tearDown(self):
        thumbs.llm.chat = self._chat
        self.con.close()

    def _seed_analysis(self):
        self.con.execute("""INSERT INTO analyses(subject_type, subject_id, input_hash, model,
                               created_at, tokens, result)
                            VALUES ('thumbs','UC1','h1','m','2026-11-01T00:00:00Z',10,?)""",
                         (json.dumps(ANALYSIS),))
        self.con.commit()

    def test_no_analysis_means_error(self):
        self.assertEqual(thumbs.prompt(self.con, "UC1")["error"], "no_analysis")

    def test_prompt_saved_and_cached(self):
        self._seed_analysis()
        out = thumbs.prompt(self.con, "UC1", "японские авто")
        res = out.get("result") or {}
        self.assertIn("16:9", res.get("prompt", ""))
        self.assertFalse(out["cached"])
        stored = thumbs.latest_prompt(self.con, "UC1") or {}
        self.assertEqual((stored.get("result") or {}).get("negative"), "text, logos, watermark")
        again = thumbs.prompt(self.con, "UC1", "японские авто")
        self.assertTrue(again["cached"])
        self.assertEqual(len(self.calls), 1, "второй раз модель не зовём")

    def test_system_forbids_copying(self):
        self._seed_analysis()
        thumbs.prompt(self.con, "UC1")
        system = self.calls[0][0]["content"]
        self.assertIn("копируй свободно", system)
        self.assertIn("Не копируй конкретный сюжет", system)
        self.assertIn("16:9", system)


if __name__ == "__main__":
    unittest.main(verbosity=2)
