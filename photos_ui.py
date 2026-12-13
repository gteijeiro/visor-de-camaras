"""View camera photos, local files and clearly identified video previews in the viewer."""

import queue
import threading

from PySide6.QtCore import QDate, Qt, QTimer
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (
    QComboBox,
    QDateEdit,
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)
from archive_view_data import catalog_note, media_priority, service_for
from photo_check import event_preview_span
from photo_preview import FramePreview, PhotoError, read_photo
from sd_archive import SDArchiveError, fetch_clip, fetch_snapshot, list_day, list_snapshots
from vault import get_secret
from ui_controls import tool_action


class _Picture(QLabel):
    def __init__(self):
        super().__init__()
        self._original = QPixmap()
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setMinimumSize(160, 110)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setStyleSheet("background: #101922; border: 1px solid #344652")
        self.setAccessibleName("Imagen seleccionada")

    def reset(self):
        self._original = QPixmap()
        self.clear()
        self.setText("Elegí una imagen para verla acá.")

    def display(self, image):
        self._original = QPixmap.fromImage(image)
        self._fit()

    def _fit(self):
        if not self._original.isNull():
            self.setPixmap(
                self._original.scaled(
                    self.contentsRect().size(),
                    Qt.AspectRatioMode.KeepAspectRatio,
                    Qt.TransformationMode.SmoothTransformation,
                )
            )

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._fit()


