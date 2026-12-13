"""Read a local camera's microSD through an isolated, noninteractive helper."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, time as wall_time, timedelta
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time

from cameras import clean_host

_FORMAT = "%Y-%m-%d %H:%M:%S"
_MAX_MEDIA = 512 * 1024 * 1024
_MAX_PHOTO = 8 * 1024 * 1024
_PHOTO_PIXELS = 32_000_000
_RESERVED = 128 * 1024 * 1024
_MAX_REPLY = 2 * 1024 * 1024
_MAX_ROWS = 10000
_LIST_TIMEOUT = 90
_FETCH_TIMEOUT = 930
_RUNTIME = Path("Library/Application Support/VisorLocal/runtime/dahua-sdk")
_MODULES = Path(__file__).resolve().parent
_MISSING = "Falta el componente de lectura de microSD para este equipo."
_FAILED = "El componente de microSD no pudo completar la consulta."
_SPACE = "No hay espacio suficiente para preparar este tramo. Elegí uno más corto o liberá espacio."
_LIMIT = "Este tramo supera el límite temporal de 512 MiB. Elegí uno más corto."
_CANCEL = "Se canceló la consulta de la microSD."
_ERRORS = {
    "auth": "La cámara rechazó el acceso. Revisá el usuario, la clave y el permiso de reproducción.",
    "denied": "La cámara rechazó el acceso a su microSD.",
    "timeout": "La cámara tardó demasiado en responder.",
    "connect": "No se pudo conectar con la cámara para acceder a su microSD.",
    "unsupported": "La cámara no admite esta operación de microSD.",
    "no_record": "La cámara no entregó video para el tramo seleccionado.",
    "no_photo": "La captura seleccionada ya no está disponible en el catálogo de la cámara.",
    "no_video": "La cámara no entregó video para el tramo seleccionado.",
    "invalid": "El componente no admite los datos de esta consulta.",
    "output": "La cámara no pudo completar el archivo temporal de reproducción.",
    "runtime": "No se pudo cargar el componente de lectura de la microSD.",
    "cancelled": _CANCEL,
    "sdk": _FAILED,
    "internal": _FAILED,
}

# Configure process-wide resource limits in the child, before loading native code.
# preexec_fn would be unsafe in a multi-threaded Qt process.
_BOOT = (
    "import os,resource,runpy,sys;"
    "os.umask(0o077);"
    "resource.setrlimit(resource.RLIMIT_CORE,(0,0));"
    "n=int(sys.argv.pop(1));"
    "resource.setrlimit(resource.RLIMIT_FSIZE,(n,n));"
    "sys.argv=sys.argv[1:];runpy.run_path(sys.argv[0],run_name='__main__')"
)


class SDArchiveError(RuntimeError):
    """Safe to show. Never pass raw helper output or credentials to the UI."""

    def __init__(self, message, *, code=None, sdk_status=None):
        super().__init__(message)
        self.code = code if isinstance(code, str) and code in _ERRORS else None
        self.sdk_status = (
            sdk_status if type(sdk_status) is int and 0 <= sdk_status <= 0xFFFFFFFF else None
        )


@dataclass(frozen=True)
class SDClip:
    start: datetime
    end: datetime
    kind: str


class SDClips(list):
    """A bounded catalog. If truncated is true, more recordings may exist."""

    def __init__(self, rows, truncated=False):
        super().__init__(rows)
        self.truncated = bool(truncated)


@dataclass(frozen=True)
class PersonMark:
    """Person metadata attached to an entire recording or a camera snapshot."""

    start: datetime
    end: datetime
    source: str


class PersonMarks(list):
    """Unique file intervals / snapshot times, not a count of people or exact detections."""

    def __init__(self, rows, truncated=False):
        super().__init__(rows)
        self.truncated = bool(truncated)


@dataclass(frozen=True)
class Photo:
    time: datetime
    token: str = field(repr=False)


class Photos(list):
    def __init__(self, rows, truncated=False):
        super().__init__(rows)
        self.truncated = bool(truncated)


class ClipLease:
    """Keep one local file until replay ends. Call close() after releasing the player."""

    def __init__(self, temporary, path):
        self._temporary = temporary
        self.path = path

    def close(self):
        if self._temporary is not None:
            self._temporary.cleanup()
            self._temporary = None

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()


def runtime_installed():
    """Cheap check for showing the initial UI. Each actual use verifies the whole runtime."""
    return (
        sys.platform == "darwin"
        and (Path.home() / _RUNTIME / "Frameworks/libdhnetsdk.so").is_file()
        and (_MODULES / "netsdk-runtime-sha256.json").is_file()
    )


def _runtime():
    if sys.platform != "darwin":
        raise SDArchiveError(
            "El componente local de microSD todavía no está disponible para este sistema."
        )
    root = Path.home() / _RUNTIME
    folder = root / "Frameworks"
    manifest = _MODULES / "netsdk-runtime-sha256.json"
    if not runtime_installed():
        raise SDArchiveError(_MISSING)
    try:
        if manifest.is_symlink() or root.is_symlink() or folder.is_symlink():
            raise ValueError
        if any(p.is_symlink() for p in root.parents if p.is_relative_to(Path.home())):
            raise ValueError
        with manifest.open("rb") as handle:
            data = handle.read(262145)
        if len(data) > 262144:
            raise ValueError
        expected = json.loads(data)
        if (
            not isinstance(expected, dict)
            or not 1 <= len(expected) <= 1024
            or "libdhnetsdk.so" not in expected
        ):
            raise ValueError
        entries = list(folder.iterdir())
        if set(expected) != {f.name for f in entries}:
            raise ValueError
        for f in entries:
            digest = expected[f.name]
            if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
                raise ValueError
            if not stat.S_ISREG(f.lstat().st_mode):
                raise ValueError
            with os.fdopen(os.open(f, os.O_RDONLY | os.O_NOFOLLOW), "rb") as handle:
                if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
                    raise ValueError
                actual = hashlib.sha256()
                while chunk := handle.read(1024 * 1024):
                    actual.update(chunk)
                if actual.hexdigest() != digest:
                    raise ValueError
    except (OSError, AttributeError, ValueError, RecursionError):
        raise SDArchiveError(
            "No se pudo verificar la integridad del componente de microSD. Volvé a instalarlo."
        ) from None
    return folder


def _command(max_file=None):
    script = _MODULES / "netsdk_worker.py"
    if not script.is_file() or script.is_symlink():
        raise SDArchiveError(_MISSING)
    for value in (sys.executable, getattr(sys, "_base_executable", None)):
        if not value:
            continue
        path = Path(value)
        if (
            path.is_absolute()
            and re.fullmatch(r"python(?:[0-9]+(?:\.[0-9]+)*)?t?", path.name, re.IGNORECASE)
            and path.is_file()
            and os.access(path, os.X_OK)
        ):
            return [str(path), "-I", "-S", "-B", "-c", _BOOT, str(max_file if max_file is not None else _MAX_MEDIA), str(script)]
    raise SDArchiveError("No se encontró el intérprete del visor para leer la microSD.")


def _base(cam, password):
    try:
        if cam.get("kind") != "local":
            raise ValueError
        host = clean_host(cam["host"])
        username = cam["username"]
        channel = int(cam["channel"])
        if not all(
            isinstance(x, str)
            and x
            and all(ord(c) >= 32 and ord(c) != 127 for c in x)
            and len(x.encode()) <= 63
            for x in (username, password)
        ):
            raise ValueError
        if not 1 <= channel <= 999:
            raise ValueError
    except (AttributeError, KeyError, TypeError, ValueError, UnicodeError):
        raise SDArchiveError(
            "Revisá la dirección, el canal, el usuario y la clave local de esta cámara."
        ) from None
    return dict(
        runtime=str(_runtime()),
        host=host,
        port=37777,
        username=username,
        password=password,
        channel=channel,
    )


def _cancelled(callback):
    if callback and callback():
        raise SDArchiveError(_CANCEL, code="cancelled")


def _monitor(path, filename, *, photo=False):
    if shutil.disk_usage(path).free < _RESERVED:
        raise SDArchiveError(_SPACE)
    if filename:
        paths = [filename]
        # The worker writes a partial in this private directory until its
        # vendor callback confirms completion, then replaces the empty target.
        pattern, basename = (".visor-photo-*", "snapshot.jpg") if photo else (".visor-clip-*", "clip.dav")
        for tmp in path.glob(pattern):
            if tmp.is_symlink():
                raise SDArchiveError(_FAILED)
            paths.append(tmp / basename)
        for media in paths:
            try:
                attr = media.lstat()
            except FileNotFoundError:
                continue
            if not stat.S_ISREG(attr.st_mode) or attr.st_nlink != 1:
                raise SDArchiveError(_FAILED)
            if photo and attr.st_size > _MAX_PHOTO:
                raise SDArchiveError("La captura supera el límite de 8 MiB.")
            if not photo and attr.st_size >= _MAX_MEDIA:
                raise SDArchiveError(_LIMIT)


def _run(request, folder, cancelled, filename=None):
    _cancelled(cancelled)
    photo = request.get("operation") == "snapshot"
    _monitor(folder, filename, photo=photo)
    command = _command(_MAX_PHOTO if photo else None)
    # No user startup hooks, loaders, inherited credentials, SDK log destination or stdout logs.
    env = {"PATH": "/usr/bin:/bin", "HOME": str(folder), "TMPDIR": str(folder), "LANG": "C"}
    deadline = time.monotonic() + (_FETCH_TIMEOUT if filename and not photo else _LIST_TIMEOUT)
    data = json.dumps(request, ensure_ascii=True).encode("ascii")
    if len(data) > 8192:
        raise SDArchiveError(_FAILED)
    try:
        proc = subprocess.Popen(
            command,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            cwd=folder,
            env=env,
            close_fds=True,
        )
    except OSError:
        raise SDArchiveError(_FAILED) from None
    reply = bytearray()
    try:
        with proc.stdin:
            proc.stdin.write(data)
        os.set_blocking(proc.stdout.fileno(), False)
        eof = False
        while True:
            _cancelled(cancelled)
            if time.monotonic() >= deadline:
                raise SDArchiveError(
                    "La consulta de la microSD tardó demasiado. Probá con un tramo más corto."
                )
            _monitor(folder, filename, photo=photo)
            if not eof:
                try:
                    data = os.read(proc.stdout.fileno(), 65536)
                except BlockingIOError:
                    data = None
                if data == b"":
                    eof = True
                elif data:
                    reply.extend(data)
                    if len(reply) > _MAX_REPLY:
                        raise SDArchiveError(
                            "La respuesta del componente de microSD excede el límite."
                        )
                    continue
            if eof and proc.poll() is not None:
                break
            time.sleep(0.08)
        if proc.returncode:
            raise SDArchiveError(
                "El componente de microSD se detuvo antes de completar la operación."
            )
        result = json.loads(reply)
        if not isinstance(result, dict) or type(result.get("ok")) is not bool:
            raise ValueError
        if not result["ok"]:
            code = result.get("code")
            message = _ERRORS.get(code, _FAILED) if isinstance(code, str) else _FAILED
            raise SDArchiveError(message, code=code, sdk_status=result.get("sdk_status"))
        return result
    except (OSError, UnicodeError, ValueError, RecursionError):
        raise SDArchiveError(_FAILED) from None
    finally:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=1)
            except subprocess.TimeoutExpired:
                proc.kill()
        proc.wait()
        proc.stdout.close()


def _temporary():
    try:
        return tempfile.TemporaryDirectory(prefix="visor-microsd-")
    except OSError:
        raise SDArchiveError(_SPACE) from None


def _stamp(value):
    if not isinstance(value, str) or len(value) != 19:
        raise ValueError
    return datetime.strptime(value, _FORMAT)


def _day_bounds(day):
    try:
        day = date.fromisoformat(day) if isinstance(day, str) else day
        if type(day) is not date:
            raise ValueError
        begin = datetime.combine(day, wall_time.min)
        end = datetime.combine(day, wall_time(23, 59, 59))
    except (TypeError, ValueError):
        raise SDArchiveError("Elegí una fecha válida en la zona horaria de la cámara.") from None
    return begin, end


def _day_response(cam, password, day, operation, cancelled):
    begin, end = _day_bounds(day)
    _cancelled(cancelled)
    request = _base(cam, password)
    request.update(operation=operation, start=begin.strftime(_FORMAT), end=end.strftime(_FORMAT))
    with _temporary() as folder:
        result = _run(request, Path(folder), cancelled)
    _cancelled(cancelled)
    return begin, end, result


def list_day(cam, password, day, *, cancelled=None):
    """Return only safe, in-memory rows for the given camera-local calendar date."""
    begin, end, result = _day_response(cam, password, day, "list", cancelled)
    raw = result.get("rows")
    if not isinstance(raw, list) or len(raw) > _MAX_ROWS:
        raise SDArchiveError("El componente no devolvió un catálogo válido.")
    rows = set()
    for row in raw:
        try:
            start, finish = _stamp(row["start"]), _stamp(row["end"])
            if finish <= start or start > end or finish <= begin:
                continue
            raw_kind = row.get("kind")
            kind = _KINDS.get(str(raw_kind).lower(), "Grabación")
            rows.add(SDClip(start, finish, kind))
        except (KeyError, TypeError, ValueError):
            continue
    if raw and not rows:
        raise SDArchiveError(
            "El componente devolvió tramos que no corresponden a la fecha elegida."
        )
    return SDClips(
        sorted(rows, key=lambda r: (r.start, r.end, r.kind), reverse=True),
        result.get("truncated") is True,
    )


def list_person_events(cam, password, day, *, cancelled=None):
    """List explicitly human-tagged media for a camera-local day. No pixels are requested.

    A mark on a recording identifies the whole file, never an exact detection time.
    A snapshot may have the same start and end. Keep original bounds when spanning days.
    """
    begin, last, result = _day_response(cam, password, day, "people", cancelled)
    message = "La cámara no devolvió un índice válido de archivos con detección de personas."
    raw, partial = result.get("rows"), result.get("truncated", False)
    if not isinstance(raw, list) or len(raw) > _MAX_ROWS or type(partial) is not bool:
        raise SDArchiveError(message)
    marks = set()
    invalid = False
    for row in raw:
        try:
            if not isinstance(row, dict) or row.get("kind") != "Persona":
                raise ValueError
            source = row["source"]
            if source not in ("recording", "snapshot"):
                raise ValueError
            start, end = _stamp(row["start"]), _stamp(row["end"])
            if start.strftime(_FORMAT) != row["start"] or end.strftime(_FORMAT) != row["end"]:
                raise ValueError
            if end < start or (start == end and source != "snapshot"):
                raise ValueError
            if not (begin <= start <= last or start < begin < end):
                raise ValueError
            marks.add(PersonMark(start, end, source))
        except (TypeError, KeyError, ValueError):
            invalid = True
    if invalid and not marks:
        raise SDArchiveError(message)
    return PersonMarks(sorted(marks, key=lambda r: (r.start, r.end, r.source), reverse=True), partial or invalid)


_KINDS = {
    "normal": "Continua",
    "continuous": "Continua",
    "regular": "Continua",
    "motion": "Movimiento",
    "alarm": "Alarma",
    "event": "Evento",
    "manual": "Manual",
    "all": "Grabación",
    "alarma": "Alarma",
    "movimiento": "Movimiento",
    "tarjeta": "Tarjeta",
    "analítica": "Analítica",
}


class StreamLease:
    """One growing DAV. Release the reader before calling close on this lease."""

    def __init__(self, temporary, path, cam, password, start, end, rate):
        self.path = path
        self._temporary = temporary
        self._connection = (dict(cam), password)
        self._interval = (start, end, rate)
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._writing = False

    def transfer(self, cancelled=None):
        """Run once from a background thread. The reader can start during transfer."""
        with self._lock:
            if self._stop.is_set():
                raise SDArchiveError(_CANCEL, code="cancelled")
            if self._connection is None:
                raise SDArchiveError("Este tramo ya fue solicitado.", code="invalid")
            cam, password = self._connection
            self._connection = None
            self._writing = True

        def stopped():
            return self._stop.is_set() or (cancelled is not None and cancelled())

        try:
            _cancelled(stopped)
            start, end, rate = self._interval
            request = _base(cam, password)
            request.update(operation="stream", output=str(self.path), rate=rate,
                           start=start.strftime(_FORMAT), end=end.strftime(_FORMAT))
            return _run(request, self.path.parent, stopped, self.path)
        except OSError:
            raise SDArchiveError("No se pudo leer la grabación temporal.", code="output") from None
        finally:
            with self._lock:
                self._writing = False
                temporary = self._temporary if self._stop.is_set() else None
                if temporary is not None:
                    self._temporary = None
            if temporary is not None:
                temporary.cleanup()

    def close(self):
        with self._lock:
            self._stop.set()
            self._connection = None
            temporary = None if self._writing else self._temporary
            if temporary is not None:
                self._temporary = None
        if temporary is not None:
            temporary.cleanup()


def prepare_stream(cam, password, start, end, rate):
    if (
        type(start) is not datetime or type(end) is not datetime
        or start.tzinfo is not None or end.tzinfo is not None
        or not timedelta(seconds=1) <= end - start <= timedelta(minutes=10)
        or type(rate) is not int or rate not in (1, 2, 4)
    ):
        raise SDArchiveError("Elegí un tramo local de hasta diez minutos y una velocidad válida.",
                             code="invalid")
    temporary = _temporary()
    try:
        path = Path(temporary.name).resolve() / "grabacion.dav"
        path.touch(mode=0o600, exist_ok=False)
        return StreamLease(temporary, path, cam, password, start, end, rate)
    except OSError:
        temporary.cleanup()
        raise SDArchiveError(_SPACE, code="output") from None
    except BaseException:
        temporary.cleanup()
        raise


def fetch_clip(cam, password, start, end, *, cancelled=None, source_rate=None):
    """Acquire a bounded temporary recording. Its caller owns the returned ClipLease."""
    if (
        type(start) is not datetime
        or type(end) is not datetime
        or start.tzinfo is not None
        or end.tzinfo is not None
        or not timedelta(seconds=1) <= end - start <= timedelta(days=1)
    ):
        raise SDArchiveError(
            "Elegí un tramo de entre un segundo y un día en la hora local de la cámara."
        )
    _cancelled(cancelled)
    if source_rate is not None and (
        type(source_rate) is not int or source_rate not in (1, 2, 4)
        or end - start > timedelta(minutes=2)
    ):
        raise SDArchiveError("Tramo o velocidad de reproducción directa inválidos.", code="invalid")
    request = _base(cam, password)
    temporary = _temporary()
    try:
        folder = Path(temporary.name).resolve()
        filename = folder / "grabacion.dav"
        filename.touch(mode=0o600, exist_ok=False)
        request.update(
            operation="download" if source_rate is None else "replay",
            start=start.strftime(_FORMAT),
            end=end.strftime(_FORMAT),
            output=str(filename),
        )
        if source_rate is not None:
            request["rate"] = source_rate
        _run(request, folder, cancelled, filename)
        _cancelled(cancelled)
        _monitor(folder, filename)
        if not filename.exists() or not filename.stat().st_size:
            raise SDArchiveError("La cámara no entregó datos de video para ese tramo.")
        return ClipLease(temporary, filename)
    except OSError:
        temporary.cleanup()
        raise SDArchiveError("No se pudo preparar el archivo temporal de reproducción.") from None
    except BaseException:
        temporary.cleanup()
        raise


def _photo_token(value):
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value) is not None


def list_snapshots(cam, password, day, *, cancelled=None):
    """List only camera-local stills, without downloading media or exposing camera paths."""
    begin, last, result = _day_response(cam, password, day, "snapshots", cancelled)
    rows, partial = result.get("rows"), result.get("truncated", False)
    invalid = "La cámara no devolvió un catálogo válido de capturas."
    if not isinstance(rows, list) or len(rows) > _MAX_ROWS or type(partial) is not bool:
        raise SDArchiveError(invalid)
    by_token = {}
    conflicting = set()
    for row in rows:
        try:
            if not isinstance(row, dict) or not _photo_token(row.get("token")):
                raise ValueError
            stamp = _stamp(row["time"])
            if stamp.strftime(_FORMAT) != row["time"] or not begin <= stamp <= last:
                raise ValueError
            token = row["token"]
            if token in by_token and by_token[token].time != stamp:
                conflicting.add(token)
                partial = True
                continue
            by_token[token] = Photo(stamp, token)
        except (KeyError, TypeError, ValueError):
            partial = True
    photos = [p for token, p in by_token.items() if token not in conflicting]
    if rows and not photos:
        raise SDArchiveError(invalid)
    return Photos(
        sorted(photos, key=lambda p: (p.time, p.token), reverse=True), partial
    )


def _validate_snapshot(path):
    """Check both the bounded file and a small decoded JPEG preview before returning a lease."""
    invalid = "La cámara no entregó una captura JPEG válida."
    # One read of one bounded regular inode. Neither the token nor the path crosses into GUI errors.
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    with os.fdopen(os.open(path, flags), "rb") as reader:
        info = os.fstat(reader.fileno())
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_nlink != 1
            or info.st_mode & 0o077
            or not 4 <= info.st_size <= _MAX_PHOTO
        ):
            raise SDArchiveError(invalid)
        data = reader.read(_MAX_PHOTO + 1)
    if (
        len(data) != info.st_size
        or not data.startswith(b"\xff\xd8\xff")
        or not data.endswith(b"\xff\xd9")
    ):
        raise SDArchiveError(invalid)
    # Inspect dimensions before decoding and avoid allocating a full image just to validate it.
    from PySide6.QtCore import QBuffer, QByteArray, QIODevice, QSize, Qt
    from PySide6.QtGui import QImageReader

    buffer = QBuffer()
    buffer.setData(QByteArray(data))
    if not buffer.open(QIODevice.OpenModeFlag.ReadOnly):
        raise SDArchiveError(invalid)
    image = QImageReader(buffer, b"jpeg")
    image.setAutoDetectImageFormat(False)
    if not image.canRead():
        raise SDArchiveError(invalid)
    size = image.size()
    if (
        not size.isValid()
        or size.isEmpty()
        or max(size.width(), size.height()) > 16384
        or size.width() * size.height() > _PHOTO_PIXELS
    ):
        raise SDArchiveError(
            "Las dimensiones de la captura JPEG no son válidas para el visor."
        )
    if max(size.width(), size.height()) > 128:
        preview = size.scaled(QSize(128, 128), Qt.AspectRatioMode.KeepAspectRatio)
        image.setScaledSize(QSize(max(1, preview.width()), max(1, preview.height())))
    if image.read().isNull():
        raise SDArchiveError(invalid)


def fetch_snapshot(cam, password, day, token, *, cancelled=None):
    """Resolve the opaque selector against the SDK catalog and return a private JPEG lease."""
    if not _photo_token(token):
        raise SDArchiveError("Identificador de captura inválido.")
    begin, last = _day_bounds(day)
    _cancelled(cancelled)
    request = _base(cam, password)
    temporary = _temporary()
    try:
        folder = Path(temporary.name).resolve()
        filename = folder / "captura.jpg"
        filename.touch(mode=0o600, exist_ok=False)
        request.update(
            operation="snapshot",
            token=token,
            start=begin.strftime(_FORMAT),
            end=last.strftime(_FORMAT),
            output=str(filename),
        )
        _run(request, folder, cancelled, filename)
        _cancelled(cancelled)
        _monitor(folder, filename, photo=True)
        _validate_snapshot(filename)
        _cancelled(cancelled)
        return ClipLease(temporary, filename)
    except OSError:
        temporary.cleanup()
        raise SDArchiveError(
            "No se pudo preparar el archivo temporal de la captura."
        ) from None
    except BaseException:
        temporary.cleanup()
        raise
