"""Private microSD diagnostic. The signed launcher's stdout contains only aggregate JSON."""

from contextlib import ExitStack, contextmanager
from datetime import date, datetime, time, timedelta
import os
from pathlib import Path
import re


def _parse(index, when):
    if not isinstance(index, str) or not re.fullmatch(r"[1-9][0-9]{0,2}", index):
        raise ValueError("Índice de cámara inválido.")
    if not when:
        return int(index) - 1, date.today(), None
    try:
        if re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", when):
            return int(index) - 1, date.fromisoformat(when), None
        if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}[T ][0-9]{2}:[0-9]{2}:[0-9]{2}", when):
            raise ValueError
        stamp = datetime.fromisoformat(when)
        return int(index) - 1, stamp.date(), stamp
    except (ValueError, TypeError):
        raise ValueError("Ingresá una fecha AAAA-MM-DD y, si querés, una hora HH:MM:SS.") from None


@contextmanager
def _quiet_native():
    # Some native libraries write directly to the OS descriptors before Qt logging is ready.
    # Used only inside standalone CLI commands. The launcher prints after return.
    with ExitStack() as stack, open(os.devnull, "wb") as sink:
        for fd in (1, 2):
            saved = os.dup(fd)
            stack.callback(os.close, saved)
            stack.callback(os.dup2, saved, fd)
            os.dup2(sink.fileno(), fd)
        yield


def _application():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    app.setApplicationName("VisorLocal")
    app.setOrganizationName("VisorLocal")
    return app


def _source(index):
    from PySide6.QtCore import QStandardPaths
    from cameras import load
    from vault import get_secret

    directory = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.AppDataLocation)
    local = [cam for cam in load(Path(directory) / "cameras.json") if cam.get("kind") == "local"]
    if index >= len(local):
        return None, None
    cam = local[index]
    return cam, get_secret("camera." + cam["id"])


def _span(rows, day, when):
    """Choose at most ten seconds from inside the day and an actual catalog entry."""
    begin = datetime.combine(day, time.min)
    tomorrow = begin + timedelta(days=1) if day != date.max else datetime.max
    spans = []
    for row in rows:
        a, b = max(row.start, begin), min(row.end, tomorrow)
        if b - a >= timedelta(seconds=1):
            spans.append((a, b))
    if not spans:
        return None
    preferred = when or tomorrow

    def key(pair):
        a, b = pair
        distance = max(a - preferred, preferred - b, timedelta(0))
        return (not a <= preferred < b, distance, a)

    a, b = min(spans, key=key)
    window = min(timedelta(seconds=10), b - a)
    # When probing a neighboring clip, start at its beginning. For a requested time,
    # keep the complete sample inside the actual recording, including at the day boundary.
    start = min(when, b - window) if when is not None and a <= when < b else a
    return start, start + window


def _decode(path, timeout_ms=18000):
    from PySide6.QtCore import QFile, QEventLoop, QIODevice, QTimer, QUrl
    from PySide6.QtMultimedia import QMediaPlayer, QVideoSink
    from player import _quiet_decoder_logs

    _quiet_decoder_logs()
    device = QFile(str(path))
    if not device.open(QIODevice.OpenModeFlag.ReadOnly):
        return 0, 0, 0
    player = QMediaPlayer()
    _quiet_decoder_logs()
    sink = QVideoSink()
    loop = QEventLoop()
    timer = QTimer()
    timer.setSingleShot(True)
    state = [0, 0, 0]
    finished = False

    def done(*_):
        nonlocal finished
        finished = True
        loop.quit()

    def frame_received(frame):
        if finished or not frame.isValid() or min(frame.width(), frame.height()) <= 0:
            return
        state[:] = [state[0] + 1, frame.width(), frame.height()]
        if state[0] >= 2:
            done()

    def status_changed(status):
        if status in (QMediaPlayer.MediaStatus.InvalidMedia, QMediaPlayer.MediaStatus.EndOfMedia):
            done()

    try:
        sink.videoFrameChanged.connect(frame_received)
        player.errorOccurred.connect(done)
        player.mediaStatusChanged.connect(status_changed)
        timer.timeout.connect(done)
        player.setVideoSink(sink)
        # No widget, framebuffer export, audio output, screenshot, or retained video frame.
        player.setSourceDevice(device, QUrl.fromLocalFile(str(path)))
        timer.start(timeout_ms)
        player.play()
        if not finished:
            loop.exec()
    finally:
        timer.stop()
        player.stop()
        player.setSource(QUrl())
        player.setVideoSink(None)
        device.close()
    return tuple(state)


def _failure(exc):
    # Only these static strings leave the process, even if an OS exception embeds a path
    # or a helper reports a filename, account name or address.
    msg = str(exc).lower()
    if "rechaz" in msg or "deneg" in msg or "permiso" in msg:
        return "Acceso rechazado."
    if "falta el componente" in msg or "biblioteca" in msg or "intérprete" in msg:
        return "Falta el componente de lectura de microSD."
    if "demasiado" in msg or "agotó" in msg:
        return "La cámara tardó demasiado en responder."
    if "espacio" in msg or "512 mib" in msg:
        return "No se pudo reservar espacio temporal para el tramo."
    if "no admite" in msg:
        return "La cámara no admite esta operación de microSD."
    if "conectar" in msg or "conexión" in msg:
        return "No se pudo establecer la conexión."
    return "No se pudo completar la operación."


