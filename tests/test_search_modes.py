"""Режимы поиска: каналы отдельным списком, фильтр по возрасту роликов."""
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from fastapi.testclient import TestClient  # noqa: E402

from db import store  # noqa: E402
from web import app as webapp  # noqa: E402


class SearchModesTest(unittest.TestCase):
    def setUp(self):
        self.path = os.path.join(tempfile.mkdtemp(), "sm.sqlite")
        con = store.init(self.path)
        con.commit()
        con.close()
        self._init, self._search, self._channels = store.init, webapp.yt.search, webapp.yt.search_channels
        store.init = lambda path=None: self._init(self.path)
        webapp.yt.search = lambda q, pages=1, **kwargs: [
            {"video_id": "v1", "title": "свежий", "channel_id": "UCa", "channel_title": "канал",
             "views": 1000, "published_text": "2 дня назад", "duration_s": 600, "is_short": 0},
            {"video_id": "v2", "title": "старый", "channel_id": "UCa", "channel_title": "канал",
             "views": 90000, "published_text": "4 года назад", "duration_s": 600, "is_short": 0},
        ]
        webapp.yt.search_channels = lambda q, pages=1, **kwargs: [
            {"channel_id": "UCa", "title": "канал", "subs": 5000, "subs_text": "5 тыс. подписчиков",
             "handle": "@kanal", "description": "про роблокс", "avatar": None}]
        self.cli = TestClient(webapp.app)
        self.cli.cookies.set(webapp.COOKIE, webapp.token())

    def tearDown(self):
        store.init, webapp.yt.search, webapp.yt.search_channels = self._init, self._search, self._channels

    def test_age_filter_year_drops_old(self):
        html = self.cli.get("/search?q=тест&age=year&refresh=1").text
        self.assertIn("свежий", html)
        self.assertNotIn("старый", html)

    def test_age_all_keeps_old(self):
        html = self.cli.get("/search?q=тест&age=all&refresh=1").text
        self.assertIn("старый", html)

    def test_channels_mode(self):
        html = self.cli.get("/search?q=тест&mode=channels").text
        self.assertIn("5 тыс. подписчиков", html)
        self.assertIn("в избранное", html)
        self.assertIn("Видео", html, "переключатель режимов на месте")

    def test_channels_mode_has_search_and_direct_open(self):
        html = self.cli.get("/search?q=тест&mode=channels&locale=en").text
        self.assertIn('type="search"', html)
        self.assertIn('action="/channel/open"', html)
        self.assertIn('name="locale"', html)
        self.assertIn('English / США', html)

    def test_open_channel_redirects_to_existing_analysis(self):
        if not any(getattr(r, "path", None) == "/channel/open" for r in webapp.app.routes):
            self.fail("маршрут открытия канала ещё не добавлен")
        old = webapp.yt.resolve_channel
        webapp.yt.resolve_channel = lambda value: "UCnew"
        try:
            res = self.cli.get("/channel/open?value=https://youtube.com/@new", follow_redirects=False)
        finally:
            webapp.yt.resolve_channel = old
        self.assertEqual(res.status_code, 303)
        self.assertEqual(res.headers["location"], "/channel/UCnew?similar=1&locale=ru")

    def test_similar_channels_use_keywords_and_exclude_current(self):
        if not hasattr(webapp, "find_similar"):
            self.fail("поиск похожих каналов ещё не добавлен")
        old_brand, old_search = webapp.yt.channel_branding, webapp.yt.search_channels
        seen = {}
        webapp.yt.channel_branding = lambda cid: {
            "title": "Свой канал", "keywords": "программирование,python,уроки,лишнее"}
        def fake_search(query, **kwargs):
            seen["query"] = query
            return [{"channel_id": "UCa", "title": "Свой канал"},
                    {"channel_id": "UCb", "title": "Похожий канал"}]
        webapp.yt.search_channels = fake_search
        try:
            rows = webapp.find_similar("UCa", hl="en", gl="US")
        finally:
            webapp.yt.channel_branding, webapp.yt.search_channels = old_brand, old_search
        self.assertEqual(seen["query"], "программирование python уроки")
        self.assertEqual([r["channel_id"] for r in rows], ["UCb"])

    def test_similar_channels_parse_space_separated_keywords(self):
        old_brand, old_search = webapp.yt.channel_branding, webapp.yt.search_channels
        seen = {}
        webapp.yt.channel_branding = lambda cid: {
            "title": "Свой канал",
            "keywords": 'React reactJS javascript java redux "react redux" webpack ур...'}
        def fake_search(query, **kwargs):
            seen["query"] = query
            return [{"channel_id": "UCb", "title": "Похожий канал"}]
        webapp.yt.search_channels = fake_search
        try:
            webapp.find_similar("UCa")
        finally:
            webapp.yt.channel_branding, webapp.yt.search_channels = old_brand, old_search
        self.assertEqual(seen["query"], "React reactJS javascript")

    def test_similar_channels_survive_truncated_quote(self):
        old_brand, old_search = webapp.yt.channel_branding, webapp.yt.search_channels
        seen = {}
        webapp.yt.channel_branding = lambda cid: {
            "title": "Свой канал", "keywords": 'React reactJS "javascript уроки'}
        def fake_search(query, **kwargs):
            seen["query"] = query
            return []
        webapp.yt.search_channels = fake_search
        try:
            try:
                webapp.find_similar("UCa")
            except ValueError:
                self.fail("обрезанная кавычка ломает поиск похожих")
        finally:
            webapp.yt.channel_branding, webapp.yt.search_channels = old_brand, old_search
        self.assertEqual(seen["query"], "React reactJS javascript")

    def test_open_channel_rejects_unknown_link(self):
        if not any(getattr(r, "path", None) == "/channel/open" for r in webapp.app.routes):
            self.fail("маршрут открытия канала ещё не добавлен")
        old = webapp.yt.resolve_channel
        webapp.yt.resolve_channel = lambda value: None
        try:
            res = self.cli.get("/channel/open?value=unknown", follow_redirects=False)
        finally:
            webapp.yt.resolve_channel = old
        self.assertEqual(res.status_code, 303)
        self.assertIn("mode=channels", res.headers["location"])
        self.assertIn("channel_error=1", res.headers["location"])

    def test_english_locale_reaches_collector(self):
        seen = {}
        def fake_search(q, pages=1, **kwargs):
            seen.update(kwargs)
            return []
        webapp.yt.search = fake_search
        html = self.cli.get("/search?q=roblox&locale=en&refresh=1").text
        self.assertEqual((seen.get("hl"), seen.get("gl")), ("en", "US"))
        self.assertIn("English / США", html)

    def test_age_parser(self):
        self.assertEqual(webapp._age_days("3 года назад"), 1095)
        self.assertEqual(webapp._age_days("2 недели назад"), 14)
        self.assertEqual(webapp._age_days("5 часов назад"), 0)
        self.assertIsNone(webapp._age_days("стрим"))
        recent = (datetime.now(timezone.utc) - timedelta(days=10)).isoformat()
        self.assertEqual(webapp._age_days(recent), 10)


if __name__ == "__main__":
    unittest.main(verbosity=2)
