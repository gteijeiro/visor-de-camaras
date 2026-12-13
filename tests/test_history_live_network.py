"""Offline checks for network use by the wall while browsing the recording archive."""

from contextlib import ExitStack, contextmanager
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import QCoreApplication, QEvent
from PySide6.QtWidgets import QApplication, QWidget

from app import VideoPlayer, Window
from cameras import save


class HistoryStub(QWidget):
    """Exercise real window and tile lifecycle without initializing any archive backend."""

    def __init__(self, *_):
        super().__init__()
        self.day_archive = Mock()

    def refresh(self):
        pass

    def stop_recording(self):
        pass


def local(i):
    return dict(
        id=str(i),
        name=f"Cámara {i}",
        kind="local",
        host="camera.invalid",
        port=554,
        channel=i + 1,
        quality=i % 2,
    )


class HistoryNetworkTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    @contextmanager
    def monitor(self, cameras):
        with ExitStack() as s:
            folder = Path(s.enter_context(tempfile.TemporaryDirectory()))
            path = folder / "catalog.json"
            save(path, cameras)
            s.enter_context(patch("app.History", HistoryStub))
            s.enter_context(
                patch("app.get_secret", side_effect=AssertionError("unexpected vault read"))
            )
            play = s.enter_context(patch.object(VideoPlayer, "play", autospec=True))
            stop = s.enter_context(patch.object(VideoPlayer, "stop", autospec=True))
            w = Window(path)
            try:
                yield w, play, stop
            finally:
                w.close()
                w.deleteLater()
                QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)

    def settle(self):
        for _ in range(3):
            self.app.processEvents()

    def test_open_history_at_start_and_switch_back_after_visiting_library(self):
        with self.monitor([local(i) for i in range(3)]) as (w, play, stop):
            # main(--history) selects the tab before QApplication.exec().
            w.tabs.setCurrentWidget(w.history)
            self.settle()
            play.assert_not_called()
            w.tabs.setCurrentIndex(2)
            self.settle()
            play.assert_not_called()
            w.tabs.setCurrentIndex(0)
            self.settle()
            self.assertCountEqual(
                [c.args[0] for c in play.call_args_list], [t.video for t in w.tiles]
            )
            self.assertTrue(all(t.running for t in w.tiles))
            self.assertEqual([t.quality.currentData() for t in w.tiles], [0, 1, 0])

    def test_restore_only_running_not_manual_stop_or_failed_and_leave_cloud_alone(self):
        cloud = dict(id="cloud", kind="cloud", name="Remota", channel=0, device_id="demo")
        with self.monitor([local(0), local(1), local(2), cloud]) as (w, play, stop):
            self.settle()
            a, b, c, d = w.tiles
            b.toggle()
            c.mark_failed()
            # A cloud tile which already has a stream must keep its own session.
            d.running = True
            generation = d.generation
            play.reset_mock()
            stop.reset_mock()
            w.tabs.setCurrentIndex(2)
            self.assertTrue(a.running)
            w.tabs.setCurrentWidget(w.history)
            self.assertFalse(a.running)
            stop.assert_called_once_with(a.video)
            w.tabs.setCurrentIndex(0)
            self.settle()
            self.assertEqual([i.args[0] for i in play.call_args_list], [a.video])
            self.assertEqual([t.running for t in w.tiles], [True, False, False, True])
            self.assertEqual(generation, d.generation)

    def test_refresh_rebuild_in_history_keeps_manual_stop_and_queues_new_camera(self):
        with self.monitor([local(0), local(1)]) as (w, play, _):
            self.settle()
            w.tiles[1].toggle()
            w.tabs.setCurrentWidget(w.history)
            w.cams.append(local(2))
            play.reset_mock()
            w.refresh()
            self.settle()
            play.assert_not_called()
            w.tabs.setCurrentIndex(0)
            self.settle()
            self.assertCountEqual(
                [i.args[0] for i in play.call_args_list], [w.tiles[0].video, w.tiles[2].video]
            )
            self.assertFalse(w.tiles[1].running)

    def test_fast_tab_switch_rebuild_and_manual_start_stop_override_queued_work(self):
        with self.monitor([local(0), local(1)]) as (w, play, _):
            w.tabs.setCurrentWidget(w.history)
            w.tabs.setCurrentIndex(0)
            a, b = w.tiles
            b.toggle()
            b.toggle()
            play.reset_mock()
            w.tabs.setCurrentWidget(w.history)
            w.wall()
            w.tabs.setCurrentIndex(0)
            w.tabs.setCurrentWidget(w.history)
            self.settle()
            play.assert_not_called()
            w.tabs.setCurrentIndex(0)
            self.settle()
            self.assertCountEqual([i.args[0] for i in play.call_args_list], [w.tiles[0].video])

    def test_close_before_start_never_connects(self):
        with self.monitor([local(0)]) as (w, play, _):
            w.close()
            self.settle()
            play.assert_not_called()

    def test_rebuilding_hidden_wall_leaves_unchanged_cloud_tile_and_player_alive(self):
        cloud = dict(id="cloud", kind="cloud", name="Remota", channel=0, device_id="demo")
        with self.monitor([local(0), cloud]) as (w, play, stop):
            self.settle()
            original = w.tiles[1]
            original.running = True
            w.tabs.setCurrentWidget(w.history)
            stop.reset_mock()
            w.cams = [dict(c) for c in w.cams]
            w.refresh()
            self.assertIs(w.tiles[1], original)
            self.assertTrue(original.running)
            self.assertNotIn(original.video, [c.args[0] for c in stop.call_args_list])
