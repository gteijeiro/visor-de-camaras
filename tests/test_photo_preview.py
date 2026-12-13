from pathlib import Path
import os
import struct
import tempfile
import unittest
from unittest.mock import Mock, patch
import zlib

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import QCoreApplication, QEvent, QEventLoop, QObject, QTimer
from PySide6.QtGui import QColor, QImage, QImageWriter
from PySide6.QtWidgets import QApplication

import photo_preview as gallery


def image_file(folder, name, fmt, width=450, height=300):
    path = Path(folder) / name
    image = QImage(width, height, QImage.Format.Format_RGB32)
    image.fill(QColor(15, 48, 87))
    if not image.save(str(path), fmt):
        raise ValueError("No se pudo crear la foto sintética.")
    return path


def video_lease(folder):
    path = Path(folder) / "private-camera-and-time.dav"
    path.write_bytes(
        b"YUV4MPEG2 W32 H16 F25:1 Ip A1:1 C420jpeg\n"
        + (b"FRAME\n" + bytes([100]) * 512 + bytes([128]) * 256) * 8
    )
    return Mock(path=path, close=Mock(side_effect=path.unlink))


class PhotoPreviewTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.folder = self.enterContext(tempfile.TemporaryDirectory())

    def test_local_photos_scale_and_are_independent_of_the_source(self):
        for fmt in ("PNG", "JPEG"):
            with self.subTest(fmt=fmt):
                path = image_file(self.folder, "photo.bin", fmt, 2400, 1200)
                image = gallery.read_photo(path)
                path.unlink()
                self.assertEqual((image.width(), image.height()), (2000, 1000))
                self.assertLess(abs(image.pixelColor(99, 30).blue() - 87), 5)
        self.assertEqual(list(Path(self.folder).iterdir()), [])

    def test_heic_when_both_reader_and_writer_available(self):
        writing = {bytes(value) for value in QImageWriter.supportedImageFormats()}
        reading = {bytes(value) for value in gallery.QImageReader.supportedImageFormats()}
        fmt = next((f for f in (b"heic", b"heif") if f in writing and f in reading), None)
        if not fmt:
            self.skipTest("Qt no ofrece lectura y escritura de HEIC en este sistema.")
        # ImageIO can advertise HEIC even when the host's hardware encoder is unavailable.
        try:
            path = image_file(self.folder, "photo.heic", fmt.decode(), 128, 64)
        except ValueError:
            self.skipTest("El codificador HEIC no pudo crear una muestra sintética.")
        image = gallery.read_photo(path)
        self.assertEqual((image.width(), image.height()), (128, 64))

    def test_heic_brand_uses_only_a_supported_decoder(self):
        filetype = b"\x00\x00\x00\x18ftypmif1\x00\x00\x00\x00mif1heic"
        with patch.object(gallery.QImageReader, "supportedImageFormats", return_value=[b"heif"]):
            self.assertEqual(gallery._image_format(filetype), b"heif")
            self.assertIsNone(gallery._image_format(filetype.replace(b"heic", b"avif")))
        with patch.object(gallery.QImageReader, "supportedImageFormats", return_value=[b"png"]):
            self.assertIsNone(gallery._image_format(filetype))

    def test_rejects_unapproved_formats_corruption_and_oversize_without_names(self):
        path = Path(self.folder) / "private-camera.jpg"
        for data in (b"", b"not a photo", b"<svg>private detail</svg>", b"GIF89a", b"\xff\xd8\xff"):
            path.write_bytes(data)
            with self.assertRaises(gallery.PhotoError) as error:
                gallery.read_photo(path)
            self.assertNotIn("private", str(error.exception))
        image_file(self.folder, path.name, "PNG")
        with (
            patch.object(gallery, "_MAX_PHOTO", 16),
            self.assertRaisesRegex(gallery.PhotoError, "límite"),
        ):
            gallery.read_photo(path)
        raw = bytearray(path.read_bytes())
        raw[16:24] = struct.pack(">II", 7000, 6000)
        raw[29:33] = struct.pack(">I", zlib.crc32(raw[12:29]))
        path.write_bytes(raw)
        with self.assertRaisesRegex(gallery.PhotoError, "límite"):
            gallery.read_photo(path)
        with self.assertRaises(gallery.PhotoError):
            gallery.read_photo(self.folder)

    def _run(self, preview, start):
        result, loop = [], QEventLoop()
        preview.finished.connect(lambda image, error: (result.append((image, error)), loop.quit()))
        timer = QTimer()
        timer.setSingleShot(True)
        timer.timeout.connect(loop.quit)
        timer.start(5000)
        try:
            start()
            if not result:
                loop.exec()
            self.assertEqual(len(result), 1)
            return result[0]
        finally:
            timer.stop()

    def test_one_video_frame_is_private_and_lease_closed_before_delivery(self):
        lease, decoder = video_lease(self.folder), gallery.FramePreview()
        closed = []
        decoder.finished.connect(lambda *_: closed.append(not lease.path.exists()))
        image, error = self._run(decoder, lambda: decoder.start(lease))
        self.assertEqual(closed, [True])
        self.assertIsNone(error)
        self.assertEqual((image.width(), image.height()), (32, 16))
        self.assertIsNone(decoder._player)
        self.assertIsNone(decoder._device)
        self.assertIsNone(decoder._lease)
        decoder.cancel()
        decoder.close()
        lease.close.assert_called_once()
        self.assertEqual(list(Path(self.folder).iterdir()), [])

    def test_cancel_before_frame_and_between_result_and_delivery_is_silent(self):
        for before in (True, False):
            with self.subTest(before=before):
                lease, decoder = video_lease(self.folder), gallery.FramePreview()
                if not before:
                    lease.path.write_bytes(b"not a video")
                callback = Mock()
                decoder.finished.connect(callback)
                decoder.start(lease)
                decoder.cancel()
                self.app.processEvents()
                callback.assert_not_called()
                lease.close.assert_called_once()
                self.assertIsNone(decoder._player)
                self.assertFalse(lease.path.exists())

    def test_unsupported_file_and_timeout_release_lease_with_static_message(self):
        lease, decoder = video_lease(self.folder), gallery.FramePreview()
        lease.path.write_bytes(b"#EXTM3U\nhttps://private.invalid/signed.m3u\n")
        with patch("photo_preview.QMediaPlayer") as player:
            image, error = self._run(decoder, lambda: decoder.start(lease))
            player.assert_not_called()
        self.assertIsNone(image)
        self.assertNotIn("private", error)
        self.assertFalse(lease.path.exists())
        lease, decoder = video_lease(self.folder), gallery.FramePreview(timeout_ms=5)
        with patch.object(gallery.QMediaPlayer, "play", return_value=None):
            image, error = self._run(decoder, lambda: decoder.start(lease))
        self.assertIsNone(image)
        self.assertEqual(error, gallery._TIMEOUT)
        lease.close.assert_called_once()

    def test_parent_destruction_and_deferred_delete_cancel_extraction(self):
        for delete_parent in (True, False):
            with self.subTest(delete_parent=delete_parent):
                parent = QObject()
                lease, decoder = video_lease(self.folder), gallery.FramePreview(parent)
                callback = Mock()
                decoder.finished.connect(callback)
                decoder.start(lease)
                target = parent if delete_parent else decoder
                target.deleteLater()
                QCoreApplication.sendPostedEvents(target, QEvent.Type.DeferredDelete)
                callback.assert_not_called()
                lease.close.assert_called_once()
