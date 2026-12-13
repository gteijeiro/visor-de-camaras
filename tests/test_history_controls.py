"""UI navigation tests with synthetic camera metadata and no network or Keychain."""

from contextlib import ExitStack
from datetime import datetime, timedelta
import os
import unittest
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import QDate, QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from app import History
from photos_ui import PhotoGallery
from sd_archive import SDClip, SDClips


class HistoryControlTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qt = QApplication.instance() or QApplication([])

    def setUp(self):
        self.cam = dict(kind="local", id="camera-a", name="Entrada")
        self.day = QDate(2026, 12, 4)
        self.stack = self.enterContext(ExitStack())

    def history(self):
        self.stack.enter_context(patch("app.work"))
        self.stack.enter_context(patch("app.runtime_installed", return_value=True))
        history = History(Mock(cams=[self.cam]))
        history.refresh()
        self.addCleanup(history.deleteLater)
        self.addCleanup(history.close)
        history.show()
        self.qt.processEvents()
        return history

    def test_timebar_starts_simple_and_controls_remain_available(self):
        w = self.history()
        self.assertTrue(w.day_archive.date.isVisible())
        self.assertTrue(w.photo_button.isVisible())
        self.assertFalse(w.archive_method.isVisible())
        self.assertFalse(w.slider.isVisible())
        self.assertIn(w.catalog, w.source_menu.actions())
        actions = [a.text() for a in w.source_menu.actions()]
        self.assertIn("Abrir archivo de video…", actions)
        track = w.day_archive.track
        self.assertTrue(track.more_button.isVisible())
        self.assertFalse(track.next_button.isVisible())
        track.more_button.click()
        self.assertTrue(track.next_button.isVisible())
        self.assertTrue(track.day_button.isVisible())
        track.day_button.click()
        self.assertFalse(track.day_button.isVisible())

        w.method_actions[1].trigger()
        self.assertEqual(w.archive_method.currentData(), "rtsp")
        self.assertFalse(w.day_archive.date.isVisible())
        self.assertTrue(w.manual_controls.isVisible())
        self.assertTrue(w.slider.isVisible())
        w.method_actions[0].trigger()
        self.assertTrue(w.method_actions[0].isChecked())
        self.assertTrue(w.day_archive.date.isVisible())

    def test_player_controls_reflect_state_and_are_named_for_keyboard_navigation(self):
        w = self.history()
        self.assertEqual(w.camera.accessibleName(), "Cámara del historial")
        self.assertEqual(w.source_controls.accessibleName(), "Más opciones de grabaciones")
        self.assertEqual(w.sound.focusPolicy(), Qt.FocusPolicy.StrongFocus)
        w.player.status_changed.emit("En pausa")
        self.assertEqual(w.pause_button.accessibleName(), "Reanudar grabación")
        w.player.status_changed.emit("Reproduciendo")
        self.assertEqual(w.pause_button.toolTip(), "Pausar grabación")
        w.player.status_changed.emit("Fin de grabación")
        self.assertTrue(w.pause_button.isEnabled())
        self.assertEqual(w.pause_button.accessibleName(), "Volver a reproducir")
        with patch.object(w.player, "set_muted") as mute:
            w.sound.click()
            mute.assert_called_once_with(False)
            w.sound.click()
            self.assertTrue(mute.call_args.args[0])

    def test_playback_speed_can_be_selected_from_the_keyboard_and_survives_source_change(self):
        w = self.history()
        speed = w.playback_speed
        self.assertTrue(speed.isVisible())
        self.assertEqual(speed.accessibleName(), "Velocidad de reproducción")
        self.assertEqual(speed.currentText(), "1×")
        speed.setFocus()
        with patch.object(w.player, "set_playback_rate") as set_rate:
            for key, rate in ((Qt.Key.Key_Down, 2), (Qt.Key.Key_Down, 4), (Qt.Key.Key_Home, 1)):
                QTest.keyClick(speed, key)
                self.assertEqual(speed.currentText(), f"{rate}×")
                set_rate.assert_called_with(rate)
            QTest.keyClick(speed, Qt.Key.Key_End)
            w.method_actions[1].trigger()
            self.assertTrue(speed.isVisible())
            self.assertEqual(speed.currentData(), 4)
            self.assertEqual(set_rate.call_count, 4)

    def gallery(self):
        base = datetime(2026, 12, 4, 12)
        rows = SDClips(
            [
                SDClip(
                    base + timedelta(minutes=n),
                    base + timedelta(minutes=n, seconds=20),
                    "Movimiento",
                )
                for n in range(3)
            ]
        )
        gallery = PhotoGallery(None, self.cam, self.day)
        gallery._task = lambda run, done: done(run(lambda: False))
        self.stack.enter_context(patch("photos_ui.get_secret", return_value="mock"))
        self.stack.enter_context(patch("photos_ui.list_day", return_value=rows))
        self.addCleanup(gallery.deleteLater)
        self.addCleanup(gallery.reject)
        gallery.show()
        self.qt.processEvents()
        return gallery

    def test_open_does_not_fetch_and_a_click_on_the_first_row_opens_once(self):
        with patch("photos_ui.fetch_clip") as fetch, patch("photos_ui.FramePreview") as preview:
            g = self.gallery()
            QTest.qWait(350)
            fetch.assert_not_called()
            r = g.listing.visualItemRect(g.listing.item(0))
            QTest.mouseClick(
                g.listing.viewport(), Qt.MouseButton.LeftButton, pos=QPoint(r.center())
            )
            QTest.qWait(400)
            fetch.assert_called_once()
            preview.return_value.start.assert_called_once()
            g.listing.itemActivated.emit(g.listing.item(0))
            fetch.assert_called_once()

    def test_quick_keyboard_selections_fetch_only_final_item_and_close_cancels(self):
        with patch("photos_ui.fetch_clip") as fetch, patch("photos_ui.FramePreview"):
            g = self.gallery()
            g.listing.setFocus()
            QTest.keyClick(g.listing, Qt.Key.Key_Down)
            QTest.keyClick(g.listing, Qt.Key.Key_Down)
            fetch.assert_not_called()
            QTest.qWait(410)
            fetch.assert_called_once()
            self.assertEqual(fetch.call_args.args[2], g.rows[2].start)
            QTest.keyClick(g.listing, Qt.Key.Key_Up)
            g.reject()
            QTest.qWait(355)
            fetch.assert_called_once()
