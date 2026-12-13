"""Exercise launch, media priority and a reopened local log without camera traffic."""

from datetime import date, datetime, timedelta
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import QUrl
from PySide6.QtMultimedia import QVideoFrame
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QApplication

from app import Window
from archive_cache import ArchiveCache
from archive_service import ArchiveService
from cameras import save
from catalog_log_ui import LogDialog
from player import VideoPlayer
from sd_archive import SDClip, SDClips
from timeline_history import DayArchive


def cameras():
    return [
        dict(
            id=str(i),
            kind="local",
            host="test.invalid",
            name=f"Fixture {i}",
            channel=i + 1,
            port=554,
            quality=0,
            username="fixture",
        )
        for i in range(3)
    ]


class CatalogWorkflowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qt = QApplication.instance() or QApplication([])

    def test_only_first_real_live_frame_activates_all_configured_local_cameras(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        cams = cameras() + [
            dict(id="cloud", name="Fixture nube", kind="cloud", device_id="fixture", channel=1)
        ]
        save(folder / "catalog.json", cams)
        self.enterContext(patch.object(VideoPlayer, "play"))
        self.enterContext(patch.object(VideoPlayer, "stop"))
        self.enterContext(patch("app.get_secret", return_value="fixture"))
        self.enterContext(patch("app.runtime_installed", return_value=True))
        self.enterContext(patch.object(DayArchive, "_ensure_loaded"))
        service = Mock()
        w = Window(folder / "catalog.json", archive_service=service)
        try:
            w.layout_box.setCurrentIndex(1)
            w.show()
            self.qt.processEvents()
            self.assertEqual(len(w.tiles), 1)
            service.activate.assert_not_called()
            w.tiles[0].video.live_started.emit()
            w.tiles[0].video.live_started.emit()
            self.assertEqual(
                [call.args[0]["id"] for call in service.activate.call_args_list], ["0", "1", "2"]
            )
        finally:
            w.close()
            w.deleteLater()
        service.close.assert_called_once()

    def test_video_emits_live_started_only_on_first_valid_live_frame(self):
        video = VideoPlayer()
        self.addCleanup(video.deleteLater)
        self.addCleanup(video.close)
        begin = Mock()
        video.live_started.connect(begin)
        frame = QVideoFrame(QImage(32, 16, QImage.Format.Format_RGB32))
        self.assertTrue(frame.isValid())
        video._source = QUrl("file:///fixture")
        video._on_frame(frame)
        begin.assert_not_called()
        video._backend = Mock()
        try:
            video._live = False
            video._on_frame(frame)
            begin.assert_not_called()
            video._first_frame = False
            video._live = True
            video._on_frame(QVideoFrame())
            begin.assert_not_called()
            video._on_frame(frame)
            video._on_frame(frame)
            begin.assert_called_once()
        finally:
            video._backend = None

    def test_log_reads_retired_movement_without_starting_camera_or_network(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        path = folder / "catalog.sqlite3"
        cam = cameras()[0]
        day = date.today() - timedelta(days=2)
        start = datetime.combine(day, datetime.min.time()) + timedelta(hours=1)
        move = SDClip(start, start + timedelta(minutes=1), "Movimiento")
        regular = SDClip(start + timedelta(hours=1), start + timedelta(hours=2), "Continua")
        store = ArchiveCache(path)
        store.write(cam, day, "clips", SDClips([move, regular]))
        store.write(cam, day, "clips", SDClips([regular]))
        store.close()
        network = Mock(side_effect=AssertionError("unexpected camera read"))
        secret = Mock(side_effect=AssertionError("unexpected credential read"))
        service = ArchiveService(
            ArchiveCache(path),
            secret_reader=secret,
            loaders={kind: network for kind in ("clips", "people", "photos")},
        )
        self.addCleanup(service.close)

        def direct(_parent, work, done, _error):
            done(work())

        w = LogDialog(None, service, cam, day, True, direct)
        try:
            self.assertEqual(w.model.rowCount(), 2)
            w.filter.setCurrentIndex(w.filter.findData("Movimiento"))
            self.assertEqual(w.model.rowCount(), 1)
            self.assertEqual(w.model.data(w.model.index(0, 3)), "Solo en el registro")
            network.assert_not_called()
            secret.assert_not_called()
        finally:
            w.reject()
            w.deleteLater()
