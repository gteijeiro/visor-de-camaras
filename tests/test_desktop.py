import os
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtWidgets import QApplication
from app import Window, CameraDialog
from cameras import clean_host, load, save, live_url, replay_url


class DesktopTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_catalog_keeps_secrets_out_and_mode_private(self):
        with tempfile.TemporaryDirectory() as t:
            path = Path(t) / "catalog.json"
            camera = dict(
                id="1",
                name="Demo",
                kind="local",
                host="camera.invalid",
                port=554,
                channel=1,
                password="sensitive",
                url="secret",
            )
            save(path, [camera])
            loaded = load(path)
            self.assertNotIn("password", loaded[0])
            self.assertNotIn("secret", path.read_text())
            if os.name == "posix":
                self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            save(path, [])
            self.assertEqual(load(path), [])

    def test_host_and_stream_profiles(self):
        for raw in [
            "rtsp://host/cam",
            "user@host",
            "198.51.100.256",
            "255.0.0.257",
            "bad\naddress",
            "",
        ]:
            with self.assertRaises(ValueError):
                clean_host(raw)
        cam = dict(host="2001:db8::1", port=554, channel=4)
        self.assertEqual(
            live_url(cam, 0), "rtsp://[2001:db8::1]:554/cam/realmonitor?channel=4&subtype=0"
        )
        self.assertTrue(live_url(cam, 1).endswith("subtype=1"))
        self.assertTrue(live_url(cam, 3).endswith("subtype=3"))
        with self.assertRaises(ValueError):
            live_url(cam, -1)
        start = datetime(2024, 2, 1, 9, 10, 0)
        self.assertIn(
            "endtime=2024_02_01_09_11_00", replay_url(cam, start, start + timedelta(minutes=1))
        )
        with self.assertRaises(ValueError):
            replay_url(cam, start, start)

    @patch("app.get_secret", return_value="fixture")
    def test_wall_and_history_use_selected_profile(self, secret):
        with tempfile.TemporaryDirectory() as t:
            cam = dict(
                id="1",
                name="Test",
                kind="local",
                host="camera.invalid",
                port=554,
                channel=1,
                username="admin",
                quality=0,
            )
            path = Path(t) / "catalog"
            save(path, [cam])
            w = Window(path)
            try:
                from unittest.mock import Mock

                play = Mock()
                w.tiles[0].video.play = play
                w.history.player.play = play
                self.app.processEvents()
                self.assertEqual(w.stage.currentIndex(), 1)
                self.assertEqual(len(w.tiles), 1)
                tile = w.tiles[0]
                tile.quality.setCurrentIndex(1)
                self.assertTrue(play.call_args.args[0].endswith("subtype=1"))
                self.assertEqual(load(path)[0]["quality"], 1)
                from recording_probe import ReplayInspection

                with (
                    patch("app.inspect_replay", return_value=ReplayInspection(200, "ready", "")),
                    patch("app.work", side_effect=lambda owner, fn, done, error: done(fn())),
                ):
                    w.history.archive_method.setCurrentIndex(w.history.archive_method.findData("rtsp"))
                    w.history.start()
                self.assertIn("/cam/playback?", play.call_args.args[0])
                self.assertFalse(play.call_args.kwargs["live"])
                self.assertTrue(w.history.catalog.isEnabled())
                self.assertFalse(w.history.search.isEnabled())
                tile.halt()
                self.assertFalse(tile.running)
            finally:
                w.close()
                w.deleteLater()

    @patch("app.runtime_installed", return_value=True)
    @patch("app.get_secret", return_value="fixture")
    def test_sd_selection_plays_privately_and_stale_results_are_disposed(self, *_):
        from sd_archive import SDClip
        from unittest.mock import Mock

        with tempfile.TemporaryDirectory() as t:
            cam = dict(id="sd1", name="Prueba", kind="local", host="camera.invalid",
                       port=554, channel=1, username="admin", quality=0)
            path = Path(t) / "catalog"
            save(path, [cam])
            window = Window(path)
            start = datetime(2026, 1, 5, 12, 10, 0)
            clip = SDClip(start, start + timedelta(seconds=12), "Movimiento")
            try:
                history = window.history
                self.assertEqual(history.archive_method.currentData(), "sd")
                history.player.play = Mock()
                lease = Mock(path=Path(t) / "video.dav")
                with (
                    patch("sd_archive_ui.choose_sd_clip", return_value=clip),
                    patch("app.fetch_clip", return_value=lease) as fetch,
                    patch("app.work", side_effect=lambda owner, fn, done, error: done(fn())),
                ):
                    history.browse_records()
                self.assertEqual(fetch.call_args.args, (cam, "fixture", clip.start, clip.end))
                self.assertEqual(history.when.dateTime().toPython(), start)
                url = history.player.play.call_args.args[0]
                self.assertTrue(url.startswith("file:"))
                self.assertFalse(history.player.play.call_args.kwargs["live"])
                lease.close.assert_not_called()
                history.player.failed.emit()
                self.app.processEvents()
                lease.close.assert_called_once()
                history.stop_recording()
                lease.close.assert_called_once()
                history.player.play.reset_mock()
                with patch("app.work") as pending:
                    history.play_sd(cam, clip.start, clip.end)
                history.stop_recording()
                abandoned = Mock()
                pending.call_args.args[2](abandoned)
                abandoned.close.assert_called_once()
                history.player.play.assert_not_called()
            finally:
                window.close()
                window.deleteLater()

    def test_first_run_is_empty_and_offline(self):
        with tempfile.TemporaryDirectory() as t:
            w = Window(Path(t) / "catalog")
            try:
                self.assertEqual(w.stage.currentIndex(), 0)
                self.assertFalse(w.tiles)
                self.assertFalse(w.history.catalog.isEnabled())
                self.assertFalse(w.history.search.isEnabled())
                d = CameraDialog(w)
                d.name.setText("Cam")
                d.host.setText("http://host")
                d.validate()
                self.assertEqual(d.result(), 0)
                d.host.setText("studio.local")
                d.validate()
                self.assertEqual(d.cam["host"], "studio.local")
            finally:
                w.close()
                w.deleteLater()
