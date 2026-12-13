"""Read the local observation log without a camera connection."""

from datetime import datetime
from pathlib import Path
import sqlite3

from PySide6.QtCore import QAbstractTableModel, QModelIndex, QStandardPaths, Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QTableView,
    QVBoxLayout,
)


def start_service():
    """Keep playback and a session-only index available on a read-only/full disk."""
    from archive_cache import ArchiveCache
    from archive_service import ArchiveService

    base = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.AppLocalDataLocation)
    if base:
        try:
            folder = Path(base) / "indice"
            if folder.is_symlink():
                raise OSError
            folder.mkdir(parents=True, exist_ok=True, mode=0o700)
            return ArchiveService(ArchiveCache(folder / "catalogo.sqlite3")), True
        except (OSError, RuntimeError, ValueError, sqlite3.Error):
            pass
    try:
        return ArchiveService(ArchiveCache(":memory:")), False
    except (OSError, RuntimeError, ValueError, sqlite3.Error):
        return None, False


def _local_rows(service, cam, day):
    items = []
    for kind in ("clips", "people", "photos"):
        known = service.observed(cam, day, kind)
        if known is None:
            continue
        retired = set(service.retired(cam, day, kind) or ())
        for record in known:
            if kind == "clips":
                start, end = record.start, record.end
                text = "Grabación · " + record.kind
                group = "Movimiento" if record.kind == "Movimiento" else "Grabación"
            elif kind == "people":
                start, end = record.start, record.end
                text = "Persona · " + ("captura" if record.source == "snapshot" else "grabación")
                group = "Persona"
            else:
                start, end, text, group = record.time, None, "Foto de la tarjeta", "Foto"
            state = "Solo en el registro" if record in retired else "En el índice de la tarjeta"
            items.append((start, end, text, state, group))
    return sorted(items, key=lambda row: (row[0], row[2]), reverse=True)


class LogModel(QAbstractTableModel):
    headers = ("Desde", "Hasta", "Registro", "Última consulta")

    def __init__(self, parent):
        super().__init__(parent)
        self.all_rows = []
        self.rows = []
        self.day = None

    def update_rows(self, rows, day, group):
        self.beginResetModel()
        self.all_rows = rows
        self.day = day
        self.rows = [r for r in rows if r[4] == group] if group else rows
        self.endResetModel()

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.headers)

    def headerData(self, section, orientation, role=Qt.ItemDataRole.DisplayRole):
        if (
            role == Qt.ItemDataRole.DisplayRole
            and orientation == Qt.Orientation.Horizontal
            and 0 <= section < len(self.headers)
        ):
            return self.headers[section]
        return super().headerData(section, orientation, role)

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if (
            not index.isValid()
            or role not in (Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.AccessibleTextRole)
            or not 0 <= index.row() < len(self.rows)
            or not 0 <= index.column() < 4
        ):
            return None
        value = self.rows[index.row()][index.column()]
        if isinstance(value, datetime):
            return value.strftime("%H:%M:%S" if value.date() == self.day else "%d/%m %H:%M:%S")
        return value if value is not None else "—"


class LogDialog(QDialog):
    def __init__(self, parent, service, cam, day, persistent, run):
        super().__init__(parent)
        self.setWindowTitle("Registro local · " + cam["name"])
        self.resize(760, 430)
        self.service, self.cam, self.run = service, dict(cam), run
        self.gen = 0
        layout = QVBoxLayout(self)
        intro = QLabel(
            "Horarios que Visor guardó en este equipo. Podés consultarlos sin conexión, aunque la tarjeta ya haya sobrescrito el video."
            if persistent
            else "Horarios guardados en memoria. En esta sesión no se pudo usar el archivo permanente."
        )
        intro.setWordWrap(True)
        layout.addWidget(intro)
        controls = QHBoxLayout()
        self.days = QComboBox()
        self.days.setAccessibleName("Días registrados")
        self.days.setPlaceholderText("Sin días registrados")
        self.filter = QComboBox()
        self.filter.setAccessibleName("Filtrar el registro guardado")
        for title, group in (
            ("Todos los registros", ""),
            ("Movimientos", "Movimiento"),
            ("Personas", "Persona"),
            ("Fotos", "Foto"),
        ):
            self.filter.addItem(title, group)
        controls.addWidget(self.days)
        controls.addWidget(self.filter)
        controls.addStretch()
        layout.addLayout(controls)
        view = QTableView()
        view.setAccessibleName("Registro guardado de la cámara")
        view.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        view.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        view.setAlternatingRowColors(True)
        view.setShowGrid(False)
        view.verticalHeader().hide()
        self.model = LogModel(view)
        view.setModel(self.model)
        view.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        view.setColumnWidth(0, 100)
        view.setColumnWidth(1, 100)
        view.setColumnWidth(3, 175)
        layout.addWidget(view)
        footer = QHBoxLayout()
        self.status = QLabel("Abriendo el índice local…")
        self.status.setAccessibleName("Estado del registro local")
        self.status.setWordWrap(True)
        footer.addWidget(self.status, 1)
        close = QPushButton("Cerrar")
        close.clicked.connect(self.reject)
        footer.addWidget(close)
        layout.addLayout(footer)
        self.days.currentIndexChanged.connect(self._read)
        self.filter.currentIndexChanged.connect(self._filter)

        def dates_loaded(dates):
            if self.gen != 0:
                return
            self.days.blockSignals(True)
            for d in sorted(dates, reverse=True):
                self.days.addItem(d.strftime("%d/%m/%Y"), d.isoformat())
            self.days.setCurrentIndex(max(0, self.days.findData(day.isoformat())) if dates else -1)
            self.days.blockSignals(False)
            self._read()

        run(
            self,
            lambda: service.observed_days(self.cam),
            dates_loaded,
            lambda _: self.status.setText("No se pudo leer el índice de este equipo."),
        )

    def _read(self, *_):
        from datetime import date

        self.gen += 1
        version = self.gen
        key = self.days.currentData()
        self.model.update_rows([], None, "")
        if not key:
            self.status.setText("Todavía no hay registros guardados para esta cámara.")
            return
        day = date.fromisoformat(key)
        self.status.setText("Leyendo el registro local…")

        def shown(rows):
            if self.gen == version:
                self.model.update_rows(rows, day, self.filter.currentData())
                self._count()

        self.run(
            self,
            lambda: _local_rows(self.service, self.cam, day),
            shown,
            lambda _: self.status.setText("No se pudo leer este día.")
            if self.gen == version
            else None,
        )

    def _filter(self, *_):
        self.model.update_rows(self.model.all_rows, self.model.day, self.filter.currentData())
        if self.model.day:
            self._count()

    def _count(self):
        n = self.model.rowCount()
        self.status.setText(f"{n} registros guardados." if n != 1 else "1 registro guardado.")

    def done(self, result):
        self.gen += 1
        super().done(result)


def open_log(parent, service, cam, day, persistent, run):
    dialog = LogDialog(parent, service, cam, day, persistent, run)
    try:
        dialog.exec()
    finally:
        dialog.deleteLater()
