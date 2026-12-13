"""Probar video autenticado y reconexión sin hardware: python tests/rtsp_loopback.py."""

import base64
import os
from pathlib import Path
import socketserver
import struct
import sys
import threading
import time

# Imagen sintética JPEG 128x96, segmento de datos RFC 2435, 4:2:0, Q=75.
SCAN = base64.b64decode(
    "7CiiivhzwQooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAoooo"
    "AKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAoooo"
    "AKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKAPw=="
)
PASSWORD = "p@ss:/?%7fñ"  # Local fixture only.
AUTH = "Basic " + base64.b64encode(("test:" + PASSWORD).encode()).decode()


class FakeCamera(socketserver.StreamRequestHandler):
    def handle(self):
        addr = f"rtsp://127.0.0.1:{self.server.server_address[1]}/video"
        while True:
            command = self.rfile.readline().strip()
            if not command or command[0] == 36:
                return
            method = command.split()[0].decode()
            h = {}
            while s := self.rfile.readline().strip():
                key, value = s.decode().split(":", 1)
                h[key.lower()] = value.strip()

            code, headers, body = "200 OK", "", b""
            if method == "OPTIONS":
                headers = "Public: OPTIONS, DESCRIBE, SETUP, PLAY, TEARDOWN\r\n"
            elif h.get("authorization") != AUTH:
                if h.get("authorization"):
                    self.server.rejections += 1
                code, headers = "401 Unauthorized", 'WWW-Authenticate: Basic realm="demo"\r\n'
            elif method == "DESCRIBE":
                self.server.authorizations += 1
                headers = f"Content-Type: application/sdp\r\nContent-Base: {addr}/\r\n"
                body = (
                    b"v=0\r\no=- 0 0 IN IP4 127.0.0.1\r\ns=Demo\r\nt=0 0\r\n"
                    b"a=control:*\r\nm=video 0 RTP/AVP 26\r\na=control:track0\r\n"
                )
            elif method == "SETUP":
                transport = h.get("transport", "")
                if "interleaved=" in transport:
                    self.channel = int(transport.split("interleaved=")[1].split("-")[0])
                    headers = f"Session: 0123456789\r\nTransport: {transport}\r\n"
                else:
                    code = "461 Unsupported Transport"
            elif method == "PLAY":
                headers = (
                    f"Session: 0123456789\r\nRange: npt=0.000-\r\n"
                    f"RTP-Info: url={addr}/track0;seq=1;rtptime=1\r\n"
                )
            if body:
                headers += f"Content-Length: {len(body)}\r\n"
            self.wfile.write(
                (f"RTSP/1.0 {code}\r\nCSeq: {h['cseq']}\r\n{headers}\r\n").encode() + body
            )
            if method == "PLAY" and code == "200 OK":
                for seq in range(1, 50):
                    packet = (
                        struct.pack("!BBHII", 0x80, 26 | 0x80, seq, 1 + (seq - 1) * 9000, 99)
                        + bytes([0, 0, 0, 0, 1, 75, 16, 12])
                        + SCAN
                    )
                    try:
                        self.wfile.write(
                            b"$" + bytes([self.channel]) + struct.pack("!H", len(packet)) + packet
                        )
                    except (BrokenPipeError, ConnectionResetError):
                        return
                    time.sleep(0.1)
                # Simulate losing the camera after five seconds.
                return


def check_video():
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from player import VideoPlayer
    from PySide6.QtWidgets import QApplication
    from PySide6.QtCore import QEventLoop, QTimer

    with socketserver.ThreadingTCPServer(("127.0.0.1", 0), FakeCamera) as server:
        server.authorizations = server.rejections = 0
        server.daemon_threads = True
        threading.Thread(target=server.serve_forever, daemon=True).start()
        _app = QApplication.instance() or QApplication([])
        player, result = VideoPlayer(), []
        loop = QEventLoop()

        def on_status(s):
            result.append(s)
            if result.count("En vivo") >= 2:
                loop.quit()

        player.status_changed.connect(on_status)
        player.resolution_changed.connect(result.append)
        try:
            player.play(
                f"rtsp://127.0.0.1:{server.server_address[1]}/video",
                username="test",
                password=PASSWORD,
            )
            QTimer.singleShot(30000, loop.quit)
            loop.exec()
            assert server.authorizations >= 2, "Faltó la segunda autenticación"
            assert result.count("En vivo") >= 2 and "128 × 96" in result, result
            player.stop()
            player.failed.connect(loop.quit)
            player.play(
                f"rtsp://127.0.0.1:{server.server_address[1]}/video",
                username="test",
                password="incorrect-demo-only",
            )
            QTimer.singleShot(6000, loop.quit)
            loop.exec()
            assert server.rejections == 1 and not player._retry.isActive(), result
        finally:
            player.stop()
            server.shutdown()
        print(
            "OK: dos sesiones RTSP autenticadas, video 128 × 96 y reconexión automática. Clave inválida sin reintentos."
        )


if __name__ == "__main__":
    check_video()
