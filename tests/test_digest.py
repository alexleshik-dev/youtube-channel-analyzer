"""Слепок канала: один текст с разборами, промптом и ссылками на обложки."""
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from db import store  # noqa: E402
from web import digest  # noqa: E402


class DigestTest(unittest.TestCase):
    def setUp(self):
        self.con = store.init(os.path.join(tempfile.mkdtemp(), "t.sqlite"))

    def tearDown(self):
        self.con.close()

    def _channel(self, cid="UC1"):
        self.con.execute("INSERT INTO channels(id, title, subs) VALUES (?,?,?)", (cid, "Тест", 1000))
        for i in range(6):
            self.con.execute("""INSERT INTO videos(id, channel_id, title, published_at, first_seen)
                                VALUES (?,?,?,?,?)""",
                             (f"v{i}", cid, f"Ролик {i}", "2026-01-01T00:00:00Z", store.now()))
            self.con.execute("INSERT INTO snapshots(video_id, ts, views) VALUES (?,?,?)",
                             (f"v{i}", store.now(), 5000 * (i + 1)))
        self.con.commit()

    def _analysis(self, kind, result, cid="UC1"):
        self.con.execute("""INSERT INTO analyses(subject_type, subject_id, input_hash, model,
                               created_at, tokens, result)
                            VALUES (?,?,?,?,?,?,?)""",
                         (kind, cid, "h", "test-model", "2026-11-01T10:00:00Z", 10,
                          json.dumps(result, ensure_ascii=False)))
        self.con.commit()

    def test_empty_channel_still_gives_header(self):
        out = digest.build(self.con, "UC_NONE")
        self.assertIn("# Обложка для канала: UC_NONE", out)
        self.assertIn("youtube.com/channel/UC_NONE", out)

    def test_includes_analyses_prompt_and_thumbnails(self):
        self._channel()
        self._analysis("thumbs", {"hits": [{"pattern": "крупный объект", "proof": "ролик 5"}]})
        self._analysis("channel", {"verdict": "формат работает", "what_works": ["альтернативная история"]})
        self.con.execute("""INSERT INTO analyses(subject_type, subject_id, input_hash, model,
                               created_at, tokens, result)
                            VALUES ('thumb_prompt','UC1','h','test-model','2026-11-01T10:05:00Z',10,?)""",
                         (json.dumps({"prompt": "flat comic style, 16:9", "negative": "no text"}),))
        self.con.commit()

        out = digest.build(self.con, "UC1")
        self.assertIn("## Разбор обложек от ИИ", out)
        self.assertIn("крупный объект", out)
        self.assertIn("## Разбор канала от ИИ", out)
        self.assertIn("flat comic style, 16:9", out)
        self.assertIn("## Сильные обложки канала", out)
        self.assertIn("https://i.ytimg.com/vi/v5/maxresdefault.jpg", out)

    def test_no_prompt_no_thumb_section(self):
        self._channel()
        out = digest.build(self.con, "UC1")
        self.assertNotIn("## Готовый промпт", out)
        self.assertNotIn("## Разбор обложек", out)


if __name__ == "__main__":
    unittest.main(verbosity=2)
