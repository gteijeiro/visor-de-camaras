"""Read local gallery photos and extract one camera-recording frame in memory."""

import os
import stat

from PySide6.QtCore import (
    QBuffer,
    QCoreApplication,
    QEvent,
    QFile,
    QFileDevice,
    QIODevice,
    QObject,
    QSize,
    Qt,
    QThread,
    QTimer,
    QUrl,
    Signal,
    Slot,
)
from PySide6.QtGui import QImageReader
from PySide6.QtMultimedia import QMediaPlayer, QVideoFrame, QVideoSink

_EDGE = 2000
_MAX_DIMENSION = 20000
_MAX_PIXELS = 32_000_000
_MAX_PHOTO = 32 * 1024 * 1024
_MAX_CLIP = 512 * 1024 * 1024
_BAD_PHOTO = "No se pudo leer la foto. Usá una imagen JPEG, PNG o HEIC compatible."
_LARGE_PHOTO = "La foto supera el límite de tamaño o resolución del visor."
_BAD_FRAME = "No se pudo obtener una vista previa de la grabación."
_TIMEOUT = "Se agotó la espera para obtener una vista previa de la grabación."
_HEIC = {b"heic", b"heix", b"hevc", b"hevx", b"heim", b"heis", b"hevm", b"hevs"}


class PhotoError(ValueError):
    """Static error suitable for display. Contains no file path or image metadata."""


def _open_regular(path):
    flags = (
        os.O_RDONLY
        | getattr(os, "O_NONBLOCK", 0)
        | getattr(os, "O_BINARY", 0)
        | getattr(os, "O_NOFOLLOW", 0)
    )
    handle = os.fdopen(os.open(os.fspath(path), flags), "rb", buffering=0)
    try:
        info = os.fstat(handle.fileno())
        if not stat.S_ISREG(info.st_mode):
            raise OSError
        return handle, info.st_size
    except BaseException:
        handle.close()
        raise


def _bounded(size):
    w, h = size.width(), size.height()
    return 0 < w <= _MAX_DIMENSION and 0 < h <= _MAX_DIMENSION and w * h <= _MAX_PIXELS


def _scale(image):
    if max(image.width(), image.height()) <= _EDGE:
        return image
    size = image.size().scaled(QSize(_EDGE, _EDGE), Qt.AspectRatioMode.KeepAspectRatio)
    return image.scaled(
        max(1, size.width()),
        max(1, size.height()),
        Qt.AspectRatioMode.IgnoreAspectRatio,
        Qt.TransformationMode.SmoothTransformation,
    )


def _image_format(data):
    if data.startswith(b"\xff\xd8\xff"):
        return b"jpeg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return b"png"
    if len(data) >= 16 and data[4:8] == b"ftyp":
        end = min(int.from_bytes(data[:4], "big"), len(data), 1024)
        brands = {data[8:12], *(data[n : n + 4] for n in range(16, end - 3, 4))}
        if brands & _HEIC:
            supported = {bytes(item) for item in QImageReader.supportedImageFormats()}
            return next((fmt for fmt in (b"heic", b"heif") if fmt in supported), None)
    return None


def read_photo(path):
    """Decode bounded image data, apply metadata orientation, and fit within 2000px."""
    try:
        handle, length = _open_regular(path)
        with handle:
            if length > _MAX_PHOTO:
                raise PhotoError(_LARGE_PHOTO)
            data = handle.read(_MAX_PHOTO + 1)
        if len(data) > _MAX_PHOTO:
            raise PhotoError(_LARGE_PHOTO)
        fmt = _image_format(data)
        if not fmt:
            raise PhotoError(_BAD_PHOTO)
        device = QBuffer()
        device.setData(data)
        device.open(QIODevice.OpenModeFlag.ReadOnly)
        reader = QImageReader(device, fmt)
        reader.setAutoDetectImageFormat(False)
        reader.setAutoTransform(True)
        size = reader.size()
        if not size.isValid() or size.isEmpty():
            raise PhotoError(_BAD_PHOTO)
        if not _bounded(size):
            raise PhotoError(_LARGE_PHOTO)
        if max(size.width(), size.height()) > _EDGE:
            target = size.scaled(QSize(_EDGE, _EDGE), Qt.AspectRatioMode.KeepAspectRatio)
            reader.setScaledSize(QSize(max(1, target.width()), max(1, target.height())))
        image = reader.read()
        if image.isNull():
            raise PhotoError(_BAD_PHOTO)
        return _scale(image)
    except PhotoError:
        raise
    except (OSError, RuntimeError, TypeError, ValueError, OverflowError):
        raise PhotoError(_BAD_PHOTO) from None


