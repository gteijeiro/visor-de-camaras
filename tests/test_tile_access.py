"""Local authentication states in the live monitor. Nothing is sent to a camera."""

import os
import unittest
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtWidgets import QApplication

from app import Tile


class TileAccessTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.window = Mock()
        self.cam = dict(
            id="test-camera",
            name="Prueba",
            kind="local",
            host="cam.invalid",
            port=554,
            channel=1,
            username="test-user",
        )
        self.tile = Tile(self.window, self.cam)
        self.tile.video.play = Mock()

    def tearDown(self):
        self.tile.halt()
        self.tile.close()
        self.tile.deleteLater()

    @patch("app.get_secret", return_value="")
    def test_empty_password_suppresses_play_and_opens_just_this_camera(self, read_key):
        self.tile.connect_video()
        read_key.assert_called_once_with("camera.test-camera")
        self.tile.video.play.assert_not_called()
        self.assertFalse(self.tile.running)
        self.assertIn("Falta la clave", self.tile.state.text())
        self.assertTrue(self.tile.switch.isHidden())
        self.assertEqual(self.tile.edit_access.text(), "Ingresar clave")
        self.assertFalse(self.tile.edit_access.isHidden())
        self.tile.edit_access.click()
        self.window.form.assert_called_once_with(self.cam)

    @patch("app.get_secret", return_value="fixture")
    def test_play_failure_keeps_retry_and_access_editor(self, _):
        self.tile.connect_video()
        self.tile.video.play.assert_called_once()
        self.assertTrue(self.tile.running)
        self.tile.video.status_changed.emit("Acceso denegado.")
        self.tile.video.failed.emit()
        self.assertFalse(self.tile.running)
        self.assertEqual(self.tile.switch.text(), "Reintentar")
        self.assertFalse(self.tile.edit_access.isHidden())
        self.assertEqual(self.tile.state.text(), "Acceso denegado.")
        self.tile.switch.click()
        self.assertEqual(self.tile.video.play.call_count, 2)
        self.assertTrue(self.tile.edit_access.isHidden())

    @patch("app.get_secret", side_effect=RuntimeError("Llavero bloqueado"))
    def test_vault_error_is_not_reported_as_missing_password(self, _):
        self.tile.connect_video()
        self.tile.video.play.assert_not_called()
        self.assertEqual(self.tile.state.text(), "Llavero bloqueado")
        self.assertFalse(self.tile.edit_access.isHidden())
        self.assertFalse(self.tile.running)

    @patch("app.get_secret")
    def test_anonymous_camera_does_not_need_vault(self, read_key):
        self.cam["username"] = ""
        self.tile.connect_video()
        read_key.assert_not_called()
        self.tile.video.play.assert_called_once()
        self.assertEqual(self.tile.video.play.call_args.kwargs, {"username": "", "password": ""})
