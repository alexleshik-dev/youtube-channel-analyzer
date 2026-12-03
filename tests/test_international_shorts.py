"""Shorts и зарубежная выдача: компактные числа, канал и раздельный кэш."""
import inspect
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from collector import innertube as yt  # noqa: E402
from db import store  # noqa: E402


class InternationalShortsTest(unittest.TestCase):
    def test_english_compact_counts(self):
        self.assertEqual(yt.parse_count("4.8K views"), 4800)
        self.assertEqual(yt.parse_count("1.2M views"), 1_200_000)
        self.assertEqual(yt.parse_count("2.1B views"), 2_100_000_000)

    def test_extracts_shorts(self):
        data = {"shortsLockupViewModel": {
            "accessibilityText": "Roblox story, 4.8K views - play Short",
            "onTap": {"innertubeCommand": {"reelWatchEndpoint": {"videoId": "short123"}}},
            "overlayMetadata": {
                "primaryText": {"content": "Roblox story"},
                "secondaryText": {"content": "4.8K views"},
            },
        }}
        rows = yt._extract(data)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["video_id"], "short123")
        self.assertEqual(rows[0]["title"], "Roblox story")
        self.assertEqual(rows[0]["views"], 4800)
        self.assertTrue(rows[0]["is_short"])

    def test_search_enriches_shorts_with_channel_and_date(self):
        old_paginate, old_details = yt._paginate, yt.video_details
        yt._paginate = lambda *a, **kw: [{
            "video_id": "short123", "title": "Roblox story", "views": 4800,
            "channel_id": None, "channel_title": None, "published_text": None,
            "duration_s": None, "is_short": True, "thumbnail": None,
        }]
        yt.video_details = lambda vid: {
            "video_id": vid, "channel_id": "UCchannel", "channel_title": "Channel",
            "published_at": "2026-10-31T12:19:40-07:00", "duration_s": 62, "views": "4896",
        }
        try:
            rows = yt.search("roblox stories", pages=1)
        finally:
            yt._paginate, yt.video_details = old_paginate, old_details
        self.assertEqual(rows[0]["channel_id"], "UCchannel")
        self.assertEqual(rows[0]["channel_title"], "Channel")
        self.assertEqual(rows[0]["duration_s"], 62)
        self.assertEqual(rows[0]["published_at"], "2026-10-31T12:19:40-07:00")

    def test_search_passes_language_and_region(self):
        if not {"hl", "gl"}.issubset(inspect.signature(yt.search).parameters):
            self.fail("поиск ещё не принимает язык и регион")
        old_paginate = yt._paginate
        seen = {}
        def fake_paginate(*args, **kwargs):
            seen.update(kwargs)
            return []
        yt._paginate = fake_paginate
        try:
            yt.search("roblox stories", hl="en", gl="US")
        finally:
            yt._paginate = old_paginate
        self.assertEqual((seen.get("hl"), seen.get("gl")), ("en", "US"))

    def test_cache_separates_locales(self):
        if "params" not in inspect.signature(store.load_search).parameters:
            self.fail("кэш ещё не умеет выбирать регион")
        con = store.init(os.path.join(tempfile.mkdtemp(), "locale.sqlite"))
        base = {"video_id": "v1", "channel_id": "UCa", "channel_title": "канал",
                "published_text": None, "duration_s": 30, "is_short": True, "views": 100}
        store.save_search(con, "roblox", [{**base, "video_id": "v_en", "title": "English"}], params="en:US")
        store.save_search(con, "roblox", [{**base, "video_id": "v_ru", "title": "Русский"}], params="ru:RU")
        rows = store.load_search(con, "roblox", params="en:US")
        assert rows is not None
        self.assertEqual(rows[0]["title"], "English")


if __name__ == "__main__":
    unittest.main(verbosity=2)
