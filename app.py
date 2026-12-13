"""Visor local • desktop application. Run with python3 app.py."""

from __future__ import annotations
import sys
import threading
from datetime import timedelta
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from time import monotonic
from uuid import uuid4

from PySide6.QtCore import QDate, QDateTime, QStandardPaths, QSettings, Qt, QTimer, QUrl
from PySide6.QtCore import QEvent
from PySide6.QtGui import QAction, QKeySequence
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QDateEdit,
    QDateTimeEdit,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QSlider,
    QSpinBox,
    QStackedWidget,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)
from cameras import clean_host, live_url, load, replay_url, save
from imou_cloud import CloudError, get_cloud
from cloud_ui import configure_cloud
from player import RECORDING_RATES, VideoPlayer
from monitor_layout import fullscreen_rects
from camera_library import build_library, populate as populate_library
from ui_controls import icon_for, tool_action
from viewer_theme import STYLE
from archive_view_data import media_priority, service_for
from local_records import recording_file_url
from recording_probe import inspect_replay
from sd_archive import SDArchiveError, fetch_clip, runtime_installed
from timeline_history import DayArchive
from timeline_stream import TimelineStream
from vault import PERSISTENT, get_secret, set_secret

APP_NAME = "Visor de cámaras"
POOL = ThreadPoolExecutor(max_workers=6, thread_name_prefix="visor")


def btn(text, callback):
    b = QPushButton(text)
    b.clicked.connect(lambda: callback())
    return b


def label(text, style=None):
    w = QLabel(text)
    w.setTextFormat(Qt.TextFormat.PlainText)
    if style:
        w.setObjectName(style)
    w.setWordWrap(True)
    return w


def work(owner, fn, done, error):
    """GUI-thread completion with lifetime-bound polling and no callback after close."""
    future = POOL.submit(fn)
    t = QTimer(owner)

    def poll():
        if not future.done():
            return
        t.stop()
        t.deleteLater()
        try:
            result = future.result()
        except (CloudError, SDArchiveError) as exc:
            error(str(exc))
        except Exception:
            error(
                "No se pudo completar la operación. Revisá los permisos, el acceso y la conexión."
            )
        else:
            done(result)

    t.timeout.connect(poll)
    t.start(100)


class CameraDialog(QDialog):
    def __init__(self, parent, cam=None):
        super().__init__(parent)
        cam = cam or {}
        self.setWindowTitle("Editar cámara" if cam else "Agregar cámara")
        self.setMinimumWidth(450)
        box = QVBoxLayout(self)
        box.setContentsMargins(20, 18, 20, 16)
        box.addWidget(label("Acceso local", "heading"))
        box.addWidget(label("Buscá la cámara en tu red o ingresá su dirección. Fuera de casa, conectá tu VPN.", "secondary"))
        self.scan = tool_action(self, "Buscar cámaras en mi red", "search", self.discover, text=True)
        box.addWidget(self.scan, 0, Qt.AlignmentFlag.AlignLeft)
        form = QFormLayout()
        self.name = QLineEdit(cam.get("name", ""))
        self.name.setPlaceholderText("Ej. Entrada")
        self.host = QLineEdit(cam.get("host", ""))
        self.host.setPlaceholderText("Dirección IP o nombre del equipo")
        self.port = QSpinBox()
        self.port.setRange(1, 65535)
        self.port.setValue(cam.get("port", 554))
        self.channel = QSpinBox()
        self.channel.setRange(1, 999)
        self.channel.setValue(cam.get("channel", 1))
        self.user = QLineEdit(cam.get("username", "admin"))
        self.pw = QLineEdit()
        self.pw.setEchoMode(QLineEdit.EchoMode.Password)
        self.pw.setPlaceholderText(
            "Clave local (si ya hay una guardada, dejá vacío)"
            if cam
            else "Clave local de la cámara"
        )
        for title, w in [
            ("Nombre", self.name),
            ("Dirección", self.host),
            ("Usuario local", self.user),
            ("Contraseña", self.pw),
        ]:
            w.setAccessibleName(title)
            form.addRow(title, w)
        box.addLayout(form)
        self.advanced = tool_action(self, "Puerto y canal", "settings", None, text=True)
        self.advanced.setCheckable(True)
        box.addWidget(self.advanced, 0, Qt.AlignmentFlag.AlignLeft)
        advanced_form = QWidget()
        inputs = QFormLayout(advanced_form)
        inputs.setContentsMargins(0, 0, 0, 0)
        for name, field in (("Puerto RTSP", self.port), ("Canal", self.channel)):
            field.setAccessibleName(name)
            inputs.addRow(name, field)
        box.addWidget(advanced_form)
        self.advanced.toggled.connect(advanced_form.setVisible)
        custom = self.port.value() != 554 or self.channel.value() != 1
        self.advanced.setChecked(custom)
        advanced_form.setVisible(custom)
        self.status = label(
            "La clave se guarda en el Llavero de macOS."
            if PERSISTENT
            else "La clave se conserva solo mientras el visor esté abierto."
        )
        box.addWidget(self.status)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.button(QDialogButtonBox.StandardButton.Save).setText("Guardar")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("Cancelar")
        buttons.accepted.connect(self.validate)
        buttons.rejected.connect(self.reject)
        box.addWidget(buttons)
        self.original = cam

    def discover(self):
        from discovery import discover

        self.scan.setEnabled(False)
        self.status.setText("Buscando dispositivos que anuncian ONVIF…")

        def success(rows):
            self.scan.setEnabled(True)
            if not rows:
                self.status.setText("Sin respuestas ONVIF. Podés ingresar la IP manualmente.")
                return
            choices = [f"{r['name']}  ·  {r['host']}" for r in rows]
            item, ok = QInputDialog.getItem(
                self, "Cámaras encontradas", "Elegí un equipo", choices, 0, False
            )
            if ok:
                r = rows[choices.index(item)]
                self.host.setText(r["host"])
                if not self.name.text():
                    self.name.setText(r["name"])
            self.status.setText("Verificá el nombre y completá el acceso local.")

        def fail(msg):
            self.scan.setEnabled(True)
            self.status.setText(msg)

        work(self, discover, success, fail)

    def validate(self):
        try:
            if not self.name.text().strip():
                raise ValueError("Dale un nombre a la cámara.")
            self.cam = dict(
                id=self.original.get("id") or uuid4().hex,
                kind="local",
                name=self.name.text().strip(),
                host=clean_host(self.host.text()),
                port=self.port.value(),
                channel=self.channel.value(),
                username=self.user.text().strip(),
                quality=self.original.get("quality", 0),
            )
            if self.pw.text() and not self.cam["username"]:
                raise ValueError("Completá el usuario para guardar esta clave.")
            if self.pw.text():
                set_secret("camera." + self.cam["id"], self.pw.text())
            elif self.original and (
                self.original.get("host"),
                self.original.get("port"),
                self.original.get("username"),
            ) != (self.cam["host"], self.cam["port"], self.cam["username"]):
                # Don't send an existing credential to a different destination.
                set_secret("camera." + self.cam["id"], "")
            self.accept()
        except (ValueError, RuntimeError) as exc:
            self.status.setText(str(exc))


