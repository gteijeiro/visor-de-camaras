"""Select an existing microSD clip without blocking the main Qt thread."""

from datetime import datetime
import queue
import threading

from PySide6.QtCore import QDate, Qt, QTime, QTimer
from PySide6.QtGui import QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView,
    QDateEdit,
    QDialog,
    QDialogButtonBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QTimeEdit,
    QVBoxLayout,
)
from archive_view_data import catalog_note, service_for
from sd_archive import SDArchiveError, list_day
from vault import get_secret


class _SDDialog(QDialog):
    def __init__(self, parent, cam, day):
        super().__init__(parent)
        self._cam = cam
        self._generation = 0
        self._cancel = threading.Event()
        self._replies = queue.Queue()
        self._rows = []
        self._loaded_day = None
        self.setWindowTitle("Grabaciones de la microSD")
        self.resize(650, 450)
        layout = QVBoxLayout(self)
        self.caption = QLabel()
        self.caption.setTextFormat(Qt.TextFormat.PlainText)
        self.caption.setText(f"{cam.get('name', 'Cámara')} · Hora local de la cámara")
        layout.addWidget(self.caption)
        toolbar = QHBoxLayout()
        self.day = QDateEdit()
        self.day.setCalendarPopup(True)
        self.day.setDisplayFormat("dd/MM/yyyy")
        value = QDate.fromString(str(day), "yyyy-MM-dd")
        self.day.setDate(value if value.isValid() else QDate.currentDate())
        self.day.setAccessibleName("Fecha de la grabación")
        toolbar.addWidget(self.day)
        self.reload = QPushButton("Volver a buscar")
        toolbar.addWidget(self.reload)
        toolbar.addStretch()
        hour_label = QLabel("&Hora")
        toolbar.addWidget(hour_label)
        self.at = QTimeEdit(QTime.currentTime())
        self.at.setDisplayFormat("HH:mm:ss")
        self.at.setAccessibleName("Hora que querés buscar")
        hour_label.setBuddy(self.at)
        toolbar.addWidget(self.at)
        self.jump = QPushButton("Ir a la hora")
        self.jump.setEnabled(False)
        self.jump.setToolTip(
            "Selecciona el tramo que contiene la hora indicada o el más cercano de la lista."
        )
        self.jump.clicked.connect(self._jump)
        toolbar.addWidget(self.jump)
        for key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            shortcut = QShortcut(key, self.at)
            shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
            shortcut.activated.connect(self._jump)
        layout.addLayout(toolbar)
        self.status = QLabel()
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.table = QTableWidget(0, 3)
        self.table.setHorizontalHeaderLabels(["Inicio", "Fin", "Tipo"])
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        layout.addWidget(self.table, 1)
        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        self.play = self.buttons.addButton("Reproducir", QDialogButtonBox.ButtonRole.AcceptRole)
        self.play.setEnabled(False)
        layout.addWidget(self.buttons)
        self.timer = QTimer(self)
        self.timer.setInterval(100)
        self.timer.timeout.connect(self._poll)
        self.reload.clicked.connect(lambda: self._load(force=True))
        self.day.dateChanged.connect(self._load)
        self.table.itemSelectionChanged.connect(
            lambda: self.play.setEnabled(self.selected() is not None)
        )
        self.table.cellDoubleClicked.connect(
            lambda *_: self.accept() if self.selected() is not None else None
        )
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)

    def _stop(self):
        self._generation += 1
        self._cancel.set()
        self.timer.stop()

    def done(self, r):
        self._stop()
        super().done(r)

    def _load(self, *_, force=False):
        self._stop()
        target = self.day.date().toPython()
        service = service_for(self)
        if self._loaded_day != target:
            self._loaded_day = target
            self.table.setRowCount(0)
            self._rows = []
            self.play.setEnabled(False)
            self.jump.setEnabled(False)
        self.reload.setEnabled(False)
        self.status.setText("Actualizando el índice de la tarjeta…" if force else "Abriendo el catálogo…")
        self._cancel = stop = threading.Event()
        generation, cam, replies = self._generation, self._cam, self._replies

        def read():
            try:
                if stop.is_set():
                    return
                if service is not None:
                    result = service.get(cam, target, "clips", force=force, cancelled=stop.is_set)
                else:
                    password = get_secret("camera." + cam["id"])
                    if not password:
                        raise SDArchiveError("Falta la clave local. Completala en Cámaras → Editar.")
                    result = list_day(cam, password, target, cancelled=stop.is_set)
                if not stop.is_set():
                    replies.put((generation, result, None))
            except SDArchiveError as err:
                if not stop.is_set():
                    replies.put((generation, None, str(err)))
            except Exception:
                if not stop.is_set():
                    replies.put(
                        (
                            generation,
                            None,
                            "No se pudo consultar la microSD con la credencial local.",
                        )
                    )

        self.timer.start()
        threading.Thread(target=read, daemon=True, name="Consulta de microSD").start()

    def _poll(self):
        while True:
            try:
                gen, rows, error = self._replies.get_nowait()
            except queue.Empty:
                return
            if gen == self._generation:
                break
        self.timer.stop()
        self.reload.setEnabled(True)
        if error:
            kept = " Se conserva el índice que ya estaba abierto." if self._rows else ""
            self.status.setText(error + kept)
            return
        previous = self.selected()
        self._rows = rows
        self.table.setRowCount(len(rows))
        day = self.day.date().toString("yyyy-MM-dd")
        for i, row in enumerate(rows):
            cols = [
                d.strftime("%H:%M:%S" if d.date().isoformat() == day else "%d/%m %H:%M:%S")
                for d in (row.start, row.end)
            ]
            for col, text in enumerate([*cols, row.kind]):
                self.table.setItem(i, col, QTableWidgetItem(text))
        self.status.setText(
            (
                f"{len(rows)} grabaciones. Elegí una y pulsá «Reproducir»."
                if rows
                else "La cámara no devolvió grabaciones para este día."
            )
            + (" La lista es parcial." if getattr(rows, "truncated", False) else "")
            + (" " + note if (note := catalog_note(rows)) else "")
        )
        self.jump.setEnabled(bool(rows))
        if rows:
            self.table.selectRow(rows.index(previous) if previous is not None and previous in rows else 0)

    def _jump(self):
        if not self._rows:
            return
        self.at.interpretText()
        moment = datetime.combine(self.day.date().toPython(), self.at.time().toPython())

        # Half-open clip intervals ensure that a boundary belongs to the new
        # recording. On ties in a gap, prefer the next recording.
        def distance(row):
            if row.start <= moment < row.end:
                return (0, moment - row.start, 0)
            if moment < row.start:
                return (1, row.start - moment, 0)
            return (1, moment - row.end, 1)

        index = min(range(len(self._rows)), key=lambda i: distance(self._rows[i]))
        row = self._rows[index]
        self.table.selectRow(index)
        self.table.scrollToItem(
            self.table.item(index, 0), QAbstractItemView.ScrollHint.PositionAtCenter
        )
        stamp = moment.strftime("%H:%M:%S")
        result = (
            f"El tramo seleccionado incluye las {stamp}."
            if row.start <= moment < row.end
            else f"Ningún tramo de la lista incluye las {stamp}. Se seleccionó el más cercano."
        )
        self.status.setText(
            result + (" La lista es parcial." if getattr(self._rows, "truncated", False) else "")
            + (" " + note if (note := catalog_note(self._rows)) else "")
        )

    def selected(self):
        index = self.table.currentRow()
        return self._rows[index] if 0 <= index < len(self._rows) else None


def choose_sd_clip(parent, cam, day):
    dialog = _SDDialog(parent, cam, day)
    QTimer.singleShot(0, dialog, dialog._load)
    try:
        if dialog.exec() == QDialog.DialogCode.Accepted:
            return dialog.selected()
        return None
    finally:
        dialog._stop()
        dialog.deleteLater()
