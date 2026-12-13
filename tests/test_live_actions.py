"""Camera shortcuts and shared menus, without opening network connections."""

import os
import unittest
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QCheckBox, QComboBox
from app import Tile


class LiveActionsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qt = QApplication.instance() or QApplication([])

    def make_tile(self, kind="local", profile=0):
        cam = dict(id="example", name="Cámara de prueba", kind=kind, quality=profile, channel=1)
        window = Mock()
        tile = Tile(window, cam)
        self.addCleanup(tile.deleteLater)
        self.addCleanup(tile.close)
        tile.resize(610, 280)
        tile.show()
        self.qt.processEvents()
        return tile, cam, window

    def test_camera_actions_have_keyboard_focus_and_shortcuts_keep_channel_identity(self):
        t, cam, win = self.make_tile()
        self.assertFalse(t.findChildren(QComboBox))
        self.assertFalse(t.findChildren(QCheckBox))
        for btn in (t.switch, t.options_button, t.history_button, t.photo_button):
            self.assertTrue(btn.isVisible())
            self.assertEqual(btn.focusPolicy(), Qt.FocusPolicy.StrongFocus)
            self.assertIn(cam["name"], btn.accessibleName())
            self.assertFalse(btn.icon().isNull())
        QTest.keyClick(t.history_button, Qt.Key.Key_Space)
        win.open_camera_history.assert_called_once_with(cam)
        self.assertEqual(t.switch.text(), "Ver")
        t._set_switch("Detener", "stop")
        self.assertIn("Detener", t.switch.accessibleName())

    def test_menu_tracks_actual_audio_and_profile_and_only_reconnects_on_profile_change(self):
        t, _, win = self.make_tile(profile=4)
        self.assertIs(t.options_button.menu(), t.compact_button.menu())
        t.running = True
        with patch.object(t, "connect_video") as play, patch.object(t.video, "set_muted") as mute:
            for _ in range(3):
                t._build_menu()
                actions = {a.text(): a for a in t.options_button.menu().actions()}
                self.assertIn("Resolución…", actions)
                self.assertIn("Editar acceso…", actions)
            self.assertNotIn("Detener", actions)
            menu = actions["Perfil de video"].menu()
            self.assertEqual([a.data() for a in menu.actions() if a.isChecked()], [4])
            menu.actions()[-1].trigger()
            play.assert_not_called()
            win.persist.assert_not_called()
            menu.actions()[1].trigger()
            self.assertEqual(t.quality.currentData(), 1)
            play.assert_called_once_with()
            win.persist.assert_called_once_with()
            actions["Audio"].trigger()
            mute.assert_called_once_with(False)
            t._build_menu()
            self.assertTrue(t.audio.isChecked())
            self.assertTrue([a for a in menu.actions() if a.data() == 1][0].isChecked())

    def test_narrow_fullscreen_offers_recordings_in_menu_and_preserves_gallery(self):
        t, cam, win = self.make_tile()
        t.set_presentation(True, True)
        t.resize(190, 140)
        self.qt.processEvents()
        self.assertTrue(t.compact_photos.isVisible())
        self.assertFalse(t.compact_history.isVisible())
        t._build_menu()
        action = next(a for a in t.compact_menu.actions() if a.text() == "Grabaciones")
        action.trigger()
        win.open_camera_history.assert_called_once_with(cam)
        t.resize(610, 280)
        self.qt.processEvents()
        self.assertTrue(t.compact_history.isVisible())
        t.compact_history.click()
        self.assertEqual(win.open_camera_history.call_count, 2)

    def test_cloud_hides_local_actions_and_menu_only_offers_supported_controls(self):
        t, _, _ = self.make_tile("cloud")
        self.assertFalse(t.history_button.isVisible())
        self.assertFalse(t.photo_button.isVisible())
        self.assertTrue(t.switch.isVisible())
        t._build_menu()
        self.assertEqual([a.text() for a in t.compact_menu.actions()], ["Perfil de video", "Audio"])
