"""Day selection and asynchronous catalog state for the local playback timeline."""
from datetime import datetime, timedelta
import threading

from PySide6.QtCore import QDate, QTimer, Signal, Qt
from PySide6.QtWidgets import QDateEdit, QHBoxLayout, QLabel, QVBoxLayout, QWidget

from archive_view_data import catalog_note, service_for
from sd_archive import SDArchiveError, list_day, list_person_events
from sd_timeline import SDTimeline
from vault import get_secret
from ui_controls import tool_action


def _segment_end(start, end, chunk_factor):
    # Avoid opening a second camera transfer just for the last 1–4 seconds of a file.
    duration = timedelta(seconds=12 * chunk_factor)
    return end if end - start <= duration + timedelta(seconds=4) else start + duration


class DayArchive(QWidget):
    play_requested = Signal(object, object)
    stop_requested = Signal()
    notice = Signal(str)

    def __init__(self, work, parent=None, *, date_bar=None):
        super().__init__(parent)
        self._work = work
        self.cam = None
        self.rows = []
        self._loaded = False
        self._cancel = threading.Event()
        self._pending = None
        self._clip_message = ""
        self._marks = []
        self._last_view = None
        self._force_refresh = False
        self._debounce = QTimer(self, singleShot=True, interval=280)
        self._debounce.timeout.connect(self._play_pending)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(3)
        self.date_controls = QWidget()
        bar = QHBoxLayout(self.date_controls)
        bar.setContentsMargins(0, 0, 0, 0)
        bar.setSpacing(3)
        previous = tool_action(self, "Día anterior", "back", lambda: self.date.setDate(self.date.date().addDays(-1)))
        bar.addWidget(previous)
        self.date = QDateEdit(QDate.currentDate())
        self.date.setDisplayFormat("dd/MM/yyyy")
        self.date.setCalendarPopup(True)
        self.date.setAccessibleName("Día de la línea de tiempo")
        self.date.setToolTip("Cambiar fecha de grabación")
        bar.addWidget(self.date)
        forward = tool_action(self, "Día siguiente", "next", lambda: self.date.setDate(self.date.date().addDays(1)))
        bar.addWidget(forward)
        self.reload = tool_action(self, "Actualizar grabaciones", "refresh", lambda: self.reload_day(force=True))
        bar.addWidget(self.reload)
        self.track = SDTimeline(self)
        if date_bar is None:
            self.track.toolbar.insertWidget(0, self.date_controls)
        else:
            date_bar.insertWidget(1, self.date_controls)
        layout.addWidget(self.track)
        self.info = QLabel()
        self.info.setAccessibleDescription("Estado del historial de la tarjeta")
        self.info.setWordWrap(True)
        self.info.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(self.info)
        self.track.selection_changed.connect(self._select)
        self.date.dateChanged.connect(self.reload_day)

    def configure(self, cam):
        if cam == self.cam:
            return
        self.cam = dict(cam) if cam else None
        self.reload_day()

    def cancel_pick(self):
        self._pending = None
        self._debounce.stop()

    def shutdown(self):
        self.cancel_pick()
        self._cancel.set()

    def showEvent(self, event):
        super().showEvent(event)
        QTimer.singleShot(0, self, self._ensure_loaded)

    def hideEvent(self, event):
        if service_for(self) is not None:
            self.shutdown()
            self._loaded = False
        super().hideEvent(event)

    def reload_day(self, *_, force=False):
        self.shutdown()
        self._loaded = False
        self._force_refresh = force
        view = (self.cam, self.date.date().toPython())
        if self._last_view != view:
            self._last_view = view
            self.rows = []
            self._marks = []
            self._clip_message = ""
            self.track.set_day(self.date.date(), [])
            self.track.set_person_events([])
            self.info.clear()
            self.stop_requested.emit()
        self._ensure_loaded()

    def _ensure_loaded(self):
        cam = self.cam
        if not self.isVisible() or not cam or self._loaded:
            return
        day = self.date.date().toPython()
        service = service_for(self)
        force, self._force_refresh = self._force_refresh, False
        self._loaded = True
        self._cancel = stop = threading.Event()
        self.info.setText("Actualizando el índice de la tarjeta…" if force else "Abriendo el catálogo…")

        def catalog(kind):
            if service is not None:
                return service.get(cam, day, kind, force=force, cancelled=stop.is_set)
            key = get_secret("camera." + cam["id"])
            if not key:
                raise SDArchiveError("Falta la clave local de la cámara.")
            read = list_day if kind == "clips" else list_person_events
            return read(cam, key, day, cancelled=stop.is_set)

        def shown(rows):
            if stop.is_set():
                return
            if self.rows != rows or getattr(self.rows, "truncated", False) != getattr(rows, "truncated", False):
                self.track.set_day(day, rows)
                self.track.set_person_events(self._marks)
            self.rows = rows
            self._clip_message = (
                f"{len(rows)} tramos" + (" (lista parcial)" if getattr(rows, "truncated", False) else "")
                if rows else "Sin grabaciones en el catálogo de este día"
            )
            note = catalog_note(rows)
            if note:
                self._clip_message += " · " + note
            self.info.setText(self._clip_message + " · Consultando las marcas de persona…")
            self._work(self, lambda: catalog("people"), marked, unavailable)

        def marked(marks):
            if stop.is_set():
                return
            self._marks = marks
            self.track.set_person_events(marks)
            persons = (f"{len(marks)} registros con marca de persona"
                       if marks else "Sin marcas de persona en este catálogo")
            if getattr(marks, "truncated", False):
                persons += " (lista parcial)"
            note = catalog_note(marks)
            if note and note not in self._clip_message:
                persons += ". " + note
            self.info.setText(self._clip_message + " · " + persons.rstrip(".") + ".")

        def unavailable(message):
            if not stop.is_set():
                self.info.setText(self._clip_message + " · Marcas de persona no disponibles. " + message)

        def failure(message):
            if not stop.is_set():
                kept = " Se conserva el índice que ya estaba abierto." if self.rows else ""
                self.info.setText(message + kept)

        self._work(self, lambda: catalog("clips"), shown, failure)

    def _select(self, index, moment):
        # Repeated arrow presses/drags collapse to a single transfer on release.
        self.cancel_pick()
        self.stop_requested.emit()
        if not isinstance(moment, datetime) or moment.date() != self.date.date().toPython():
            return
        if 0 <= index < len(self.rows) and self.rows[index].start <= moment < self.rows[index].end:
            self._pending = (moment, self.rows[index].end)
            self.notice.emit("Hora seleccionada " + moment.strftime("%H:%M:%S"))
        else:
            following = self.next_recording(moment)
            if following is None:
                self.notice.emit("No queda video en el catálogo de este día desde ese punto.")
                return
            start, end = following
            self._pending = (start, end)
            self.notice.emit("Sin video a las " + moment.strftime("%H:%M:%S")
                             + ". La reproducción empieza a las " + start.strftime("%H:%M:%S") + ".")
        self._debounce.start()

    def _play_pending(self):
        if self._pending:
            moment, end = self._pending
            self._pending = None
            midnight = (datetime.combine(moment.date() + timedelta(days=1), datetime.min.time())
                        if moment.date() != datetime.max.date() else datetime.max)
            self.play_requested.emit(moment, _segment_end(moment, min(end, midnight), 1))

    def next_span(self, after, chunk_factor=1):
        # A queued transfer is rechecked with the same size that determined its end.
        recording = self.next_recording(after)
        if recording:
            start, end = recording
            return start, _segment_end(start, end, chunk_factor)
        return None

    def continuous_recording(self, after):
        """Merge touching and overlapping catalog rows up to ten minutes or local midnight."""
        first = self.next_recording(after)
        if first is None:
            return None
        start, end = first
        if start.date() == datetime.max.date():
            midnight = datetime.max
        else:
            midnight = datetime.combine(start.date() + timedelta(days=1), datetime.min.time())
        limit = start + min(timedelta(minutes=10), midnight - start)
        end = min(end, limit)
        for row in sorted(self.rows, key=lambda r: r.start):
            if row.start > end or end >= limit:
                break
            end = min(limit, max(end, row.end))
        return start, end

    def next_recording(self, after):
        """Find playable camera time at/after 'after' within the current day's catalog."""
        day = self.date.date().toPython()
        if not isinstance(after, datetime) or after.tzinfo is not None or after.date() != day:
            return None
        boundary = datetime.combine(day + timedelta(days=1), datetime.min.time()) if day != datetime.max.date() else datetime.max
        # Catalog order is newest first; a file can overlap its neighbours or midnight.
        # Select chronologically, count overlap once, and never include a gap in the request.
        spans = ((max(after, row.start), min(row.end, boundary)) for row in self.rows)
        playable = [(a, b) for a, b in spans if a < b]
        if not playable:
            return None
        start = min(a for a, _ in playable)
        end = max(b for a, b in playable if a == start)
        return start, end
