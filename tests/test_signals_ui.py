"""Сигналы через интерфейс: добавление условия без сети (коллектор подменён)."""
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from db import store  # noqa: E402
from web import app as webapp  # noqa: E402


class SignalsUiTest(unittest.TestCase):
    def setUp(self):
        self.con = store.init(os.path.join(tempfile.mkdtemp(), "t.sqlite"))
        self._resolve = webapp.yt.resolve_channel
        self._stats = webapp.yt.channel_stats
        webapp.yt.resolve_channel = lambda v: "UCtest" if "test" in str(v) else None
        webapp.yt.channel_stats = lambda cid: {
            "title": "тестовый", "subs": 1000, "total_views": 5000, "created_text": "2015"}

    def tearDown(self):
        webapp.yt.resolve_channel = self._resolve
        webapp.yt.channel_stats = self._stats
        self.con.close()

    def test_add_signal_marks_channel_tracked(self):
        cid = webapp.add_signal(self.con, "@test", 3000, 60)
        self.assertEqual(cid, "UCtest")
        row = self.con.execute("SELECT tracked FROM channels WHERE id='UCtest'").fetchone()
        self.assertEqual(row["tracked"], 1)
        cfg = self.con.execute("SELECT * FROM signal_configs").fetchone()
        self.assertEqual((cfg["min_views"], cfg["window_min"], cfg["active"]), (3000, 60, 1))

    def test_unknown_channel_raises(self):
        with self.assertRaises(ValueError):
            webapp.add_signal(self.con, "нет такого", 3000, 60)
        self.assertEqual(self.con.execute("SELECT COUNT(*) FROM signal_configs").fetchone()[0], 0)

    def test_existing_channel_not_refetched(self):
        self.con.execute("""INSERT INTO channels(id, title, subs) VALUES ('UCtest','уже есть',10)""")
        self.con.commit()
        called = []
        webapp.yt.channel_stats = lambda cid: called.append(cid) or {}
        webapp.add_signal(self.con, "https://youtube.com/@test", 1000, 30)
        self.assertEqual(called, [], "статистику уже известного канала не тянем заново")
        self.assertEqual(self.con.execute("SELECT title FROM channels").fetchone()[0], "уже есть")


if __name__ == "__main__":
    unittest.main(verbosity=2)


class DuplicateTest(unittest.TestCase):
    def test_same_condition_not_duplicated(self):
        con = store.init(os.path.join(tempfile.mkdtemp(), "d.sqlite"))
        orig = webapp.yt.resolve_channel
        webapp.yt.resolve_channel = lambda v: "UCdup"
        webapp.yt.channel_stats = lambda cid: {"title": "т", "subs": 1, "total_views": 1,
                                              "created_text": "2020"}
        try:
            webapp.add_signal(con, "UCdup", 3000, 60)
            webapp.add_signal(con, "UCdup", 3000, 60)
            self.assertEqual(con.execute("SELECT COUNT(*) FROM signal_configs").fetchone()[0], 1)
            webapp.add_signal(con, "UCdup", 5000, 60)
            self.assertEqual(con.execute("SELECT COUNT(*) FROM signal_configs").fetchone()[0], 2)
        finally:
            webapp.yt.resolve_channel = orig
            con.close()
