"""Standalone diagnostic for a frame derived from a microSD event recording.

No snapshot download, cloud service, photo export, or display is involved.
"""

from datetime import date, datetime, time, timedelta

import sd_check


SD_EVENT_TYPES = frozenset({"Movimiento", "Alarma", "Analítica", "Evento", "Persona", "Tarjeta"})
_LENGTH = timedelta(seconds=6)


def event_preview_span(row, day, when=None):
    """Pick up to six seconds within this event and camera-local day, or None."""
    if row.kind not in SD_EVENT_TYPES:
        return None
    first = datetime.combine(day, time.min)
    limit = datetime.combine(day + timedelta(days=1), time.min) if day < date.max else datetime.max
    start, end = max(row.start, first), min(row.end, limit)
    if when is not None:
        if not start <= when < end:
            return None
        start = when
    if end - start < timedelta(seconds=1):
        return None
    return start, start + min(_LENGTH, end - start)


def _decode_preview(lease):
    """Run the gallery's one-shot frame decoder offscreen and immediately discard the image."""
    from PySide6.QtCore import QEventLoop, QTimer
    from PySide6.QtGui import QImage
    from photo_preview import FramePreview

    loop = QEventLoop()
    decoder = FramePreview(timeout_ms=10000)
    guard = QTimer()
    guard.setSingleShot(True)
    done = valid = False

    def finished(image, error):
        nonlocal done, valid
        done = True
        valid = error is None and isinstance(image, QImage) and not image.isNull()
        loop.quit()

    decoder.finished.connect(finished)
    guard.timeout.connect(loop.quit)
    try:
        guard.start(13000)
        decoder.start(lease)
        if not done:
            loop.exec()
        return valid
    finally:
        guard.stop()
        decoder.cancel()


def check_event_preview(index, when=""):
    """Report only status and whether a real preview frame was obtained.

    Use the first eligible event in gallery order (newest first), or the
    requested time if provided and actually covered by an event.
    """

    def report(status, frame=False):
        return {"estado": status, "cuadro": frame}

    try:
        offset, day, stamp = sd_check._parse(index, when)
    except (TypeError, ValueError):
        return report("entrada_invalida")
    try:
        with sd_check._quiet_native():
            from sd_archive import fetch_clip, list_day, SDArchiveError

            _app = sd_check._application()
            cam, password = sd_check._source(offset)
            if cam is None or not password:
                return report("sin_acceso")
            try:
                rows = list_day(cam, password, day)
                for row in rows:
                    span = event_preview_span(row, day, stamp)
                    if span:
                        with fetch_clip(cam, password, *span) as lease:
                            found = _decode_preview(lease)
                        return report("verificado" if found else "sin_cuadro", found)
                return report("catalogo_parcial" if rows.truncated else "sin_eventos")
            except SDArchiveError as exc:
                status = {
                    "auth": "acceso_rechazado",
                    "denied": "acceso_rechazado",
                    "unsupported": "no_admitido",
                    "connect": "sin_conexion",
                    "timeout": "tiempo_agotado",
                    "runtime": "componente_no_disponible",
                    "no_video": "sin_video",
                    "no_record": "sin_video",
                }.get(exc.code, "error")
                return report(status)
    except Exception:
        return report("error")
