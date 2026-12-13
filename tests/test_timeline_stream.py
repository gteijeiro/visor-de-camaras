"""Verify fast SD playback through the same History controls as an actual camera."""
from datetime import datetime, timedelta
import os
from threading import Event, Lock
from pathlib import Path
import unittest
from unittest.mock import MagicMock, Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QDate
from PySide6.QtWidgets import QApplication

from app import History
from sd_archive import SDClip
from timeline_stream import TimelineStream


class HistoryStreamTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qt = QApplication.instance() or QApplication([])

    def setUp(self):
        self.history = h = History(Mock())
        self.addCleanup(h.deleteLater)
        self.addCleanup(h.close)
        self.secret = self.enterContext(patch("app.get_secret", return_value="fixture"))
        self.network = self.enterContext(patch("app.work"))
        self.cam = dict(kind="local", id="test", name="Test", host="camera.invalid", channel=1)
        self.begin = datetime(2026, 12, 10, 12)
        self.end = self.begin + timedelta(seconds=45)
        self.later = self.end + timedelta(minutes=3)
        h.camera.addItem("Test", self.cam)
        h.archive_method.setCurrentIndex(h.archive_method.findData("sd"))
        h.day_archive.date.setDate(QDate(self.begin.date()))
        h.day_archive.rows = [SDClip(self.begin, self.end, "Continua"),
                              SDClip(self.later, self.later + timedelta(seconds=40), "Movimiento")]
        h.player.play = Mock()
        self.opened = []
        self.enterContext(patch("app.TimelineStream", side_effect=self.new_stream))

    def new_stream(self, cam, password, start, end, rate, lock, catalog):
        stream = TimelineStream.__new__(TimelineStream)
        stream.start, stream.end = start, end
        stream.error = stream.first_pts = None
        stream.opened = stream.closing = False
        stream.frames = stream.elapsed_ms = 0
        stream.complete = Event()
        stream.close = Mock()
        stream.ready_url = Mock(return_value="http://127.0.0.1:33000/example.dav")
        self.opened.append((start, end, rate, stream))
        return stream

    def seek(self, rate=4):
        self.history.playback_speed.setCurrentText(f"{rate}×")
        self.history.play_on_timeline(self.begin, self.begin + timedelta(seconds=12))

    def frames(self, *seconds):
        for seconds_into_file in seconds:
            frame = Mock()
            frame.isValid.return_value = True
            frame.width.return_value, frame.height.return_value = 32, 16
            frame.startTime.return_value = (63 + seconds_into_file) * 1_000_000
            self.history._recording_frame(frame)

    def test_camera_receives_rate_and_changes_at_the_displayed_frame(self):
        self.seek(4)
        h = self.history
        self.assertEqual(self.opened[-1][:3], (self.begin, self.end, 4))
        h._poll_stream()
        h.player.play.assert_called_once_with(h._native.ready_url(), live=False)
        self.frames(0, 11)
        h.player.position_changed.emit(0)
        self.assertEqual(h._cursor_second, self.begin + timedelta(seconds=11))
        first = h._native
        h.playback_speed.setCurrentText("2×")
        first.close.assert_called_once()
        self.assertEqual(self.opened[-1][:3], (self.begin + timedelta(seconds=11), self.end, 2))
        self.secret.assert_called_once()
        h.playback_speed.setCurrentText("1×")
        self.assertIsNone(h._native)
        self.assertEqual(h._current_fetch.start, self.begin + timedelta(seconds=11))

    def test_speed_change_from_an_ordinary_selection_uses_current_point(self):
        self.seek(1)
        h = self.history
        self.assertIsNone(h._native)
        req = h._current_fetch
        h._timeline_span = (self.begin, self.begin + timedelta(seconds=12), True)
        h.follow_timeline(7600)
        h.playback_speed.setCurrentText("4×")
        self.assertTrue(req.cancelled.is_set())
        self.assertEqual(self.opened[-1][0], self.begin + timedelta(seconds=7))

    def test_partial_eof_uses_existing_download_path_from_last_observed_second(self):
        self.seek()
        h = self.history
        stream = h._native
        stream.complete.set()
        h._poll_stream()
        self.frames(0, 16)
        h.player.ended.emit()
        self.qt.processEvents()
        self.assertIsNone(h._native)
        req = h._current_fetch
        self.assertEqual(req.start, self.begin + timedelta(seconds=16))
        self.assertLessEqual(req.end, self.end)
        self.assertEqual(len(self.opened), 1)
        stream.close.assert_called_once()

    def test_contiguous_files_share_a_single_session_and_do_not_cross_holes(self):
        h = self.history
        h.day_archive.rows.extend([
            SDClip(self.end, self.end + timedelta(seconds=10), "Continua"),
            SDClip(self.end + timedelta(seconds=8), self.end + timedelta(seconds=22), "Movimiento"),
            SDClip(self.end + timedelta(seconds=23), self.later, "Continua"),
        ])
        self.seek()
        self.assertEqual(self.opened[-1][1], self.end + timedelta(seconds=22))

    def test_compatibility_stops_at_file_boundary_then_restarts_native_replay(self):
        h = self.history
        h.day_archive.rows.append(SDClip(self.end, self.end + timedelta(minutes=1), "Continua"))
        self.seek()
        h._poll_stream()
        h._native.complete.set()
        self.frames(0, 42)
        h.player.failed.emit()
        self.qt.processEvents()
        self.assertIsNone(h._native)
        self.assertEqual(h._compat_until, self.end)
        tail = h._current_fetch
        self.assertEqual(tail.start, self.end - timedelta(seconds=3))
        self.assertEqual(tail.end, self.end)
        h._current_fetch = None
        tail.deposit(Mock(path=Path("/unused/clip.dav")))
        h._play_prepared(tail)
        self.assertIsNone(h._next_fetch)
        h.player.has_frames = Mock(return_value=True)
        h.player.ended.emit()
        h.player.ended.emit()
        self.qt.processEvents()
        self.assertIsNone(h._compat_until)
        self.assertEqual(len(self.opened), 2)
        self.assertEqual(self.opened[-1][:3], (self.end, self.end + timedelta(minutes=1), 4))
        self.secret.assert_called_once()

    def test_native_session_that_stops_exactly_at_rotation_reopens_at_the_next_file(self):
        h = self.history
        h.day_archive.rows.append(SDClip(self.end, self.end + timedelta(minutes=1), "Continua"))
        self.seek()
        h._poll_stream()
        h._native.complete.set()
        self.frames(0, 45)
        h.player.ended.emit()
        self.qt.processEvents()
        self.assertIsNone(h._current_fetch)
        self.assertEqual(self.opened[-1][:3], (self.end, self.end + timedelta(minutes=1), 4))

    def test_finished_file_skips_gap_and_opens_next_recording(self):
        self.seek()
        h = self.history
        h._poll_stream()
        h._native.complete.set()
        self.frames(0, 44)
        h.player.ended.emit()
        h.player.ended.emit()
        self.qt.processEvents()
        self.assertEqual(len(self.opened), 2)
        self.assertEqual(self.opened[-1][0], self.later)
        self.assertFalse(h.gap_notice.isHidden())

    def test_qt_error_at_end_of_complete_stream_advances_to_next_file(self):
        self.seek()
        h = self.history
        h._poll_stream()
        h._native.complete.set()
        self.frames(0, 44)
        h.player.failed.emit()
        self.qt.processEvents()
        self.assertEqual(len(self.opened), 2)
        self.assertEqual(self.opened[-1][0], self.later)
        self.assertIsNone(h._current_fetch)

    def test_qt_error_without_enough_decoded_video_returns_to_last_frame(self):
        self.seek()
        h = self.history
        h._poll_stream()
        h._native.complete.set()
        self.frames(0, 7)
        h.player.failed.emit()
        self.qt.processEvents()
        self.assertIsNone(h._native)
        self.assertEqual(h._current_fetch.start, self.begin + timedelta(seconds=7))

    def test_unsupported_falls_back_but_denied_never_retries_credential(self):
        h = self.history
        self.seek()
        h._native.error = ("unsupported", "Sin soporte.")
        h._poll_stream()
        self.qt.processEvents()
        self.assertIsNotNone(h._current_fetch)
        self.seek()
        self.assertIsNone(h._native)
        self.assertEqual(len(self.opened), 1)
        self.seek(2)
        old = h._native
        old.error = ("auth", "Acceso rechazado.")
        self.network.reset_mock()
        h._poll_stream()
        self.qt.processEvents()
        self.assertEqual(h.status.text(), "Acceso rechazado.")
        self.network.assert_not_called()
        self.assertIsNone(h._current_fetch)

    def test_stop_during_queued_failure_never_reopens_selection(self):
        h = self.history
        self.seek()
        stream = h._native
        h.player.failed.emit()
        h.stop_recording()
        self.qt.processEvents()
        stream.close.assert_called_once()
        self.assertIsNone(h._native)
        self.assertIsNone(h._current_fetch)
        self.assertFalse(h._stream_timer.isActive())


