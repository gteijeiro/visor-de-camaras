import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import Qt
from PySide6.QtGui import QKeySequence
from PySide6.QtWidgets import QApplication

from app import CameraDialog, Window
from cameras import save
from player import VideoPlayer
from timeline_history import DayArchive


class DesktopNavigationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.file = Path(folder) / "cameras.json"
        cameras = [
            dict(
                id=str(i),
                kind="local",
                name=f"Prueba {i}",
                host="camera.invalid",
                port=554,
                channel=i + 1,
                quality=0,
            )
            for i in range(3)
        ]
        save(self.file, cameras)
        self.play = self.enterContext(patch.object(VideoPlayer, "play", autospec=True))
        self.stop = self.enterContext(patch.object(VideoPlayer, "stop", autospec=True))
        self.enterContext(patch.object(DayArchive, "_ensure_loaded"))
        self.enterContext(patch("app.runtime_installed", return_value=True))
        self.w = Window(self.file)
        self.addCleanup(self.w.deleteLater)
        self.addCleanup(self.w.close)
        self.w.show()
        self.app.processEvents()

    def test_navigation_and_contextual_management(self):
        w = self.w
        self.assertEqual([w.tabs.tabText(i) for i in range(3)], ["En vivo", "Historial", "Cámaras"])
        self.assertTrue(all(not w.tabs.tabIcon(i).isNull() for i in range(3)))
        for i in range(3):
            self.assertIn(
                QKeySequence(f"Ctrl+{i + 1}"), [action.shortcut() for action in w.actions()]
            )
        self.assertFalse(w.prev.isVisible())
        self.assertFalse(w.nxt.isVisible())
        w.tabs.setCurrentIndex(2)
        self.assertFalse(w.library_edit.isVisible())
        w.list.setCurrentRow(1)
        self.assertTrue(w.library_edit.isVisible())
        w.list.setFocus()
        self.assertEqual(w.list.currentItem().data(Qt.ItemDataRole.UserRole), "1")
        self.assertEqual(w.library_more.menu().actions()[0].text(), "Quitar del visor…")

    def test_go_to_recordings_selects_the_right_camera_day_and_source(self):
        from PySide6.QtCore import QDate

        w = self.w
        w.history.day_archive.date.setDate(QDate.currentDate().addDays(-2))
        w.history.archive_method.setCurrentIndex(1)
        w.open_camera_history(w.cams[2])
        self.assertIs(w.tabs.currentWidget(), w.history)
        self.assertEqual(w.history.camera.currentData()["id"], "2")
        self.assertEqual(w.history.day_archive.date.date(), QDate.currentDate())
        self.assertEqual(w.history.archive_method.currentData(), "sd")
        self.assertTrue(w.history.day_archive.isVisible())

    def test_three_cameras_fill_both_orientations_without_restart(self):
        w = self.w
        self.play.reset_mock()
        self.stop.reset_mock()
        players = [t.video for t in w.tiles]

        def positions():
            return [w.grid.getItemPosition(w.grid.indexOf(t)) for t in w.tiles]

        w.wall_widget.resize(900, 500)
        self.assertEqual(positions(), [(0, 0, 2, 1), (0, 1, 1, 1), (1, 1, 1, 1)])
        w.wall_widget.resize(600, 850)
        self.assertEqual(positions(), [(0, 0, 1, 2), (1, 0, 1, 1), (1, 1, 1, 1)])
        self.assertEqual(players, [t.video for t in w.tiles])
        self.stop.assert_not_called()
        self.play.assert_not_called()

    def test_back_from_history_restores_fullscreen_focus_and_controls(self):
        w = self.w
        tile = w.tiles[1]
        w.toggle_tile_focus(tile)
        w.monitor_controls.setChecked(True)
        w.open_camera_history(tile.cam)
        self.assertIs(w.tabs.currentWidget(), w.history)
        w.tabs.setCurrentIndex(0)
        self.assertIs(w._focus_tile, tile)
        self.assertTrue(tile.isVisible())
        self.assertTrue(w.monitor_controls.isChecked())
        w.fullscreen()
        self.assertIsNone(w._focus_tile)
        self.assertFalse(w.monitor_controls.isChecked())

    def test_advanced_camera_settings_follow_nonstandard_config(self):
        for custom in (False, True):
            c = dict(self.w.cams[0], port=8554 if custom else 554)
            dialog = CameraDialog(self.w, c)
            dialog.show()
            try:
                self.assertEqual(dialog.port.isVisible(), custom)
                self.assertEqual(dialog.port.value(), c["port"])
                dialog.advanced.click()
                self.assertEqual(dialog.port.isVisible(), not custom)
                self.assertTrue(dialog.user.isVisible())
            finally:
                dialog.close()
                dialog.deleteLater()
