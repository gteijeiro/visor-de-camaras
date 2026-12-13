"""Read a bounded local recording through a NetSDK playback handle.

Runs inside the isolated SDK worker. Data and progress callbacks belong to
vendor threads. The worker thread alone controls playback and releases handles.
"""

from contextlib import contextmanager
import ctypes as C
import os
from pathlib import Path
import stat
import tempfile
import threading
import time


def _declare(worker, lib):
    handle, uint32, user = worker._HANDLE, worker._U32, worker._USER
    progress = worker._CALL(None, handle, uint32, uint32, user)
    receive = worker._CALL(C.c_int, handle, uint32, C.c_void_p, uint32, user)
    stamp = C.POINTER(worker.NetTime)
    signatures = {
        "PlayBackByTimeEx": (
            handle, [handle, C.c_int, stamp, stamp, C.c_void_p, progress, user, receive, user]
        ),
        "FastPlayBack": (C.c_int, [handle]),
        "StopPlayBack": (C.c_int, [handle]),
    }
    for name, (result, args) in signatures.items():
        fn = getattr(lib, "CLIENT_" + name, None)
        if fn is None:
            raise worker.WorkerError("Falta el control de reproducción en NetSDK.", "unsupported")
        fn.restype, fn.argtypes = result, args
    return progress, receive


@contextmanager
def _recording_output(worker, target, progressive):
    before = worker._target_state(target)
    if progressive:
        if before is None:
            raise worker.WorkerError("Falta el archivo privado de reproducción.", "output")
        flags = os.O_WRONLY | os.O_NOFOLLOW | os.O_NONBLOCK
        with os.fdopen(os.open(target, flags), "wb", buffering=0) as handle:
            st = os.fstat(handle.fileno())
            if (
                not stat.S_ISREG(st.st_mode)
                or (st.st_dev, st.st_ino, st.st_mtime_ns) != before
                or stat.S_IMODE(st.st_mode) != 0o600 or st.st_nlink != 1 or st.st_size
                or st.st_uid != os.getuid()
            ):
                raise worker.WorkerError("El archivo de reproducción no es privado.", "output")
            yield handle
            end = target.lstat()
            if (end.st_dev, end.st_ino) != before[:2] or end.st_nlink != 1:
                raise worker.WorkerError("El destino cambió durante la reproducción.", "output")
        return
    with tempfile.TemporaryDirectory(prefix=".visor-clip-", dir=target.parent) as folder:
        partial = Path(folder) / "clip.dav"
        with partial.open("xb") as handle:
            os.chmod(partial, 0o600)
            yield handle
        if worker._target_state(target) != before:
            raise worker.WorkerError("El destino cambió durante la reproducción.", "output")
        if before is None:
            os.link(partial, target)
        else:
            os.replace(partial, target)


def replay(worker, lib, login, data, cancel, offline):
    rate = data["rate"]
    duration = (data["end"] - data["start"]).total_seconds()
    progressive = data.get("operation") == "stream"
    if type(rate) is not int or rate not in (1, 2, 4) or not 0 < duration <= (600 if progressive else 120):
        raise worker.WorkerError("Intervalo o velocidad de reproducción inválidos.", "invalid")
    progress_type, data_type = _declare(worker, lib)
    left = worker.NetTime.from_date(data["start"])
    right = worker.NetTime.from_date(data["end"])
    done = threading.Event()
    lock = threading.Lock()
    failure = None
    received, packets = 0, 0
    first = last = None
    started = time.monotonic()
    deadline = started + duration + 35
    with _recording_output(worker, data["output"], progressive) as output:
        @progress_type
        def progress(_handle, _total, position, _user):
            nonlocal failure
            if position in (0xFFFFFFFE, 0xFFFFFFFF):
                with lock:
                    if position == 0xFFFFFFFE:
                        failure = "denied"
                    done.set()

        @data_type
        def receive(_handle, kind, buf, size, _user):
            nonlocal received, packets, first, last, failure
            # Stream type 0 is the original multiplexed stream, consumable by
            # the same DAV demuxer as the camera's downloaded recordings.
            if kind != 0 or size == 0:
                return 1
            with lock:
                if done.is_set() or cancel.is_set() or offline.is_set():
                    return 1
                if not buf or size > 16 * 1024**2 or received + size >= 512 * 1024**2:
                    failure = "output"
                    done.set()
                    return 1
                try:
                    if output.write(C.string_at(buf, size)) != size:
                        raise OSError("Escritura incompleta")
                except (OSError, ValueError, MemoryError):
                    failure = "output"
                    done.set()
                    return 1
                now = time.monotonic()
                if first is None:
                    first = now
                last = now
                received += size
                packets += 1
            return 1

        worker._check(cancel, offline, deadline)
        handle = lib.CLIENT_PlayBackByTimeEx(
            login, data["channel"] - 1, C.byref(left), C.byref(right),
            None, progress, 0, receive, 0,
        )
        if not handle:
            raise worker._sdk_error(lib, "No se pudo iniciar la reproducción en la cámara")
        try:
            for _ in range({1: 0, 2: 1, 4: 2}[rate]):
                if not lib.CLIENT_FastPlayBack(handle):
                    raise worker._sdk_error(
                        lib, "La cámara rechazó el avance rápido", "unsupported"
                    )
            while not done.wait(0.1):
                with lock:
                    idle_deadline = (last or started) + 20
                worker._check(cancel, offline, min(deadline, idle_deadline))
            worker._check(cancel, offline, deadline)
            if failure is not None:
                raise worker.WorkerError("No se pudo recibir la grabación.", failure)
        finally:
            done.set()
            if not lib.CLIENT_StopPlayBack(handle):
                raise worker._sdk_error(lib, "No se pudo cerrar la reproducción")
        if first is None or not received:
            raise worker.WorkerError("La cámara no entregó video para ese tramo.", "no_video")
        worker._check(cancel, offline, deadline)
    return {
        "ok": True,
        "rate": rate,
        "first_data_ms": round((first - started) * 1000),
        "last_data_ms": round((last - started) * 1000),
        "elapsed_ms": round((time.monotonic() - started) * 1000),
        "bytes": received,
        "packets": packets,
    }
