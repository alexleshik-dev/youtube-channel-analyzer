"""Проверка логики сигналов на подставном коллекторе (без сети)."""
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from db import store  # noqa: E402
from worker import poll  # noqa: E402

CH = "UCtesttesttesttesttestte"


def fake_video(views, minutes_ago, vid="vid00000001"):
    pub = datetime.now(timezone.utc) - timedelta(minutes=minutes_ago)
    return {"video_id": vid, "title": "тест", "channel_id": CH, "channel_title": "канал",
            "views": views, "published_text": "x", "duration_s": 600,
            "is_short": False, "thumbnail": None,
            "_pub": pub.strftime("%Y-%m-%dT%H:%M:%S+00:00")}


class SignalTest(unittest.TestCase):
    def setUp(self):
        self.db = os.path.join(tempfile.mkdtemp(), "t.sqlite")
        self.con = store.init(self.db)
        self.con.execute("INSERT INTO channels(id, title, subs, tracked) VALUES (?,?,?,1)",
                         (CH, "канал", 1000))
        self.con.execute("""INSERT INTO signal_configs(channel_id, min_views, window_min, created_at)
                            VALUES (?,?,?,?)""", (CH, 1000, 60, store.now()))
        self.con.commit()
        self._orig = (poll.yt.channel_videos, poll.yt.video_details)

    def tearDown(self):
        poll.yt.channel_videos, poll.yt.video_details = self._orig
        self.con.close()

    def _feed(self, views, minutes_ago):
        v = fake_video(views, minutes_ago)
        pub = v.pop("_pub")
        poll.yt.channel_videos = lambda ch, pages=1, shorts=False: [v]
        poll.yt.video_details = lambda vid: {"published_at": pub, "duration_s": 600}
        return poll.poll_channel(self.con, CH)

    def test_fires_inside_window(self):
        res = self._feed(2000, 30)
        self.assertEqual(len(res["fired"]), 1, res)
        self.assertEqual(store.count(self.con, "signals_fired"), 1)

    def test_no_refire(self):
        self._feed(2000, 30)
        res = self._feed(5000, 30)
        self.assertEqual(len(res["fired"]), 0, "сигнал не должен дублироваться")
        self.assertEqual(store.count(self.con, "signals_fired"), 1)

    def test_no_fire_after_window(self):
        res = self._feed(999999, 5 * 60)
        self.assertEqual(len(res["fired"]), 0, "вне окна сигнала быть не должно")

    def test_no_fire_below_threshold(self):
        res = self._feed(999, 10)
        self.assertEqual(len(res["fired"]), 0)

    def test_snapshot_not_duplicated_within_minute(self):
        self._feed(100, 600)
        before = store.count(self.con, "snapshots")
        self._feed(120, 600)
        self.assertEqual(store.count(self.con, "snapshots"), before,
                         "второй прогон в ту же минуту не должен плодить снапшоты")


if __name__ == "__main__":
    unittest.main(verbosity=2)
