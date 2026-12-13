import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEventLoop, QTimer
from PySide6.QtMultimedia import QMediaPlayer, QVideoFrame
from PySide6.QtWidgets import QApplication

from player import VideoPlayer


def sample(folder, name, width):
    path = Path(folder) / name
    height = 32
    header = f"YUV4MPEG2 W{width} H{height} F10:1 Ip A1:1 C420jpeg\n".encode()
    chroma = bytes([128]) * (width * height // 2)
    path.write_bytes(header + b"".join(
        b"FRAME\n" + bytes([i + 60]) * (width * height) + chroma for i in range(4)
    ))
    return path.as_uri()


class ContinuationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.player = VideoPlayer()
        self.addCleanup(self.player.close)
        self.folder = self.enterContext(tempfile.TemporaryDirectory())
        self.first = sample(self.folder, "one.dav", 64)
        self.second = sample(self.folder, "two.dav", 80)

    def until_end(self, start):
        loop, timer, ends = QEventLoop(), QTimer(), []

        def end():
            ends.append(True)
            loop.quit()

        self.player.ended.connect(end)
        timer.setSingleShot(True)
        timer.timeout.connect(loop.quit)
        timer.start(6000)
        try:
            start()
            if not ends:
                loop.exec()
            self.assertEqual(ends, [True])
        finally:
            self.player.ended.disconnect(end)
            timer.stop()

    def test_native_yuv_frame_stays_until_replacement_and_clears_on_stop(self):
        p, display = self.player, self.player.surface.videoSink()
        self.until_end(lambda: p.play(self.first, live=False, continuous_local=True))
        previous = display.videoFrame()
        self.assertTrue(previous.isValid())
        self.assertEqual(previous.width(), 64)
        old_sink = p._segment_sink
        # Simulate the decoder clearing its sink while waiting for the next file.
        old_sink.setVideoFrame(QVideoFrame())
        self.assertEqual(display.videoFrame().width(), 64)
        frames = []
        display.videoFrameChanged.connect(lambda f: frames.append(f.width() if f.isValid() else 0))

        def replace():
            p.play_next_local(self.second)
            self.assertEqual(display.videoFrame().width(), 64)
            self.assertFalse(p.has_frames())
            # A late signal from the retired source cannot count as a frame of the new file.
            old_sink.videoFrameChanged.emit(previous)
            self.assertFalse(p.has_frames())

        self.until_end(replace)
        self.assertTrue(frames)
        self.assertTrue(all(n == 80 for n in frames), frames)
        self.assertEqual(display.videoFrame().width(), 80)
        self.assertTrue(p.has_frames())
        last_sink = p._segment_sink
        p.stop()
        self.assertIsNone(p._engine.videoSink())
        last_sink.videoFrameChanged.emit(previous)
        self.assertFalse(display.videoFrame().isValid())
        self.assertFalse(p.has_frames())

    def test_speed_selected_before_loading_and_while_paused_continues_on_next_file(self):
        p = self.player
        p.set_playback_rate(2)
        observed = []

        def change_speed(status):
            if status == "Reproduciendo" and not observed:
                observed.append(p._engine.playbackRate())
                p.toggle_pause()
                p.set_playback_rate(4)
                observed.extend((p._engine.playbackState(), p._engine.playbackRate()))
                p.toggle_pause()

        p.status_changed.connect(change_speed)
        self.until_end(lambda: p.play(self.first, live=False, continuous_local=True))
        self.assertEqual(observed, [2, QMediaPlayer.PlaybackState.PausedState, 4])
        self.assertTrue(p.has_frames())
        self.until_end(lambda: p.play_next_local(self.second))
        self.assertTrue(p.has_frames())
        self.assertEqual(p._engine.playbackRate(), 4)
        p.set_playback_rate(1)
        self.until_end(lambda: p.play(self.first, live=False))
        self.assertEqual(p._engine.playbackRate(), 1)

    def test_new_selection_failure_and_close_clear_previous_frame(self):
        p, display = self.player, self.player.surface.videoSink()
        for action in ("replace", "fail", "close"):
            with self.subTest(action=action):
                self.until_end(lambda: p.play(self.first, live=False, continuous_local=True))
                retired, previous = p._segment_sink, display.videoFrame()
                self.assertTrue(previous.isValid())
                if action == "replace":
                    # Avoid requesting any file or network source for the new selection.
                    with patch.object(p, "_connect"):
                        p.play(self.second, live=False, continuous_local=True)
                    retired.videoFrameChanged.emit(previous)
                elif action == "fail":
                    p.play_next_local((Path(self.folder) / "missing.dav").as_uri())
                else:
                    p.close()
                self.assertFalse(display.videoFrame().isValid())

    def test_mode_requires_local_file_and_explicit_continuation(self):
        with patch.object(self.player, "_connect") as connect:
            with self.assertRaises(ValueError):
                self.player.play("rtsp://fixture.invalid/video", continuous_local=True)
            with self.assertRaises(ValueError):
                self.player.play("https://fixture.invalid/video", live=False, continuous_local=True)
            with self.assertRaises(ValueError):
                self.player.play_next_local(self.first)
            connect.assert_not_called()
