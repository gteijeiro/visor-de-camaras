from datetime import datetime, timedelta
import os
import threading
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import QTime
from PySide6.QtWidgets import QApplication, QDialog
from sd_archive import SDClip, SDClips
from sd_archive_ui import _SDDialog


class CatalogDialogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.w = _SDDialog(None, dict(id="mock", name="Ejemplo"), "2026-01-02")

    def tearDown(self):
        self.w.reject()
        self.w.deleteLater()

    def test_selection_and_partial_rows(self):
        now = datetime(2026, 1, 2, 12)
        rows = SDClips([SDClip(now, now + timedelta(minutes=1), "Alarma")], True)
        self.w._replies.put((self.w._generation, rows, None))
        self.w._poll()
        self.assertEqual(self.w.selected(), rows[0])
        self.assertTrue(self.w.play.isEnabled())
        self.assertIn("parcial", self.w.status.text())
        self.assertEqual(self.w.table.item(0, 0).text(), "12:00:00")

    def test_cancel_slow_read_without_stale_qt_updates(self):
        started, finished, release = threading.Event(), threading.Event(), threading.Event()

        def fake(*args, cancelled):
            started.set()
            release.wait(2)
            if cancelled():
                finished.set()
            return []

        with (
            patch("sd_archive_ui.get_secret", return_value="fixture"),
            patch("sd_archive_ui.list_day", side_effect=fake),
        ):
            self.w._load()
            try:
                self.assertTrue(started.wait(1))
                self.w.done(QDialog.DialogCode.Rejected)
            finally:
                release.set()
            self.assertTrue(finished.wait(1))
            self.assertFalse(self.w.timer.isActive())
            self.assertTrue(self.w._replies.empty())

    def test_old_reply_does_not_overwrite_active_query(self):
        self.w._generation = 5
        self.w._replies.put((4, None, "Error anterior"))
        self.w._replies.put((5, None, "Error actual"))
        self.w._poll()
        self.assertEqual(self.w.status.text(), "Error actual")
        self.assertFalse(self.w.play.isEnabled())

    def test_jump_uses_current_list_including_gap_boundary_and_midnight(self):
        base = datetime(2026, 1, 2)

        def clip(minute, length):
            a = base + timedelta(minutes=minute)
            return SDClip(a, a + timedelta(minutes=length), "Continua")

        rows = SDClips([clip(80, 5), clip(70, 5), clip(60, 10), clip(-5, 10)], True)
        self.w._replies.put((self.w._generation, rows, None))
        self.w._poll()
        self.assertTrue(self.w.jump.isEnabled())
        with patch("sd_archive_ui.list_day") as consult:
            for t, i, contained in [
                (QTime(0, 1), 3, True),
                (QTime(1, 3), 2, True),
                (QTime(1, 10), 1, True),
                (QTime(1, 16), 1, False),
                (QTime(1, 17, 30), 0, False),
                (QTime(23, 55), 0, False),
            ]:
                with self.subTest(t=t):
                    self.w.at.setTime(t)
                    self.w.jump.click()
                    self.assertEqual(self.w.selected(), rows[i])
                    self.assertEqual(self.w.table.rowCount(), len(rows))
                    self.assertIn("parcial", self.w.status.text())
                    self.assertEqual("más cercano" in self.w.status.text(), not contained)
            consult.assert_not_called()

    def test_empty_catalog_keeps_time_jump_disabled(self):
        self.assertFalse(self.w.jump.isEnabled())
        self.w._replies.put((self.w._generation, SDClips([]), None))
        self.w._poll()
        self.assertFalse(self.w.jump.isEnabled())
        self.w._jump()
        self.assertIsNone(self.w.selected())
