"""Разбор канала без сети: модель подменяется заглушкой."""
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from db import store  # noqa: E402
from web import ai  # noqa: E402

ANSWER = json.dumps({
    "verdict": "тест", "what_works": [{"pattern": "p", "proof": "x"}],
    "what_fails": [], "ideas": [{"title": "t", "why": "w", "proof": "e"}],
    "titles": ["a"], "limits": "мало данных"}, ensure_ascii=False)


class AiTest(unittest.TestCase):
    def setUp(self):
        self.db = os.path.join(tempfile.mkdtemp(), "t.sqlite")
        self.con = store.init(self.db)
        self.con.execute("INSERT INTO channels(id, title, subs) VALUES ('UC1','канал',1000)")
        for i in range(3):
            self.con.execute("""INSERT INTO videos(id, channel_id, title, published_at,
                                duration_s, first_seen) VALUES (?,?,?,?,?,?)""",
                             (f"v{i}", "UC1", f"ролик {i}", f"2026-10-0{i+1}T10:00:00Z",
                              600, store.now()))
            self.con.execute("INSERT INTO snapshots(video_id, ts, views) VALUES (?,?,?)",
                             (f"v{i}", store.now(), 1000 * (i + 1)))
        self.con.commit()
        self.calls = []
        self._orig = ai.llm.chat

        def fake(messages, model=None, **kw):
            self.calls.append(model)
            return ANSWER, {"total_tokens": 123}
        ai.llm.chat = fake

    def tearDown(self):
        ai.llm.chat = self._orig
        self.con.close()

    def test_payload_shape(self):
        p = ai.channel_payload(self.con, "UC1")
        self.assertEqual(p["videos_analyzed"], 3)
        self.assertEqual(p["median_views"], 2000)
        self.assertTrue(all(v["views_per_sub"] for v in p["videos"]))

    def test_empty_channel_returns_error(self):
        res = ai.analyze_channel(self.con, "NOPE")
        self.assertIn("error", res)
        self.assertEqual(self.calls, [], "модель не должна зваться без данных")

    def test_analyze_then_cache(self):
        first = ai.analyze_channel(self.con, "UC1")
        self.assertFalse(first["cached"])
        self.assertEqual(len(self.calls), 1)
        second = ai.analyze_channel(self.con, "UC1")
        self.assertTrue(second["cached"], "повторный разбор должен браться из базы")
        self.assertEqual(len(self.calls), 1, "модель не должна зваться второй раз")

    def test_force_reruns(self):
        ai.analyze_channel(self.con, "UC1")
        ai.analyze_channel(self.con, "UC1", force=True)
        self.assertEqual(len(self.calls), 2)

    def test_new_data_invalidates_cache(self):
        ai.analyze_channel(self.con, "UC1")
        self.con.execute("INSERT INTO snapshots(video_id, ts, views) VALUES ('v0','2030-01-01T00:00:00Z', 9999)")
        self.con.commit()
        ai.analyze_channel(self.con, "UC1")
        self.assertEqual(len(self.calls), 2, "новые цифры должны пересчитать разбор")


if __name__ == "__main__":
    unittest.main(verbosity=2)
