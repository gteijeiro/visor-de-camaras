"""Day timeline for an in-memory catalog of recordings in camera-local time."""

from bisect import bisect_left, bisect_right
from datetime import date, datetime, time, timedelta
from math import ceil, floor

from PySide6.QtCore import QDate, QEvent, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPalette, QPen
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QSizePolicy,
    QSlider,
    QToolTip,
    QVBoxLayout,
    QWidget,
)
from ui_controls import tool_action

_DAY = 86400
_WIDTHS = (_DAY, 43200, 21600, 10800, 3600, 1800, 900, 300, 60)
_TICKS = (
    1,
    2,
    5,
    10,
    15,
    30,
    60,
    120,
    300,
    600,
    900,
    1800,
    3600,
    7200,
    10800,
    14400,
    21600,
    43200,
    86400,
)
_KEYS = (
    "Clic para elegir una hora. También podés arrastrar el cabezal y soltar al llegar a la hora. "
    "Izquierda y derecha recorren los tramos. "
    "Mayús y flechas mueven un minuto. Más y menos cambian la escala. "
    "Re Pág y Av Pág desplazan la vista. Inicio y Fin van a los extremos del día. "
    "Usá el trackpad para desplazarte. Pellizcá o usá Control y la rueda para ampliar."
)


def _clock(second, full=False):
    h, rem = divmod(int(second), 3600)
    m, s = divmod(rem, 60)
    return f"{h:02d}:{m:02d}:{s:02d}" if full else f"{h:02d}:{m:02d}"


_PERSON_TYPES = frozenset(
    ("persona", "persona detectada", "detección de persona", "human detection", "person detected")
)


def _runs(spans):
    """Merge adjoining pixels' source intervals once; preserve exact rows separately."""
    result = []
    for a, b, _ in spans:
        if result and a <= result[-1][1]:
            result[-1] = (result[-1][0], max(result[-1][1], b))
        else:
            result.append((a, b))
    return result


