"""Shared access to recording metadata for the viewer's Qt screens."""

from datetime import datetime
from contextlib import nullcontext


def media_priority(service):
    return service.media_priority() if service is not None else nullcontext()


def service_for(widget):
    """Resolve on the GUI thread; never access a QWidget from the camera worker."""
    while widget is not None:
        service = getattr(widget, "archive_service", None)
        if service is not None:
            return service
        widget = widget.parentWidget()
    return None


def catalog_note(rows):
    """Describe the age of a saved list without exposing camera or account details."""
    if not getattr(rows, "from_cache", False):
        return ""
    stamp = getattr(rows, "cached_at", None)
    try:
        when = datetime.fromtimestamp(stamp).strftime("%d/%m %H:%M")
    except (ValueError, OSError, TypeError, OverflowError):
        when = None
    note = "Copia local" + (f" del {when}." if when else ".")
    if getattr(rows, "refresh_error", None):
        return note + " No se pudo actualizar desde la cámara."
    if getattr(rows, "stale", False):
        return note + " La tarjeta puede haber cambiado."
    return note
