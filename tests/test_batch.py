"""Мелочи массового анализа: относительные даты и разбор списка каналов."""
import os
import sys
import unittest
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from web.app import _rel  # noqa: E402


class RelTest(unittest.TestCase):
    def iso(self, **kw):
        return (datetime.now(timezone.utc) - timedelta(**kw)).strftime("%Y-%m-%dT%H:%M:%SZ")

    def test_today(self):
        self.assertEqual(_rel(self.iso(hours=2)), "сегодня")

    def test_yesterday(self):
        self.assertEqual(_rel(self.iso(days=1)), "вчера")

    def test_days(self):
        self.assertEqual(_rel(self.iso(days=5)), "5 дн. назад")

    def test_months(self):
        self.assertEqual(_rel(self.iso(days=70)), "2 мес. назад")

    def test_garbage(self):
        self.assertEqual(_rel(None), "—")
        self.assertEqual(_rel("не дата"), "—")


if __name__ == "__main__":
    unittest.main(verbosity=2)


class PluralTest(unittest.TestCase):
    def test_forms(self):
        from web.app import plural
        cases = {1: "канал", 2: "канала", 4: "канала", 5: "каналов",
                 11: "каналов", 12: "каналов", 21: "канал", 22: "канала", 0: "каналов"}
        for n, want in cases.items():
            self.assertEqual(plural(n, "канал", "канала", "каналов"), want, n)


class PerChannelTest(unittest.TestCase):
    def test_medians_per_channel(self):
        from web.app import per_channel
        rows = [
            {"channel_id": "A", "channel_title": "большой", "subs": 1000, "views": 100, "ratio": 0.1},
            {"channel_id": "A", "channel_title": "большой", "subs": 1000, "views": 300, "ratio": 0.3},
            {"channel_id": "A", "channel_title": "большой", "subs": 1000, "views": 100000, "ratio": 100.0},
            {"channel_id": "B", "channel_title": "малый", "subs": 100, "views": 5000, "ratio": 50.0},
        ]
        out = {c["id"]: c for c in per_channel(rows)}
        self.assertEqual(out["A"]["median_views"], 300, "выброс не должен двигать медиану")
        self.assertEqual(out["A"]["n"], 3)
        self.assertEqual(out["B"]["median_ratio"], 50.0)
        self.assertEqual([c["id"] for c in per_channel(rows)], ["B", "A"], "сортировка по коэффициенту")

    def test_empty_channel_does_not_crash(self):
        from web.app import per_channel
        out = per_channel([{"channel_id": "C", "channel_title": "x", "subs": 10,
                            "views": None, "ratio": None}])
        self.assertIsNone(out[0]["median_views"])


class HighlightsTest(unittest.TestCase):
    def test_counts_and_top(self):
        from web.app import highlights
        rows = [{"views": 100, "ratio": 0.1, "title": "а"},
                {"views": 300, "ratio": 0.3, "title": "б"},
                {"views": 5000, "ratio": 5.0, "title": "в"}]
        h = highlights(rows)
        self.assertEqual(h["typical"], 300)
        self.assertEqual(h["above"], 1)
        self.assertEqual(h["above_pct"], 33)
        self.assertEqual(h["top"]["title"], "в")
        self.assertEqual(h["top_x"], 16.7)

    def test_empty(self):
        from web.app import highlights
        h = highlights([])
        self.assertIsNone(h["typical"])
        self.assertEqual(h["above"], 0)
