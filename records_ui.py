"""Manual local camera recording search and selection."""

import queue
import threading
from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QLabel,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QAbstractItemView,
    QHeaderView,
    QPushButton,
)
from local_records import CatalogError, search_recordings
from vault import get_secret


def choose_recording(parent, cam, day: str):
    """Return the selected recording, including its in-memory file reference when supplied."""
    dialog = QDialog(parent)
    dialog.setWindowTitle("Grabaciones en la cámara")
    dialog.resize(640, 480)
    layout = QVBoxLayout(dialog)
    hint = QLabel(
        f"{cam['name']}  ·  {day}\nBuscá los videos de la microSD o del grabador y, si el equipo los informa, sus eventos. Se usará el usuario local de esta cámara."
    )
    hint.setTextFormat(Qt.TextFormat.PlainText)
    hint.setWordWrap(True)
    layout.addWidget(hint)
    form = QFormLayout()
    protocol, port = QComboBox(), QSpinBox()
    protocol.addItems(["HTTP (red local o VPN)", "HTTPS (certificado válido)"])
    port.setRange(1, 65535)
    port.setValue(80)
    protocol.currentIndexChanged.connect(lambda idx: port.setValue(443 if idx else 80))
    form.addRow("Protocolo", protocol)
    form.addRow("Puerto web del equipo", port)
    layout.addLayout(form)
    search = QPushButton("Volver a consultar")
    layout.addWidget(search)
    status = QLabel("Al consultar se usará la dirección configurada para esta cámara.")
    status.setWordWrap(True)
    layout.addWidget(status)
    table = QTableWidget(0, 4)
    table.setHorizontalHeaderLabels(["Inicio", "Fin", "Eventos", "Tipo"])
    table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
    table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
    layout.addWidget(table)
    buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
    play = buttons.addButton("Reproducir", QDialogButtonBox.ButtonRole.AcceptRole)
    play.setEnabled(False)
    layout.addWidget(buttons)
    rows, results = [], queue.Queue()
    stopped = threading.Event()
    timer = QTimer(dialog)
    timer.setInterval(100)

    def start():
        if not search.isEnabled():
            return
        search.setEnabled(False)
        rows.clear()
        table.setRowCount(0)
        play.setEnabled(False)
        requested_port, tls = port.value(), bool(protocol.currentIndex())
        protocol.setEnabled(False)
        port.setEnabled(False)
        status.setText("Consultando el catálogo de grabaciones…")

        def worker():
            try:
                password = get_secret("camera." + cam["id"])
                results.put(
                    search_recordings(cam, day, requested_port, tls, password, stopped.is_set)
                )
            except (CatalogError, RuntimeError) as exc:
                results.put(str(exc))
            except Exception:
                results.put(
                    "No se pudo consultar este equipo. Revisá el protocolo y el puerto web."
                )

        threading.Thread(target=worker, daemon=True, name="Catálogo de grabaciones").start()
        timer.start()

    def poll():
        try:
            result = results.get_nowait()
        except queue.Empty:
            return
        timer.stop()
        search.setEnabled(True)
        protocol.setEnabled(True)
        port.setEnabled(True)
        if isinstance(result, str):
            status.setText(
                result + " Podés cerrar esta ventana y probar «Ver tramo» con una hora conocida."
            )
            return
        rows.extend(result.recordings)
        table.setRowCount(len(rows))
        for i, row in enumerate(rows):
            for j, value in enumerate(
                (
                    row.start.strftime("%H:%M:%S"),
                    row.end.strftime("%H:%M:%S"),
                    ", ".join(row.events) or "—",
                    ", ".join(row.flags) or "—",
                )
            ):
                table.setItem(i, j, QTableWidgetItem(value))
        suffix = " Lista parcial por límite de consulta." if result.truncated else ""
        status.setText(
            (
                f"{len(rows)} grabaciones. Seleccioná una para reproducirla."
                if rows
                else "El equipo no devolvió grabaciones de video para este día."
            )
            + suffix
        )
        if rows:
            table.selectRow(0)

    search.clicked.connect(start)
    timer.timeout.connect(poll)
    table.itemSelectionChanged.connect(
        lambda: play.setEnabled(bool(rows) and table.currentRow() >= 0)
    )
    table.cellDoubleClicked.connect(lambda *_: dialog.accept() if table.currentRow() >= 0 else None)
    buttons.accepted.connect(dialog.accept)
    buttons.rejected.connect(dialog.reject)
    try:
        QTimer.singleShot(0, dialog, start)
        if dialog.exec() == QDialog.DialogCode.Accepted and 0 <= table.currentRow() < len(rows):
            return rows[table.currentRow()]
        return None
    finally:
        timer.stop()
        stopped.set()