class PhotoGallery(QDialog):
    def __init__(self, parent, cam, day):
        super().__init__(parent)
        self.setWindowTitle("Capturas · " + cam["name"] if cam and cam.get("name") else "Capturas")
        self.setSizeGripEnabled(True)
        self.resize(880, 500)
        self.cam = dict(cam) if cam else {}
        self.rows = []
        self._closed = False
        self._loaded_view = None
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._results = queue.Queue()
        self._preview = None
        self._choosing_first = False
        self._requested_row = None
        self._selection_timer = QTimer(self, interval=300, singleShot=True)
        self._selection_timer.timeout.connect(self.display_selected)
        self.timer = QTimer(self, interval=90)
        self.timer.timeout.connect(self._poll)
        layout = QVBoxLayout(self)
        bar = QHBoxLayout()
        self.source = QComboBox()
        self.source.setAccessibleName("Tipo de imágenes")
        self.source.addItem("Vistas previas de eventos", "events")
        self.source.addItem("Fotos de la microSD", "photos")
        bar.addWidget(self.source)
        self.day = QDateEdit()
        self.day.setDisplayFormat("dd/MM/yyyy")
        self.day.setCalendarPopup(True)
        self.day.setAccessibleName("Fecha de las capturas")
        self.day.setDate(day if isinstance(day, QDate) and day.isValid() else QDate.currentDate())
        bar.addWidget(self.day)
        self.refresh = tool_action(self, "Actualizar capturas", "refresh", lambda: self.load(force=True))
        bar.addWidget(self.refresh)
        bar.addStretch()
        self.open_button = tool_action(
            self, "Abrir foto guardada", "folder", self.open_local,
            text=self.cam.get("kind") != "local",
        )
        bar.addWidget(self.open_button)
        layout.addLayout(bar)
        self.origin = QLabel(
            "La miniatura original del aviso está en el historial de Imou. Acá ves las imágenes de la tarjeta."
        )
        self.origin.setWordWrap(True)
        self.origin.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(self.origin)
        self.help = QLabel()
        self.help.setWordWrap(True)
        self.help.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(self.help)
        body = QHBoxLayout()
        self.listing = QListWidget()
        self.listing.setAccessibleName("Imágenes disponibles por hora")
        self.listing.setMaximumWidth(260)
        body.addWidget(self.listing)
        right = QWidget()
        col = QVBoxLayout(right)
        col.setContentsMargins(0, 0, 0, 0)
        self.image = _Picture()
        self.image.reset()
        col.addWidget(self.image, 1)
        self.caption = QLabel()
        self.caption.setWordWrap(True)
        self.caption.setTextFormat(Qt.TextFormat.PlainText)
        col.addWidget(self.caption)
        body.addWidget(right, 1)
        layout.addLayout(body, 1)
        actions = QHBoxLayout()
        self.show_button = tool_action(self, "Ver imagen", "eye", self.display_selected, text=True)
        self.show_button.setEnabled(False)
        self.status = QLabel()
        self.status.setWordWrap(True)
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        actions.addWidget(self.show_button)
        actions.addWidget(self.status, 1)
        close = QPushButton("Cerrar")
        close.clicked.connect(self.reject)
        actions.addWidget(close)
        layout.addLayout(actions)
        self.source.currentIndexChanged.connect(self.load)
        self.day.dateChanged.connect(self.load)
        self.listing.itemClicked.connect(self._queue_selected)
        self.listing.itemActivated.connect(self.display_selected)
        self.listing.currentRowChanged.connect(self._row_changed)
        local = self.cam.get("kind") == "local"
        for widget in (self.source, self.day, self.refresh, self.listing, self.show_button):
            widget.setVisible(local)
        if not local:
            self.help.setText("Podés abrir una captura que hayas exportado a este equipo.")
        else:
            QTimer.singleShot(0, self, self.load)

    def _row_changed(self, index):
        self._cancel()
        self.image.reset()
        self.caption.clear()
        self.status.clear()
        self.show_button.setEnabled(0 <= index < len(self.rows))
        if not self._choosing_first:
            self._queue_selected()

    def _queue_selected(self, *_):
        index = self.listing.currentRow()
        if not self._closed and 0 <= index < len(self.rows) and index != self._requested_row:
            self._selection_timer.start()

    def _key(self):
        key = get_secret("camera." + self.cam["id"])
        if not key:
            raise SDArchiveError("Falta la clave local de la cámara.")
        return key

    @staticmethod
    def _dispose(value):
        if hasattr(value, "close"):
            value.close()

    def _cancel(self):
        self._selection_timer.stop()
        self._requested_row = None
        self.timer.stop()
        with self._lock:
            self._stop.set()
            while True:
                try:
                    _, value, _, _ = self._results.get_nowait()
                except queue.Empty:
                    break
                self._dispose(value)
        if self._preview is not None:
            self._preview.cancel()
            self._preview.deleteLater()
            self._preview = None

    def _task(self, fn, done):
        self._cancel()
        self._stop = cancelled = threading.Event()

        def read():
            try:
                value, error = fn(cancelled.is_set), None
            except (SDArchiveError, PhotoError) as exc:
                value, error = None, str(exc)
            except Exception:
                value, error = None, "No se pudo completar la lectura de la imagen."
            with self._lock:
                if cancelled.is_set():
                    self._dispose(value)
                else:
                    self._results.put((cancelled, value, error, done))

        self.timer.start()
        threading.Thread(target=read, daemon=True, name="Lectura local de capturas").start()

    def _poll(self):
        try:
            stop, val, err, done = self._results.get_nowait()
        except queue.Empty:
            return
        if stop is not self._stop or stop.is_set():
            self._dispose(val)
            return
        self.timer.stop()
        if err:
            self._requested_row = None
            self.status.setText(err)
        else:
            done(val)

    def load(self, *_, force=False):
        if self._closed or self.cam.get("kind") != "local":
            return
        photos = self.source.currentData() == "photos"
        day = self.day.date().toPython()
        view = (day, photos)
        keep = self._loaded_view == view
        if not keep:
            self._loaded_view = view
            self.rows = []
            self.listing.clear()
            self.image.reset()
            self.caption.clear()
            self.show_button.setEnabled(False)
        service = service_for(self)
        self.help.setText(
            f"{self.cam['name']} · Seleccioná una hora para abrir la foto de la tarjeta."
            if photos
            else f"{self.cam['name']} · Elegí un evento para ver el primer fotograma de su grabación."
        )
        self.status.setText("Actualizando el índice de la tarjeta…" if force else "Abriendo el catálogo…")

        def read(cancel):
            if service is not None:
                rows = service.get(self.cam, day, "photos" if photos else "clips",
                                   force=force, cancelled=cancel)
            else:
                rows = (list_snapshots if photos else list_day)(self.cam, self._key(), day, cancelled=cancel)
            partial, note = bool(getattr(rows, "truncated", False)), catalog_note(rows)
            if not photos:
                rows = [r for r in rows if event_preview_span(r, day) is not None]
            return list(rows), partial, note

        def show(result):
            rows, partial, note = result
            changed = not keep or self.rows != rows
            if changed:
                self.rows = rows
                self.listing.clear()
                self.image.reset()
                self.caption.clear()
                for row in self.rows:
                    self.listing.addItem(
                        row.time.strftime("%H:%M:%S")
                        if photos
                        else row.start.strftime("%H:%M:%S") + " · " + row.kind
                    )
            if self.rows:
                # Populate the list without downloading camera media before a user chooses.
                if changed:
                    self._choosing_first = True
                    try:
                        self.listing.setCurrentRow(0)
                    finally:
                        self._choosing_first = False
                text = f"{len(self.rows)} " + ("fotos." if photos else "eventos con video.")
            elif photos:
                text = "La cámara no publicó fotos para este día. Podés elegir «Vistas previas de eventos»."
            else:
                text = "No se encontraron grabaciones identificadas como eventos en este día."
            self.status.setText(text + (" La lista es parcial." if partial else "") + (" " + note if note else ""))

        self._task(read, show)

    def display_selected(self, *_):
        self._selection_timer.stop()
        i = self.listing.currentRow()
        if self._closed or i == self._requested_row or not 0 <= i < len(self.rows):
            return
        row = self.rows[i]
        photos = self.source.currentData() == "photos"
        day = self.day.date().toPython()
        self.image.reset()
        self.caption.clear()
        self.status.setText(
            "Abriendo la foto…" if photos else "Preparando una vista previa desde la grabación…"
        )
        label = (
            row.time.strftime("Foto de la tarjeta · %H:%M:%S")
            if photos
            else row.start.strftime("Fotograma de la grabación · %H:%M:%S") + " · " + row.kind
        )

        def read(cancel):
            if photos:
                with fetch_snapshot(
                    self.cam, self._key(), day, row.token, cancelled=cancel
                ) as lease:
                    return read_photo(lease.path)
            start, end = event_preview_span(row, day)
            return fetch_clip(self.cam, self._key(), start, end, cancelled=cancel)

        service = service_for(self)

        def read_media(cancel):
            with media_priority(service):
                return read(cancel)

        def done(value):
            if photos:
                self._view(value, label)
            else:
                preview = self._preview = FramePreview(self)

                def decoded(img, err):
                    if self._preview is preview:
                        self._preview = None
                        if err or img is None:
                            self._requested_row = None
                            self.status.setText(err or "No se pudo abrir la vista previa.")
                        else:
                            self._view(img, label)
                    preview.deleteLater()

                preview.finished.connect(decoded)
                preview.start(value)

        self._task(read_media, done)
        self._requested_row = i

    def _view(self, image, caption):
        self.image.display(image)
        self.caption.setText(caption)
        self.status.setText("Imagen abierta.")

    def open_local(self):
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Abrir una captura",
            "",
            "Fotos (*.jpg *.jpeg *.png *.heic *.heif);;Todos los archivos (*)",
        )
        if path:
            self.image.reset()
            self.caption.clear()
            self.status.setText("Abriendo la imagen…")
            self._task(
                lambda cancel: read_photo(path),
                lambda img: self._view(img, "Foto guardada en este equipo"),
            )

    def done(self, result):
        self._closed = True
        self._cancel()
        self.image.reset()
        super().done(result)


def open_gallery(parent, cam, day):
    dialog = PhotoGallery(parent, cam, day)
    try:
        dialog.exec()
    finally:
        dialog._cancel()
        dialog.deleteLater()