class FramePreview(QObject):
    """One-shot GUI-thread decoder. start takes ownership of its ClipLease.

    Connect finished before start. Successful completion emits (QImage, None);
    failure emits (None, fixed text). cancel and close are silent and idempotent.
    """

    finished = Signal(object, object)

    def __init__(self, parent=None, *, timeout_ms=10000):
        super().__init__(parent)
        self._timeout_ms = min(30000, max(1, int(timeout_ms)))
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(lambda: self._queue(None, _TIMEOUT))
        self._started = self._closed = self._cleanup_error = False
        self._pending = self._lease = self._stream = self._device = None
        self._player = self._sink = None
        if parent is not None:
            parent.destroyed.connect(self.cancel)

    def start(self, lease):
        app = QCoreApplication.instance()
        if (
            self._started
            or self._closed
            or app is None
            or QThread.currentThread() != app.thread()
            or self.thread() != app.thread()
        ):
            if lease is not self._lease:
                lease.close()
            raise RuntimeError("La vista previa requiere una instancia nueva en el hilo principal.")
        self._started, self._lease = True, lease
        try:
            self._stream, length = _open_regular(lease.path)
            if not 0 < length <= _MAX_CLIP:
                raise ValueError
            head = self._stream.read(16)
            # DAV, standalone MPEG camera streams, or Y4M for offline diagnostics.
            # Never give network playlists or file lists to the multimedia backend.
            if not head.startswith(
                (b"DHAV", b"DAHUA", b"YUV4MPEG2 ", b"\x00\x00\x01\xba", b"\x00\x00\x00\x01")
            ):
                raise ValueError
            self._stream.seek(0)
            self._device = QFile(self)
            if not self._device.open(
                self._stream.fileno(),
                QIODevice.OpenModeFlag.ReadOnly,
                QFileDevice.FileHandleFlag.DontCloseHandle,
            ):
                raise ValueError
            from player import _quiet_decoder_logs

            _quiet_decoder_logs()
            self._player = QMediaPlayer(self)
            _quiet_decoder_logs()
            self._sink = QVideoSink(self)
            self._sink.videoFrameChanged.connect(self._frame)
            self._player.mediaStatusChanged.connect(self._status)
            self._player.errorOccurred.connect(self._error)
            self._player.setVideoSink(self._sink)
            # No audio output or window. Neither AVFormat's URL hint nor its QIODevice
            # has the private filename. The device provides the sole input.
            self._timer.start(self._timeout_ms)
            self._player.setSourceDevice(self._device, QUrl())
            self._player.play()
        except (AttributeError, OSError, RuntimeError, TypeError, ValueError, OverflowError):
            self._queue(None, _BAD_FRAME)

    @Slot(QVideoFrame)
    def _frame(self, frame):
        if self._closed or self._pending is not None or not frame.isValid():
            return
        if not _bounded(frame.size()):
            self._queue(None, _BAD_FRAME)
            return
        try:
            image = frame.toImage()
            if not image.isNull():
                self._queue(_scale(image).copy(), None)
        except (RuntimeError, ValueError):
            self._queue(None, _BAD_FRAME)

    def _status(self, status):
        if status in (QMediaPlayer.MediaStatus.EndOfMedia, QMediaPlayer.MediaStatus.InvalidMedia):
            self._queue(None, _BAD_FRAME)

    def _error(self, code, _private_detail):
        if code != QMediaPlayer.Error.NoError:
            self._queue(None, _BAD_FRAME)

    def _queue(self, image, error):
        if self._closed or self._pending is not None:
            return
        self._pending = (image, error)
        self._timer.stop()
        # Detach a decoder outside its own frame or status callback.
        QTimer.singleShot(0, self, self._deliver)

    def _deliver(self):
        result = self._pending
        if result is not None and not self._closed:
            self.cancel()
            self.finished.emit(*((None, _BAD_FRAME) if self._cleanup_error else result))

    @Slot()
    def cancel(self):
        if self._closed:
            return
        self._closed = True
        self._pending = None
        self._timer.stop()
        if self._player is not None:
            self._player.stop()
            self._player.setSource(QUrl())
            self._player.setVideoSink(None)
            self._player.deleteLater()
            self._player = None
        if self._sink is not None:
            self._sink.setVideoFrame(QVideoFrame())
            self._sink.deleteLater()
            self._sink = None
        if self._device is not None:
            self._device.close()
            self._device.deleteLater()
            self._device = None
        if self._stream is not None:
            self._stream.close()
            self._stream = None
        lease, self._lease = self._lease, None
        if lease is not None:
            try:
                lease.close()
            except OSError:
                self._cleanup_error = True

    close = cancel

    def event(self, event):
        if event.type() == QEvent.Type.DeferredDelete:
            self.cancel()
        return super().event(event)
