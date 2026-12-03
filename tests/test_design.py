"""Аудит канала и макет ниши без сети: брендинг, картинки и модель подменены."""
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from db import store  # noqa: E402
from web import design  # noqa: E402

AUDIT_ANSWER = json.dumps({
    "verdict": "тест", "name": {"problems": "мелко", "ideas": ["А", "Б", "В"]},
    "description": {"problems": "вода", "ideas": ["описание"]},
    "avatar": "лицо мелко", "keywords": ["роблокс"], "priorities": ["1", "2", "3"],
    "limits": "нет CTR"}, ensure_ascii=False)
NICHE_ANSWER = json.dumps({
    "verdict": "ниша живая", "name_ideas": ["А"], "description_ideas": ["Б"],
    "banner": "лицо + текст", "playlists": ["1"], "thumbnail_rules": ["2-4 слова"],
    "audience": "дети", "limits": "нет данных"}, ensure_ascii=False)


class DesignTest(unittest.TestCase):
    def setUp(self):
        self.con = store.init(os.path.join(tempfile.mkdtemp(), "t.sqlite"))
        self.con.execute("INSERT INTO channels(id,title,subs) VALUES ('UCa','канал',1000)")
        for i in range(6):
            self.con.execute("""INSERT INTO videos(id,channel_id,title,published_at,duration_s,first_seen)
                                VALUES(?,?,?,?,?,?)""",
                             (f"v{i}", "UCa", f"ролик {i}", "2026-10-01T10:00:00Z", 600, store.now()))
            self.con.execute("INSERT INTO snapshots(video_id,ts,views) VALUES(?,?,?)",
                             (f"v{i}", store.now(), 1000 * (i + 1)))
        self.con.commit()

        self._brand, self._img, self._chat = design.yt.channel_branding, design._img, design.llm.chat
        design.yt.channel_branding = lambda cid: {"title": "канал", "description": "привет",
                                                  "keywords": "роблокс", "avatar": "http://x/a.jpg"}
        design._img = lambda url, **kw: "B64"
        self.calls = []
        def fake(messages, model=None, **kw):
            self.calls.append(messages)
            answer = AUDIT_ANSWER if "оформлению YouTube" in messages[0]["content"] else NICHE_ANSWER
            return answer, {"total_tokens": 500}
        design.llm.chat = fake

    def tearDown(self):
        design.yt.channel_branding, design._img, design.llm.chat = self._brand, self._img, self._chat
        self.con.close()

    def test_audit_sends_brand_and_images(self):
        res = design.audit(self.con, "UCa")
        self.assertFalse(res["cached"])
        parts = self.calls[0][1]["content"]
        self.assertIn("привет", parts[0]["text"])
        self.assertEqual(sum(1 for p in parts if p["type"] == "image_url"), 4, "аватар + 3 обложки")

    def test_audit_cached(self):
        design.audit(self.con, "UCa")
        second = design.audit(self.con, "UCa")
        self.assertTrue(second["cached"])
        self.assertEqual(len(self.calls), 1)

    def test_audit_needs_data(self):
        res = design.audit(self.con, "UCnone")
        self.assertIn("error", res)
        self.assertEqual(self.calls, [])

    def test_niche_without_search(self):
        res = design.niche(self.con, "нет такой ниши")
        self.assertIn("error", res)

    def test_niche_with_search(self):
        rows = [{"video_id": f"v{i}", "title": f"ролик {i}", "channel_id": "UCa",
                 "channel_title": "канал", "duration_s": 600, "is_short": 0,
                 "published_text": "1 день назад", "views": 1000 * (i + 1)} for i in range(6)]
        store.save_search(self.con, "роблокс", rows)
        res = design.niche(self.con, "роблокс")
        self.assertIn("result", res)
        payload = json.loads(self.calls[0][1]["content"])
        self.assertEqual(payload["niche"], "роблокс")
        self.assertEqual(len(payload["videos"]), 6)


if __name__ == "__main__":
    unittest.main(verbosity=2)
