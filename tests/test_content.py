"""Разбор содержания: субтитры и модель подменены, проверяем логику и кэш."""
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from db import store  # noqa: E402
from web import content  # noqa: E402

ANSWER = json.dumps({
    "hook": {"what": "созвон", "why": "знакомая тусовка", "reuse": "начать с переклички"},
    "promise": {"what": "конфликт", "at": "1:10"},
    "structure": [{"at": "0:00", "beat": "сбор", "role": "зацеп"}],
    "retention": ["таймскип на 3:52"], "cta": "лайк на 9:09",
    "weak": ["провис на 17:30"], "outline": ["пункт"]}, ensure_ascii=False)


class ContentTest(unittest.TestCase):
    def setUp(self):
        self.con = store.init(os.path.join(tempfile.mkdtemp(), "t.sqlite"))
        self.con.execute("INSERT INTO channels(id,title,subs) VALUES ('UCv','канал',1000)")
        self.con.execute("""INSERT INTO videos(id,channel_id,title,published_at,duration_s,first_seen)
                            VALUES('vid1','UCv','ролик','2026-10-01T10:00:00Z',1800,?)""",
                         (store.now(),))
        self.con.execute("INSERT INTO snapshots(video_id,ts,views) VALUES('vid1',?,2000)", (store.now(),))
        self.con.commit()
        self._tr, self._chat = content.yt.transcript, content.llm.chat
        content.yt.transcript = lambda vid, **kw: {
            "segments": [{"t": 0, "text": "привет"}, {"t": 2, "text": "как дела"}],
            "text": "привет как дела", "lang": "ru", "auto": True}
        self.calls = []
        content.llm.chat = lambda m, model=None, **kw: (self.calls.append(m), (ANSWER, {"total_tokens": 100}))[1]

    def tearDown(self):
        content.yt.transcript, content.llm.chat = self._tr, self._chat
        self.con.close()

    def test_transcript_cached_after_first_run(self):
        content.load_transcript(self.con, "vid1")
        content.load_transcript(self.con, "vid1")
        row = self.con.execute("SELECT COUNT(*) FROM transcripts").fetchone()[0]
        self.assertEqual(row, 1)

    def test_analyze_passes_timestamps(self):
        res = content.analyze(self.con, "vid1")
        self.assertIn("result", res)
        user = self.calls[0][1]["content"]
        self.assertIn("0:00 привет", user)

    def test_analyze_cached(self):
        content.analyze(self.con, "vid1")
        again = content.analyze(self.con, "vid1")
        self.assertTrue(again["cached"])
        self.assertEqual(len(self.calls), 1)

    def test_no_subs_reports_reason(self):
        content.yt.transcript = lambda vid, **kw: {"segments": [], "text": "", "lang": None, "auto": None}
        res = content.analyze(self.con, "vid1")
        self.assertIn("субтитров нет", res["error"])
        self.assertEqual(self.calls, [])

    def test_paragraphs_group_words(self):
        segs = [{"t": i, "text": "слово"} for i in range(120)]
        out = content.paragraphs(segs, words=45)
        self.assertEqual(len(out), 3)
        self.assertEqual(out[0]["t"], 0)
        self.assertEqual(out[1]["t"], 45)

    def test_mmss(self):
        self.assertEqual(content._mmss(0), "0:00")
        self.assertEqual(content._mmss(125), "2:05")


if __name__ == "__main__":
    unittest.main(verbosity=2)