class Tile(QFrame):
    class _Profiles:
        """Use the same checked actions in both presentations of this camera."""

        def __init__(self, parent, selected, local, changed):
            from PySide6.QtGui import QActionGroup
            from PySide6.QtWidgets import QMenu

            self.menu = QMenu("Perfil de video", parent)
            self.group = QActionGroup(self.menu)
            self.group.setExclusive(True)
            self._add("Principal · HD", 0)
            self._add("Secundario · SD", 1)
            selected = selected if type(selected) is int and 0 <= selected <= 255 else 0
            self.select(selected if local or selected in (0, 1) else 0)
            self.group.triggered.connect(lambda action: changed(action.data()))

        def _add(self, name, value):
            action = self.menu.addAction(name)
            action.setCheckable(True)
            action.setData(value)
            self.group.addAction(action)
            return action

        def select(self, value):
            action = next((a for a in self.group.actions() if a.data() == value), None)
            if action is None:
                action = self._add(f"Perfil {value}", value)
            action.setChecked(True)

        def currentData(self):
            return self.group.checkedAction().data()

        def setCurrentIndex(self, index):
            self.group.actions()[index].trigger()

    class _CompactLabel(QLabel):
        """Elide on resize while exposing the unabridged label to assistive tools."""

        def __init__(self):
            from PySide6.QtWidgets import QSizePolicy

            super().__init__()
            self._full = ""
            self.setTextFormat(Qt.TextFormat.PlainText)
            self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            self.setMinimumWidth(0)

        def display(self, short, full=None):
            self._full = short
            self.setToolTip(full if full is not None else short)
            self.setAccessibleName(self.toolTip())
            self._fit()

        def _fit(self):
            self.setText(
                self.fontMetrics().elidedText(
                    self._full, Qt.TextElideMode.ElideRight, max(0, self.contentsRect().width())
                )
            )

        def resizeEvent(self, event):
            super().resizeEvent(event)
            self._fit()

    def __init__(self, window, cam):
        from PySide6.QtGui import QWindow
        from PySide6.QtWidgets import QMenu, QSizePolicy
        from ui_controls import tool_action

        super().__init__()
        self.cam, self.window, self.generation = cam, window, 0
        self.running = False
        self.immersive = False
        self.focused = False
        self.video_aspect = 16 / 9
        self._last_dimensions = None
        box = self.tile_layout = QVBoxLayout(self)
        self._normal_margins = box.contentsMargins()
        self._normal_spacing = box.spacing()
        self.normal_header = QWidget()
        head = QHBoxLayout(self.normal_header)
        head.setContentsMargins(0, 0, 0, 0)
        self.name_label = self._CompactLabel()
        self.name_label.setObjectName("tileTitle")
        self.name_label.display(cam["name"])
        head.addWidget(self.name_label, 1)
        self.size_info = label("")
        self.size_info.setWordWrap(False)
        self.size_info.setObjectName("tileMeta")
        head.addWidget(self.size_info)
        self.compact_menu = QMenu(self)
        self.compact_menu.aboutToShow.connect(self._build_menu)
        self.options_button = self._options_button()
        head.addWidget(self.options_button)
        box.addWidget(self.normal_header)
        self.compact_header = QWidget()
        compact = QHBoxLayout(self.compact_header)
        compact.setContentsMargins(4, 0, 4, 0)
        compact.setSpacing(3)
        self.compact_header.setFixedHeight(25)
        self.compact_name = self._CompactLabel()
        self.compact_status = self._CompactLabel()
        self.compact_size = self._CompactLabel()
        self.compact_size.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.compact_name.display(cam["name"])
        self.compact_button = self._options_button()
        self.compact_button.setFixedSize(27, 22)
        for widget, stretch in [
            (self.compact_name, 5),
            (self.compact_status, 4),
            (self.compact_size, 4),
        ]:
            compact.addWidget(widget, stretch)
        self.compact_photos = tool_action(
            self.compact_header, "Capturas", "photos", self.open_photos
        )
        self.compact_photos.setFixedHeight(22)
        self.compact_history = tool_action(
            self.compact_header, "Grabaciones", "history", self.open_recordings
        )
        self.compact_history.setFixedHeight(22)
        compact.addWidget(self.compact_history)
        compact.addWidget(self.compact_photos)
        compact.addWidget(self.compact_button)
        box.addWidget(self.compact_header)
        self.compact_header.hide()
        self.video = VideoPlayer()
        self.video.setMinimumHeight(95)
        self.video.surface.setAspectRatioMode(Qt.AspectRatioMode.KeepAspectRatio)
        self._video_policy = self.video.sizePolicy()
        self._compact_video_policy = QSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored
        )
        # Qt Multimedia may deliver actual mouse events to its embedded native window.
        for target in (
            self.video,
            self.video.surface,
            *self.video.surface.findChildren(QWidget),
            *self.video.surface.findChildren(QWindow),
        ):
            target.installEventFilter(self)
        box.addWidget(self.video, 1)
        self.state = label("Lista para conectar")
        self.state.setObjectName("tileState")
        self.state.setWordWrap(False)
        self.state.setMinimumWidth(0)
        self.state.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self._set_status(self.state.text())
        self.video.status_changed.connect(self._set_status)
        self.video.resolution_changed.connect(self._set_resolution)
        self.video.set_external_retry(cam["kind"] == "cloud")
        self.video.set_local_recovery(cam["kind"] == "local")
        self.video.retry_requested.connect(self.connect_video)
        self.normal_bar = QWidget()
        bar = QHBoxLayout(self.normal_bar)
        bar.setContentsMargins(0, 0, 0, 0)
        bar.setSpacing(5)
        bar.addWidget(self.state, 1)
        self.quality = self._Profiles(
            self, cam.get("quality", 0), cam["kind"] == "local", self.quality_changed
        )
        self.audio = QAction("Audio", self)
        self.audio.setCheckable(True)
        self.audio.toggled.connect(lambda on: self.video.set_muted(not on))
        self.video.failed.connect(self.mark_failed)
        self.switch = tool_action(self.normal_bar, "Ver", "play", self.toggle)
        self._set_switch("Ver", "play")
        bar.addWidget(self.switch)
        self.edit_access = btn("Editar acceso", lambda: self.window.form(self.cam))
        self.edit_access.setToolTip("Configurar el usuario y la clave local de esta cámara")
        self.edit_access.hide()
        bar.addWidget(self.edit_access)
        self.history_button = tool_action(
            self.normal_bar, "Grabaciones", "history", self.open_recordings, text=True
        )
        self.photo_button = tool_action(
            self.normal_bar, "Capturas", "photos", self.open_photos, text=True
        )
        for item, short in (
            (self.photo_button, "capturas"),
            (self.compact_photos, "capturas"),
            (self.history_button, "grabaciones"),
            (self.compact_history, "grabaciones"),
        ):
            title = f"Ver {short} de {cam['name']}"
            item.setAccessibleName(title)
            item.setToolTip(title)
            item.setVisible(cam["kind"] == "local")
        for item in (self.compact_photos, self.compact_history, self.compact_button):
            item.setProperty("compact", True)
        bar.addWidget(self.history_button)
        bar.addWidget(self.photo_button)
        box.addWidget(self.normal_bar)
        self.setObjectName("tile")

    def _options_button(self):
        from PySide6.QtWidgets import QToolButton
        from ui_controls import tool_action

        title = "Opciones de " + self.cam["name"]
        button = tool_action(self, title, "more", None)
        button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        button.setMenu(self.compact_menu)
        return button

    def _set_switch(self, text, symbol):
        from ui_controls import icon_for

        self.switch.setText(text)
        self.switch.setIcon(icon_for(symbol))
        title = f"{text} video de {self.cam['name']}"
        self.switch.setAccessibleName(title)
        self.switch.setToolTip(title)

    def set_presentation(self, immersive: bool, controls: bool = False, focused: bool = False):
        """Relayout the current tile without pausing or changing its active player."""
        self.immersive, self.focused = immersive, focused
        self._fit_buttons()
        self.normal_header.setVisible(not immersive)
        self.normal_bar.setVisible(not immersive)
        self.state.setVisible(not immersive)
        self.compact_header.setVisible(immersive)
        self.compact_button.setVisible(immersive and controls)
        if immersive:
            self.tile_layout.setContentsMargins(1, 1, 1, 1)
            self.tile_layout.setSpacing(0)
            self.video.setMinimumHeight(1)
            self.video.setSizePolicy(self._compact_video_policy)
        else:
            self.tile_layout.setContentsMargins(self._normal_margins)
            self.tile_layout.setSpacing(self._normal_spacing)
            self.video.setMinimumHeight(95)
            self.video.setSizePolicy(self._video_policy)
        self.setProperty("focusedCamera", focused)
        self.setAccessibleName(self.cam["name"] + (" · Ampliada" if focused else ""))

    def _fit_buttons(self):
        self.compact_history.setVisible(self.cam["kind"] == "local" and self.width() >= 390)
        for button in (self.history_button, self.photo_button, self.switch):
            button.setToolButtonStyle(
                Qt.ToolButtonStyle.ToolButtonTextBesideIcon
                if self.width() >= 400
                else Qt.ToolButtonStyle.ToolButtonIconOnly
            )
        self.compact_photos.setToolButtonStyle(
            Qt.ToolButtonStyle.ToolButtonIconOnly
            if self.width() < 300
            else Qt.ToolButtonStyle.ToolButtonTextOnly
        )

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, "photo_button"):
            self._fit_buttons()

    def _set_status(self, text):
        self.state.setText(text)
        self.state.setToolTip(text)
        self.state.setAccessibleName(text)
        translations = (
            ("Falta la clave", "Falta la clave"),
            ("sin conexión", "Sin conexión"),
            ("Acceso denegado", "Acceso denegado"),
            ("Reintento en", "Reconectando…"),
            ("Revisá el acceso", "Revisar acceso"),
            ("Comprobando acceso", "Conectando…"),
            ("No se pudo abrir", "Sin video"),
            ("La cámara dejó de enviar", "Sin video"),
        )
        brief = next((short for prefix, short in translations if prefix in text), text)
        self.compact_status.display(brief, text)

    def _set_resolution(self, text):
        import re

        self.size_info.setText(text)
        self.compact_size.display(text, "Resolución recibida · " + text if text else "")
        match = re.fullmatch(r"\s*(\d{1,5})\s*[×xX]\s*(\d{1,5})\s*", text)
        if not match:
            return
        width, height = map(int, match.groups())
        if not (width and height) or self._last_dimensions == (width, height):
            return
        self._last_dimensions = (width, height)
        self.video_aspect = width / height
        relayout = getattr(self.window, "schedule_wall_layout", None)
        if callable(relayout):
            relayout()

    def _build_menu(self):
        m = self.compact_menu
        m.clear()
        if (
            self.immersive
            and isinstance(getattr(self.window, "tiles", None), list)
            and len(self.window.tiles) > 1
        ):
            m.addAction(
                "Volver al mosaico" if self.focused else "Ampliar cámara",
                lambda: self.window.toggle_tile_focus(self),
            )
            m.addSeparator()
        if self.immersive and self.cam["kind"] == "local" and self.compact_history.isHidden():
            m.addAction("Grabaciones", self.open_recordings)
            m.addSeparator()
        m.addMenu(self.quality.menu)
        if self.cam["kind"] == "local":
            m.addAction("Resolución…", self.choose_resolution)
        m.addAction(self.audio)
        if self.immersive and not self.switch.isHidden():
            m.addSeparator()
            m.addAction(self.switch.text(), self.toggle)
        if self.cam["kind"] == "local":
            m.addSeparator()
            title = self.edit_access.text() if not self.edit_access.isHidden() else "Editar acceso…"
            m.addAction(title, lambda: self.window.form(self.cam))

    def eventFilter(self, obj, event):
        from PySide6.QtCore import QEvent

        if (
            event.type() == QEvent.Type.MouseButtonDblClick
            and event.button() == Qt.MouseButton.LeftButton
        ):
            toggle = getattr(self.window, "toggle_tile_focus", None)
            if callable(toggle):
                toggle(self)
                return True
        return super().eventFilter(obj, event)

    def mark_failed(self):
        self.running = False
        self._set_switch("Reintentar", "play")
        if self.cam["kind"] == "local":
            self.edit_access.setText("Editar acceso")
            self.edit_access.show()

    def open_photos(self):
        if self.cam["kind"] == "local":
            from photos_ui import open_gallery

            open_gallery(self, self.cam, QDate.currentDate())

    def open_recordings(self):
        if self.cam["kind"] == "local":
            self.window.open_camera_history(self.cam)

    def quality_changed(self, subtype):
        if self.cam.get("quality", 0) == subtype:
            return
        self.cam["quality"] = subtype
        self.window.persist()
        if self.running:
            self.connect_video()

    def choose_resolution(self):
        from modes_ui import choose_camera_mode

        subtype = choose_camera_mode(self, self.cam)
        if type(subtype) is not int or not 0 <= subtype <= 255:
            return
        self.quality.select(subtype)
        self.cam["quality"] = subtype
        self.window.persist()
        self.connect_video()

    def toggle(self):
        if self.running:
            self.halt()
        else:
            self.connect_video()

    def halt(self):
        self.running = False
        self.generation += 1
        self.video.stop()
        self._set_switch("Ver", "play")

    def connect_video(self):
        self.generation += 1
        version = self.generation
        c = self.cam
        self.running = True
        self._set_switch("Detener", "stop")
        self.switch.show()
        self.edit_access.hide()
        self.video.stop()
        if c["kind"] == "cloud":
            self._set_status("Solicitando video a Imou…")
            index = self.quality.currentData()

            def failed(msg):
                if version == self.generation:
                    self.halt()
                    self._set_status(msg)

            work(
                self,
                lambda: get_cloud().stream_url(c["device_id"], c["channel"], index),
                lambda u: self.video.play(u) if version == self.generation else None,
                failed,
            )
        else:
            try:
                username = c.get("username", "")
                password = get_secret("camera." + c["id"]) if username else ""
                if username and not password:
                    self.running = False
                    self._set_status("Cámara agregada. Falta la clave local para ver el video.")
                    self.switch.hide()
                    self.edit_access.setText("Ingresar clave")
                    self.edit_access.show()
                    return
                self.video.play(
                    live_url(c, self.quality.currentData()),
                    username=username,
                    password=password,
                )
            except (ValueError, RuntimeError) as exc:
                self.halt()
                self._set_status(str(exc))
                self.mark_failed()


