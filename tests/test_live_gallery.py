"""Offline tests for opening the selected camera's gallery without leaving live view."""

import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import QCoreApplication, QDate, QEvent, Qt, QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from app import VideoPlayer, Window
from cameras import save
from photos_ui import PhotoGallery


class LiveGalleryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qt = QApplication.instance() or QApplication([])

    def setUp(self):
        # Two names match deliberately. The actual camera and channel determine the gallery.
        cameras = [
            dict(
                id=f"local-{i}",
                name="Entrada" if i in (1, 4) else f"Prueba {i}",
                kind="local",
                host="camera.invalid",
                port=554,
                channel=i + 1,
                quality=i % 2,
            )
            for i in range(5)
        ]
        cameras.append(
            dict(id="cloud", name="Remota", kind="cloud", device_id="fixture", channel=0)
        )
        path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "cameras.json"
        save(path, cameras)
        self.play = self.enterContext(patch.object(VideoPlayer, "play", autospec=True))
        self.stop = self.enterContext(patch.object(VideoPlayer, "stop", autospec=True))
        self.enterContext(
            patch("app.work", side_effect=AssertionError("unexpected background request"))
        )
        self.enterContext(
            patch("app.get_secret", side_effect=AssertionError("unexpected vault read"))
        )
        self.window = Window(path)
        self.addCleanup(self.close_window)
        self.window.show()
        self.settle()

    def close_window(self):
        self.window.close()
        self.window.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)

    def settle(self):
        for _ in range(3):
            self.qt.processEvents()

    def assert_gallery(self, tile, compact=False):
        w = self.window
        button = tile.compact_photos if compact else tile.photo_button
        self.assertTrue(button.isVisible())
        before = tuple((t, t.video, t.generation, t.running) for t in w.tiles)
        monitor = (w.tabs.currentIndex(), w.page, w.view_size, w._focus_tile, w.isFullScreen())
        self.assertEqual(monitor[0], 0)
        self.play.reset_mock()
        self.stop.reset_mock()
        with patch("photos_ui.open_gallery") as gallery:
            QTest.mouseClick(button, Qt.MouseButton.LeftButton)
            self.settle()
            gallery.assert_called_once_with(tile, tile.cam, QDate.currentDate())
        self.assertEqual(
            monitor, (w.tabs.currentIndex(), w.page, w.view_size, w._focus_tile, w.isFullScreen())
        )
        self.assertEqual(before, tuple((t, t.video, t.generation, t.running) for t in w.tiles))
        self.play.assert_not_called()
        self.stop.assert_not_called()

    def test_mosaic_and_next_page_pass_tile_identity(self):
        w = self.window
        for tile in w.tiles:
            self.assertFalse(tile.compact_photos.isVisible())
            self.assert_gallery(tile)
        w.nxt.click()
        self.settle()
        local, cloud = w.tiles
        self.assertEqual(local.cam["id"], "local-4")
        self.assert_gallery(local)
        for compact in [False, True]:
            if compact:
                w.fullscreen()
                self.settle()
                self.assert_gallery(local, compact=True)
            for name in ("compact_photos", "photo_button"):
                button = getattr(cloud, name, None)
                self.assertFalse(button is not None and button.isVisible())

    def test_individual_page_opens_that_camera_even_if_live_was_stopped(self):
        w = self.window
        w.layout_box.setCurrentIndex(1)
        w.nxt.click()
        self.settle()
        (tile,) = w.tiles
        self.assertEqual(tile.cam["id"], "local-1")
        tile.halt()
        self.assert_gallery(tile)
        self.assertFalse(tile.running)

    def test_fullscreen_shortcut_also_available_with_controls_hidden_or_camera_focused(self):
        w = self.window
        w.fullscreen()
        self.settle()
        self.assertFalse(w.monitor_controls.isChecked())
        tile = w.tiles[2]
        self.assertFalse(tile.photo_button.isVisible())
        self.assert_gallery(tile, compact=True)
        w.monitor_controls.click()
        self.settle()
        self.assert_gallery(tile, compact=True)
        w.toggle_tile_focus(tile)
        self.settle()
        self.assertIs(w._focus_tile, tile)
        self.assert_gallery(tile, compact=True)
        for other in w.tiles:
            if other is not tile:
                self.assertFalse(other.compact_photos.isVisible())

    def test_compact_shortcut_switches_between_accessible_icon_and_text(self):
        w = self.window
        w.fullscreen()
        self.settle()
        tile = w.tiles[1]
        button = tile.compact_photos
        for width, style in [
            (190, Qt.ToolButtonStyle.ToolButtonIconOnly),
            (520, Qt.ToolButtonStyle.ToolButtonTextOnly),
        ]:
            with self.subTest(width=width):
                tile.resize(width, 150)
                self.settle()
                self.assertEqual(tile.width(), width)
                self.assertEqual(button.toolButtonStyle(), style)
                if style == Qt.ToolButtonStyle.ToolButtonIconOnly:
                    self.assertFalse(button.icon().pixmap(16, 16).isNull())
                else:
                    self.assertIn("Capturas", button.text())
                self.assertIn("capturas", button.accessibleName().lower())
                self.assertIn(tile.cam["name"], button.accessibleName())
                self.assert_gallery(tile, compact=True)

    def test_open_and_close_modal_keeps_live_tab_and_active_players(self):
        w = self.window
        tile = w.tiles[1]
        observed = []

        class ProbeGallery(PhotoGallery):
            def load(dialog, *_):
                # Avoid all camera I/O and close through the normal Qt event loop.
                observed.append(
                    (
                        dialog.cam["id"],
                        dialog.day.date(),
                        w.tabs.currentIndex(),
                        tuple(t.running for t in w.tiles),
                        dialog.isVisible(),
                    )
                )
                QTimer.singleShot(0, dialog, dialog.reject)

            def exec(dialog):
                QTimer.singleShot(1000, dialog, dialog.reject)
                return super().exec()

        self.play.reset_mock()
        self.stop.reset_mock()
        with patch("photos_ui.PhotoGallery", ProbeGallery):
            tile.photo_button.click()
        self.settle()
        self.assertEqual(observed, [(tile.cam["id"], QDate.currentDate(), 0, (True,) * 4, True)])
        self.assertEqual(w.tabs.currentIndex(), 0)
        self.assertIsNone(self.qt.activeModalWidget())
        self.play.assert_not_called()
        self.stop.assert_not_called()
