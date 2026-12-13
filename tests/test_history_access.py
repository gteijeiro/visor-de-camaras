import os
import unittest
from datetime import datetime, timedelta
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtWidgets import QApplication
from app import History
from local_records import Recording
from recording_probe import ReplayInspection


class HistoryAccessTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.cam = dict(
            kind="local", id="one", channel=1, port=554, host="camera.invalid", username="test"
        )
        self.widget = History(Mock())
        self.widget.player.play = Mock()
        self.start = datetime(2025, 1, 1, 12)
        self.end = self.start + timedelta(minutes=1)
        self.clip = Recording(self.start, self.end, (), (), "/mnt/sd/clip.dav")

    def tearDown(self):
        self.widget.close()
        self.widget.deleteLater()

    def test_retries_interval_only_when_device_rejects_file_reference(self):
        def immediate(owner, fn, done, error):
            done(fn())

        with (
            patch("app.get_secret", return_value="fixture"),
            patch("app.work", side_effect=immediate),
            patch(
                "app.inspect_replay",
                side_effect=[
                    ReplayInspection(404, "not_found", "Tramo no encontrado"),
                    ReplayInspection(200, "ready", "Listo"),
                ],
            ) as probe,
        ):
            self.widget.play_span(self.cam, self.start, self.end, self.clip)
        self.assertIn("//mnt/sd/clip.dav", probe.call_args_list[0].args[2])
        self.assertIn("/cam/playback?", probe.call_args_list[1].args[2])
        self.assertEqual(self.widget.player.play.call_args.args[0], probe.call_args_list[1].args[2])

    def test_denied_does_not_repeat_authentication(self):
        with (
            patch("app.get_secret", return_value="fixture"),
            patch("app.work", side_effect=lambda owner, fn, done, error: done(fn())),
            patch(
                "app.inspect_replay",
                return_value=ReplayInspection(403, "denied", "Permiso rechazado"),
            ) as probe,
        ):
            self.widget.play_span(self.cam, self.start, self.end, self.clip)
        probe.assert_called_once()
        self.widget.player.play.assert_not_called()
        self.assertIn("Permiso rechazado", self.widget.status.text())

    def test_stop_cancels_a_pending_result(self):
        with patch("app.get_secret", return_value="fixture"), patch("app.work") as work:
            self.widget.play_span(self.cam, self.start, self.end)
        self.widget.stop_recording()
        work.call_args.args[2]((ReplayInspection(200, "ready", "Listo"), "rtsp://camera.invalid/"))
        self.widget.player.play.assert_not_called()