class History(QWidget):
    class _Download:
        """Own the temp file from worker completion until playback takes it."""

        def __init__(self, start, end, timeline, advance, previous_end, chunk_factor):
            self.start, self.end = start, end
            self.previous_end = previous_end
            self.chunk_factor = chunk_factor
            self.delivery_rate = 1.0
            self.timeline, self.advance = timeline, advance
            self.cancelled = threading.Event()
            self.lock = threading.Lock()
            self.value = self.disposed = None
            self.ready = self.waiting = False
            self.error = None
            self.error_code = None
            self.retries = 0
            self.retry_timer = None

        def cancel_retry(self):
            timer, self.retry_timer = self.retry_timer, None
            if timer is not None:
                timer.stop()
                timer.deleteLater()

        def deposit(self, clip):
            # A window can close after fetch_clip returned but before Qt's next poll.
            # Either cancel() owns this result or the worker disposes it here.
            if clip is None:
                return False
            with self.lock:
                if not self.cancelled.is_set():
                    self.value = clip
                    return True
                if clip is self.disposed:
                    return False
                self.disposed = clip
            clip.close()
            return False

        def take(self):
            with self.lock:
                clip, self.value = self.value, None
            return clip

        def cancel(self):
            self.cancel_retry()
            with self.lock:
                self.cancelled.set()
                clip, self.value = self.value, None
                if clip is not None:
                    self.disposed = clip
            if clip is not None:
                clip.close()

    def __init__(self, win):
        super().__init__()
        from PySide6.QtGui import QActionGroup
        from PySide6.QtWidgets import QMenu, QToolButton
        from ui_controls import tool_action

        self.win = win
        self.cursor = None
        self.gen = 0
        self._record_gen = 0
        self._clip = None
        self._current_fetch = self._next_fetch = self._reserve_fetch = None
        self._sd_fetch_lock = threading.Lock()
        self._sd_delivery_rate = 1.0
        self._sd_source = None
        self._timeline_span = None
        self._cursor_second = None
        self._timeline_cam = None
        self._timeline_anchor = None
        self._native = None
        self._native_unsupported = set()
        self._compat_until = None
        self._pause_on_frame = False
        self._stream_timer = QTimer(self, interval=65)
        self._stream_timer.timeout.connect(self._poll_stream)
        QApplication.instance().aboutToQuit.connect(self.stop_recording)
        v = QVBoxLayout(self)
        row = QHBoxLayout()
        self.camera = QComboBox()
        self.camera.setAccessibleName("Cámara del historial")
        self.camera.setToolTip("Elegir la cámara del historial")
        self.camera.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.camera.setMinimumContentsLength(12)
        row.addWidget(self.camera, 1)
        v.addLayout(row)
        self.mode = QTabWidget()
        v.addWidget(self.mode, 1)
        video = QWidget()
        box = QVBoxLayout(video)
        self.history_hint = label("Elegí una fecha y hacé clic en una franja de la línea de tiempo.")
        box.addWidget(self.history_hint)
        self.manual_controls = QWidget()
        bar = QHBoxLayout(self.manual_controls)
        bar.setContentsMargins(0, 0, 0, 0)
        self.when = QDateTimeEdit(QDateTime.currentDateTime().addSecs(-3600))
        self.when.setDisplayFormat("dd/MM/yyyy HH:mm:ss")
        self.when.setCalendarPopup(True)
        self.minutes = QSpinBox()
        self.minutes.setRange(1, 1440)
        self.minutes.setValue(10)
        self.minutes.setSuffix(" min")
        bar.addWidget(self.when)
        bar.addWidget(self.minutes)
        self.replay = btn("Ver tramo", self.start)
        bar.addWidget(self.replay)
        self.file_fallback = btn("Abrir archivo…", self.open_file)
        bar.addWidget(self.file_fallback)
        box.addWidget(self.manual_controls)
        # The combo remains the value model for the two recording backends.
        # Both choices live in the More menu so the common path is camera → day → time.
        self.archive_method = QComboBox(self)
        self.archive_method.hide()
        self.archive_method.addItem("Tarjeta microSD · acceso local", "sd")
        self.archive_method.addItem("Grabador compatible · CGI / RTSP", "rtsp")
        self.archive_method.setCurrentIndex(0 if runtime_installed() else 1)
        self.photo_button = tool_action(self, "Capturas", "photos", self.open_photos, text=True)
        row.addWidget(self.photo_button)
        self.source_controls = tool_action(self, "Más opciones de grabaciones", "more", None)
        self.source_controls.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.source_menu = QMenu(self.source_controls)
        self.source_controls.setMenu(self.source_menu)
        self.catalog = self.source_menu.addAction("Lista de grabaciones…", self.browse_records)
        self.saved_catalog = self.source_menu.addAction("Registro local…", self.open_saved_catalog)
        self.source_menu.addAction("Abrir archivo de video…", self.open_file)
        self.today_action = self.source_menu.addAction(
            "Volver a hoy", lambda: self.day_archive.date.setDate(QDate.currentDate())
        )
        self.source_menu.addSeparator()
        source = self.source_menu.addMenu("Origen del video")
        group = QActionGroup(source)
        self.method_actions = []
        for i in range(self.archive_method.count()):
            action = source.addAction(self.archive_method.itemText(i))
            action.setCheckable(True)
            group.addAction(action)
            action.triggered.connect(lambda _checked=False, idx=i: self.archive_method.setCurrentIndex(idx))
            self.method_actions.append(action)
        row.addWidget(self.source_controls)
        self.player = VideoPlayer()
        box.addWidget(self.player, 1)
        self.status = label("Elegí una grabación.")
        self.gap_notice = label("")
        self.gap_notice.setAccessibleName("Salto entre grabaciones")
        self.gap_notice.hide()
        box.addWidget(self.gap_notice)
        self.player.failed.connect(self.release_failed_clip)
        bar = QHBoxLayout()
        self.pause_button = tool_action(self, "Pausar grabación", "pause", self.player.toggle_pause)
        bar.addWidget(self.pause_button)
        self.stop_button = tool_action(self, "Detener grabación", "stop", self.stop_recording)
        bar.addWidget(self.stop_button)
        self.sound = tool_action(self, "Audio de la grabación", "mute", None)
        self.sound.setCheckable(True)
        self.sound.toggled.connect(self._toggle_sound)
        bar.addWidget(self.sound)
        self.playback_speed = QComboBox()
        self.playback_speed.setAccessibleName("Velocidad de reproducción")
        self.playback_speed.setToolTip("Velocidad de reproducción")
        self.playback_speed.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        for rate in RECORDING_RATES:
            self.playback_speed.addItem(f"{rate}×", rate)
        bar.addWidget(self.playback_speed)
        self.status.setAccessibleName("Estado de la reproducción")
        bar.addWidget(self.status, 1)
        self.player.status_changed.connect(self._transport_status)
        self.slider = QSlider(Qt.Orientation.Horizontal)
        self.slider.setAccessibleName("Posición en el archivo de video")
        self.slider.setRange(0, 0)
        self.player.duration_changed.connect(lambda n: self.slider.setRange(0, max(0, n)))
        self.player.position_changed.connect(
            lambda n: None if self.slider.isSliderDown() else self.slider.setValue(n)
        )
        self.slider.sliderReleased.connect(lambda: self.player.seek(self.slider.value()))
        box.addLayout(bar)
        box.addWidget(self.slider)
        self.day_archive = DayArchive(work, self, date_bar=row)
        self.playback_speed.currentIndexChanged.connect(self._change_speed)
        self.player.surface.videoSink().videoFrameChanged.connect(self._recording_frame)
        box.addWidget(self.day_archive)
        self.day_archive.stop_requested.connect(self.stop_recording)
        self.day_archive.play_requested.connect(self.play_on_timeline)
        self.day_archive.notice.connect(self.status.setText)
        self.player.position_changed.connect(self.follow_timeline)
        self.player.ended.connect(self.continue_timeline)
        self.mode.addTab(video, "Grabaciones")
        ev = QWidget()
        b = QVBoxLayout(ev)
        b.addWidget(
            label(
                "Consultá el historial que Imou pone a disposición de la cuenta vinculada. Los tipos de evento y su retención dependen del equipo y del plan."
            )
        )
        bar = QHBoxLayout()
        self.day = QDateEdit(QDate.currentDate())
        self.day.setCalendarPopup(True)
        self.day.setDisplayFormat("dd/MM/yyyy")
        self.search = btn("Consultar", lambda: self.events(False))
        self.more = btn("Ver más", lambda: self.events(True))
        bar.addWidget(self.day)
        bar.addWidget(self.search)
        bar.addWidget(self.more)
        bar.addStretch()
        b.addLayout(bar)
        self.msg = label("")
        self.rows = QListWidget()
        b.addWidget(self.rows, 1)
        b.addWidget(self.msg)
        self.mode.addTab(ev, "Eventos Imou")
        self.archive_method.currentIndexChanged.connect(self.reset)
        self.camera.currentIndexChanged.connect(self.reset)
        self.day.dateChanged.connect(self.reset)

    def _transport_status(self, text):
        from ui_controls import icon_for

        self.status.setText(text)
        paused = text == "En pausa"
        finished = text == "Fin de grabación"
        title = "Volver a reproducir" if finished else "Reanudar grabación" if paused else "Pausar grabación"
        self.pause_button.setIcon(icon_for("play" if paused or finished else "pause"))
        self.pause_button.setText(title)
        self.pause_button.setAccessibleName(title)
        self.pause_button.setToolTip(title)
        self.pause_button.setEnabled(paused or finished or text in ("Reproduciendo", "Esperando el próximo cuadro…"))

    def _toggle_sound(self, enabled):
        from ui_controls import icon_for

        self.player.set_muted(not enabled)
        self.sound.setIcon(icon_for("volume" if enabled else "mute"))

    def reset(self, *_):
        self.gen += 1
        self.cursor = None
        self.more.setEnabled(False)
        self.rows.clear()
        self.stop_recording()
        c = self.camera.currentData() or {}
        timeline = c.get("kind") == "local" and self.archive_method.currentData() == "sd"
        self.method_actions[self.archive_method.currentIndex()].setChecked(True)
        self.today_action.setVisible(timeline)
        self.day_archive.date_controls.setVisible(timeline)
        self.slider.setVisible(not timeline)
        self.day_archive.configure(c if timeline else None)
        self.day_archive.setVisible(timeline)
        self.manual_controls.setVisible(not timeline)
        self.file_fallback.setVisible(c.get("kind") != "local")
        for control in (self.when, self.minutes, self.replay):
            control.setVisible(c.get("kind") == "local")
        self.source_controls.setVisible(c.get("kind") == "local")
        self.history_hint.setVisible(not timeline)
        self.mode.tabBar().setVisible(c.get("kind") == "cloud")
        if c.get("kind") != "cloud":
            self.mode.setCurrentIndex(0)
        self.history_hint.setText(
            "Elegí el día y hacé clic en una franja grabada para ver ese momento."
            if timeline else "Elegí un archivo de video o consultá un grabador compatible por fecha y hora."
        )
        self.photo_button.setEnabled(bool(c))
        self.catalog.setEnabled(c.get("kind") == "local")
        self.saved_catalog.setVisible(c.get("kind") == "local" and getattr(self.win, "archive_service", None) is not None)
        self.replay.setEnabled(c.get("kind") == "local")
        self.search.setEnabled(c.get("kind") == "cloud")
        self.msg.setText(
            "Elegí la fecha y consultá los eventos."
            if c.get("kind") == "cloud"
            else "Los videos y los eventos guardados en la tarjeta se consultan en Grabaciones, en la línea de tiempo. Esta pestaña es para los avisos de la nube."
        )
        self.status.setText(
            "Hacé clic en la línea para reproducir." if timeline else "Elegí un tramo o abrí un archivo de video."
            if c.get("kind") == "local"
            else "Podés abrir archivos locales. Para leer la microSD, agregá también el acceso local de la cámara."
        )

    def refresh(self):
        from camera_library import camera_contexts

        old = (self.camera.currentData() or {}).get("id")
        blocked = self.camera.blockSignals(True)
        try:
            self.camera.clear()
            for c, context in zip(self.win.cams, camera_contexts(self.win.cams)):
                suffix = context or ("Imou" if c["kind"] == "cloud" else "")
                title = c["name"] + (" · " + suffix if suffix else "")
                self.camera.addItem(title, c)
                if context:
                    self.camera.setItemData(self.camera.count() - 1, title, Qt.ItemDataRole.ToolTipRole)
                if c["id"] == old:
                    self.camera.setCurrentIndex(self.camera.count() - 1)
        finally:
            self.camera.blockSignals(blocked)
        self.reset()

    def open_photos(self):
        from photos_ui import open_gallery

        open_gallery(self, self.camera.currentData(), self.day_archive.date.date())

    def open_saved_catalog(self):
        from catalog_log_ui import open_log

        cam = self.camera.currentData()
        if cam and self.win.archive_service is not None:
            open_log(self, self.win.archive_service, cam, self.day_archive.date.date().toPython(),
                     self.win.archive_persistent, work)

    def open_file(self):
        p, _ = QFileDialog.getOpenFileName(
            self, "Elegí un video", "", "Videos (*.dav *.mp4 *.mov *.mkv *.avi *.m4v *.ts);;Todos (*)"
        )
        if p:
            self.stop_recording()
            self.slider.show()
            self.player.play(QUrl.fromLocalFile(p).toString(), live=False)

    def browse_records(self):
        from records_ui import choose_recording

        c = self.camera.currentData()
        if not c or c["kind"] != "local":
            return
        day = self.when.date().toString("yyyy-MM-dd")
        direct = self.archive_method.currentData() == "sd"
        if direct:
            from sd_archive_ui import choose_sd_clip

            choice = choose_sd_clip(self, c, self.day_archive.date.date().toString("yyyy-MM-dd"))
        else:
            choice = choose_recording(self, c, day)
        if choice:
            self.when.setDateTime(QDateTime(choice.start))
            self.minutes.setValue(
                max(1, int((choice.end - choice.start).total_seconds() + 59) // 60)
            )
            if direct:
                self.day_archive.date.setDate(self.when.date())
                self.play_sd(c, choice.start, choice.end, timeline=True, advance=False)
            else:
                self.play_span(c, choice.start, choice.end, choice)

    def stop_recording(self):
        self._stream_timer.stop()
        if self._native is not None:
            stream, self._native = self._native, None
            stream.close()
        self._timeline_cam = self._timeline_anchor = None
        self._compat_until = None
        self._pause_on_frame = False
        self._timeline_span = None
        self._cursor_second = None
        self.gap_notice.clear()
        self.gap_notice.hide()
        self.day_archive.cancel_pick()
        self.day_archive.track.set_cursor(None)
        self._record_gen += 1
        self._cancel_downloads()
        self.player.stop()
        if self._clip is not None:
            self._clip.close()
            self._clip = None

    def _cancel_downloads(self):
        for request in (self._current_fetch, self._next_fetch, self._reserve_fetch):
            if request is not None:
                request.cancel()
        self._current_fetch = self._next_fetch = self._reserve_fetch = None
        self._sd_source = None
        self._sd_delivery_rate = 1.0

    def hideEvent(self, event):
        if self._native is not None or self._current_fetch is not None or self._next_fetch is not None or self._clip is not None:
            self.stop_recording()
        else:
            self.day_archive.cancel_pick()
        super().hideEvent(event)

    def closeEvent(self, event):
        self.stop_recording()
        super().closeEvent(event)

    def release_failed_clip(self):
        if self._native is not None:
            self._queue_stream_end()
            return
        lease = self._clip
        if lease is None:
            return
        self._record_gen += 1
        self._timeline_span = None
        self.gap_notice.hide()
        self._cancel_downloads()

        def cleanup():
            if self._clip is lease:
                self._timeline_span = None
                self._clip = None
                lease.close()

        # VideoPlayer has queued its backend release before emitting failed.
        QTimer.singleShot(0, self, cleanup)

    def play_on_timeline(self, start, end):
        cam = self.camera.currentData()
        if cam and cam.get("kind") == "local" and self.archive_method.currentData() == "sd":
            self.play_sd(cam, start, end, timeline=True, interactive=True)

    @staticmethod
    def _stream_key(cam, rate):
        return (cam["id"], cam.get("host"), cam.get("channel"), cam.get("username"), rate)

    def _change_speed(self, index):
        rate = self.playback_speed.itemData(index)
        self.player.set_playback_rate(rate)
        cam = self._timeline_cam
        if cam is None or (self._native is None and (
            rate == 1 or self._stream_key(cam, rate) in self._native_unsupported
        )):
            return
        point = self._cursor_second or self._timeline_anchor
        if point is None or (self._native is None and self.status.text() == "Fin de grabación"):
            return
        paused = self._pause_on_frame or self.status.text() == "En pausa"
        self._resume_at(cam, point, try_native=True, paused=paused)

    def _recording_frame(self, frame):
        stream = self._native
        if stream is not None and stream.observe(frame):
            self._display_time(stream.elapsed_ms)
        if self._pause_on_frame and frame.isValid():
            self._pause_on_frame = False
            generation = self._record_gen

            def pause():
                if generation == self._record_gen and self.status.text() == "Reproduciendo":
                    self.player.toggle_pause()

            QTimer.singleShot(0, self, pause)

    def _poll_stream(self):
        stream = self._native
        if stream is None or stream.closing:
            return
        if stream.error:
            self._queue_stream_end()
            return
        if not stream.opened:
            try:
                url = stream.ready_url()
                if url:
                    stream.opened = True
                    self.player.play(url, live=False)
            except (RuntimeError, OSError, ValueError):
                self._queue_stream_end()

    def _queue_stream_end(self):
        stream = self._native
        if stream is None or stream.closing:
            return
        stream.closing = True
        QTimer.singleShot(0, self, lambda: self._stream_end(stream))

    def _stream_end(self, stream):
        if self._native is not stream:
            return
        cam = self._timeline_cam
        error = stream.error
        if error and error[0] in ("auth", "denied"):
            self.stop_recording()
            self.status.setText(error[1])
            return
        rate = self.playback_speed.currentData()
        if error and error[0] == "unsupported":
            self._native_unsupported.add(self._stream_key(cam, rate))
        point = self._cursor_second or stream.start
        # A device can acknowledge the whole request but stop sending frames early.
        # Resume from the displayed timestamp unless decoded frames cover the interval.
        # Qt's DAV demuxer can report ResourceError at the end of a sequential source.
        # An error alone cannot discard the producer's confirmed EOF and displayed video.
        duration_ms = (stream.end - stream.start).total_seconds() * 1000
        tolerance_ms = min(2000, duration_ms / 2)
        full = (not error and stream.complete.is_set() and stream.first_pts is not None
                and stream.elapsed_ms >= duration_ms - tolerance_ms)
        # If a device truncates a continuous stream at a file boundary, finish
        # the current catalog row in compatibility mode, then try a fresh native session.
        boundary = None
        if not full and self._stream_key(cam, rate) not in self._native_unsupported:
            row = self.day_archive.next_recording(point)
            if row is not None:
                at_file_end = point > stream.start and any(clip.end == point for clip in self.day_archive.rows)
                boundary = point if row[0] > point or at_file_end else min(row[1], stream.end)
        self._resume_at(cam, stream.end if full else point, try_native=full, compat_until=boundary)
        if not full and self._current_fetch is not None:
            self.status.setText("Continuando desde el mismo punto con la descarga por tramos…")

    def _resume_at(self, cam, point, *, try_native, paused=False, compat_until=None):
        span = self.day_archive.next_span(point)
        if not span:
            self.stop_recording()
            self.day_archive.track.set_cursor(point)
            self.status.setText("Fin de las grabaciones de este día.")
            return
        start, end = span
        if compat_until is not None:
            if start >= compat_until:
                try_native, compat_until = True, None
            else:
                end = min(end, compat_until)
        password = self._sd_source[1] if self._sd_source else None
        self.play_sd(cam, start, end, timeline=True, interactive=True, try_native=try_native,
                     password=password, paused=paused, compat_until=compat_until)
        if point < start:
            self.gap_notice.setText(f"Salto de {point:%H:%M:%S} a {start:%H:%M:%S}.")
            self.gap_notice.show()

    def follow_timeline(self, milliseconds):
        if self._native is not None:
            return
        self._display_time(milliseconds)

    def _display_time(self, milliseconds):
        if self._timeline_span is None:
            return
        start, end, _advance = self._timeline_span
        point = min(end, start + timedelta(seconds=max(0, milliseconds) // 1000))
        if point != self._cursor_second:
            self._cursor_second = point
            self.day_archive.track.set_cursor(point)

    def _next_span(self, end, chunk_factor):
        # Only request existing camera-local footage, and stop at the original day boundary.
        span = self.day_archive.next_span(end, chunk_factor)
        if span is None:
            return None
        start, finish = span
        if self._compat_until is not None:
            finish = min(finish, self._compat_until)
        if end <= start < finish and start.date() == self._sd_day and finish <= self._sd_day_end:
            return start, finish
        return None

    def _still_in_catalog(self, request):
        # A speed change affects only new requests. Recheck the reserved range as planned.
        span = self._next_span(request.previous_end, request.chunk_factor)
        return span == (request.start, request.end)

    def continue_timeline(self):
        if self._native is not None:
            self._queue_stream_end()
            return
        span = self._timeline_span
        if span is None or not span[2]:
            return
        end = span[1]
        self._timeline_span = None
        self.day_archive.track.set_cursor(end)
        request = self._next_fetch
        if not self.player.has_frames():
            self._cancel_downloads()
            gen = self._record_gen
            message = "El archivo terminó sin mostrar imágenes. Elegí otro tramo de la tarjeta."
            self.status.setText(message)

            def discard_empty():
                if self._record_gen == gen:
                    self.stop_recording()
                    self.status.setText(message)

            QTimer.singleShot(0, self, discard_empty)
            return
        if request is None:
            cam, boundary = self._timeline_cam, self._compat_until
            if cam is not None and boundary is not None:
                # New selections can arrive before an EOF callback returns.
                generation = self._record_gen
                def next_recording():
                    if generation == self._record_gen:
                        self._resume_at(cam, end, try_native=True)
                QTimer.singleShot(0, self, next_recording)
            else:
                self._cancel_downloads()
            return
        if request.previous_end != end or not self._still_in_catalog(request):
            self._cancel_downloads()
            self.status.setText("La lista cambió. Elegí un tramo de la línea de tiempo.")
            return
        request.waiting = True
        if request.error or request.ready:
            # Release the previous media source outside the Qt EndOfMedia callback.
            QTimer.singleShot(0, self, lambda: self._advance_sd(request))
        else:
            self.status.setText(f"Esperando el siguiente tramo de la tarjeta, a las {request.start:%H:%M:%S}…")

    def _advance_sd(self, request):
        if self._next_fetch is not request or not request.waiting:
            return
        if request.error:
            if self._retry_sd(request):
                return
            self._cancel_downloads()
            # The previous file finished successfully. Keep its final frame and lease
            # until the viewer stops or selects another recording.
            self.status.setText(
                "No se pudo cargar el siguiente tramo. Se conserva el último cuadro. "
                + request.error
            )
        elif not self._still_in_catalog(request):
            self.stop_recording()
            self.status.setText("La lista cambió. Elegí un tramo de la línea de tiempo.")
        elif request.ready:
            self._next_fetch, self._reserve_fetch = self._reserve_fetch, None
            self._play_prepared(request)

    def _play_prepared(self, request):
        clip = request.take()
        if clip is None:
            return
        previous, self._clip = self._clip, clip
        self._timeline_span = (
            (request.start, request.end, request.advance) if request.timeline else None
        )
        jumped = request.previous_end is not None and request.previous_end < request.start
        if jumped:
            self.gap_notice.setText(
                f"Salto de {request.previous_end:%H:%M:%S} a {request.start:%H:%M:%S}. "
                "El catálogo no contiene video entre esos horarios."
            )
        self.gap_notice.setVisible(jumped)
        self.follow_timeline(0)
        url = QUrl.fromLocalFile(str(clip.path)).toString()
        try:
            if previous is not None:
                # Switch sources with the last decoded frame visible. The old file
                # must remain in place until the backend has released it.
                self.player.play_next_local(url)
            elif request.timeline and request.advance:
                self.player.play(url, live=False, continuous_local=True)
            else:
                self.player.play(url, live=False)
        finally:
            if previous is not None:
                previous.close()
        if request.timeline and request.advance:
            self._fill_sd_buffer()
        else:
            self._sd_source = None

    def _fill_sd_buffer(self):
        """Prepare at most two ordered files ahead, starting the second after the first is ready."""
        if not self._sd_source or not self._timeline_span or not self._timeline_span[2]:
            return
        head = self._next_fetch
        if head is not None and (not head.ready or self._reserve_fetch is not None):
            return
        previous_end = self._timeline_span[1] if head is None else head.end
        limit = min(self.playback_speed.currentData(), self._sd_delivery_rate)
        factor = max((rate for rate in RECORDING_RATES if rate <= limit), default=1)
        following = self._next_span(previous_end, factor)
        if following is not None:
            self._request_sd(*following, True, True, previous_end=previous_end,
                             reserve=head is not None, chunk_factor=factor)
        elif head is None and self._compat_until is None:
            self._sd_source = None

    def _request_sd(self, start, end, timeline, advance, *, previous_end=None, reserve=False, chunk_factor=1):
        request = self._Download(start, end, timeline, advance, previous_end, chunk_factor)
        if reserve:
            self._reserve_fetch = request
        elif previous_end is not None:
            self._next_fetch = request
        else:
            self._current_fetch = request
        self._submit_sd(request)

    def _retry_sd(self, request):
        if (self._next_fetch is not request or request.cancelled.is_set()
                or request.error_code not in ("connect", "timeout")
                or request.retries >= 2 or not self.player.has_frames()):
            return False
        if request.retry_timer is not None:
            return True
        request.retries += 1
        request.error = None
        timer = request.retry_timer = QTimer(self)
        timer.setSingleShot(True)

        def retry():
            if self._next_fetch is not request or request.cancelled.is_set():
                return
            request.cancel_retry()
            self._submit_sd(request)

        timer.timeout.connect(retry)
        timer.start(1000 * request.retries)
        if request.waiting:
            self.status.setText(
                f"Reintentando cargar el siguiente tramo de la tarjeta ({request.retries} de 2)…"
            )
        return True

    def _submit_sd(self, request):
        cam, password = self._sd_source
        standby = request.previous_end is not None
        request.error_code = None

        lock = self._sd_fetch_lock
        service = service_for(self)

        def fetch():
            # A new selection may arrive while a cancelled worker is still logging out.
            with lock, media_priority(service):
                return transfer()

        def transfer():
            if request.cancelled.is_set():
                return None
            try:
                started = monotonic()
                clip = fetch_clip(
                    cam, password, request.start, request.end, cancelled=request.cancelled.is_set
                )
                elapsed = monotonic() - started
                if elapsed > 0 and request.timeline and request.advance:
                    request.delivery_rate = (request.end - request.start).total_seconds() / elapsed
            except SDArchiveError as exc:
                # work() publishes the safe message on the GUI thread. Keep the typed
                # category from the same attempt so no retry is inferred from text.
                request.error_code = exc.code
                raise
            return clip if request.deposit(clip) else None

        def ready(clip):
            if not request.deposit(clip):
                return
            request.ready = True
            if request.timeline and request.advance:
                self._sd_delivery_rate = request.delivery_rate
            if standby:
                if request is self._next_fetch:
                    if request.waiting:
                        self._advance_sd(request)
                    else:
                        self._fill_sd_buffer()
            else:
                self._current_fetch = None
                self._play_prepared(request)

        def failed(message):
            if request.cancelled.is_set():
                return
            request.error = message
            if standby:
                if request.waiting:
                    self._advance_sd(request)
                else:
                    # If no frame has arrived yet, reconsider this failure at actual EOF.
                    self._retry_sd(request)
            else:
                self.stop_recording()
                self.status.setText(message)

        work(self, fetch, ready, failed)

    def play_sd(self, cam, start, end, *, timeline=False, advance=True, interactive=False,
                try_native=True, password=None, paused=False, compat_until=None):
        self.stop_recording()
        self.slider.setVisible(not (timeline and advance))
        if password is None:
            try:
                password = get_secret("camera." + cam["id"])
            except RuntimeError:
                password = None
        if not password:
            self.status.setText("No se pudo leer la clave local. Revisá la cámara en Cámaras → Editar.")
            return
        self._sd_source = (cam, password)
        self._sd_day = start.date()
        self._sd_day_end = start.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)
        if interactive:
            self._timeline_cam, self._timeline_anchor = cam, start
            self._compat_until = compat_until
            self._pause_on_frame = paused
            rate = self.playback_speed.currentData()
            if rate in (2, 4) and try_native and self._stream_key(cam, rate) not in self._native_unsupported:
                row = self.day_archive.continuous_recording(start)
                if row is not None and row[0] == start:
                    stream = self._native = TimelineStream(
                        cam, password, start, row[1], rate, self._sd_fetch_lock, service_for(self)
                    )
                    self._timeline_span = (start, stream.end, True)
                    self._display_time(0)
                    self.status.setText(f"Pidiendo reproducción a {rate}× a la cámara…")
                    self._stream_timer.start()
                    return
        self.status.setText("Preparando el video de la tarjeta para reproducirlo acá…")
        self._request_sd(start, end, timeline, advance)

    def play_span(self, c, start, end, recording=None):
        self.stop_recording()
        gen = self._record_gen
        try:
            interval_url = replay_url(c, start, end)
            file_url = recording_file_url(c, recording) if recording is not None else None
            password = get_secret("camera." + c["id"])
        except (RuntimeError, ValueError) as exc:
            self.status.setText(str(exc))
            return
        if c.get("username") and not password:
            self.status.setText(
                "Falta la clave local de la cámara. Completala en Cámaras → Editar."
            )
            return
        self.status.setText("Comprobando si la cámara entrega video grabado…")

        def check():
            target = file_url or interval_url
            result = inspect_replay(c, password, target, recording=recording if file_url else None)
            if file_url and result.outcome in ("not_found", "unavailable"):
                # File and time are different documented playback operations.
                target = interval_url
                result = inspect_replay(c, password, target)
            return result, target

        def ready(out):
            if self._record_gen != gen:
                return
            result, target = out
            if result.outcome not in ("ready", "unknown"):
                self.status.setText(result.message)
                return
            self.player.play(target, live=False, username=c.get("username", ""), password=password)

        def failed(_msg):
            if self._record_gen == gen:
                self.status.setText("No se pudo comprobar el acceso al historial de esta cámara.")

        work(self, check, ready, failed)

    def start(self):
        c = self.camera.currentData()
        if not c or c["kind"] != "local":
            return
        s = self.when.dateTime()
        play = self.play_sd if self.archive_method.currentData() == "sd" else self.play_span
        play(c, s.toPython(), s.addSecs(self.minutes.value() * 60).toPython())

    def events(self, more):
        c = self.camera.currentData()
        if not c or c["kind"] != "cloud":
            return
        cursor = self.cursor if more else None
        day = self.day.date().toString("yyyy-MM-dd")
        if not more:
            self.rows.clear()
        self.gen += 1
        gen = self.gen
        self.search.setEnabled(False)
        self.more.setEnabled(False)
        self.msg.setText("Consultando…")

        def success(result):
            if gen != self.gen:
                return
            for event in result["events"]:
                self.rows.addItem(event["time"] + "     " + event["type"])
            self.cursor = result["next"]
            self.more.setEnabled(bool(self.cursor))
            self.search.setEnabled(True)
            self.msg.setText(
                f"{self.rows.count()} eventos."
                if self.rows.count()
                else "Imou no devolvió eventos para ese día."
            )

        def fail(msg):
            if gen == self.gen:
                self.search.setEnabled(True)
                self.more.setEnabled(bool(cursor))
                self.msg.setText(msg)

        work(
            self,
            lambda: get_cloud().events(c["device_id"], c["channel"], day, cursor),
            success,
            fail,
        )


class Window(QMainWindow):
    def __init__(self, path=None, *, archive_service=None, archive_persistent=True):
        super().__init__()
        self.archive_service = archive_service
        self.archive_persistent = archive_persistent
        self._catalog_started = False
        self._catalog_warning = ""
        self.setWindowTitle(APP_NAME)
        self.resize(1120, 750)
        self.prefs = QSettings() if path is None else None
        self.file = (
            path
            or Path(
                QStandardPaths.writableLocation(QStandardPaths.StandardLocation.AppDataLocation)
            )
            / "cameras.json"
        )
        try:
            self.cams = load(self.file)
        except (OSError, ValueError, KeyError, TypeError):
            self.cams = []
            self.file = None
            QMessageBox.warning(
                self,
                "Catálogo ilegible",
                "No se pudo abrir el catálogo. Se desactivó el guardado para proteger el original.",
            )
        self.tiles = []
        self._local_start = {}
        self._history_holds_live = False
        self._local_resume = {}
        self.page = 0
        self.view_size = 4
        self._immersive = False
        self._focus_tile = None
        self._was_maximized = False
        self._presentation_ready = False
        self._wall_timer = QTimer(self, singleShot=True)
        self._wall_timer.timeout.connect(self._layout_fullscreen)
        root = QWidget()
        self.setCentralWidget(root)
        main = self.main_layout = QVBoxLayout(root)
        main.setContentsMargins(24, 16, 24, 14)
        main.setSpacing(12)
        self.tabs = QTabWidget()
        self.tabs.setObjectName("mainNavigation")
        self.tabs.setDocumentMode(True)
        self.tabs.tabBar().setObjectName("mainTabs")
        self.tabs.tabBar().setDrawBase(False)
        self.tabs.tabBar().setAccessibleName("Secciones del visor")
        self.app_header = QWidget()
        header = QHBoxLayout(self.app_header)
        header.setContentsMargins(4, 0, 24, 0)
        mark = QLabel()
        mark.setObjectName("brandMark")
        mark.setPixmap(icon_for("cameras").pixmap(22, 22))
        mark.setAlignment(Qt.AlignmentFlag.AlignCenter)
        mark.setFixedSize(32, 32)
        header.addWidget(mark)
        header.addWidget(label("Visor", "brand"))
        self.tabs.setCornerWidget(self.app_header, Qt.Corner.TopLeftCorner)
        main.addWidget(self.tabs, 1)
        live = QWidget()
        self.live_layout = QVBoxLayout(live)
        self.live_layout.setContentsMargins(12, 12, 12, 8)
        self.live_tools = QWidget()
        bar = QHBoxLayout(self.live_tools)
        bar.setContentsMargins(0, 0, 0, 0)
        bar.addWidget(label("Monitor en vivo", "heading"))
        bar.addStretch()
        self.layout_box = QComboBox()
        self.layout_box.addItem(icon_for("grid"), "Mosaico")
        self.layout_box.addItem(icon_for("single"), "Individual")
        self.layout_box.setAccessibleName("Distribución de las cámaras")
        self.layout_box.setToolTip("Elegir entre mosaico y vista individual")
        self.layout_box.currentIndexChanged.connect(self.change_layout)
        bar.addWidget(self.layout_box)
        self.prev = tool_action(live, "Página anterior", "back", lambda: self.step(-1))
        self.nxt = tool_action(live, "Página siguiente", "next", lambda: self.step(1))
        self.pageno = label("")
        bar.addWidget(self.prev)
        bar.addWidget(self.pageno)
        bar.addWidget(self.nxt)
        bar.addWidget(tool_action(live, "Pantalla completa", "fullscreen", self.fullscreen))
        self.live_layout.addWidget(self.live_tools)
        self.monitor_bar = QWidget()
        self.monitor_bar.setObjectName("monitorBar")
        compact = QHBoxLayout(self.monitor_bar)
        compact.setContentsMargins(8, 2, 6, 2)
        compact.setSpacing(5)
        self.monitor_caption = label("Monitor en vivo", "monitorCaption")
        self.monitor_caption.setWordWrap(False)
        self.monitor_caption.setToolTip("Doble clic en una cámara o teclas 1 a 4 para ampliarla")

        compact.addWidget(self.monitor_caption)
        compact.addStretch(1)
        self.monitor_back = tool_action(self.monitor_bar, "Volver al mosaico", "grid", self.clear_tile_focus)
        compact.addWidget(self.monitor_back)
        self.monitor_prev = tool_action(self.monitor_bar, "Página anterior", "back", lambda: self.step(-1))
        self.monitor_prev.setAccessibleName("Página anterior")
        self.monitor_next = tool_action(self.monitor_bar, "Página siguiente", "next", lambda: self.step(1))
        self.monitor_next.setAccessibleName("Página siguiente")
        self.monitor_page = label("")
        for item in (self.monitor_prev, self.monitor_page, self.monitor_next):
            compact.addWidget(item)
        self.monitor_fill = tool_action(self.monitor_bar, "Llenar celdas", "fit", None)
        self.monitor_fill.setCheckable(True)
        self.monitor_fill.setToolTip(
            "Llenar cada celda recortando los bordes del video. Desactivá para ver el cuadro completo."
        )
        self.monitor_fill.setAccessibleName("Llenar celdas recortando los bordes del video")
        self.monitor_fill.setChecked(
            self.prefs.value("monitor/fill", False, type=bool) if self.prefs is not None else False
        )
        self.monitor_fill.toggled.connect(self._change_fill)
        compact.addWidget(self.monitor_fill)
        self.monitor_controls = tool_action(self.monitor_bar, "Controles", "settings", None)
        self.monitor_controls.setCheckable(True)
        self.monitor_controls.setToolTip("Mostrar u ocultar los controles de las cámaras")
        self.monitor_controls.toggled.connect(self._present_tiles)
        compact.addWidget(self.monitor_controls)
        close_monitor = tool_action(self.monitor_bar, "Salir de pantalla completa", "exit_fullscreen", self.fullscreen)
        close_monitor.setToolTip("Salir de pantalla completa (Esc)")
        close_monitor.setAccessibleName("Salir de pantalla completa")
        compact.addWidget(close_monitor)
        self.live_layout.addWidget(self.monitor_bar)
        self.monitor_bar.hide()
        self.stage = QStackedWidget()
        self.live_layout.addWidget(self.stage, 1)
        blank = QWidget()
        bl = QVBoxLayout(blank)
        bl.addStretch()
        for s, style in [
            ("Tu monitor está listo", "welcome"),
            ("Agregá una cámara de tu red para empezar a ver el video en vivo.", "hint"),
        ]:
            title = label(s, style)
            title.setAlignment(Qt.AlignmentFlag.AlignCenter)
            bl.addWidget(title)
        center = QHBoxLayout()
        center.addStretch()
        center.addWidget(btn("Buscar o agregar mi primera cámara", self.add))
        center.addStretch()
        bl.addLayout(center)
        bl.addStretch()
        self.stage.addWidget(blank)
        wall = self.wall_widget = QWidget()
        wall.installEventFilter(self)
        self.grid = QGridLayout(wall)
        self._normal_shape = None
        self.stage.addWidget(wall)
        self.tabs.addTab(live, icon_for("live"), "En vivo")
        self.history = History(self)
        self.tabs.addTab(self.history, icon_for("history"), "Historial")
        self.tabs.addTab(build_library(self), icon_for("cameras"), "Cámaras")
        for i, title in enumerate(("En vivo", "Historial", "Cámaras")):
            key = QKeySequence(f"Ctrl+{i+1}")
            switch = QAction(title, self)
            switch.setShortcut(key)
            switch.triggered.connect(lambda checked=False, index=i: self.tabs.setCurrentIndex(index))
            self.addAction(switch)
            self.tabs.setTabToolTip(i, title + "  ·  " + key.toString(QKeySequence.SequenceFormat.NativeText))
        esc = QAction(self)
        esc.setShortcut(QKeySequence("Escape"))
        esc.triggered.connect(self.escape_monitor)
        self.addAction(esc)
        toggle_full = QAction(self)
        keys = [QKeySequence("F11")]
        for key in QKeySequence.keyBindings(QKeySequence.StandardKey.FullScreen):
            if key not in keys:
                keys.append(key)
        toggle_full.setShortcuts(keys)
        toggle_full.triggered.connect(self.fullscreen)
        self.addAction(toggle_full)
        self._focus_keys = []
        for index in range(4):
            action = QAction(self)
            action.setShortcut(QKeySequence(str(index + 1)))
            action.triggered.connect(lambda checked=False, i=index: self._focus_index(i))
            action.setEnabled(False)
            self.addAction(action)
            self._focus_keys.append(action)
        self.tabs.currentChanged.connect(self._sync_live_network)
        self.tabs.currentChanged.connect(self._sync_presentation)
        self._presentation_ready = True
        self.statusBar().setSizeGripEnabled(False)
        self.statusBar().messageChanged.connect(
            lambda message: self.statusBar().setVisible(bool(message) and not self._immersive)
        )
        self.statusBar().hide()
        if self.archive_service is not None:
            self._catalog_monitor = QTimer(self, interval=10000)
            self._catalog_monitor.timeout.connect(self._check_catalog_storage)
            self._catalog_monitor.start()
        if self.prefs is not None:
            individual = self.prefs.value("monitor/individual", False, type=bool)
            self.layout_box.blockSignals(True)
            self.layout_box.setCurrentIndex(int(individual))
            self.layout_box.blockSignals(False)
            self.view_size = 1 if individual else 4
            self.page = self.prefs.value("monitor/page", 0, type=int)
        self.refresh()

    def open_camera_history(self, cam):
        """Prepare the selected camera while the timeline is still hidden."""
        combo = self.history.camera
        index = next((i for i in range(combo.count())
                      if (combo.itemData(i) or {}).get("id") == cam.get("id")), -1)
        if index < 0:
            return
        combo.setCurrentIndex(index)
        self.history.mode.setCurrentIndex(0)
        if cam.get("kind") == "local" and runtime_installed():
            self.history.archive_method.setCurrentIndex(self.history.archive_method.findData("sd"))
            self.history.day_archive.date.setDate(QDate.currentDate())
        self.tabs.setCurrentWidget(self.history)

    def fullscreen(self):
        if self.isFullScreen():
            if self._was_maximized:
                self.showMaximized()
            else:
                self.showNormal()
        else:
            self._was_maximized = self.isMaximized()
            self.showFullScreen()
        self._sync_presentation()

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() == QEvent.Type.WindowStateChange and getattr(
            self, "_presentation_ready", False
        ):
            if self.isFullScreen() and not event.oldState() & Qt.WindowState.WindowFullScreen:
                self._was_maximized = bool(event.oldState() & Qt.WindowState.WindowMaximized)
            self._sync_presentation()

    def eventFilter(self, obj, event):
        if event.type() in (QEvent.Type.Resize, QEvent.Type.Show) and obj is getattr(
            self, "wall_widget", None
        ):
            if self._immersive:
                self.schedule_wall_layout()
            elif hasattr(self, "grid"):
                self._layout_windowed()
        return super().eventFilter(obj, event)

    def schedule_wall_layout(self):
        if self._immersive and not self._wall_timer.isActive():
            self._wall_timer.start(0)

    def _sync_presentation(self, *_):
        if not self._presentation_ready:
            return
        full = self.isFullScreen() and self.tabs.currentIndex() == 0
        if not self.isFullScreen():
            self._focus_tile = None
            self.monitor_controls.blockSignals(True)
            self.monitor_controls.setChecked(False)
            self.monitor_controls.blockSignals(False)
        if full == self._immersive:
            return
        self._immersive = full
        if not full:
            self._wall_timer.stop()
        self.grid.setEnabled(not full)
        self.app_header.setVisible(not full)
        self.tabs.tabBar().setVisible(not full)
        self.tabs.setStyleSheet("QTabWidget::pane { border: 0; }" if full else "")
        self.statusBar().setVisible(bool(self.statusBar().currentMessage()) and not full)
        self.live_tools.setVisible(not full)
        self.monitor_bar.setVisible(full)
        self.main_layout.setContentsMargins(*((0, 0, 0, 0) if full else (24, 16, 24, 14)))
        self.main_layout.setSpacing(0 if full else 12)
        self.live_layout.setContentsMargins(*((0, 0, 0, 0) if full else (12, 12, 12, 8)))
        self.live_layout.setSpacing(0 if full else -1)
        self._present_tiles()
        if not full:
            self._layout_windowed()
            self.grid.invalidate()
            self.grid.activate()

    def _change_fill(self, enabled):
        if self.prefs is not None:
            self.prefs.setValue("monitor/fill", enabled)
        self._present_tiles()

    def _present_tiles(self, *_):
        if not self._presentation_ready:
            return
        for tile in self.tiles:
            focused = self._immersive and tile is self._focus_tile
            tile.set_presentation(self._immersive, self.monitor_controls.isChecked(), focused)
            tile.video.surface.setAspectRatioMode(
                Qt.AspectRatioMode.KeepAspectRatioByExpanding
                if self._immersive and self.monitor_fill.isChecked()
                else Qt.AspectRatioMode.KeepAspectRatio
            )
            tile.setVisible(not self._immersive or self._focus_tile is None or focused)
        self.monitor_back.setVisible(self._focus_tile is not None and len(self.tiles) > 1)
        pages = max(1, (len(self.cams) + self.view_size - 1) // self.view_size)
        for w in (self.monitor_prev, self.monitor_page, self.monitor_next, self.prev, self.pageno, self.nxt):
            w.setVisible(pages > 1)
        self.monitor_prev.setEnabled(self.page > 0)
        self.monitor_next.setEnabled(self.page + 1 < pages)
        self.monitor_page.setText(f"{self.page + 1} / {pages}")
        count = len(self.tiles)
        self.monitor_caption.setText(
            "Monitor en vivo"
            if count == 0
            else "Vista individual"
            if self._focus_tile is not None or count == 1
            else f"En vivo · {count} cámaras"
        )
        self.monitor_controls.setVisible(bool(self.tiles))
        self.monitor_fill.setVisible(bool(self.tiles))
        for index, key in enumerate(self._focus_keys):
            key.setEnabled(self._immersive and len(self.tiles) > 1 and index < len(self.tiles))
        self._layout_fullscreen()
        self.schedule_wall_layout()

    def _layout_fullscreen(self):
        if not self._immersive or not self.tiles:
            return
        visible = [self._focus_tile] if self._focus_tile is not None else self.tiles
        r = self.wall_widget.contentsRect()
        # Camera controls are menus in the existing caption. Opening them never
        # changes the image size or the layout of another camera.
        header = 27
        rects = fullscreen_rects(
            r.width(), r.height(), [t.video_aspect for t in visible], gap=4, header=header
        )
        for tile, (x, y, w, h) in zip(visible, rects):
            tile.setGeometry(r.x() + x, r.y() + y, w, h)

    def _layout_windowed(self):
        """Move existing tiles in the grid without reopening camera streams."""
        n = len(self.tiles)
        tall = self.wall_widget.height() > self.wall_widget.width()
        shape = (n, tall)
        if self._normal_shape == shape:
            return
        self._normal_shape = shape
        positions = [(i // 2, i % 2, 1, 1) for i in range(n)]
        rows = (1, int(n > 2))
        columns = (1, int(n > 1))
        if n == 2 and tall:
            positions, rows, columns = [(0, 0, 1, 1), (1, 0, 1, 1)], (1, 1), (1, 0)
        elif n == 3:
            if tall:
                positions, rows = [(0, 0, 1, 2), (1, 0, 1, 1), (1, 1, 1, 1)], (3, 2)
            else:
                positions, columns = [(0, 0, 2, 1), (0, 1, 1, 1), (1, 1, 1, 1)], (3, 2)
        for tile, position in zip(self.tiles, positions):
            self.grid.addWidget(tile, *position)
        for i in range(2):
            self.grid.setRowStretch(i, rows[i])
            self.grid.setColumnStretch(i, columns[i])

    def toggle_tile_focus(self, tile):
        if tile not in self.tiles:
            return
        if not self.isFullScreen():
            self.fullscreen()
        if not self._immersive or len(self.tiles) == 1:
            return
        self._focus_tile = None if self._focus_tile is tile else tile
        self._present_tiles()

    def _focus_index(self, index):
        if self._immersive and 0 <= index < len(self.tiles):
            self.toggle_tile_focus(self.tiles[index])

    def clear_tile_focus(self):
        self._focus_tile = None
        self._present_tiles()

    def escape_monitor(self):
        if self._immersive and self._focus_tile is not None:
            self.clear_tile_focus()
        elif self.isFullScreen():
            self.fullscreen()

    def persist(self):
        if self.file is None:
            return
        try:
            save(self.file, self.cams)
        except OSError:
            QMessageBox.warning(self, "Guardado", "No se pudo guardar el catálogo en este equipo.")

    def change_layout(self, index):
        first = self.page * self.view_size
        self.view_size = 1 if index else 4
        self.page = first // self.view_size
        self.wall()

    def step(self, n):
        self.page += n
        self.wall()

    def _queue_local_start(self, tile):
        # A timer may run after switching tabs, rebuilding the wall, or a manual
        # start/stop before the first event-loop turn. Only its owner can start.
        ticket = object()
        generation = tile.generation
        self._local_start[tile] = (ticket, generation)

        def start():
            if self._local_start.get(tile) != (ticket, generation):
                return
            del self._local_start[tile]
            if not self._history_holds_live and tile.generation == generation and not tile.running:
                tile.connect_video()

        QTimer.singleShot(0, tile, start)

    def _sync_live_network(self, index):
        if self.tabs.widget(index) is self.history and not self._history_holds_live:
            self._history_holds_live = True
            for tile in self.tiles:
                if tile.cam["kind"] != "local":
                    continue
                pending = self._local_start.pop(tile, None)
                wanted = tile.running or (pending is not None and pending[1] == tile.generation)
                self._local_resume[tile.cam["id"]] = wanted
                if tile.running:
                    tile.halt()
        elif index == 0 and self._history_holds_live:
            self._history_holds_live = False
            for tile in self.tiles:
                if tile.cam["kind"] == "local" and self._local_resume.pop(tile.cam["id"], False):
                    self._queue_local_start(tile)

    def wall(self):
        self._focus_tile = None
        total = max(1, (len(self.cams) + self.view_size - 1) // self.view_size)
        self.page = min(max(0, self.page), total - 1)
        subset = self.cams[self.page * self.view_size : (self.page + 1) * self.view_size]
        cloud = {
            c["id"]: (c["name"], c["device_id"], c["channel"])
            for c in subset
            if c["kind"] == "cloud"
        }
        keep = {}
        for t in self.tiles:
            self._local_start.pop(t, None)
            self.grid.removeWidget(t)
            key = t.cam["id"]
            if (
                self._history_holds_live
                and t.cam["kind"] == "cloud"
                and key in cloud
                and t._wall_cloud_config == cloud[key]
            ):
                # Refreshing the hidden layout must not discard an unchanged cloud session.
                keep[key] = t
            else:
                t.halt()
                t.hide()
                t.deleteLater()
        self.tiles = []
        self.prev.setEnabled(self.page > 0)
        self.nxt.setEnabled(self.page + 1 < total)
        self.pageno.setText(f"{self.page + 1} / {total}")
        self.stage.setCurrentIndex(int(bool(self.cams)))
        for i, c in enumerate(subset):
            tile = keep.get(c["id"])
            if tile is None:
                tile = Tile(self, c)
                if self.archive_service is not None and c["kind"] == "local":
                    tile.video.live_started.connect(self._activate_catalog)
                if c["kind"] == "cloud":
                    tile._wall_cloud_config = cloud[c["id"]]
            else:
                tile.cam = c
            self.grid.addWidget(tile, i // 2, i % 2)
            self.tiles.append(tile)
            if c["kind"] == "local":
                if self._history_holds_live:
                    # Newly visible cameras would ordinarily have started here.
                    self._local_resume.setdefault(c["id"], True)
                elif self._local_resume.pop(c["id"], True):
                    self._queue_local_start(tile)
        self._normal_shape = None
        self._layout_windowed()
        self._present_tiles()

    def refresh(self):
        ids = {cam["id"] for cam in self.cams if cam["kind"] == "local"}
        self._local_resume = {key: wanted for key, wanted in self._local_resume.items() if key in ids}
        populate_library(self)
        if self.archive_service is not None:
            self.archive_service.retain(self.cams)
            if self._catalog_started:
                self._index_local_cameras()
        self.history.refresh()
        self.wall()

    def _activate_catalog(self):
        if self._catalog_started or self.archive_service is None or not runtime_installed():
            return
        self._catalog_started = True
        self._index_local_cameras()

    def _index_local_cameras(self):
        for camera in self.cams:
            if camera.get("kind") == "local":
                self.archive_service.activate(camera)

    def _check_catalog_storage(self):
        warning = self.archive_service.storage_warning
        if isinstance(warning, str) and warning and warning != self._catalog_warning:
            self._catalog_warning = warning
            self.statusBar().showMessage(warning, 15000)

    def add(self):
        self.form()

    def form(self, cam=None):
        d = CameraDialog(self, cam)
        try:
            if d.exec() != QDialog.DialogCode.Accepted:
                return
            if cam:
                self.cams[self.cams.index(cam)] = d.cam
                if self.archive_service is not None and (d.pw.text() or any(
                    d.cam.get(field) != cam.get(field) for field in ("host", "port", "username", "channel")
                )):
                    self.archive_service.credentials_changed(d.cam)
            else:
                self.cams.append(d.cam)
            self.page = self.cams.index(d.cam) // self.view_size
            self.persist()
            self.refresh()
            self.tabs.setCurrentIndex(0)
        finally:
            d.deleteLater()

    def edit(self):
        idx = self.list.currentRow()
        if idx < 0:
            return
        c = self.cams[idx]
        if c["kind"] == "local":
            self.form(c)
            return
        name, ok = QInputDialog.getText(self, "Nombre", "Nombre de la cámara", text=c["name"])
        if ok and name.strip():
            c["name"] = name.strip()
            self.persist()
            self.refresh()

    def remove(self):
        idx = self.list.currentRow()
        if idx < 0:
            return
        if (
            QMessageBox.question(
                self,
                "Quitar cámara",
                "¿Quitar esta cámara del visor? También se quitará su índice local. Las grabaciones de la cámara quedan intactas.",
            )
            != QMessageBox.StandardButton.Yes
        ):
            return
        if self.cams[idx]["kind"] == "local":
            if self.archive_service is not None:
                try:
                    self.archive_service.remove(self.cams[idx])
                except (RuntimeError, OSError):
                    self.archive_service.retain(self.cams)
                    if self._catalog_started:
                        self._index_local_cameras()
                    QMessageBox.warning(self, "Registro local",
                                        "No se pudo quitar el índice local. La cámara y su acceso se conservaron.")
                    return
            try:
                set_secret("camera." + self.cams[idx]["id"], "")
            except RuntimeError as exc:
                if self.archive_service is not None:
                    self.archive_service.retain(self.cams)
                    if self._catalog_started:
                        self._index_local_cameras()
                QMessageBox.warning(self, "Llavero", str(exc))
                return
        self.cams.pop(idx)
        self.persist()
        self.refresh()

    def open_cloud_import(self):
        from login_project import is_linked

        try:
            linked = is_linked()
        except CloudError as exc:
            QMessageBox.warning(self, "Cuenta Imou", str(exc))
            return
        if linked:
            self.import_cloud()
        else:
            self.link()

    def link(self):
        if configure_cloud(self):
            self.import_cloud()

    def import_cloud(self, page=1):
        self.statusBar().showMessage("Consultando la lista de cámaras de Imou…")

        def fail(msg):
            self.statusBar().showMessage("Cuenta Imou")
            QMessageBox.information(self, "Importar cámaras", msg)

        def show(rows):
            self.statusBar().showMessage("Consulta terminada")
            if not rows:
                QMessageBox.information(
                    self, "Cuenta Imou", "No se encontraron canales en esta página."
                )
                return
            d = QDialog(self)
            d.setWindowTitle(f"Importar cámaras · página {page}")
            b = QVBoxLayout(d)
            b.addWidget(label("Marcá las cámaras que querés agregar."))
            listing = QListWidget()
            b.addWidget(listing)
            existing = {
                (c.get("device_id"), c["channel"]) for c in self.cams if c["kind"] == "cloud"
            }
            for row in rows:
                item = QListWidgetItem(row["name"] + "  ·  " + row.get("model", ""))
                listing.addItem(item)
                item.setCheckState(Qt.CheckState.Unchecked)
                if (row["device_id"], row["channel"]) in existing:
                    item.setFlags(Qt.ItemFlag.NoItemFlags)
            bar = QHBoxLayout()
            bar.addWidget(btn("Siguiente página", lambda: d.done(2)))
            bar.addWidget(btn("Cancelar", d.reject))
            bar.addWidget(btn("Agregar selección", d.accept))
            b.addLayout(bar)
            result = d.exec()
            if result == 2:
                self.import_cloud(page + 1)
            if result == 1:
                for idx, row in enumerate(rows):
                    if (
                        listing.item(idx).checkState() == Qt.CheckState.Checked
                        and (row["device_id"], row["channel"]) not in existing
                    ):
                        self.cams.append(
                            dict(
                                id=uuid4().hex,
                                kind="cloud",
                                device_id=row["device_id"],
                                channel=row["channel"],
                                name=row["name"],
                                quality=0,
                            )
                        )
                        existing.add((row["device_id"], row["channel"]))
                self.persist()
                self.refresh()
                self.tabs.setCurrentIndex(0)
            d.deleteLater()

        work(self, lambda: get_cloud().devices(page), show, fail)

    def closeEvent(self, event):
        self._local_start.clear()
        self._local_resume.clear()
        if self.prefs is not None:
            self.prefs.setValue("monitor/individual", self.view_size == 1)
            self.prefs.setValue("monitor/page", self.page)
        for t in self.tiles:
            t.halt()
        self.history.day_archive.shutdown()
        self.history.stop_recording()
        if self.archive_service is not None:
            self._catalog_monitor.stop()
            self.archive_service.close()
        super().closeEvent(event)


def main():
    app = QApplication(sys.argv)
    app.setApplicationName("VisorLocal")
    app.setApplicationDisplayName(APP_NAME)
    app.setOrganizationName("VisorLocal")
    app.setStyle("Fusion")
    app.setStyleSheet(STYLE)
    from catalog_log_ui import start_service
    service, persistent = start_service()
    window = Window(archive_service=service, archive_persistent=persistent)
    if not persistent:
        window.statusBar().showMessage(
            "No se pudo abrir el índice permanente. Se usará memoria durante esta sesión."
            if service is not None else "Índice local no disponible. Se consultará la tarjeta directamente.",
            15000,
        )
    if "--history" in sys.argv[1:]:
        args = sys.argv[sys.argv.index("--history") + 1:]
        if args and args[0].isascii() and args[0].isdigit() and len(args[0]) < 5:
            cameras = window.history.camera
            local_rows = [i for i in range(cameras.count()) if cameras.itemData(i).get("kind") == "local"]
            if 1 <= int(args[0]) <= len(local_rows):
                cameras.setCurrentIndex(local_rows[int(args[0]) - 1])
        window.tabs.setCurrentWidget(window.history)
    if "--fullscreen" in sys.argv[1:]:
        window.showFullScreen()
    else:
        window.show()
    rc = app.exec()
    POOL.shutdown(wait=False, cancel_futures=True)
    return rc


if __name__ == "__main__":
    sys.exit(main())
