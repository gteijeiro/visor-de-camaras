"""Lifetime of a continuous microSD recording delivered by the camera's playback service."""

from datetime import timedelta
from threading import Event, Thread

from archive_view_data import media_priority
from progressive_replay import ProgressiveReplay
from sd_archive import SDArchiveError, prepare_stream


class TimelineStream:
    """One selected interval. The GUI polls readiness and presents decoded frames."""

    def __init__(self, cam, password, start, end, rate, lock, catalog):
        self.start, self.end = start, min(end, start + timedelta(minutes=10))
        self.first_pts = None
        self.elapsed_ms = 0
        self.frames = 0
        self.opened = False
        self.closing = False
        self.cancelled = Event()
        self.complete = Event()
        self.error = None
        self.bridge = None
        self.completed_path = None
        self._thread = Thread(
            target=self._receive,
            args=(cam, password, rate, lock, catalog),
            name="Reproducción de la microSD",
            daemon=False,  # let cancelled native workers release the camera and temporary file at exit
        )
        self._thread.start()

    def _receive(self, cam, password, rate, lock, catalog):
        bridge = lease = None
        try:
            # Also serialize against a cancelled transfer from the previous selection.
            with lock, media_priority(catalog):
                if self.cancelled.is_set():
                    return
                lease = prepare_stream(cam, password, self.start, self.end, rate)
                if self.cancelled.is_set():
                    return
                bridge = self.bridge = ProgressiveReplay(lease.path)
                lease.transfer(cancelled=self.cancelled.is_set)
                if self.cancelled.is_set():
                    return
                self.completed_path = lease.path
                self.complete.set()
                bridge.finish()
            # Qt can still need buffered data after the camera has finished sending.
            self.cancelled.wait()
        except SDArchiveError as exc:
            self.error = (exc.code, str(exc))
        except Exception:
            self.error = ("output", "No se pudo abrir la reproducción continua.")
        finally:
            if bridge is not None:
                bridge.close()
            if lease is not None:
                lease.close()

    def ready_url(self):
        if self.cancelled.is_set():
            return None
        # Very short recordings sometimes arrive in full before the first GUI poll.
        # Give Qt that complete file directly, with its seekable end-of-file semantics.
        if self.complete.is_set():
            return self.completed_path.as_uri()
        if self.bridge is not None and self.bridge.ready():
            return self.bridge.url
        return None

    def observe(self, frame):
        if not self.opened or not frame.isValid() or min(frame.width(), frame.height()) <= 0:
            return False
        self.frames += 1
        pts = frame.startTime()
        if pts >= 0:
            if self.first_pts is None:
                self.first_pts = pts
            self.elapsed_ms = max(self.elapsed_ms, (pts - self.first_pts) // 1000)
        return True

    def close(self):
        self.cancelled.set()
        # Release any blocked decoder read before asking Qt to stop the source.
        if self.bridge is not None:
            self.bridge.close()
