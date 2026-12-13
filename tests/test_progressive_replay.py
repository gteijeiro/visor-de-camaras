import http.client
import os
from pathlib import Path
import tempfile
import struct
import unittest
from urllib.parse import urlsplit

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from progressive_replay import ProgressiveReplay


class ProgressiveReplayTests(unittest.TestCase):
    def setUp(self):
        self.folder = self.enterContext(tempfile.TemporaryDirectory())
        self.path = Path(self.folder, "grabacion.dav")
        self.path.touch(mode=0o600)
        try:
            self.stream = ProgressiveReplay(self.path)
        except PermissionError:
            self.skipTest("El entorno no permite abrir un puerto de loopback.")
        self.addCleanup(self.stream.close)

    def request(self, method="GET", path=None, headers=None):
        url = urlsplit(self.stream.url)
        conn = http.client.HTTPConnection(url.hostname, url.port, timeout=3)
        self.addCleanup(conn.close)
        conn.request(method, url.path if path is None else path, headers=headers or {})
        return conn.getresponse()

    def test_incremental_read_includes_last_bytes_and_stops_at_eof(self):
        self.assertFalse(self.stream.ready())
        with self.assertRaises(RuntimeError):
            _ = self.stream.url
        self.path.write_bytes(b"x"*32768)
        response = self.request(headers={"Range": "bytes=0-"})
        self.assertEqual(response.status, 200)
        self.assertEqual(response.read(32768), b"x"*32768)
        with self.path.open("ab") as out:
            out.write(b"cola")
        self.stream.finish()
        self.assertEqual(response.read(), b"cola")
        self.assertEqual(self.request().status, 410)

    def test_only_exact_path_and_authority_can_read_one_file(self):
        self.path.write_bytes(b"video")
        self.stream.finish()
        self.assertTrue(self.stream.ready())
        self.assertEqual(self.request(path="/grabacion.dav").status, 404)
        self.assertEqual(self.request(headers={"Host":"external.invalid"}).status, 404)
        self.assertEqual(self.request(headers={"Range":"bytes=100-"}).status, 416)
        self.assertEqual(self.request("HEAD").read(), b"")
        self.assertEqual(self.request().read(), b"video")

    def test_cancel_closes_waiting_connection_and_releases_port(self):
        self.path.write_bytes(b"z"*32768)
        response = self.request()
        self.assertEqual(len(response.read(32768)), 32768)
        self.stream.close()
        self.stream.close()
        with self.assertRaises(http.client.IncompleteRead):
            response.read()
        self.assertFalse(self.stream.ready())
        self.stream._thread.join(1)
        self.assertFalse(self.stream._thread.is_alive())

    def test_qt_decodes_while_producer_is_still_open(self):
        from PySide6.QtCore import QEventLoop, QTimer
        from PySide6.QtWidgets import QApplication
        from player import VideoPlayer

        app = QApplication.instance() or QApplication([])
        player = VideoPlayer()
        loop, deadline = QEventLoop(), QTimer(singleShot=True)
        deadline.timeout.connect(loop.quit)
        frame_times = []
        # Pack a synthetic JPEG as DAV video frames, with 25 fps camera timestamps.
        from PySide6.QtCore import QBuffer, QIODevice
        from PySide6.QtGui import QImage
        jpg = QBuffer()
        jpg.open(QIODevice.OpenModeFlag.WriteOnly)
        pic = QImage(64, 64, QImage.Format.Format_RGB32)
        pic.fill(0xff909090)
        self.assertTrue(pic.save(jpg, "JPEG"))
        picture = bytes(jpg.data())
        extension = bytes((0x80, 0, 8, 8, 0x81, 0, 3, 25))
        length = 32 + len(extension) + len(picture)

        def frame(index):
            camera_date = (24 << 26) | (1 << 22) | (1 << 17) | (index // 25)
            return (struct.pack("<4s4BIIIHBB", b"DHAV", 0xfd, 0, 0, 0, index, length,
                                camera_date, index * 40, len(extension), 0)
                    + extension + picture + struct.pack("<4sI", b"dhav", length))

        self.path.write_bytes(b"".join(frame(i) for i in range(175)))

        def painted(f):
            if f.isValid() and f.width() == 64:
                frame_times.append(f.startTime())
                if frame_times[-1] - frame_times[0] >= 600000:
                    loop.quit()

        player.surface.videoSink().videoFrameChanged.connect(painted)
        player.failed.connect(loop.quit)
        try:
            player.set_playback_rate(4)
            deadline.start(12000)
            player.play(self.stream.url, live=False)
            loop.exec()
            self.assertGreaterEqual(len(frame_times), 2)
            self.assertGreaterEqual(frame_times[-1] - frame_times[0], 600000)
        finally:
            deadline.stop()
            self.stream.close()
            player.stop()
            player.close()
            app.processEvents()
