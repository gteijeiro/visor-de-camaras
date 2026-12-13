"""Exercise playback controls and ownership of the temporary recording."""
import ctypes as C
from datetime import datetime, timedelta
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import Mock

import native_replay
import netsdk_worker as worker


class ReplayTests(unittest.TestCase):
    def setUp(self):
        temp = self.enterContext(tempfile.TemporaryDirectory())
        start = datetime(2026, 12, 1, 12)
        self.target = Path(temp) / "clip.dav"
        self.target.touch(mode=0o600)
        self.args = dict(output=self.target, rate=4, channel=2, start=start,
                         end=start + timedelta(seconds=20))
        self.lib = Mock()
        self.lib.CLIENT_PlayBackByTimeEx.side_effect = self.open_replay
        self.lib.CLIENT_GetLastError.return_value = 0x8000004F
        self.lib.CLIENT_FastPlayBack.side_effect = self.fast
        self.lib.CLIENT_StopPlayBack.return_value = 1
        self.cancel = threading.Event()
        self.control_count = 0
        self.finish = 0xFFFFFFFF

    def open_replay(self, login, channel, begin, end, window, progress, user, consume, data_user):
        self.assertEqual(login, 0x210000000B)
        self.assertEqual(channel, 1)
        self.assertEqual(C.cast(begin, C.POINTER(worker.NetTime)).contents.as_date(), self.args["start"])
        self.assertEqual(C.cast(end, C.POINTER(worker.NetTime)).contents.as_date(), self.args["end"])
        self.assertIsNone(window)
        self.assertEqual((user, data_user), (0, 0))
        self.handle = 0xB00000004
        self.progress = progress
        self.consume = consume
        return self.handle

    def fast(self, handle):
        self.assertEqual(handle, self.handle)
        self.control_count += 1
        if self.control_count == 2:
            block = C.create_string_buffer(b"abc")
            self.assertEqual(self.consume(handle, 0, block, 3, 0), 1)
            self.progress(handle, 0, self.finish, 0)
            self.assertEqual(self.consume(handle, 0, block, 3, 0), 1)
        return 1

    def run_replay(self):
        return native_replay.replay(worker, self.lib, 0x210000000B, self.args,
                                    self.cancel, threading.Event())

    def test_two_controls_and_multiplexed_data_published_only_on_success(self):
        result = self.run_replay()
        self.assertEqual(self.lib.CLIENT_FastPlayBack.call_count, 2)
        self.lib.CLIENT_StopPlayBack.assert_called_once_with(self.handle)
        self.assertEqual((result["rate"], result["bytes"], result["packets"]), (4, 3, 1))
        self.assertEqual(self.target.read_bytes(), b"abc")
        self.assertEqual(self.target.stat().st_mode & 0o777, 0o600)
        self.assertEqual(list(self.target.parent.iterdir()), [self.target])

    def test_rejection_or_denied_progress_never_publishes_partial(self):
        self.finish = 0xFFFFFFFE
        with self.assertRaises(worker.WorkerError) as caught:
            self.run_replay()
        self.assertEqual(caught.exception.code, "denied")
        self.assertEqual(self.target.read_bytes(), b"")
        self.lib.CLIENT_StopPlayBack.assert_called_once_with(self.handle)

        self.lib.CLIENT_FastPlayBack.side_effect = lambda h: 0
        with self.assertRaises(worker.WorkerError) as caught:
            self.run_replay()
        self.assertEqual(caught.exception.code, "unsupported")
        self.assertEqual(self.target.read_bytes(), b"")
        self.assertEqual(self.lib.CLIENT_StopPlayBack.call_count, 2)

    def test_cancellation_after_start_closes_handle(self):
        def cancel_and_return(handle):
            self.cancel.set()
            return 1
        self.lib.CLIENT_FastPlayBack.side_effect = cancel_and_return
        with self.assertRaises(worker.WorkerError) as caught:
            self.run_replay()
        self.assertEqual(caught.exception.code, "cancelled")
        self.lib.CLIENT_StopPlayBack.assert_called_once_with(self.handle)
        self.assertEqual(self.target.read_bytes(), b"")

    def test_stream_writes_through_the_original_descriptor_before_eof(self):
        self.args["operation"] = "stream"
        first_inode = self.target.stat().st_ino
        with self.target.open("rb") as reader:
            def write_and_verify(handle):
                block = C.create_string_buffer(b"abc")
                self.assertEqual(self.consume(handle, 0, block, 3, 0), 1)
                self.assertEqual(reader.read(3), b"abc")
                self.control_count += 1
                if self.control_count == 2:
                    self.progress(handle, 0, self.finish, 0)
                return 1

            self.lib.CLIENT_FastPlayBack.side_effect = write_and_verify
            result = self.run_replay()
        self.assertEqual(result["bytes"], 6)
        self.assertEqual(first_inode, self.target.stat().st_ino)

    def test_stream_requires_an_empty_private_regular_file(self):
        self.args["operation"] = "stream"
        self.target.chmod(0o644)
        with self.assertRaises(worker.WorkerError):
            self.run_replay()
        self.assertEqual(self.target.read_bytes(), b"")
        self.lib.CLIENT_PlayBackByTimeEx.assert_not_called()
        self.target.unlink()
        with self.assertRaises(worker.WorkerError):
            self.run_replay()
        self.lib.CLIENT_PlayBackByTimeEx.assert_not_called()


class LeaseTests(unittest.TestCase):
    def test_close_before_transfer_and_close_while_writing(self):
        from concurrent.futures import ThreadPoolExecutor
        from unittest.mock import patch
        import sd_archive

        start = datetime(2026, 1, 1, 12)
        args = (dict(kind="local", id="mock"), "fixture", start, start + timedelta(seconds=50), 2)
        with patch("sd_archive._base", return_value={}) as base:
            unused = sd_archive.prepare_stream(*args)
            unused.close()
            self.assertFalse(unused.path.exists())
            with self.assertRaises(sd_archive.SDArchiveError):
                unused.transfer()
            base.assert_not_called()

            lease = sd_archive.prepare_stream(*args)
            self.addCleanup(lease.close)
            running, ready = threading.Event(), threading.Event()

            def run(request, folder, cancelled, path):
                self.assertEqual(request["operation"], "stream")
                self.assertFalse(cancelled())
                self.assertTrue(path.exists())
                running.set()
                self.assertTrue(ready.wait(timeout=3))
                self.assertTrue(cancelled())
                self.assertTrue(path.exists())

            with patch("sd_archive._run", side_effect=run), ThreadPoolExecutor(max_workers=1) as pool:
                transfer = pool.submit(lease.transfer)
                try:
                    self.assertTrue(running.wait(timeout=3))
                    with self.assertRaises(sd_archive.SDArchiveError):
                        lease.transfer()
                    lease.close()
                    lease.close()
                    self.assertTrue(lease.path.exists())
                finally:
                    ready.set()
                transfer.result(timeout=3)
            self.assertFalse(lease.path.exists())
            base.assert_called_once()
