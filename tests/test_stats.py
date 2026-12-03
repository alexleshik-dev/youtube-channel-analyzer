"""Срез по выборке: группировка и медианы без базы."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from web import stats  # noqa: E402


def v(views, dur, ratio=None, day="2026-10-05T09:00:00Z", short=0):
    return {"views": views, "duration_s": dur, "ratio": ratio, "published_at": day, "is_short": short}


class StatsTest(unittest.TestCase):
    def test_duration_buckets(self):
        rows = [v(100, 30, 0.1), v(200, 40, 0.2), v(300, 50, 0.3), v(9000, 700, 5.0)]
        d = {g["label"]: g for g in stats.by_duration(rows)}
        self.assertEqual(d["до 1 мин"]["n"], 3)
        self.assertEqual(d["до 1 мин"]["median_views"], 200)
        self.assertEqual(d["10-20 мин"]["n"], 1)
        self.assertEqual(d["больше 20 мин"]["n"], 0)

    def test_weekday_msk(self):
        # 2026-10-05 — понедельник
        rows = [v(100, 600, day="2026-10-05T09:00:00Z"), v(300, 600, day="2026-10-06T09:00:00Z")]
        w = {g["label"]: g for g in stats.by_weekday(rows)}
        self.assertEqual(w["Пн"]["n"], 1)
        self.assertEqual(w["Вт"]["n"], 1)

    def test_no_crash_without_dates(self):
        rows = [{"views": 10, "duration_s": None, "ratio": None, "published_at": None}]
        self.assertTrue(stats.by_duration(rows))
        self.assertFalse(any(g["n"] for g in stats.by_weekday(rows)))

    def test_summary_prefers_big_group(self):
        rows = [v(1000, 30), v(2000, 30), v(3000, 30), v(90000, 700), v(800, 60), v(900, 60), v(700, 60)]
        dur = stats.by_duration(rows)
        text = stats.summary(dur, stats.by_weekday(rows), stats.by_format(rows), len(rows))
        self.assertTrue(any("до 1 мин" in t for t in text), text)

    def test_median_ratio_keeps_fraction(self):
        rows = [v(100, 400, 0.1), v(200, 400, 0.2), v(300, 400, 0.3)]
        g = {x["label"]: x for x in stats.by_duration(rows)}["5-10 мин"]
        self.assertEqual(g["median_ratio"], 0.2, "0,2 не должно превращаться в 0")

    def test_leaders_by_ratio(self):
        rows = [v(100, 60, 1.0), v(5000, 60, 9.0), v(300, 60, 0.5)]
        self.assertEqual(stats.leaders(rows)[0]["views"], 5000)

    def test_leaders_without_ratio_on_some_rows(self):
        """Ролик без подписчиков не должен ронять сортировку (было 500 на /results)."""
        rows = [v(100, 60, 1.0), v(5000, 60, None), v(300, 60, 0.5)]
        leaders = stats.leaders(rows)
        self.assertEqual(leaders[0]["views"], 100)
        self.assertEqual(len(leaders), 3)


if __name__ == "__main__":
    unittest.main(verbosity=2)