def check_sd(index, when="", *, verify=False):
    """Return a safe summary for --check-sd / --verify-sd; never print helper data."""
    try:
        offset, day, stamp = _parse(index, when)
    except ValueError as exc:
        return {"estado": "error", "error": str(exc)}
    result = {"estado": "error"}
    phase = "acceso"
    try:
        with _quiet_native():
            from sd_archive import fetch_clip, list_day

            _app = _application()  # Keep the application alive until decoding finishes.
            cam, password = _source(offset)
            if cam is None or not password:
                return {
                    "estado": "error",
                    "error": "No hay una cámara local en esa posición." if cam is None
                    else "No se encontró el acceso de esta cámara.",
                }
            phase = "catálogo"
            rows = list_day(cam, password, day)
            result.update(grabaciones=len(rows), parcial=bool(getattr(rows, "truncated", False)))
            if verify:
                result.update(verificado=False, cuadros=0)
                span = _span(rows, day, stamp)
                if not span:
                    return dict(result, estado="sin_grabaciones")
                phase = "lectura"
                with fetch_clip(cam, password, *span) as lease:
                    phase = "reproducción"
                    count, width, height = _decode(lease.path)
                result.update(verificado=count >= 2, cuadros=count)
                if count:
                    result.update(ancho=width, alto=height)
                return dict(result, estado="verificado" if count >= 2 else "video_sin_verificar")
            return dict(result, estado="catálogo")
    except Exception as exc:
        return dict(result, fase=phase, error=_failure(exc))


def _archive_diagnostic(exc):
    fields = {"estado": "error", "error": _failure(exc), "code": exc.code or "internal"}
    if exc.code == "unsupported":
        fields["estado"] = "no_admitido"
    if exc.sdk_status is not None:
        fields["sdk_status"] = exc.sdk_status
    return fields


def check_events(index, when=""):
    """Compare broad clip categories with verified person metadata. Return only counts."""
    try:
        offset, day, _ = _parse(index, when)
    except ValueError as exc:
        return {"estado": "error", "error": str(exc), "code": "invalid"}
    result = {"estado": "error"}
    try:
        with _quiet_native():
            from sd_archive import SDArchiveError, list_day, list_person_events

            _app = _application()
            cam, password = _source(offset)
            if cam is None or not password:
                return {
                    "estado": "error",
                    "code": "invalid",
                    "error": "No hay una cámara local en esa posición." if cam is None
                    else "No se encontró el acceso de esta cámara.",
                }
            allowed = {
                "Continua", "Movimiento", "Alarma", "Evento", "Manual", "Grabación",
                "Tarjeta", "Analítica",
            }
            try:
                rows = list_day(cam, password, day)
                counts = {}
                for row in rows:
                    category = row.kind if row.kind in allowed else "Grabación"
                    counts[category] = counts.get(category, 0) + 1
                result["catalogo"] = {
                    "estado": "ok", "grabaciones": len(rows), "por_tipo": counts,
                    "parcial": rows.truncated,
                }
            except SDArchiveError as exc:
                result["catalogo"] = _archive_diagnostic(exc)
                # Never authenticate a second time following a credential rejection.
                if exc.code in ("auth", "denied"):
                    result["personas"] = {"estado": "no_consultado"}
                    return result
            try:
                marks = list_person_events(cam, password, day)
                result["personas"] = {
                    "estado": "parcial" if marks.truncated else ("ok" if marks else "sin_eventos"),
                    "tramos_con_marca": sum(m.source == "recording" for m in marks),
                    "capturas_con_marca": sum(m.source == "snapshot" for m in marks),
                    "parcial": marks.truncated,
                }
            except SDArchiveError as exc:
                result["personas"] = _archive_diagnostic(exc)
            if result["catalogo"]["estado"] == "ok" and result["personas"]["estado"] in (
                "ok", "sin_eventos",
            ) and not result["catalogo"]["parcial"]:
                result["estado"] = "ok"
            elif result["catalogo"]["estado"] == "ok" or result["personas"]["estado"] in (
                "ok", "sin_eventos", "parcial",
            ):
                result["estado"] = "parcial"
            return result
    except Exception as exc:
        return dict(result, error=_failure(exc), code="internal")


def check_snapshots(index, when=""):
    """Return only the selected local day's snapshot count. Never download images."""
    try:
        offset, day, _ = _parse(index, when)
    except (TypeError, ValueError):
        return {
            "estado": "error",
            "code": "invalid",
            "error": "Índice de cámara o fecha inválidos.",
        }
    try:
        with _quiet_native():
            from sd_archive import SDArchiveError, list_snapshots

            _app = _application()
            cam, password = _source(offset)
            if cam is None or not password:
                return {
                    "estado": "error",
                    "code": "invalid",
                    "error": "No hay una cámara local en esa posición."
                    if cam is None
                    else "No se encontró el acceso de esta cámara.",
                }
            try:
                rows = list_snapshots(cam, password, day)
                return {
                    "estado": "parcial"
                    if rows.truncated
                    else ("ok" if rows else "sin_capturas"),
                    "capturas": len(rows),
                    "parcial": rows.truncated,
                }
            except SDArchiveError as exc:
                return _archive_diagnostic(exc)
    except Exception as exc:
        return {"estado": "error", "code": "internal", "error": _failure(exc)}
