"""Метрики структуры ролика и их хранение."""
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from db import store  # noqa: E402
from worker import structure  # noqa: E402


def shot(dur, label, vlm_label=None):
    s = {"duration": dur, "base": {"label": label}}
    if vlm_label:
        s["vlm"] = {"label": vlm_label}
    return s


class MetricsTest(unittest.TestCase):
    def test_counts_and_shares(self):
        bd = {"summary": {"duration": 60.0},
              "shots": [shot(30, "live_action"), shot(20, "live_action"),
                        shot(5, "cg_3d"), shot(5, "screen_capture")]}
        m = structure.metrics(bd)
        self.assertEqual(m["shots"], 4)
        self.assertEqual(m["cuts_per_min"], 4.0)
        self.assertEqual(m["avg_shot_s"], 15.0)
        self.assertEqual(m["insert_share"], 0.17)
        self.assertEqual(m["screen_share"], 0.08)
        self.assertEqual(m["analyzed_s"], 60.0)

    def test_vlm_label_wins(self):
        bd = {"summary": {"duration": 10.0},
              "shots": [shot(10, "live_action", vlm_label="screen_capture")]}
        self.assertEqual(structure.metrics(bd)["screen_share"], 1.0)

    def test_empty_is_zero(self):
        m = structure.metrics({"shots": []})
        self.assertEqual((m["shots"], m["cuts_per_min"], m["insert_share"]), (0, 0.0, 0.0))


class StoreTest(unittest.TestCase):
    def test_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            con = store.init(os.path.join(tmp, "t.sqlite"))
            m = {"shots": 4, "cuts_per_min": 12.0, "avg_shot_s": 5.0,
                 "insert_share": 0.25, "screen_share": 0.1, "analyzed_s": 60.0}
            store.save_structure(con, "abc", m, "/tmp/b.json")
            got = store.structure_map(con, ["abc", "нет"])["abc"]
            self.assertEqual(got["cuts_per_min"], 12.0)
            self.assertEqual(got["breakdown"], "/tmp/b.json")


if __name__ == "__main__":
    unittest.main()
