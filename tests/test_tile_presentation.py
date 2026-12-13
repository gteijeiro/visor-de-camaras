"""Widget-only checks. No network, camera, credentials or media playback."""

import os
import unittest
from unittest.mock import Mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
from app import Tile


class TilePresentationTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.application = QApplication.instance() or QApplication([])

    def setUp(self):
        self.controller = Mock()
        self.cam = dict(
            id="synthetic",
            name="Vista muy larga " * 9,
            kind="local",
            host="example.invalid",
            port=554,
            channel=1,
            username="test",
            quality=0,
        )
        self.tile = Tile(self.controller, self.cam)
        self.tile.video.stop = Mock()
        self.tile.video.play = Mock()
        self.addCleanup(self.tile.deleteLater)
        self.addCleanup(self.tile.close)

    def test_toggle_without_stream_restart(self):
        t = self.tile
        initial_margins = t.tile_layout.contentsMargins()
        surface = t.video.surface
        for show_controls in [False, True]:
            t.set_presentation(True, show_controls, True)
            self.assertFalse(t.compact_header.isHidden())
            self.assertLessEqual(t.compact_header.height(), 26)
            self.assertEqual(t.compact_button.isHidden(), not show_controls)
            self.assertTrue(t.normal_bar.isHidden())
            self.assertTrue(t.normal_header.isHidden())
            self.assertTrue(t.state.isHidden())
            self.assertEqual(t.video.minimumHeight(), 1)
            self.assertEqual(surface.aspectRatioMode(), Qt.AspectRatioMode.KeepAspectRatio)
        t.set_presentation(False)
        self.assertEqual(t.tile_layout.contentsMargins(), initial_margins)
        self.assertEqual(t.video.minimumHeight(), 95)
        self.assertFalse(t.normal_bar.isHidden())
        self.assertFalse(t.normal_header.isHidden())
        self.assertFalse(t.state.isHidden())
        self.assertTrue(t.compact_header.isHidden())
        self.assertIs(t.video.surface, surface)
        t.video.stop.assert_not_called()
        t.video.play.assert_not_called()

    def test_resolution_updates_aspect_and_survives_loss_of_source(self):
        t = self.tile
        self.assertAlmostEqual(t.video_aspect, 16 / 9)
        for text in ["640 × 480", "640 × 480", "", "bad", "0x200"]:
            t.video.resolution_changed.emit(text)
        self.controller.schedule_wall_layout.assert_called_once_with()
        self.assertAlmostEqual(t.video_aspect, 4 / 3)
        t.video.resolution_changed.emit("1920x1080")
        self.assertEqual(self.controller.schedule_wall_layout.call_count, 2)
        self.assertAlmostEqual(t.video_aspect, 16 / 9)

    def test_narrow_tile_keeps_text_accessible_and_controls_in_menu(self):
        t = self.tile
        t.set_presentation(True, True)
        t.resize(190, 150)
        t.show()
        self.application.processEvents()
        message = "Cámara sin conexión. Nueva comprobación en 12 s."
        t.video.status_changed.emit(message)
        self.assertEqual(t.compact_status.toolTip(), message)
        self.assertEqual(t.compact_status.accessibleName(), message)
        self.assertIn("Sin", t.compact_status.text())
        self.assertLess(t.minimumSizeHint().width(), 190)
        t._build_menu()
        actions = {a.text(): a for a in t.compact_menu.actions()}
        self.assertIn("Resolución…", actions)
        self.assertIn("Ver", actions)
        actions["Audio"].trigger()
        self.assertTrue(t.audio.isChecked())
        self.assertEqual(len(actions["Perfil de video"].menu().actions()), 2)
        self.assertEqual(t.compact_name.toolTip(), self.cam["name"])

    def test_left_double_click_focuses_exact_tile(self):
        t = self.tile
        t.set_presentation(True)
        QTest.mouseDClick(t.video.surface, Qt.MouseButton.LeftButton)
        self.controller.toggle_tile_focus.assert_called_once_with(t)
        QTest.mouseDClick(t.video.surface, Qt.MouseButton.RightButton)
        self.controller.toggle_tile_focus.assert_called_once()
        t.video.play.assert_not_called()
        t.video.stop.assert_not_called()
