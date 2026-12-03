"""Формы: кнопку нельзя гасить до отправки, иначе браузер отменяет submit.

Ловилось на «Словах» и «Нише»: onclick ставил disabled, отправка не уходила вовсе.
"""
import os
import re
import sys
import unittest
from pathlib import Path

TPL = Path(__file__).resolve().parent.parent / "web" / "templates"


class SubmitGuardTest(unittest.TestCase):
    def test_no_disable_before_submit(self):
        bad = []
        for path in sorted(TPL.glob("*.html")):
            for i, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                if re.search(r"on(click|submit)=\"[^\"]*disabled\s*=\s*true", line):
                    bad.append(f"{path.name}:{i}")
        self.assertEqual(bad, [], "кнопка гаснет до отправки: " + ", ".join(bad))

    def test_busy_helper_exists(self):
        base = (TPL / "base.html").read_text(encoding="utf-8")
        self.assertIn("function busy(", base)
        self.assertIn("setTimeout", base)


if __name__ == "__main__":
    unittest.main(verbosity=2)
