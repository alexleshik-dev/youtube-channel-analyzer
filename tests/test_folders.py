"""Папки в «Каналах»: создание, переименование, удаление, перенос каналов."""
import os
import sys
import tempfile
import unittest
from urllib.parse import unquote

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from fastapi.testclient import TestClient  # noqa: E402

from db import store  # noqa: E402
from web import app as webapp  # noqa: E402


class FolderTest(unittest.TestCase):
    def setUp(self):
        self.path = os.path.join(tempfile.mkdtemp(), "folders.sqlite")
        con = store.init(self.path)
        con.execute("INSERT INTO channels(id,title,subs,favorite,folder) VALUES('UCa','свой',1000,1,'роблокс')")
        con.execute("INSERT INTO channels(id,title,subs,favorite) VALUES('UCb','второй',2000,1)")
        con.commit()
        con.close()
        self._init = store.init
        store.init = lambda path=None: self._init(self.path)
        self.cli = TestClient(webapp.app)
        self.cli.cookies.set(webapp.COOKIE, webapp.token())

    def tearDown(self):
        store.init = self._init

    def _folders(self):
        con = self._init(self.path)
        rows = [r["name"] for r in con.execute("SELECT name FROM folders ORDER BY name")]
        con.close()
        return rows

    def test_create_empty_folder(self):
        r = self.cli.post("/folders", data={"name": "авто"}, follow_redirects=False)
        self.assertEqual(r.status_code, 303)
        self.assertIn("авто", self._folders())
        html = self.cli.get("/channels").text
        self.assertIn("авто", html, "пустая папка должна быть видна в списке")
        self.assertIn("авто · 0", html)

    def test_create_keeps_existing_channel_folder(self):
        self.assertEqual(self._folders(), ["роблокс"], "папка из канала попадает в список сама")
        self.cli.post("/folders", data={"name": "роблокс"}, follow_redirects=False)
        self.assertEqual(self._folders(), ["роблокс"])

    def test_rename_moves_channels(self):
        self.cli.post("/folders/rename", data={"old": "роблокс", "new": "roblox"}, follow_redirects=False)
        con = self._init(self.path)
        self.assertEqual(con.execute("SELECT folder FROM channels WHERE id='UCa'").fetchone()[0], "roblox")
        con.close()
        self.assertEqual(self._folders(), ["roblox"])

    def test_rename_into_existing_merges(self):
        self.cli.post("/folders", data={"name": "игры"}, follow_redirects=False)
        self.cli.post("/folders/rename", data={"old": "роблокс", "new": "игры"}, follow_redirects=False)
        con = self._init(self.path)
        self.assertEqual(con.execute("SELECT folder FROM channels WHERE id='UCa'").fetchone()[0], "игры")
        con.close()
        self.assertEqual(self._folders(), ["игры"])

    def test_delete_unfiles_but_keeps_channel(self):
        self.cli.post("/folders/delete", data={"name": "роблокс"}, follow_redirects=False)
        con = self._init(self.path)
        row = con.execute("SELECT favorite, folder FROM channels WHERE id='UCa'").fetchone()
        con.close()
        self.assertEqual((row["favorite"], row["folder"]), (1, None))
        self.assertEqual(self._folders(), [])

    def test_move_channel_from_list(self):
        self.cli.post("/folders", data={"name": "авто"}, follow_redirects=False)
        r = self.cli.post("/channel/UCb/folder",
                          data={"folder": "авто", "next": "/channels?folder=авто"},
                          follow_redirects=False)
        self.assertEqual(r.status_code, 303)
        self.assertEqual(unquote(r.headers["location"]), "/channels?folder=авто")
        con = self._init(self.path)
        self.assertEqual(con.execute("SELECT folder FROM channels WHERE id='UCb'").fetchone()[0], "авто")
        con.close()

    def test_folder_name_trimmed(self):
        self.cli.post("/folders", data={"name": "  авто  "}, follow_redirects=False)
        self.assertIn("авто", self._folders())


class NextRedirectTest(unittest.TestCase):
    def test_safe_next_blocks_external(self):
        self.assertEqual(webapp._safe_next("//evil.com"), "/")
        self.assertEqual(webapp._safe_next("https://evil.com"), "/")
        self.assertEqual(webapp._safe_next("/channels"), "/channels")
        self.assertEqual(webapp._safe_next(""), "/")


if __name__ == "__main__":
    unittest.main(verbosity=2)
