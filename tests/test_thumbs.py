"""Разбор обложек без сети: картинки и модель подменены."""
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from db import store  # noqa: E402
from web import thumbs  # noqa: E402

ANSWER = json.dumps({"hits": [{"pattern": "лицо крупно", "proof": "ролик А"}],
                     "flops": [], "fixes": [{"video": "ролик Б", "what": "убрать текст"}],
                     "text_rules": ["не больше 3 слов"], "next_three": ["идея"],
                     "limits": "нет CTR"}, ensure_ascii=False)


class ThumbsTest(unittest.TestCase):
    def setUp(self):
        self.con = store.init(os.path.join(tempfile.mkdtemp(), "t.sqlite"))
        self.con.execute("INSERT INTO channels(id, title, subs) VALUES ('UCt','канал',1000)")
        for i in range(6):
            vid = f"v{i}"
            self.con.execute("""INSERT INTO videos(id, channel_id, title, published_at,
                                duration_s, first_seen) VALUES (?,?,?,?,?,?)""",
                             (vid, "UCt", f"ролик {i}", "2026-10-01T10:00:00Z", 600, store.now()))
            self.con.execute("INSERT INTO snapshots(video_id, ts, views) VALUES (?,?,?)",
                             (vid, store.now(), 1000 * (i + 1) * 10))
        self.con.commit()
        self.calls = []
        self._chat, self._img = thumbs.llm.chat, thumbs._image
        thumbs._image = lambda vid: "B64"
        thumbs.llm.chat = lambda messages, model=None, **kw: (self.calls.append(messages), (ANSWER, {"total_tokens": 900}))[1]

    def tearDown(self):
        thumbs.llm.chat, thumbs._image = self._chat, self._img
        self.con.close()

    def test_pick_splits_strong_and_weak(self):
        good, bad = thumbs.pick(self.con, "UCt", pairs=2)
        self.assertEqual([g["id"] for g in good], ["v5", "v4"])
        self.assertEqual([b["id"] for b in bad], ["v0", "v1"])

    def test_ignores_videos_below_min_views(self):
        self.con.execute("INSERT INTO snapshots(video_id, ts, views) VALUES ('v0','2030-01-01T00:00:00Z', 10)")
        self.con.commit()
        _, bad = thumbs.pick(self.con, "UCt", pairs=3)
        self.assertNotIn("v0", [b["id"] for b in bad])

    def test_too_few_videos(self):
        res = thumbs.analyze(self.con, "UCempty")
        self.assertIn("error", res)
        self.assertEqual(self.calls, [])

    def test_sends_images_and_caches(self):
        first = thumbs.analyze(self.con, "UCt", pairs=2)
        self.assertFalse(first["cached"])
        parts = self.calls[0][1]["content"]
        self.assertEqual(sum(1 for p in parts if p["type"] == "image_url"), 4)
        self.assertTrue(any("СИЛЬНАЯ" in p.get("text", "") for p in parts))
        second = thumbs.analyze(self.con, "UCt", pairs=2)
        self.assertTrue(second["cached"])
        self.assertEqual(len(self.calls), 1, "повторный разбор из базы, модель не зовём")


if __name__ == "__main__":
    unittest.main(verbosity=2)
