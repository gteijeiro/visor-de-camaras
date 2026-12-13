from datetime import datetime, timedelta
import os
from pathlib import Path
import unittest
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import QDate
from PySide6.QtWidgets import QApplication
from app import History
from sd_archive import SDArchiveError, SDClip


class HistoryPrefetchTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.h = History(Mock())
        self.h.player.play = Mock()
        self.h.player.play_next_local = Mock(
            side_effect=lambda url: self.h.player.play(url, live=False, continuous_local=True)
        )
        self.h.player.stop = Mock()
        self.h.player.has_frames = Mock(return_value=True)
        self.s = datetime(2026, 1, 2, 12)
        self.a = self.s + timedelta(seconds=12)
        self.b = self.a + timedelta(seconds=24)
        self.c = self.b + timedelta(seconds=24)
        self.next = {self.a: (self.a, self.b), self.b: (self.b, self.c)}
        self.h.day_archive.next_span = Mock(side_effect=lambda after, rate: self.next.get(after))
        self.cam = dict(kind="local", id="test")
        self.jobs = []
        self.leases = []
        self.enterContext(patch("app.get_secret", return_value="fixture"))
        self.enterContext(
            patch(
                "app.work",
                side_effect=lambda owner, fn, done, fail: self.jobs.append((fn, done, fail)),
            )
        )
        self.fetch = self.enterContext(patch("app.fetch_clip", side_effect=self.new_lease))

    def new_lease(self, *a, **kw):
        self.assertFalse(kw["cancelled"]())
        lease = Mock(path=Path("/mock") / f"{len(self.leases)}.dav")
        self.leases.append(lease)
        return lease

    def tearDown(self):
        self.h.close()
        self.h.deleteLater()

    def finish(self, index):
        fn, done, _ = self.jobs[index]
        result = fn()
        done(result)
        return result

    def fail_transfer(self, index, code):
        run, _, failed = self.jobs[index]
        self.fetch.side_effect = SDArchiveError("Falló la transferencia.", code=code)
        try:
            with self.assertRaises(SDArchiveError) as raised:
                run()
            failed(str(raised.exception))
        finally:
            self.fetch.side_effect = self.new_lease

    def play(self, advance=True):
        self.h.play_sd(self.cam, self.s, self.a, timeline=True, advance=advance)
        self.assertEqual(len(self.jobs), 1)
        return self.finish(0)

    def test_ready_head_starts_one_reserve_and_handoff_uses_existing_requests(self):
        current = self.play()
        self.assertEqual(len(self.jobs), 2)
        future = self.finish(1)
        self.assertEqual(self.h.player.play.call_count, 1)
        self.assertEqual(len(self.jobs), 3)
        self.h.player.ended.emit()
        self.h.player.ended.emit()
        self.app.processEvents()
        self.assertEqual(self.h.player.play.call_count, 2)
        self.assertEqual(len(self.jobs), 3)
        self.assertIs(self.h._clip, future)
        current.close.assert_called_once()
        self.assertEqual(self.fetch.call_args_list[1].args[-2:], (self.a, self.b))
        self.h.stop_recording()
        future.close.assert_called_once()

    def test_fin_waits_for_the_same_inflight_request(self):
        self.play()
        self.h.continue_timeline()
        self.assertIn("Esperando", self.h.status.text())
        self.assertEqual(self.h.player.stop.call_count, 1)  # only the initial selection reset
        self.leases[0].close.assert_not_called()
        self.assertEqual(len(self.jobs), 2)
        self.finish(1)
        self.assertEqual(len(self.jobs), 3)
        self.assertEqual(self.h.player.play.call_count, 2)
        self.assertEqual(self.fetch.call_count, 2)
        self.assertEqual(self.h.player.stop.call_count, 1)
        self.h.player.play_next_local.assert_called_once()

    def test_speed_changes_preserve_pending_and_ready_files_and_resize_new_transfers(self):
        archive = self.h.day_archive
        del archive.next_span  # use the actual file boundaries and rate-dependent cuts
        archive.date.setDate(QDate(self.s.date()))
        archive.rows = [SDClip(self.s, self.s + timedelta(minutes=5), "Continua")]

        def seconds(request):
            return int((request.end - request.start).total_seconds())

        self.play()
        pending = self.h._next_fetch
        self.assertEqual(seconds(pending), 12)
        self.h.playback_speed.setCurrentText("4×")
        self.h.continue_timeline()
        self.assertTrue(pending.waiting)
        self.assertIs(self.h._next_fetch, pending)
        second_file = self.finish(1)
        self.assertIs(self.h._clip, second_file)
        third = self.h._next_fetch
        self.assertEqual(seconds(third), 48)
        third_file = self.finish(2)
        fourth = self.h._reserve_fetch
        self.assertEqual(seconds(fourth), 48)

        self.h.playback_speed.setCurrentText("2×")
        self.h.continue_timeline()
        self.app.processEvents()
        self.assertIs(self.h._clip, third_file)
        self.assertIs(self.h._next_fetch, fourth)
        self.finish(3)
        fifth = self.h._reserve_fetch
        self.assertEqual(seconds(fifth), 24)
        self.assertEqual(fifth.start, fourth.end)
        self.assertEqual(self.h.player.play_next_local.call_count, 2)
        self.assertEqual(len(self.jobs), 5)

    def test_new_transfers_follow_the_last_successful_download_speed(self):
        archive = self.h.day_archive
        del archive.next_span
        archive.date.setDate(QDate(self.s.date()))
        archive.rows = [SDClip(self.s, self.s + timedelta(minutes=5), "Continua")]
        self.h.playback_speed.setCurrentText("4×")

        # Each pair times fetch_clip alone. Inter-transfer and GUI time is excluded.
        times = [0, 12, 100, 104, 200, 205, 300, 349]
        with patch("app.monotonic", side_effect=times):
            self.play()
            self.assertEqual(self.h._next_fetch.chunk_factor, 1)     # 12 s in 12 s
            self.finish(1)
            self.assertEqual(self.h._reserve_fetch.chunk_factor, 2)  # 12 s in 4 s
            self.h.continue_timeline()
            self.app.processEvents()
            self.finish(2)
            self.assertEqual(self.h._reserve_fetch.chunk_factor, 4)  # 24 s in 5 s
            self.h.continue_timeline()
            self.app.processEvents()
            self.finish(3)
            self.assertEqual(self.h._reserve_fetch.chunk_factor, 1)  # 48 s in 49 s

    def test_end_of_catalog_stops_sequence(self):
        self.next.clear()
        self.play()
        self.h.continue_timeline()
        self.assertEqual(len(self.jobs), 1)
        self.assertEqual(self.h.player.play.call_count, 1)

    def test_pending_ended_callback_and_ready_lease_cleaned_on_stop(self):
        current = self.play()
        standby = self.finish(1)
        self.h.continue_timeline()
        self.h.stop_recording()
        self.app.processEvents()
        current.close.assert_called_once()
        standby.close.assert_called_once()
        self.assertEqual(self.h.player.play.call_count, 1)
        self.assertEqual(len(self.jobs), 3)
        self.assertIsNone(self.jobs[2][0]())  # cancelled before the reserve worker started
        self.assertEqual(self.fetch.call_count, 2)

    def test_close_after_worker_completion_before_ui_notification(self):
        current = self.play()
        fn, done, _ = self.jobs[1]
        standby = fn()
        self.h.close()
        standby.close.assert_called_once()
        current.close.assert_called_once()
        done(standby)
        standby.close.assert_called_once()
        self.assertEqual(self.h.player.play.call_count, 1)

    def test_file_selection_disables_prefetch_and_decoder_failure_cancels(self):
        first = self.play(advance=False)
        self.assertEqual(len(self.jobs), 1)
        self.h.play_sd(self.cam, self.s, self.a, timeline=True, advance=True)
        first.close.assert_called_once()
        second = self.finish(1)
        future = self.finish(2)
        self.h.player.failed.emit()
        future.close.assert_called_once()
        self.app.processEvents()
        second.close.assert_called_once()
        self.h.continue_timeline()
        self.assertEqual(self.h.player.play.call_count, 2)

    def test_background_error_leaves_current_playing_until_boundary(self):
        current = self.play()
        self.jobs[1][2]("No se pudo obtener el siguiente tramo.")
        self.assertIs(self.h._clip, current)
        current.close.assert_not_called()
        self.h.continue_timeline()
        self.app.processEvents()
        current.close.assert_not_called()
        self.assertIs(self.h._clip, current)
        self.assertIn("siguiente tramo", self.h.status.text())
        self.assertIn("último cuadro", self.h.status.text())
        self.assertEqual(self.h.player.play.call_count, 1)
        self.assertIsNone(self.h._sd_source)
        self.h.stop_recording()
        current.close.assert_called_once()

    def test_transient_request_before_first_frame_retries_after_playback(self):
        first = self.play()
        request = self.h._next_fetch
        self.h.player.has_frames.return_value = False
        self.fail_transfer(1, "timeout")
        self.assertIsNone(request.retry_timer)
        self.h.player.has_frames.return_value = True
        self.h.continue_timeline()
        self.app.processEvents()
        self.assertEqual(request.retry_timer.interval(), 1000)
        self.assertIn("Reintentando", self.h.status.text())
        request.retry_timer.timeout.emit()
        next_clip = self.finish(2)
        first.close.assert_called_once()
        self.assertIs(self.h._clip, next_clip)
        self.h.player.play_next_local.assert_called_once()
        self.assertEqual(len(self.jobs), 4)  # following segment is already preparing

    def test_transient_retries_twice_at_most_and_retains_last_displayed_frame(self):
        first = self.play()
        request = self.h._next_fetch
        self.fail_transfer(1, "connect")
        self.assertEqual(request.retry_timer.interval(), 1000)
        self.h.continue_timeline()
        request.retry_timer.timeout.emit()
        self.fail_transfer(2, "timeout")
        self.assertEqual(request.retry_timer.interval(), 2000)
        request.retry_timer.timeout.emit()
        self.fail_transfer(3, "connect")
        self.assertEqual(request.retries, 2)
        self.assertEqual(len(self.jobs), 4)
        self.assertIsNone(self.h._next_fetch)
        self.h.player.play_next_local.assert_not_called()
        self.assertIs(self.h._clip, first)
        self.assertIn("último cuadro", self.h.status.text())
        first.close.assert_not_called()
        self.h.close()
        first.close.assert_called_once()

    def test_stop_or_new_selection_prevents_pending_retry(self):
        for stop in (True, False):
            with self.subTest(stop=stop):
                self.jobs.clear()
                first = self.play()
                request = self.h._next_fetch
                self.fail_transfer(1, "connect")
                timer = request.retry_timer
                self.assertTrue(timer.isActive())
                if stop:
                    self.h.stop_recording()
                else:
                    self.h.play_sd(self.cam, self.b, self.c, timeline=True)
                count = len(self.jobs)
                self.assertFalse(timer.isActive())
                timer.timeout.emit()
                self.assertEqual(len(self.jobs), count)
                self.assertIsNone(request.retry_timer)
                first.close.assert_called_once()

    def test_other_errors_and_initial_transfer_never_retry(self):
        for code in ("auth", "denied", "unsupported", None):
            with self.subTest(code=code):
                self.jobs.clear()
                self.play()
                request = self.h._next_fetch
                self.fail_transfer(1, code)
                self.h.continue_timeline()
                self.app.processEvents()
                self.assertIsNone(request.retry_timer)
                self.assertEqual(len(self.jobs), 2)
                self.h.stop_recording()
        self.jobs.clear()
        self.h.play_sd(self.cam, self.s, self.a, timeline=True)
        self.fail_transfer(0, "timeout")
        self.assertEqual(len(self.jobs), 1)
        self.assertIsNone(self.h._clip)

    def test_changed_catalog_while_waiting_does_not_jump_a_gap(self):
        self.play()
        self.h.continue_timeline()
        del self.next[self.a]
        future = self.finish(1)
        future.close.assert_called_once()
        self.assertEqual(self.h.player.play.call_count, 1)
        self.assertEqual(len(self.jobs), 2)

    def test_hiding_history_cancels_running_prefetch_and_releases_playing_clip(self):
        self.h.show()
        self.app.processEvents()
        current = self.play()
        standby = self.finish(1)
        self.h.hide()
        self.app.processEvents()
        current.close.assert_called_once()
        standby.close.assert_called_once()
        self.h.continue_timeline()
        self.assertEqual(self.h.player.play.call_count, 1)

    def test_three_sections_cross_gap_request_only_recorded_times_and_report_jump(self):
        offset = self.a + timedelta(minutes=5)
        middle_end = offset + timedelta(seconds=24)
        finished = middle_end + timedelta(seconds=17)
        self.next.clear()
        self.next.update({self.a: (offset, middle_end), middle_end: (middle_end, finished)})
        self.h.day_archive.track.set_cursor = Mock()
        one = self.play()
        two = self.finish(1)
        self.h.player.ended.emit()
        self.h.player.ended.emit()
        self.app.processEvents()
        one.close.assert_called_once()
        self.assertEqual(self.h._cursor_second, offset)
        self.assertIn(offset.strftime("%H:%M:%S"), self.h.gap_notice.text())
        self.assertFalse(self.h.gap_notice.isHidden())
        self.h.continue_timeline()
        three = self.finish(2)
        two.close.assert_called_once()
        self.assertEqual(self.h._cursor_second, middle_end)
        self.assertTrue(self.h.gap_notice.isHidden())
        self.h.player.ended.emit()
        self.app.processEvents()
        self.assertEqual(
            [call.args[-2:] for call in self.fetch.call_args_list],
            [(self.s, self.a), (offset, middle_end), (middle_end, finished)],
        )
        self.assertEqual(self.h.player.play.call_count, 3)
        self.assertFalse(
            any(
                self.a < call.args[0] < offset
                for call in self.h.day_archive.track.set_cursor.call_args_list
                if call.args[0]
            )
        )
        self.h.stop_recording()
        three.close.assert_called_once()

    def test_invalid_next_range_or_other_day_never_downloaded(self):
        for span in [
            (self.s, self.a),
            (self.a, self.a),
            (self.s + timedelta(days=1), self.a + timedelta(days=1)),
        ]:
            with self.subTest(span=span):
                self.h.stop_recording()
                self.jobs.clear()
                self.next[self.a] = span
                self.play()
                self.h.continue_timeline()
                self.assertEqual(len(self.jobs), 1)

    def test_real_qt_eof_advances_across_gap_without_duplicate_downloads(self):
        import tempfile
        from PySide6.QtCore import QEventLoop, QTimer

        del (
            self.h.player.play,
            self.h.player.play_next_local,
            self.h.player.stop,
            self.h.player.has_frames,
        )
        after_gap = self.a + timedelta(minutes=1)
        mid = after_gap + timedelta(seconds=24)
        end = mid + timedelta(seconds=24)
        self.next.clear()
        self.next.update({self.a: (after_gap, mid), mid: (mid, end)})
        loop = QEventLoop()
        seen = []

        def eof():
            seen.append(self.h._clip.path)
            if len(seen) >= 3:
                loop.quit()

        self.h.player.ended.connect(eof)
        with tempfile.TemporaryDirectory() as folder:

            def synthetic(*args, **kwargs):
                lease = self.new_lease(*args, **kwargs)
                lease.path = Path(folder) / f"synthetic-{len(self.leases)}.y4m"
                lease.path.write_bytes(
                    b"YUV4MPEG2 W64 H48 F12:1 Ip A1:1 C420jpeg\n"
                    + b"".join(
                        b"FRAME\n" + bytes([60 + i]) * 3072 + bytes([128]) * 1536 for i in range(8)
                    )
                )
                lease.close.side_effect = lambda: lease.path.unlink(missing_ok=True)
                return lease

            self.fetch.side_effect = synthetic
            with patch("app.work", side_effect=lambda owner, fn, done, error: done(fn())):
                timer = QTimer()
                timer.setSingleShot(True)
                timer.timeout.connect(loop.quit)
                timer.start(8500)
                try:
                    self.h.play_sd(self.cam, self.s, self.a, timeline=True)
                    loop.exec()
                    self.assertEqual(len(seen), 3)
                    self.assertEqual(len(set(seen)), 3)
                    self.assertEqual(
                        [call.args[-2:] for call in self.fetch.call_args_list],
                        [(self.s, self.a), (after_gap, mid), (mid, end)],
                    )
                finally:
                    timer.stop()
                    self.h.stop_recording()
                self.assertEqual(list(Path(folder).iterdir()), [])

    def test_eof_without_frames_gives_status_and_does_not_advance(self):
        first = self.play()
        standby = self.finish(1)
        self.h.player.has_frames.return_value = False
        self.h.continue_timeline()
        standby.close.assert_called_once()
        self.assertIn("sin mostrar imágenes", self.h.status.text())
        self.h.player.play_next_local.assert_not_called()
        self.app.processEvents()
        first.close.assert_called_once()
        self.assertIsNone(self.h._clip)

    def test_short_middle_clip_with_two_ready_does_not_wait_or_fetch_twice(self):
        short_end = self.a + timedelta(seconds=2)
        after_gap = short_end + timedelta(minutes=1)
        third_end = after_gap + timedelta(seconds=12)
        fourth_end = third_end + timedelta(seconds=12)
        self.next.clear()
        self.next.update(
            {
                self.a: (self.a, short_end),
                short_end: (after_gap, third_end),
                third_end: (third_end, fourth_end),
            }
        )
        first = self.play()
        self.assertEqual(len(self.jobs), 2)
        self.assertIsNone(self.h._reserve_fetch)
        second = self.finish(1)
        self.assertEqual(len(self.jobs), 3)
        reserve = self.h._reserve_fetch
        self.assertFalse(reserve.ready)
        third = self.finish(2)
        self.assertTrue(reserve.ready)
        self.assertEqual(len(self.jobs), 3)  # current plus two ready, never a third ahead
        self.h.continue_timeline()
        self.app.processEvents()
        self.assertIs(self.h._next_fetch, reserve)
        self.assertIs(self.h._clip, second)
        self.assertTrue(self.h._next_fetch.ready)
        first.close.assert_called_once()
        self.assertEqual(len(self.jobs), 4)
        # EOF of the 2-second clip arrives while slot four is still in flight.
        self.h.continue_timeline()
        self.app.processEvents()
        self.assertIs(self.h._clip, third)
        self.assertTrue(self.h._next_fetch is not None and not self.h._next_fetch.ready)
        self.assertEqual(self.h._cursor_second, after_gap)
        self.assertEqual(self.h.player.play_next_local.call_count, 2)
        self.assertEqual(len(self.jobs), 4)
        self.finish(3)
        self.assertEqual(
            [c.args[-2:] for c in self.fetch.call_args_list],
            [
                (self.s, self.a),
                (self.a, short_end),
                (after_gap, third_end),
                (third_end, fourth_end),
            ],
        )
        self.h.stop_recording()
        for clip in self.leases:
            clip.close.assert_called_once()

    def test_reserve_error_is_delayed_and_retries_only_when_it_is_the_next_segment(self):
        first = self.play()
        second = self.finish(1)
        reserve = self.h._reserve_fetch
        self.fail_transfer(2, "connect")
        self.assertIsNone(reserve.retry_timer)
        self.assertEqual(len(self.jobs), 3)
        self.assertIs(self.h._clip, first)
        self.h.continue_timeline()
        self.app.processEvents()
        self.assertIs(self.h._clip, second)
        self.assertIs(self.h._next_fetch, reserve)
        self.h.continue_timeline()
        self.app.processEvents()
        self.assertTrue(reserve.retry_timer.isActive())
        reserve.retry_timer.timeout.emit()
        third = self.finish(3)
        self.assertIs(self.h._clip, third)
        self.assertEqual(self.h.player.play_next_local.call_count, 2)
        self.assertEqual(self.fetch.call_args_list[-1].args[-2:], (self.b, self.c))
        self.h.stop_recording()

    def test_new_selection_disposes_ready_head_and_reserve_finished_before_gui_callback(self):
        first = self.play()
        second = self.finish(1)
        fn, done, _ = self.jobs[2]
        third = fn()
        self.h.play_sd(self.cam, self.a, self.b, timeline=True, advance=False)
        for item in (first, second, third):
            item.close.assert_called_once()
        done(third)
        for item in (first, second, third):
            item.close.assert_called_once()
        self.assertIsNone(self.h._next_fetch)
        self.assertIsNone(self.h._reserve_fetch)
        self.h.player.play_next_local.assert_not_called()

    def test_new_selection_waits_for_previous_transfer_to_release_camera(self):
        import threading
        from concurrent.futures import ThreadPoolExecutor

        old_started = threading.Event()
        allow_old_finish = threading.Event()
        new_called = threading.Event()

        def simulated(cam, pw, start, end, *, cancelled):
            if start == self.s:
                old_started.set()
                allow_old_finish.wait(2)
            else:
                new_called.set()
            lease = Mock(path=Path("/mock/clip.dav"))
            self.leases.append(lease)
            return lease

        self.fetch.side_effect = simulated
        with ThreadPoolExecutor(max_workers=2) as pool:
            self.h.play_sd(self.cam, self.s, self.a)
            old = pool.submit(self.jobs[0][0])
            try:
                self.assertTrue(old_started.wait(1))
                self.h.play_sd(self.cam, self.a, self.b)
                new = pool.submit(self.jobs[1][0])
                self.assertFalse(new_called.wait(0.05))
            finally:
                allow_old_finish.set()
            self.assertIsNone(old.result(timeout=2))
            clip = new.result(timeout=2)
            self.assertTrue(new_called.is_set())
            self.jobs[1][1](clip)
            self.h.stop_recording()
        self.assertEqual(len(self.leases), 2)
        for acquired in self.leases:
            acquired.close.assert_called_once()
