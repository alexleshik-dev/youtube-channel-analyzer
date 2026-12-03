"""Избранное и папки: канал без избранного в «Каналах» не виден."""
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from fastapi.testclient import TestClient  # noqa: E402

from db import store  # noqa: E402
from web import app as webapp  # noqa: E402


class FavoriteTest(unittest.TestCase):
    def setUp(self):
        self.path = os.path.join(tempfile.mkdtemp(), "fav.sqlite")
        con = store.init(self.path)
        con.execute("INSERT INTO channels(id,title,subs,favorite) VALUES('UCa','свой',1000,1)")
        con.execute("INSERT INTO channels(id,title,subs,favorite) VALUES('UCb','чужой',2000,0)")
        con.commit()
        con.close()
        self._init = store.init
        store.init = lambda path=None: self._init(self.path)
        self.cli = TestClient(webapp.app)
        self.cli.cookies.set(webapp.COOKIE, webapp.token())

    def tearDown(self):
        store.init = self._init

    def test_favorite_only(self):
        html = self.cli.get("/channels").text
        self.assertIn("свой", html)
        self.assertNotIn("чужой", html)

    def test_add_and_remove(self):
        self.cli.post("/channel/UCb/favorite", data={"folder": "авто"}, follow_redirects=False)
        con = self._init(self.path)
        row = con.execute("SELECT favorite, folder FROM channels WHERE id='UCb'").fetchone()
        self.assertEqual((row["favorite"], row["folder"]), (1, "авто"))
        con.close()

        html = self.cli.get("/channels?folder=авто").text
        self.assertIn("чужой", html)
        self.assertNotIn("свой", html)

        self.cli.post("/channel/UCb/unfavorite", follow_redirects=False)
        con = self._init(self.path)
        self.assertEqual(con.execute("SELECT favorite FROM channels WHERE id='UCb'").fetchone()[0], 0)
        con.close()

    def test_search_right_on_channels_page(self):
        self._search = webapp.yt.search_channels
        webapp.yt.search_channels = lambda q, pages=1: [
            {"channel_id": "UCz", "title": "новый канал", "subs": 7000,
             "subs_text": "7 тыс. подписчиков", "handle": "@new", "description": "", "avatar": None}]
        try:
            html = self.cli.get("/channels?q=роблокс").text
            self.assertIn("новый канал", html)
            self.assertIn("Найти каналы по нише", html)
        finally:
            webapp.yt.search_channels = self._search

    def test_empty_folder_bucket(self):
        html = self.cli.get("/channels?folder=-").text
        self.assertIn("свой", html)
        self.assertNotIn("чужой", html)


if __name__ == "__main__":
    unittest.main(verbosity=2)
