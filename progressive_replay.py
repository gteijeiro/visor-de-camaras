"""Serve one growing private recording to Qt on this computer."""
import hmac
from http.server import BaseHTTPRequestHandler, HTTPServer
import os
from pathlib import Path
import secrets
import socket
import stat
import threading


class _ReplayHandler(BaseHTTPRequestHandler):
    """An unseekable HTTP response ending when the producer finishes the file."""

    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def do_HEAD(self):
        self._recording(head=True)

    def do_GET(self):
        self._recording(head=False)

    def _recording(self, *, head):
        stream = self.server.stream
        if (self.headers.get("Host") != stream._host or self.headers.get("Origin")
                or not hmac.compare_digest(self.path.encode("latin-1"), stream._route.encode("ascii"))):
            self.send_error(404)
            return
        if self.headers.get("Range") not in (None, "bytes=0-"):
            self.send_error(416)
            return
        if not stream.ready():
            self.send_error(503)
            return
        if stream._consumed:
            self.send_error(410)
            return
        self.send_response(200)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Accept-Ranges", "none")
        self.send_header("Connection", "close")
        self.send_header("Transfer-Encoding", "chunked")
        self.end_headers()
        if head:
            return
        stream._consumed = True
        while not stream._closed.is_set():
            # Check completion *before* reading so the final write cannot be missed.
            complete = stream._finished.is_set()
            data = stream._file.read(64 * 1024)
            if not data:
                if complete:
                    self.wfile.write(b"0\r\n\r\n")
                    return
                stream._finished.wait(0.04)
                continue
            pending = memoryview(b"%x\r\n" % len(data) + data + b"\r\n")
            while pending and not stream._closed.is_set():
                try:
                    sent = self.connection.send(pending)
                except TimeoutError:
                    # A paused decoder may stop consuming while the producer keeps writing.
                    continue
                if not sent:
                    return
                pending = pending[sent:]


class _ReplayServer(HTTPServer):
    allow_reuse_address = False
    request_queue_size = 2

    def server_bind(self):
        # No DNS or wildcard interfaces.
        self.socket.bind(self.server_address)
        self.server_address = self.socket.getsockname()


class ProgressiveReplay:
    """One HTTP reader for a caller-owned local file. finish signals EOF; close cancels."""

    def __init__(self, path):
        path = Path(path)
        folder = path.parent.lstat()
        if not stat.S_ISDIR(folder.st_mode) or folder.st_mode & 0o077:
            raise ValueError("La grabación necesita una carpeta privada.")
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
        self._file = os.fdopen(fd, "rb", buffering=0)
        try:
            info = os.fstat(fd)
            if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_mode & 0o077
                    or (hasattr(os, "getuid") and (info.st_uid != os.getuid() or folder.st_uid != os.getuid()))):
                raise ValueError("El archivo de reproducción debe ser privado.")
            server = _ReplayServer(("127.0.0.1", 0), _ReplayHandler)
        except BaseException:
            self._file.close()
            raise
        self._server = server
        server.stream = self
        server.timeout = 0.15
        self._host = f"127.0.0.1:{server.server_address[1]}"
        self._route = f"/{secrets.token_hex(24)}.dav"
        self._closed = threading.Event()
        self._finished = threading.Event()
        self._lock = threading.Lock()
        self._consumed = False
        self._connection = None
        self._thread = threading.Thread(target=self._serve, name="visor-reproduccion-local", daemon=True)
        try:
            self._thread.start()
        except BaseException:
            server.server_close()
            self._file.close()
            raise

    def ready(self):
        """Check from the GUI without waiting on a network connection or a producer."""
        with self._lock:
            if self._closed.is_set():
                return False
            size = os.fstat(self._file.fileno()).st_size
            return size >= 32768 or (size > 0 and self._finished.is_set())

    @property
    def url(self):
        if not self.ready():
            raise RuntimeError("La cámara aún no entregó datos para reproducir.")
        return "http://" + self._host + self._route

    def finish(self):
        self._finished.set()

    def close(self):
        """Stop serving and wake any active reader. Never wait for Qt on its GUI thread."""
        with self._lock:
            if self._closed.is_set():
                return
            self._closed.set()
            self._finished.set()
            connection = self._connection
            if connection is not None:
                try:
                    connection.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass

    def _serve(self):
        server = self._server
        try:
            server.socket.settimeout(server.timeout)
            while not self._closed.is_set():
                try:
                    connection, address = server.get_request()
                except TimeoutError:
                    continue
                with self._lock:
                    self._connection = connection
                try:
                    if not self._closed.is_set():
                        connection.settimeout(2)
                        server.finish_request(connection, address)
                except OSError:
                    pass
                finally:
                    with self._lock:
                        self._connection = None
                    server.shutdown_request(connection)
        finally:
            with self._lock:
                self._closed.set()
                self._file.close()
            server.server_close()
