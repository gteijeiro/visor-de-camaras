"""Offline Qt integration tests of monitor layout and playback continuity."""

import os
import tempfile
import unittest
from contextlib import ExitStack, contextmanager
from itertools import combinations
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import QCoreApplication, QEvent, QPoint, QRect, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from app import VideoPlayer, Window
from cameras import save


class FullscreenTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def settle(self):
        # Let queued resize/layout requests and shortcut events reach their targets.
        QTest.qWait(100)
        self.app.processEvents()

    @contextmanager
    def monitor(self, count):
        with ExitStack() as stack:
            path = Path(stack.enter_context(tempfile.TemporaryDirectory())) / "catalog.json"
            save(
                path,
                [
                    dict(
                        id=str(i),
                        name=f"Test {i}",
                        kind="local",
                        host="camera.invalid",
                        port=554,
                        channel=i + 1,
                        quality=0,
                    )
                    for i in range(count)
                ],
            )
            secret = stack.enter_context(patch("app.get_secret"))
            # Exercise actual tile startup and Qt signals, with all media I/O intercepted.
            play = stack.enter_context(patch.object(VideoPlayer, "play", autospec=True))
            stop = stack.enter_context(patch.object(VideoPlayer, "stop", autospec=True))
            w = Window(path)
            try:
                w.show()
                self.settle()
                tiles = tuple(w.tiles)
                players = tuple(t.video for t in tiles)
                self.assertEqual(len(tiles), count)
                self.assertCountEqual([call.args[0] for call in play.call_args_list], players)
                generation = tuple(t.generation for t in tiles)
                play.reset_mock()
                stop.reset_mock()
                yield w
                self.settle()
                self.assertEqual(tuple(w.tiles), tiles)
                self.assertEqual(tuple(t.video for t in w.tiles), players)
                self.assertTrue(all(t.running for t in tiles))
                self.assertEqual(tuple(t.generation for t in tiles), generation)
                play.assert_not_called()
                stop.assert_not_called()
                secret.assert_not_called()
            finally:
                w.close()
                w.deleteLater()
                QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)

    def assert_mosaic(self, w, expected):
        visible = [t for t in w.tiles if t.isVisible()]
        self.assertEqual(visible, list(expected))
        wall = w.wall_widget
        rects = [QRect(t.mapTo(wall, QPoint(0, 0)), t.size()) for t in visible]
        area = wall.rect()
        for rect in rects:
            self.assertFalse(rect.isEmpty())
            self.assertTrue(area.contains(rect), (area, rect))
        for a, b in combinations(rects, 2):
            self.assertFalse(a.intersects(b), (a, b))
        coverage = sum(r.width() * r.height() for r in rects) / (area.width() * area.height())
        self.assertGreater(coverage, 0.90, (area, rects))
        return rects

    def test_fill_and_focus_keys_only_change_presentation(self):
        with self.monitor(3) as w:
            w.fullscreen()
            self.settle()
            fit, fill = (
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.AspectRatioMode.KeepAspectRatioByExpanding,
            )
            self.assertTrue(all(t.video.surface.aspectRatioMode() == fit for t in w.tiles))
            self.assertFalse(w.monitor_fill.isChecked())
            w.monitor_fill.click()
            self.assertTrue(all(t.video.surface.aspectRatioMode() == fill for t in w.tiles))
            w.activateWindow()
            self.settle()
            QTest.keyClick(w, Qt.Key.Key_2)
            self.settle()
            self.assert_mosaic(w, [w.tiles[1]])
            self.assertTrue(w.monitor_back.isVisible())
            w.monitor_back.click()
            self.settle()
            self.assert_mosaic(w, w.tiles)
            w.fullscreen()
            self.settle()
            self.assertTrue(all(t.video.surface.aspectRatioMode() == fit for t in w.tiles))

    def test_adaptive_mosaics_use_the_whole_viewport(self):
        for count in range(1, 5):
            with self.subTest(count=count), self.monitor(count) as w:
                self.assertFalse(w.isFullScreen())
                w.fullscreen()
                self.settle()
                self.assertTrue(w.isFullScreen())
                self.assertEqual(w.windowHandle().windowState(), Qt.WindowState.WindowFullScreen)
                for width, height in ((1600, 650), (650, 1400)):
                    with self.subTest(width=width, height=height):
                        # Simulate two display orientations without changing the host screen.
                        w.wall_widget.resize(width, height)
                        self.settle()
                        self.assertEqual(
                            (w.wall_widget.width(), w.wall_widget.height()),
                            (width, height),
                        )
                        rects = self.assert_mosaic(w, w.tiles)
                        if count == 2:
                            if width > height:
                                self.assertEqual(rects[0].top(), rects[1].top())
                            else:
                                self.assertEqual(rects[0].left(), rects[1].left())
                        if count == 3:
                            a, b, c = rects
                            if width > height:
                                self.assertEqual(a.height(), height)
                                self.assertEqual(b.left(), c.left())
                                self.assertGreater(c.top(), b.bottom())
                                self.assertGreater(a.width(), b.width())
                            else:
                                self.assertTrue(all(r.width() == width for r in rects))
                                self.assertGreater(b.top(), a.bottom())
                                self.assertGreater(c.top(), b.bottom())
                                self.assertGreater(a.height(), max(b.height(), c.height()))
                w.fullscreen()
                self.settle()
                self.assertFalse(w.isFullScreen())
                self.assertEqual(w.windowHandle().windowState(), Qt.WindowState.WindowNoState)

    def test_controls_focus_and_escape_keep_all_streams_running(self):
        with self.monitor(3) as w:
            self.assertTrue(all(t.options_button.isVisible() for t in w.tiles))
            w.fullscreen()
            self.settle()
            button = w.monitor_controls
            self.assertTrue(button.isVisible())
            self.assertTrue(button.isCheckable())
            self.assertFalse(button.isChecked())
            self.assertTrue(all(not t.compact_button.isVisible() for t in w.tiles))
            button.click()
            self.settle()
            self.assertTrue(button.isChecked())
            self.assertTrue(all(t.compact_button.isVisible() for t in w.tiles))
            button.click()
            self.settle()
            self.assertTrue(all(not t.compact_button.isVisible() for t in w.tiles))
            mosaic = self.assert_mosaic(w, w.tiles)
            chosen = w.tiles[1]
            w.toggle_tile_focus(chosen)
            self.settle()
            (full,) = self.assert_mosaic(w, [chosen])
            self.assertGreater(full.width() * full.height(), mosaic[1].width() * mosaic[1].height())
            w.toggle_tile_focus(chosen)
            self.settle()
            self.assertEqual(self.assert_mosaic(w, w.tiles), mosaic)
            w.toggle_tile_focus(chosen)
            self.settle()
            w.escape_monitor()
            self.settle()
            self.assertTrue(w.isFullScreen())
            self.assertEqual(self.assert_mosaic(w, w.tiles), mosaic)
            # Dispatch Escape through the real keyboard shortcut as well.
            w.activateWindow()
            self.settle()
            QTest.keyClick(w, Qt.Key.Key_Escape)
            self.settle()
            self.assertFalse(w.isFullScreen())
            self.assertTrue(all(t.options_button.isVisible() for t in w.tiles))
            w.resize(1080, 720)
            self.settle()

    def test_native_window_state_and_reported_frame_shape_relayout_existing_players(
        self,
    ):
        with self.monitor(2) as w:
            # OS window-management transitions can bypass the application's own button.
            w.showFullScreen()
            self.settle()
            self.assertTrue(w.monitor_bar.isVisible())
            w.wall_widget.resize(900, 900)
            self.settle()
            a, b = self.assert_mosaic(w, w.tiles)
            self.assertGreater(b.top(), a.bottom())
            for tile in w.tiles:
                tile.video.resolution_changed.emit("1080 × 1920")
            self.settle()
            a, b = self.assert_mosaic(w, w.tiles)
            self.assertGreater(b.left(), a.right())
            w.toggle_tile_focus(w.tiles[0])
            self.settle()
            w.showNormal()
            self.settle()
            self.assertFalse(w.monitor_bar.isVisible())
            self.assertTrue(all(t.options_button.isVisible() for t in w.tiles))
            w.showFullScreen()
            self.settle()
            self.assert_mosaic(w, w.tiles)