class StreamLifetimeTests(unittest.TestCase):
    def test_cancel_releases_listener_and_worker_before_fallback_uses_camera(self):
        running, left = Event(), Event()
        lease, bridge = Mock(), Mock()

        def transfer(*, cancelled):
            running.set()
            self.assertTrue(left.wait(2))
            self.assertTrue(cancelled())

        lease.transfer.side_effect = transfer
        bridge.close.side_effect = left.set
        cam_lock = Lock()
        with patch("timeline_stream.ProgressiveReplay", return_value=bridge), \
                patch("timeline_stream.prepare_stream", return_value=lease):
            start = datetime(2026, 1, 1)
            stream = TimelineStream({}, "test", start, start + timedelta(hours=1), 4, cam_lock, None)
            try:
                self.assertTrue(running.wait(2))
                self.assertEqual(stream.end - start, timedelta(minutes=10))
                self.assertFalse(cam_lock.acquire(blocking=False))
            finally:
                stream.close()
                stream._thread.join(2)
            self.assertFalse(stream._thread.is_alive())
            lease.close.assert_called_once()
            bridge.finish.assert_not_called()

    def test_success_keeps_file_until_decoder_stops_and_releases_camera_lock(self):
        lease, bridge = Mock(), Mock()
        lease.path = Path("/unused/complete.dav")
        ready = Event()
        bridge.finish.side_effect = ready.set
        cam_lock = Lock()
        catalog = Mock()
        priority = catalog.media_priority.return_value = MagicMock()
        with patch("timeline_stream.ProgressiveReplay", return_value=bridge), \
                patch("timeline_stream.prepare_stream", return_value=lease):
            start = datetime(2026, 1, 1)
            stream = TimelineStream({}, "test", start, start + timedelta(seconds=30), 2, cam_lock, catalog)
            try:
                self.assertTrue(ready.wait(2))
                with cam_lock:
                    self.assertTrue(stream.complete.is_set())
                    self.assertEqual(stream.ready_url(), lease.path.as_uri())
                    priority.__exit__.assert_called_once()
                lease.close.assert_not_called()
            finally:
                stream.close()
                stream._thread.join(2)
            lease.close.assert_called_once()


if __name__ == "__main__":
    unittest.main()
