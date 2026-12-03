"""Проверка фильтров выдачи: без сети, на синтетических роликах."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from web.app import _apply  # noqa: E402

BASE = {"type": "all", "sort": "views", "vmin": None, "vmax": None, "smin": None,
        "smax": None, "rmin": None, "rmax": None, "dmin": None, "dmax": None,
        "minus": [], "plus": []}


def f(**kw):
    d = dict(BASE)
    d.update(kw)
    return d


ROWS = [
    {"video_id": "a", "title": "роблокс история", "views": 5000, "subs": 1000,
     "duration_s": 600, "is_short": False},
    {"video_id": "b", "title": "роблокс shorts", "views": 500, "subs": 50000,
     "duration_s": 30, "is_short": True},
    {"video_id": "c", "title": "БЕКОНША и друзья", "views": 900000, "subs": 100000,
     "duration_s": 1800, "is_short": False},
]


class FilterTest(unittest.TestCase):
    def ids(self, spec):
        return [r["video_id"] for r in _apply([dict(r) for r in ROWS], spec)]

    def test_no_filters_keeps_all(self):
        self.assertEqual(len(self.ids(f())), 3)

    def test_shorts_only(self):
        self.assertEqual(self.ids(f(type="short")), ["b"])

    def test_long_only(self):
        self.assertEqual(self.ids(f(type="long")), ["c", "a"])

    def test_views_range(self):
        self.assertEqual(self.ids(f(vmin=1000, vmax=10000)), ["a"])

    def test_ratio(self):
        # a: 5.0, b: 0.01, c: 9.0
        self.assertEqual(self.ids(f(rmin=4)), ["c", "a"])

    def test_duration_minutes(self):
        self.assertEqual(self.ids(f(dmin=20)), ["c"])

    def test_minus_word(self):
        # minus убирает ролик с «беконша»; остальные по убыванию просмотров
        self.assertEqual(self.ids(f(minus=["беконша"])), ["a", "b"])

    def test_plus_word(self):
        self.assertEqual(self.ids(f(plus=["роблокс", "история"])), ["a"])

    def test_subs_filter_excludes_unknown(self):
        rows = [dict(ROWS[0], subs=None)]
        self.assertEqual(_apply(rows, f(smin=1)), [])

    def test_ratio_present_in_output(self):
        out = _apply([dict(ROWS[0])], f())
        self.assertEqual(out[0]["ratio"], 5.0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
