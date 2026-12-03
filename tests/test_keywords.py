"""Ключевые слова: подсказки и выдача подменены, считаем логику."""
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from db import store  # noqa: E402
from web import keywords  # noqa: E402


def fake_suggest(seed):
    return {
        "роблокс истории": ["роблокс истории", "роблокс истории любовь", "роблокс истории школа"],
        "роблокс истории ": ["роблокс истории", "роблокс истории вампиры"],
        "как роблокс истории": ["роблокс истории", "как снимать роблокс истории"],
        "роблокс истории 2026": ["роблокс истории", "роблокс истории 2026"],
        "роблокс истории для": ["роблокс истории для детей"],
    }.get(seed, [])


class KeywordsTest(unittest.TestCase):
    def setUp(self):
        self._suggest = keywords.yt.suggest
        keywords.yt.suggest = fake_suggest
        self.con = store.init(os.path.join(tempfile.mkdtemp(), "t.sqlite"))

    def tearDown(self):
        keywords.yt.suggest = self._suggest
        self.con.close()

    def test_collect_ranks_by_position(self):
        rows = keywords.collect("роблокс истории")
        self.assertEqual(rows[0]["phrase"], "роблокс истории", "фраза с максимумом попаданий сверху")
        self.assertEqual(rows[0]["demand"], 100)

    def test_measure_and_score(self):
        rows = [{"views": v} for v in (500_000, 400_000, 5_000, 1_000, 300)]
        m = keywords.measure("x", rows)
        assert m is not None
        self.assertEqual(m["strong"], 2)
        self.assertEqual(m["competition"], 40)
        self.assertEqual(m["median_views"], 5000)
        self.assertEqual(keywords.score(100, 40), 60)
        self.assertEqual(keywords.verdict(60), "стоит")
        self.assertEqual(keywords.verdict(40), "тесно")
        self.assertEqual(keywords.verdict(10), "не лезть")

    def test_shorts_not_counted(self):
        rows = [{"views": 5_000_000, "is_short": True},
                {"views": 10_000}, {"views": 2_000, "is_short": True}]
        m = keywords.measure("x", rows)
        assert m is not None
        self.assertEqual(m["total"], 1)
        self.assertEqual(m["competition"], 0)
        self.assertEqual(m["shorts"], 2)

    def test_strong_is_relative_to_channel(self):
        rows = [{"views": 50_000, "channel_id": "a"}, {"views": 5_000, "channel_id": "b"}]
        m = keywords.measure("x", rows, {"a": 10_000, "b": 100_000})
        assert m is not None
        # 50 тыс меньше 100 тыс, значит ролик не сильный, а подписчики идут отдельной медианой
        self.assertEqual((m["strong"], m["competition"]), (0, 0))
        self.assertEqual(m["subs_median"], 55_000)

    def test_seed_must_be_whole_word(self):
        keywords.yt.suggest = lambda s: (["автоматически включить впн", "авто из японии",
                                          "автостоп кс 2"] if s.startswith("авто") else [])
        rows = keywords.collect("авто")
        self.assertEqual([r["phrase"] for r in rows], ["авто из японии"])

    def test_run_passes_subs_and_shorts(self):
        def fetch(phrase):
            return [{"views": 50_000, "channel_id": "a", "is_short": False},
                    {"views": 900_000, "channel_id": "z", "is_short": True}]
        out = keywords.run(self.con, "роблокс истории", fetch=fetch, limit=1,
                           subs_fn=lambda con, ids: {"a": 1_000})
        self.assertEqual(out[0]["competition"], 0)
        self.assertEqual(out[0]["shorts"], 1)
        stored = self.con.execute("SELECT shorts, subs_median FROM keywords").fetchone()
        self.assertEqual((stored["shorts"], stored["subs_median"]), (1, 1_000))

    def test_run_writes_to_db(self):
        def fetch(phrase):
            return [{"views": 500_000}, {"views": 4_000}, {"views": 2_000}]
        out = keywords.run(self.con, "роблокс истории", fetch=fetch, limit=3)
        self.assertTrue(out)
        stored = self.con.execute("SELECT COUNT(*) FROM keywords").fetchone()[0]
        self.assertEqual(stored, len(out))
        top = self.con.execute("SELECT * FROM keywords ORDER BY score DESC").fetchone()
        self.assertEqual(top["competition"], 33)
        self.assertIsNotNone(top["median_views"])

    def test_summary_is_russian(self):
        rows = [{"phrase": "а", "score": 70, "verdict": "стоит", "demand": 90},
                {"phrase": "б", "score": 30, "verdict": "тесно", "demand": 50}]
        text = keywords.summary(rows)
        self.assertIn("Свободных 1", text)
        self.assertIn("«а»", text)


if __name__ == "__main__":
    unittest.main(verbosity=2)