class SDTimeline(QWidget):
    """A click or keyboard selection reports (original row index or -1, local datetime).

    Never starts playback. An index of -1 means no row covers that time. A table can
    reflect selection back with set_selected(), which never emits selection_changed.
    """

    selection_changed = Signal(int, object)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._midnight = datetime.combine(date.today(), time.min)
        self._rows = []
        self._spans = []
        self._starts = []
        self._by_row = {}
        self._origin = 0
        self._level = 0
        self._second = None
        self._index = -1
        self._partial = False
        self._runs, self._people, self._people_base = [], [], []
        self._movement, self._points = [], []
        self._cursor = None
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(3)
        bar = self.toolbar = QHBoxLayout()
        bar.setSpacing(4)
        caption = QLabel("Línea de tiempo")
        bar.addWidget(caption)
        self.scale_label = QLabel()
        self.scale_label.setAccessibleDescription("Intervalo visible")
        bar.addWidget(self.scale_label)
        self.play_clock = QLabel()
        self.play_clock.setAccessibleDescription("Hora de la grabación en reproducción")
        self.play_clock.setToolTip("Hora del video en la cámara")
        bar.addWidget(self.play_clock)
        self.pointer_time = QLabel()
        self.pointer_time.setAccessibleDescription("Hora señalada en la línea de tiempo")
        self.pointer_time.setMinimumWidth(
            self.pointer_time.fontMetrics().horizontalAdvance("00:00:00") + 6
        )
        self.pointer_time.setAlignment(Qt.AlignmentFlag.AlignCenter)
        bar.addWidget(self.pointer_time)
        bar.addStretch()

        def button(icon, name, action):
            b = tool_action(self, name, icon, action)
            bar.addWidget(b)
            return b

        self.prev_button = button("back", "Desplazar la vista hacia atrás", lambda: self._pan(-1))
        self.next_button = button("next", "Desplazar la vista hacia adelante", lambda: self._pan(1))
        self.less_button = button("zoom_out", "Alejar la línea de tiempo", lambda: self._zoom(-1))
        self.more_button = button("zoom_in", "Ampliar la línea de tiempo", lambda: self._zoom(1))
        self.day_button = button("fit", "Ver el día completo", self.show_day)
        layout.addLayout(bar)
        self.canvas = _DayStrip(self)
        self.canvas.setAccessibleName("Línea de tiempo de las grabaciones")
        self.canvas.setToolTip(_KEYS)
        self.canvas.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setFocusProxy(self.canvas)
        layout.addWidget(self.canvas)
        self.detail = QLabel()
        self.detail.setTextFormat(Qt.TextFormat.PlainText)
        self.detail.setWordWrap(True)
        layout.addWidget(self.detail)
        self._refresh()

    @property
    def _width(self):
        return _WIDTHS[self._level]

    def set_day(self, day, clips):
        if isinstance(day, QDate):
            day = day.toPython()
        if isinstance(day, str):
            day = date.fromisoformat(day)
        if isinstance(day, datetime):
            day = day.date()
        self.canvas._dragging = False
        self.canvas._point(None)
        self._midnight = datetime.combine(day, time.min)
        self._rows = list(clips)
        self._partial = getattr(clips, "truncated", False)
        self._spans = []
        for i, row in enumerate(self._rows):
            # A file crossing midnight is painted only on the selected day.
            start = max(0, floor((row.start - self._midnight).total_seconds()))
            end = min(_DAY, ceil((row.end - self._midnight).total_seconds()))
            if end > start:
                self._spans.append((start, end, i))
        self._spans.sort()
        self._runs = _runs(self._spans)
        self._points = []
        self._people_base = self._people = _runs(
            s for s in self._spans if self._rows[s[2]].kind.casefold().strip() in _PERSON_TYPES
        )
        self._movement = _runs(
            s
            for s in self._spans
            if self._rows[s[2]].kind.casefold().strip()
            in {"motion", "movimiento", "motion detection", "detección de movimiento"}
        )
        self._cursor = None
        self.play_clock.clear()
        self._starts = [s for s, _, _ in self._spans]
        self._by_row = {i: (s, e) for s, e, i in self._spans}
        self._origin, self._level, self._second, self._index = 0, 0, None, -1
        self._refresh()

    def show_day(self):
        self._level, self._origin = 0, 0
        self._refresh()

    def set_selected(self, index):
        """Sync the table's selected row without emitting a signal or starting a clip."""
        if index not in self._by_row:
            self._index, self._second = -1, None
        else:
            if self._index != index or self._second is None:
                self._second = self._by_row[index][0]
            self._index = index
            self._reveal()
        self._refresh()

    def set_person_events(self, marks):
        """Overlay verified person events; a matching recording only narrows the time to its span."""
        spans = [(s, e, 0) for s, e in self._people_base]
        points = set()
        for mark in marks:
            try:
                start = floor((mark.start - self._midnight).total_seconds())
                if mark.source == "snapshot" and 0 <= start < _DAY:
                    points.add(start)
                elif mark.source == "recording":
                    a = max(0, start)
                    b = min(_DAY, ceil((mark.end - self._midnight).total_seconds()))
                    if b > a:
                        spans.append((a, b, 0))
            except (AttributeError, OverflowError, TypeError, ValueError):
                continue
        self._people = _runs(sorted(spans))
        self._points = sorted(points)
        self._refresh()

    def set_cursor(self, moment):
        """Follow playback as it leaves the visible range, unless the user has panned away."""
        at = floor((moment - self._midnight).total_seconds()) if moment is not None else None
        if self._cursor == at:
            return
        previous = self._cursor if self._cursor is not None else self._second
        self._cursor = at
        self.play_clock.setText("▶ " + _clock(at, True) if at is not None and 0 <= at <= _DAY else "")
        if (at is not None and previous is not None and self._width < _DAY
                and self._origin <= previous < self._origin + self._width
                and not self._origin <= at < self._origin + self._width):
            self._origin = self._bound(at - self._width * 0.2)
            self._refresh()
        else:
            self.canvas.update()

    def _reveal(self):
        if (
            self._second is not None
            and not self._origin <= self._second < self._origin + self._width
        ):
            self._origin = self._bound(self._second - self._width // 2)

    def _bound(self, origin):
        return max(0, min(_DAY - self._width, round(origin)))

    def _zoom(self, direction, anchor=None):
        old = self._width
        if anchor is None:
            anchor = self._second
        if anchor is None or not self._origin <= anchor <= self._origin + old:
            anchor = self._origin + old / 2
        fraction = (anchor - self._origin) / old
        self._level = max(0, min(len(_WIDTHS) - 1, self._level + direction))
        self._origin = self._bound(anchor - self._width * fraction)
        self._refresh()

    def _pan(self, direction):
        self._origin = self._bound(self._origin + direction * self._width * 0.75)
        self._refresh()

    def _cover(self, second):
        # The most recently started containing file wins when the camera reports overlaps.
        hi = bisect_right(self._starts, second)
        for pos in range(hi - 1, -1, -1):
            _, end, index = self._spans[pos]
            if second < end:
                return index
        return -1

    def _choose(self, second, index=None):
        second = max(0, min(_DAY - 1, int(second)))
        self._cursor = None
        self._index = self._cover(second) if index is None else index
        self._second = second
        self._reveal()
        self._refresh()
        self.selection_changed.emit(self._index, self._midnight + timedelta(seconds=second))

    def _step(self, direction):
        if not self._spans:
            return
        if self._index in self._by_row:
            start, end = self._by_row[self._index]
            pos = bisect_left(self._spans, (start, end, self._index)) + direction
        elif self._second is None:
            pos = 0 if direction > 0 else len(self._spans) - 1
        else:
            pos = (
                bisect_right(self._starts, self._second)
                if direction > 0
                else bisect_left(self._starts, self._second) - 1
            )
        if 0 <= pos < len(self._spans):
            at, _, index = self._spans[pos]
            self._choose(at, index)

    def _description(self, index, second):
        t = _clock(second, True)
        if index < 0:
            return f"A las {t} no figura ningún tramo en la lista."
        row = self._rows[index]

        def fmt(value):
            return value.strftime(
                "%H:%M:%S" if value.date() == self._midnight.date() else "%d/%m %H:%M:%S"
            )

        return f"{t} · Tramo de {fmt(row.start)} a {fmt(row.end)} · {row.kind}"

    def _refresh(self):
        left, right = self._origin, self._origin + self._width
        show_seconds = self._width <= 300 or left % 60 != 0 or right % 60 != 0
        self.scale_label.setText(f"{_clock(left, show_seconds)} – {_clock(right, show_seconds)}")
        self.less_button.setEnabled(self._level > 0)
        self.more_button.setEnabled(self._level < len(_WIDTHS) - 1)
        self.day_button.setEnabled(self._level > 0)
        self.prev_button.setEnabled(left > 0)
        self.next_button.setEnabled(right < _DAY)
        for control in (self.prev_button, self.next_button, self.less_button, self.day_button):
            control.setVisible(self._level > 0)
        if self._second is not None:
            text = self._description(self._index, self._second)
        elif self._spans:
            text = "Las barras indican grabaciones. Elegí una hora en la línea."
        else:
            text = "No hay tramos en la lista para mostrar en la línea."
        if self._people:
            text += " Persona · barra superior si hubo detección dentro del tramo."
        if self._points:
            text += " Persona · punto a la hora de la captura."
        if self._movement:
            text += " Movimiento · franja inferior."
        if self._partial:
            text += " Lista parcial."
        self.detail.setText(text)
        old = self.canvas.blockSignals(True)
        self.canvas.setValue(self._second or 0)
        self.canvas.blockSignals(old)
        self.canvas.setAccessibleDescription(f"{self.scale_label.text()}. {text} {_KEYS}")
        self.canvas.update()


class _DayStrip(QSlider):
    def __init__(self, timeline):
        super().__init__(Qt.Orientation.Horizontal, timeline)
        self.setRange(0, _DAY - 1)
        self.setSingleStep(1)
        self.valueChanged.connect(timeline._choose)
        self.timeline = timeline
        self._pinch = 0.0
        self._dragging = False
        self._hover = None
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.CrossCursor)
        self._pan_remainder = 0.0
        self.setMinimumHeight(58)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def sizeHint(self):
        return QSize(240, max(58, 38 + self.fontMetrics().height()))

    def minimumSizeHint(self):
        return self.sizeHint()

    def _track(self):
        # Leave enough room for centered tick text at the start/end of the day.
        pad = max(22, self.fontMetrics().horizontalAdvance("00:00") / 2 + 3)
        return QRectF(pad, 11, max(1, self.width() - 2 * pad), 18)

    def _pixel(self, second):
        v = self.timeline
        r = self._track()
        return r.left() + (second - v._origin) * r.width() / v._width

    def _second_at(self, x):
        v = self.timeline
        r = self._track()
        rel = max(0, min(1, (x - r.left()) / r.width()))
        return min(_DAY - 1, v._origin + min(v._width - 1, int(rel * v._width)))

    def paintEvent(self, ev):
        v = self.timeline
        p = QPainter(self)
        r = self._track()
        palette = self.palette()
        dark = palette.color(QPalette.ColorRole.Window).lightness() < 128
        ink = palette.color(QPalette.ColorRole.WindowText)
        track = QColor("#354851" if dark else "#d5dfe2")
        fill = QColor("#57c5b3" if dark else "#18786e")
        selected = QColor("#85b9ff" if dark else "#3269ab")
        person = QColor("#d2a7ff" if dark else "#6938a5")
        movement = QColor("#ffbe60" if dark else "#905300")
        p.fillRect(r, track)
        left, right = v._origin, v._origin + v._width

        factor = r.width() / v._width

        def paint_span(start, end, color, marker=False, motion=False):
            x0, x1 = [r.left() + (s - left) * factor for s in (max(left, start), min(right, end))]
            if x1 > x0:
                p.fillRect(
                    QRectF(
                        x0,
                        2 if marker else (r.bottom() - 3 if motion else r.top()),
                        x1 - x0,
                        4 if marker else (3 if motion else r.height()),
                    ),
                    color,
                )

        for start, end in v._runs:
            if start >= right:
                break
            if end > left:
                paint_span(start, end, fill)
        if v._index in v._by_row:
            start, end = v._by_row[v._index]
            if start < right and end > left:
                paint_span(start, end, selected)
        for start, end in v._people:
            if start >= right:
                break
            if end > left:
                paint_span(start, end, person, True)
        for start, end in v._movement:
            if start >= right:
                break
            if end > left:
                paint_span(start, end, movement, motion=True)
        # Multiple snapshots in the same screen pixel are combined only for drawing.
        first = bisect_left(v._points, left)
        last = bisect_left(v._points, right)
        if last > first:
            p.setPen(QPen(palette.color(QPalette.ColorRole.WindowText), 1))
            p.setBrush(person)
            previous = None
            for sec in v._points[first:last]:
                x = round(r.left() + (sec - left) * factor)
                if x != previous:
                    p.drawEllipse(QRectF(x - 3.5, 0.5, 7, 7))
                    previous = x
            p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(ink, 1))
        fm = self.fontMetrics()
        wanted = v._width * (fm.horizontalAdvance("00:00:00") + 18) / r.width()
        step = next((s for s in _TICKS if s >= wanted), _DAY)
        s = ceil(left / step) * step
        while s <= right:
            x = self._pixel(s)
            p.drawLine(round(x), int(r.bottom()), round(x), int(r.bottom()) + 4)
            label = _clock(s, step < 60)
            label_w = fm.horizontalAdvance(label)
            xtext = max(0, min(self.width() - label_w, x - label_w / 2))
            p.drawText(round(xtext), int(r.bottom()) + 6 + fm.ascent(), label)
            s += step
        cursor = self._hover if self._dragging else (v._second if v._cursor is None else v._cursor)
        if cursor is not None and left <= cursor < right:
            x = round(self._pixel(cursor))
            p.setPen(QPen(palette.color(QPalette.ColorRole.Window), 4))
            p.drawLine(x, 2, x, int(r.bottom()))
            p.setPen(QPen(ink, 2))
            p.drawLine(x, 2, x, int(r.bottom()))
        if not self._dragging and self._hover is not None and left <= self._hover < right:
            x = round(self._pixel(self._hover))
            p.setPen(QPen(ink, 1, Qt.PenStyle.DashLine))
            p.drawLine(x, 1, x, int(r.bottom()))
        if self.hasFocus():
            p.setPen(QPen(ink, 1, Qt.PenStyle.DashLine))
            p.drawRect(self.rect().adjusted(1, 1, -2, -2))
        p.end()

    def _point(self, second):
        if second != self._hover:
            self._hover = second
            self.timeline.pointer_time.setText(_clock(second, True) if second is not None else "")
            self.update()

    def mousePressEvent(self, event):
        if (
            event.button() == Qt.MouseButton.LeftButton
            and self._track().left() <= event.position().x() <= self._track().right()
        ):
            self.setFocus(Qt.FocusReason.MouseFocusReason)
            self._dragging = True
            self._point(self._second_at(event.position().x()))
            self.update()
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        x = event.position().x()
        if self._dragging or self._track().left() <= x <= self._track().right():
            self._point(self._second_at(x))
        else:
            self._point(None)
        event.accept()

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self._dragging:
            self._dragging = False
            at = self._second_at(event.position().x())
            self._point(at if self.rect().contains(event.position().toPoint()) else None)
            self.timeline._choose(at)
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def leaveEvent(self, event):
        if not self._dragging:
            self._point(None)
        super().leaveEvent(event)

    def wheelEvent(self, event):
        if self._dragging:
            event.accept()
            return
        if event.modifiers() & Qt.KeyboardModifier.ControlModifier and event.angleDelta().y():
            self.timeline._zoom(
                1 if event.angleDelta().y() > 0 else -1, self._second_at(event.position().x())
            )
            event.accept()
            return
        v = self.timeline
        if v._level:
            pixels = event.pixelDelta()
            angle = event.angleDelta()
            if not pixels.isNull():
                delta = -(pixels.x() if abs(pixels.x()) >= abs(pixels.y()) else pixels.y())
                shift = delta * v._width / self._track().width()
            else:
                delta = -(angle.x() if abs(angle.x()) >= abs(angle.y()) else angle.y())
                shift = delta * v._width / 1440
            if shift:
                shift += self._pan_remainder
                self._pan_remainder = shift - round(shift)
                v._origin = v._bound(v._origin + round(shift))
                v._refresh()
                event.accept()
                return
        event.ignore()

    def keyPressEvent(self, event):
        v, key = self.timeline, event.key()
        if self._dragging:
            if key == Qt.Key.Key_Escape:
                self._dragging = False
                self._point(None)
                self.update()
            event.accept()
            return
        if key in (Qt.Key.Key_Left, Qt.Key.Key_Right):
            sign = 1 if key == Qt.Key.Key_Right else -1
            if event.modifiers() & Qt.KeyboardModifier.ShiftModifier:
                at = v._second if v._second is not None else v._origin
                v._choose(at + 60 * sign)
            else:
                v._step(sign)
        elif key in (Qt.Key.Key_Home, Qt.Key.Key_End):
            v._choose(0 if key == Qt.Key.Key_Home else _DAY - 1)
        elif key in (Qt.Key.Key_Plus, Qt.Key.Key_Equal, Qt.Key.Key_Minus):
            v._zoom(-1 if key == Qt.Key.Key_Minus else 1)
        elif key in (Qt.Key.Key_PageDown, Qt.Key.Key_PageUp):
            v._pan(1 if key == Qt.Key.Key_PageDown else -1)
        else:
            super().keyPressEvent(event)
            return
        event.accept()

    def event(self, ev):
        if ev.type() in (QEvent.Type.WindowDeactivate, QEvent.Type.Hide) and getattr(
            self, "_dragging", False
        ):
            self._dragging = False
            self._point(None)
        if ev.type() == QEvent.Type.NativeGesture:
            if self._dragging:
                return True
            if ev.gestureType() == Qt.NativeGestureType.BeginNativeGesture:
                self._pinch = 0.0
            elif ev.gestureType() == Qt.NativeGestureType.ZoomNativeGesture:
                self._pinch += ev.value()
                if abs(self._pinch) >= 0.14:
                    self.timeline._zoom(
                        1 if self._pinch > 0 else -1, self._second_at(ev.position().x())
                    )
                    self._pinch = 0.0
                return True
        if (
            ev.type() == QEvent.Type.ToolTip
            and not self._dragging
            and self._track().left() <= ev.pos().x() <= self._track().right()
        ):
            at = self._second_at(ev.pos().x())
            label = self.timeline._description(self.timeline._cover(at), at)
            QToolTip.showText(ev.globalPos(), label, self)
            return True
        return super().event(ev)
