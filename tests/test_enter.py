"""Вход по одноразовой ссылке: подпись действует в текущем и прошлом слоте."""
import os
import sys
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from web import app as webapp  # noqa: E402


class EnterTest(unittest.TestCase):
    def test_current_and_previous_bucket(self):
        b = int(time.time() // 1800)
        self.assertTrue(webapp.enter_ok(webapp.enter_sig(b)))
        self.assertTrue(webapp.enter_ok(webapp.enter_sig(b - 1)))

    def test_six_hours_window(self):
        b = int(time.time() // 1800)
        self.assertTrue(webapp.enter_ok(webapp.enter_sig(b - 5)), "полчаса назад всё ещё пускаем")

    def test_personal_link_stable(self):
        self.assertEqual(webapp.personal_sig(), webapp.personal_sig(), "личная ссылка не должна меняться")

    def test_old_and_wrong_rejected(self):
        b = int(time.time() // 1800)
        self.assertFalse(webapp.enter_ok(webapp.enter_sig(b - 20)), "ночь назад уже нет")
        self.assertFalse(webapp.enter_ok("мусор"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
