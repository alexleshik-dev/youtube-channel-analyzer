"""Страница «Анализ выборки»: ролики без подписчиков не должны ронять сортировку."""
import os
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from fastapi.testclient import TestClient  # noqa: E402

from db import store  # noqa: E402
from web import app as webapp  # noqa: E402


class ResultsPageTest(unittest.TestCase):
    def setUp(self):
        self.path = os.path.join(tempfile.mkdtemp(), "results.sqlite")
        con = store.init(self.path)
        con.execute("INSERT INTO channels(id,title,subs) VALUES('UCa','свой',1000)")
        con.execute("INSERT INTO channels(id,title,subs) VALUES('UCb','без подписчиков',NULL)")
        con.execute("""INSERT INTO videos(id,channel_id,title,published_at,duration_s,first_seen)
                       VALUES('v1','UCa','ролик с подписчиками','2026-10-20T09:00:00Z',600,'2026-10-21T09:00:00Z')""")
        con.execute("""INSERT INTO videos(id,channel_id,title,published_at,duration_s,first_seen)
                       VALUES('v2','UCb','ролик без подписчиков','2026-10-21T09:00:00Z',600,'2026-10-21T09:00:00Z')""")
        for vid, views in (("v1", 5000), ("v2", 9000)):
            con.execute("INSERT INTO snapshots(video_id, ts, views) VALUES(?,?,?)",
                        (vid, "2026-10-22T09:00:00Z", views))
        con.execute("INSERT INTO searches(query, params, created_at, results_count) VALUES('роблокс',NULL,'2026-10-22T09:00:00Z',2)")
        con.execute("INSERT INTO search_results(search_id, video_id, position, views_at) VALUES(1,'v1',1,5000)")
        con.execute("INSERT INTO search_results(search_id, video_id, position, views_at) VALUES(1,'v2',2,9000)")
        con.commit()
        con.close()
        self._init = store.init
        store.init = lambda path=None: self._init(self.path)
        self.cli = TestClient(webapp.app)
        self.cli.cookies.set(webapp.COOKIE, webapp.token())

    def tearDown(self):
        store.init = self._init

    def test_page_survives_missing_subs(self):
        r = self.cli.get("/results?q=роблокс")
        self.assertEqual(r.status_code, 200)
        self.assertIn("ролик с подписчиками", r.text)


if __name__ == "__main__":
    unittest.main(verbosity=2)


class AnalyzeButtonTest(ResultsPageTest):
    def test_button_starts_job_and_fills_columns(self):
        calls = []
        m = {"shots": 6, "cuts_per_min": 6.0, "avg_shot_s": 10.0,
             "insert_share": 1.0, "screen_share": 0.0, "analyzed_s": 60.0}

        def fake(con, vid):
            calls.append(vid)
            store.save_structure(con, vid, m)
            return m

        webapp.structure_worker.run_one = fake
        try:
            r = self.cli.post("/results/analyze?q=роблокс", follow_redirects=False)
            self.assertEqual(r.status_code, 303)
            for _ in range(40):
                page = self.cli.get("/results?q=роблокс").text
                if "Разбор закончен" in page:
                    break
                time.sleep(0.05)
            self.assertIn("Разбор закончен", page)
            self.assertIn("Темп", page)
            self.assertEqual(sorted(calls), ["v1", "v2"])
            con = self._init(self.path)
            self.assertEqual(len(store.structure_map(con, ["v1", "v2"])), 2)
        finally:
            del webapp.structure_worker.run_one
