import os
import tempfile
import unittest
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import QCoreApplication, QDate
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QApplication
from photos_ui import PhotoGallery
from sd_archive import Photo, Photos, SDClip, SDClips


class PhotoGalleryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.day = QDate(2026, 12, 1)
        self.cam = dict(id="fixture", name="Cámara de prueba", kind="local")
        self.stamp = datetime(2026, 12, 1, 12, 30, 14)
        self.stop = self.stamp + timedelta(seconds=25)
        self.events = SDClips(
            [
                SDClip(self.stamp, self.stop, "Continua"),
                SDClip(self.stamp, self.stop, "Movimiento"),
            ]
        )
        self.gallery = PhotoGallery(None, self.cam, self.day)
        self.gallery._task = lambda run, done: done(run(lambda: False))
        self.enterContext(patch("photos_ui.get_secret", return_value="fixture"))
        self.catalog = self.enterContext(patch("photos_ui.list_day", return_value=self.events))
        QCoreApplication.processEvents()

    def tearDown(self):
        self.gallery.reject()
        self.gallery.deleteLater()

    def test_default_event_list_has_source_camera_and_no_cloud_association(self):
        self.assertEqual(self.gallery.source.currentData(), "events")
        self.assertIn("historial de Imou", self.gallery.origin.text())
        self.assertIn("Cámara de prueba", self.gallery.help.text())
        self.assertIn("primer fotograma", self.gallery.help.text())
        self.assertEqual(self.gallery.listing.count(), 1)
        self.assertIn("Movimiento", self.gallery.listing.item(0).text())
        self.assertTrue(self.gallery.show_button.isEnabled())
        self.assertEqual(self.catalog.call_args.args[2], self.day.toPython())

    def test_snapshot_is_decoded_from_leased_file_and_labelled_as_sd(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "fixture.jpg"
            image = QImage(32, 16, QImage.Format.Format_RGB32)
            image.fill(0xFF123456)
            self.assertTrue(image.save(str(path), "JPEG"))

            @contextmanager
            def opened():
                try:
                    yield SimpleNamespace(path=path)
                finally:
                    path.unlink()

            photos = Photos([Photo(self.stamp, "12" * 32)])
            with (
                patch("photos_ui.list_snapshots", return_value=photos),
                patch("photos_ui.fetch_snapshot", return_value=opened()),
            ):
                self.gallery.source.setCurrentIndex(1)
                self.gallery.show_button.click()
                self.assertFalse(path.exists())
                self.assertIn("Foto de la tarjeta", self.gallery.caption.text())
                self.assertFalse(self.gallery.image._original.isNull())

    def test_empty_or_partial_snapshot_catalog_is_clear(self):
        with patch("photos_ui.list_snapshots", return_value=Photos([], True)):
            self.gallery.source.setCurrentIndex(1)
            self.assertFalse(self.gallery.show_button.isEnabled())
            self.assertIn("parcial", self.gallery.status.text())
            self.assertTrue(self.gallery.image._original.isNull())

    def test_cancel_disposes_queued_resource_without_display(self):
        resource, callback = Mock(), Mock()
        self.gallery._results.put((self.gallery._stop, resource, None, callback))
        self.gallery.reject()
        self.gallery._poll()
        resource.close.assert_called_once_with()
        callback.assert_not_called()
        self.gallery.load()
        self.assertFalse(self.gallery.timer.isActive())

    def test_history_passes_selected_camera_and_date_without_stopping_video(self):
        from app import History

        history = SimpleNamespace(
            camera=Mock(), day_archive=SimpleNamespace(date=Mock()), player=Mock()
        )
        history.camera.currentData.return_value = self.cam
        history.day_archive.date.date.return_value = self.day
        with patch("photos_ui.open_gallery") as open_gallery:
            History.open_photos(history)
            open_gallery.assert_called_once_with(history, self.cam, self.day)
        self.assertFalse(history.player.mock_calls)
