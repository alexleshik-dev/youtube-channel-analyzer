"""Маленький канал: пустой RSS, точные даты и честные ошибки разбора."""
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from fastapi.testclient import TestClient  # noqa: E402
from collector import innertube as yt  # noqa: E402
from db import store  # noqa: E402
from web import app as webapp  # noqa: E402

CID = "UCsmall"


class ChannelIngestTest(unittest.TestCase):
    def setUp(self):
        self.path = os.path.join(tempfile.mkdtemp(), "channel.sqlite")
        self.con = store.init(self.path)
        self.old = (webapp.yt.channel_videos, webapp.yt.channel_rss,
                    webapp.yt.video_details, webapp.yt.channel_stats)

    def tearDown(self):
        (webapp.yt.channel_videos, webapp.yt.channel_rss,
         webapp.yt.video_details, webapp.yt.channel_stats) = self.old
        self.con.close()

    def test_ingest_fills_date_when_rss_is_empty(self):
        webapp.yt.channel_videos = lambda cid, pages=1: [{
            "video_id": "v1", "title": "Видео", "views": 100,
            "published_text": "день назад", "duration_s": 600, "is_short": False,
        }]
        webapp.yt.channel_rss = lambda cid: []
        webapp.yt.video_details = lambda vid: {
            "published_at": "2026-10-31T03:57:15Z", "duration_s": 600}
        webapp.yt.channel_stats = lambda cid: {
            "title": "Канал", "subs": 1000, "total_views": 100, "created_text": None}
        webapp.ingest(self.con, CID, pages=1)
        row = self.con.execute("SELECT published_at FROM videos WHERE id='v1'").fetchone()
        self.assertEqual(row["published_at"], "2026-10-31T03:57:15Z")

    def test_player_date_is_normalized_to_utc(self):
        old_post = yt._post
        yt._post = lambda *args, **kwargs: {"microformat": {"playerMicroformatRenderer": {
            "publishDate": "2026-10-30T20:57:15-07:00", "lengthSeconds": "2137",
            "externalChannelId": CID,
        }}}
        try:
            det = yt.video_details("v1")
        finally:
            yt._post = old_post
        self.assertEqual(det["published_at"], "2026-10-31T03:57:15Z")

    def test_small_channel_is_not_refetched_on_every_open(self):
        self.con.execute("INSERT INTO channels(id,title,subs,favorite) VALUES(?,?,?,1)",
                         (CID, "Маленький", 1000))
        for i in range(7):
            self.con.execute("""INSERT INTO videos(id,channel_id,title,published_at,first_seen)
                                VALUES(?,?,?,?,?)""",
                             (f"v{i}", CID, f"Видео {i}", "2026-10-31T03:57:15Z", store.now()))
            self.con.execute("INSERT INTO snapshots(video_id,ts,views) VALUES(?,?,?)",
                             (f"v{i}", store.now(), 100 + i))
        self.con.commit()
        old_init, old_ingest = store.init, webapp.ingest
        calls = []
        store.init = lambda path=None: old_init(self.path)
        webapp.ingest = lambda *args, **kwargs: calls.append(args)
        cli = TestClient(webapp.app)
        cli.cookies.set(webapp.COOKIE, webapp.token())
        try:
            res = cli.get(f"/channel/{CID}")
        finally:
            store.init, webapp.ingest = old_init, old_ingest
        self.assertEqual(res.status_code, 200)
        self.assertEqual(calls, [])

    def test_analysis_error_is_visible_in_redirect(self):
        old_init, old_analyze = store.init, webapp.ai.analyze_channel
        store.init = lambda path=None: old_init(self.path)
        webapp.ai.analyze_channel = lambda *args, **kwargs: {"error": "недостаточно данных"}
        cli = TestClient(webapp.app)
        cli.cookies.set(webapp.COOKIE, webapp.token())
        try:
            res = cli.post(f"/channel/{CID}/analyze", follow_redirects=False)
        finally:
            store.init, webapp.ai.analyze_channel = old_init, old_analyze
        self.assertIn("ai_error=no_data", res.headers["location"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
