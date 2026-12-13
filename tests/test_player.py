"""Run with python -m unittest discover -s tests -p test_player.py."""

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QCoreApplication, QEvent, QEventLoop, QTimer
from PySide6.QtMultimedia import QMediaPlayer
from PySide6.QtWidgets import QApplication
from player import VideoPlayer, _source_url


class PlayerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_decode_recording_reports_dimensions_and_eof(self):
        with tempfile.TemporaryDirectory() as dr:
            sample = Path(dr) / "sample.y4m"
            sample.write_bytes(
                b"YUV4MPEG2 W64 H48 F12:1 Ip A1:1 C420jpeg\n"
                + b"".join(
                    b"FRAME\n" + bytes([60 + i]) * 3072 + bytes([128]) * 1536 for i in range(10)
                )
            )
            widget = VideoPlayer()
            sizes, statuses = [], []
            widget.resolution_changed.connect(sizes.append)
            widget.status_changed.connect(statuses.append)
            loop = QEventLoop()
            widget.ended.connect(loop.quit)
            timer = QTimer()
            timer.setSingleShot(True)
            timer.timeout.connect(loop.quit)
            timer.start(7000)
            try:
                widget.play(sample.as_uri(), live=False)
                loop.exec()
                self.assertIn("64 × 48", sizes)
                self.assertIn("Reproduciendo", statuses)
                self.assertIn("Fin de grabación", statuses)
                self.assertFalse(widget._retry.isActive())
                self.assertIsNone(widget._audio)
                self.assertIsNone(widget._backend.audioOutput())
            finally:
                timer.stop()
                widget.stop()

    def test_switch_close_and_destroy_with_pending_media_events(self):
        from shiboken6 import isValid

        with tempfile.TemporaryDirectory() as dr:
            sample = Path(dr) / "sample.y4m"
            sample.write_bytes(
                b"YUV4MPEG2 W32 H32 F10:1 Ip A1:1 C420jpeg\n" + (b"FRAME\n" + b"\x80" * 1536) * 10
            )
            for i in range(4):
                player = VideoPlayer()
                player.play(sample.as_uri(), live=False)
                self.app.processEvents()
                player.stop()
                player.play(sample.as_uri(), live=False)
                if i % 2 == 0:
                    player.stop()
                player.deleteLater()
                QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
                self.app.processEvents()
                self.assertFalse(isValid(player))

    def test_audio_is_bound_on_demand_and_released_after_source(self):
        widget = VideoPlayer()
        self.assertIsNone(widget._audio)
        widget.set_muted(False)
        self.assertIsNone(widget._audio)  # No active stream yet.
        backend = MagicMock()
        widget._backend = backend
        widget._local_file = MagicMock()
        backend.audioOutput.return_value = None
        with patch("player.QAudioOutput") as audio:
            widget.set_muted(False)
            backend.setAudioOutput.assert_called_once_with(audio.return_value)
            backend.audioOutput.return_value = audio.return_value
            widget.set_muted(True)
            audio.return_value.setMuted.assert_called_with(True)
            backend.setAudioOutput.assert_called_once()
            backend.reset_mock()
            widget.stop()
            self.assertEqual(
                [call[0] for call in backend.method_calls],
                ["stop", "setSource", "audioOutput", "setAudioOutput", "setVideoOutput"],
            )
            self.assertTrue(backend.setSource.call_args.args[0].isEmpty())
            backend.setAudioOutput.assert_called_once_with(None)

    def test_live_sources_use_normal_speed_even_if_recording_speed_changes(self):
        p = VideoPlayer()
        self.addCleanup(p.close)
        backend = p._engine = MagicMock()
        p._local_file = MagicMock()
        p.set_playback_rate(4)
        p.play("rtsp://camera.invalid/recording", live=False)
        backend.setPlaybackRate.assert_called_with(4)
        p.play("rtsp://camera.invalid/live")
        backend.setPlaybackRate.assert_called_with(1)
        backend.setPlaybackRate.reset_mock()
        p.set_playback_rate(2)
        backend.setPlaybackRate.assert_not_called()
        p.play("rtsp://camera.invalid/recording", live=False)
        backend.setPlaybackRate.assert_called_once_with(2)

    def test_transient_bad_frame_recovers_without_closing_live_stream(self):
        widget = VideoPlayer()
        widget._source = _source_url("rtsp://camera.invalid/video")
        widget._backend = MagicMock()
        widget._local_file = MagicMock()
        statuses, sizes = [], []
        widget.status_changed.connect(statuses.append)
        widget.resolution_changed.connect(sizes.append)
        frame = MagicMock()
        frame.size.return_value.width.return_value = 1920
        frame.size.return_value.height.return_value = 1080
        err = QMediaPlayer.Error.FormatError
        widget._engine_error(err, "Invalid data found when processing input")
        widget._on_frame(frame)
        widget._engine_error(err, "Invalid data found when processing input")
        widget._on_frame(frame)
        self.assertEqual(statuses, ["Esperando el próximo cuadro…", "En vivo"] * 2)
        widget._backend.stop.assert_not_called()
        with patch("player.time.monotonic", side_effect=[100, 107, 109]):
            widget._engine_error(err, "Invalid data found when processing input")
            widget._watchdog()
            self.assertFalse(widget._retry.isActive())
            widget._watchdog()
            self.assertTrue(widget._retry.isActive())
        self.assertEqual(sizes, ["1920 × 1080", ""])
        widget.stop()

    def test_loaded_local_video_track_allows_time_for_first_keyframe(self):
        widget = VideoPlayer()
        widget.set_local_recovery(True)
        widget._source = _source_url("rtsp://camera.invalid/video")
        widget._backend = MagicMock()
        widget._local_file = MagicMock()
        widget._backend.hasVideo.return_value = True
        with patch("player.time.monotonic", return_value=10):
            widget._engine_status(QMediaPlayer.MediaStatus.LoadedMedia)
        self.assertTrue(widget._has_connected)
        self.assertFalse(widget._first_frame)
        with patch("player.time.monotonic", return_value=55):
            widget._watchdog()
        self.assertFalse(widget._retry.isActive())
        with patch("player.time.monotonic", return_value=72):
            widget._watchdog()
        self.assertTrue(widget._retry.isActive())
        widget.stop()

    def test_never_reconnect_unverified_source_or_unavailable_codec(self):
        for details in [
            "Invalid data found when processing input",
            "Generic error in an external library",
            "Error in the external library",
            "Cannot create codec,Decoder not found",
        ]:
            widget = VideoPlayer()
            widget._source = _source_url("rtsp://camera.invalid/video")
            widget._backend = MagicMock()
            widget._local_file = MagicMock()
            failures = []
            widget.failed.connect(lambda: failures.append(1))
            with patch("player.time.monotonic", return_value=100):
                widget._engine_error(QMediaPlayer.Error.FormatError, details)
            if not details.startswith("Cannot"):
                self.assertFalse(failures)
                with patch("player.time.monotonic", return_value=109):
                    widget._watchdog()
            self.assertEqual(failures, [1])
            self.assertFalse(widget._retry.isActive())
            self.assertTrue(widget._source.isEmpty())
            widget.stop()

    def test_recorded_rtsp_errors_are_specific_sanitized_and_do_not_retry(self):
        error = QMediaPlayer.Error
        for err, detail, expected in (
            (error.ResourceError, "RTSP/1.0 403 Forbidden", "permiso"),
            (error.AccessDeniedError, "Could not open file", "Acceso denegado"),
            (error.FormatError, "Could not open file", "si el equipo permite"),
            (error.ResourceError, "method PLAY failed: 457 Invalid Range", "no entregó el tramo"),
            (error.ResourceError, "404 Not Found", "no entregó el tramo"),
            (error.NetworkError, "Connection refused", "puerto"),
            (error.NetworkError, "Network error", "comunicación"),
            (error.ResourceError, "Connection timed out", "tiempo de espera"),
            (error.ResourceError, "461 Unsupported Transport", "no aceptó"),
            (error.FormatError, "Cannot create codec", "decodificador"),
        ):
            with self.subTest(err=err, detail=detail):
                p = VideoPlayer()
                p._live = False
                fake = "rtsp://forbidden:private@camera.invalid/404?code=private"
                p._source = _source_url(fake)
                p._backend = MagicMock()
                p._local_file = MagicMock()
                statuses, ended = [], []
                p.status_changed.connect(statuses.append)
                p.ended.connect(lambda: ended.append(True))
                p._engine_error(err, detail + " " + fake)
                p._engine_status(QMediaPlayer.MediaStatus.EndOfMedia)
                self.assertIn(expected, statuses[-1])
                self.assertNotIn("private", statuses[-1])
                self.assertNotIn("camera.invalid", statuses[-1])
                self.assertEqual(ended, [])
                self.assertFalse(p._retry.isActive())
                self.assertFalse(p._probe_timer.isActive())
                p.stop()

    def test_rtsp_empty_or_slow_archive_is_not_reported_as_finished(self):
        for eof, expected in [(True, "sin mostrar video"), (False, "tiempo de espera")]:
            p = VideoPlayer()
            p._live = False
            p._source = _source_url("rtsp://camera.invalid/archive")
            p._backend = MagicMock()
            p._local_file = MagicMock()
            statuses = []
            p.status_changed.connect(statuses.append)
            if eof:
                p._engine_status(QMediaPlayer.MediaStatus.EndOfMedia)
            else:
                p._last_frame = 10
                with patch("player.time.monotonic", return_value=50):
                    p._watchdog()
            self.assertIn(expected, statuses[-1])
            self.assertNotIn("Fin de grabación", statuses)
            p.stop()

    def test_offline_local_camera_only_retries_credentials_after_port_returns(self):
        player = VideoPlayer()
        player.set_local_recovery(True)
        player._source = _source_url("rtsp://192.0.2.77:8554/cam", "fixture", "fixture")
        player._backend = MagicMock()
        player._local_file = MagicMock()
        with patch("player.QTcpSocket") as socket, patch.object(player, "_connect") as play:
            player._engine_error(QMediaPlayer.Error.FormatError, "Could not open file")
            self.assertTrue(player._probing)
            player._probe_start()
            sock = socket.return_value
            sock.connectToHost.assert_called_once_with("192.0.2.77", 8554)
            sock.write.assert_not_called()
            self.assertEqual(player._probe_limit.interval(), 3000)
            player._probe_timeout()
            self.assertEqual(player._probe_timer.interval(), 5000)
            for i in range(8):
                player._probe_result(False)
            self.assertEqual(player._probe_timer.interval(), 30000)
            play.assert_not_called()
            player._probe_result(True)
            play.assert_called_once()
            self.assertFalse(player._probe_timer.isActive())
            self.assertFalse(player._probing)
            # If this new real attempt is rejected while port stays reachable,
            # do not send the credential again.
            player._backend = MagicMock()
            player._engine_error(QMediaPlayer.Error.ResourceError, "Cannot open")
            player._probe_result(True)
            self.assertTrue(player._source.isEmpty())
            play.assert_called_once()
        player.stop()

    def test_no_probe_on_auth_failure_remote_or_recording(self):
        for address, live, enabled, error, reason in [
            (
                "rtsp://192.0.2.77/cam",
                True,
                True,
                QMediaPlayer.Error.ResourceError,
                "401 Unauthorized",
            ),
            ("rtsp://192.0.2.77/cam", True, True, QMediaPlayer.Error.AccessDeniedError, ""),
            ("rtsp://8.8.8.8/cam", True, True, QMediaPlayer.Error.NetworkError, ""),
            ("https://camera.local/cam", True, True, QMediaPlayer.Error.NetworkError, ""),
            ("rtsp://camera.local/cam", True, False, QMediaPlayer.Error.NetworkError, ""),
            ("rtsp://camera.local/cam", False, True, QMediaPlayer.Error.NetworkError, ""),
        ]:
            player = VideoPlayer()
            player._source = _source_url(address)
            player._live = live
            player._backend = MagicMock()
            player._local_file = MagicMock()
            player.set_local_recovery(enabled)
            player._engine_error(error, reason)
            self.assertFalse(player._probe_timer.isActive(), address)
            self.assertTrue(player._source.isEmpty(), address)
            player.stop()

    def test_cancel_pending_tcp_probe_and_ignore_late_result(self):
        player = VideoPlayer()
        player._source = _source_url("rtsp://camera.local/test")
        player._backend = MagicMock()
        player._local_file = MagicMock()
        player.set_local_recovery(True)
        player._engine_error(QMediaPlayer.Error.NetworkError, "Offline")
        with patch("player.QTcpSocket") as socket, patch.object(player, "_connect") as connect:
            player._probe_start()
            self.assertTrue(player._probe_limit.isActive())
            player.stop()
            socket.return_value.abort.assert_called_once()
            self.assertFalse(player._probe_limit.isActive())
            self.assertFalse(player._probe_timer.isActive())
            player._probe_result(True)
            connect.assert_not_called()

    def test_secrets_url_validation(self):
        url = _source_url("rtsp://camera.invalid/video", "test", "p@ss:/?")
        self.assertEqual(url.host(), "camera.invalid")
        self.assertEqual(url.password(), "p@ss:/?")
        for address in ("file:///tmp/foo", "file://elsewhere/video", "concat:abc", "https:///abc"):
            with self.assertRaises(ValueError):
                _source_url(address)

    def test_retry_cancel_and_external_refresh(self):
        player = VideoPlayer()
        player._source = _source_url("rtsp://camera.invalid/video")
        player._failed("Acceso no verificado")
        self.assertFalse(player._retry.isActive())
        player._source = _source_url("rtsp://camera.invalid/video")
        player._has_connected = True
        player._failed("Prueba")
        self.assertEqual(player._retry.interval(), 2000)
        player._retry.stop()
        player._failed("Prueba")
        self.assertEqual(player._retry.interval(), 4000)
        player._retry.stop()
        for i in range(9):
            player._failed("Prueba")
            self.assertLessEqual(player._retry.interval(), 30000)
            player._retry.stop()
        refreshed = []
        player.set_external_retry(True)
        player.retry_requested.connect(lambda: refreshed.append(1))
        player._retry_now()
        self.assertEqual(refreshed, [1])
        player.stop()
        player._retry_now()
        self.assertEqual(refreshed, [1])
        self.assertFalse(player._retry.isActive())


if __name__ == "__main__":
    unittest.main()
