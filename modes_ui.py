"""Choose a local stream or explicitly change one advertised device resolution."""

import queue
import threading

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from encoder_modes import EncoderError, get_modes, set_resolution
from ui_controls import tool_action
from vault import get_secret


def _label(text=""):
    label = QLabel(text)
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setWordWrap(True)
    return label


def _mapped(subtype):
    return type(subtype) is int and 0 <= subtype <= 255


def _dimension(width, height):
    return f"{width} × {height}"


class _ModeDialog(QDialog):
    def __init__(self, parent, cam):
        super().__init__(parent)
        self.cam = dict(cam)
        self.selected_subtype = None
        self.pending = None
        self.modes = []
        self.choices = []
        self.replies = queue.Queue()
        self.timer = QTimer(self, timeout=self._poll)
        self.setWindowTitle("Calidad de video")
        self.setMinimumWidth(400)
        outer = QVBoxLayout(self)
        heading = QHBoxLayout()
        name = _label(cam["name"])
        name.setObjectName("heading")
        heading.addWidget(name, 1)
        self.query = tool_action(self, "Actualizar perfiles", "refresh", self._query)
        heading.addWidget(self.query)
        outer.addLayout(heading)
        form = QFormLayout()
        self.profiles = QComboBox()
        self.profiles.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        self.profiles.setMinimumContentsLength(24)
        form.addRow("Perfil de video", self.profiles)
        self.details = _label()
        form.addRow("Calidad actual", self.details)
        outer.addLayout(form)
        self.view = QPushButton("Ver este perfil")
        self.view.setToolTip("Usar este perfil sin cambiar la configuración de la cámara")
        self.view.clicked.connect(self._view)
        outer.addWidget(self.view)
        self.resize_tools = tool_action(
            self, "Cambiar resolución de la cámara", "expand", None, text=True
        )
        self.resize_tools.setCheckable(True)
        outer.addWidget(self.resize_tools)
        self.resize_options = QWidget()
        sizes = QVBoxLayout(self.resize_options)
        sizes.setContentsMargins(0, 0, 0, 0)
        self.sizes = QComboBox()
        resolution = QFormLayout()
        resolution.addRow("Nueva resolución", self.sizes)
        sizes.addLayout(resolution)
        self.apply = QPushButton("Aplicar resolución y ver")
        self.apply.clicked.connect(self._apply)
        sizes.addWidget(self.apply)
        outer.addWidget(self.resize_options)
        self.resize_options.hide()
        self.resize_tools.toggled.connect(self.resize_options.setVisible)
        self.connection_tools = tool_action(
            self, "Conexión y detalles técnicos", "settings", None, text=True
        )
        self.connection_tools.setCheckable(True)
        outer.addWidget(self.connection_tools)
        self.connection_options = QWidget()
        technical = QFormLayout(self.connection_options)
        technical.setContentsMargins(0, 0, 0, 0)
        self.protocol = QComboBox()
        self.protocol.addItems(["HTTP · red local o VPN", "HTTPS · certificado válido"])
        self.port = QSpinBox()
        self.port.setRange(1, 65535)
        self.port.setValue(80)
        self.codec = _label()
        self.codec.setAccessibleName("Códec informado por ONVIF")
        technical.addRow("Protocolo", self.protocol)
        technical.addRow("Puerto ONVIF", self.port)
        technical.addRow("Códec", self.codec)
        outer.addWidget(self.connection_options)
        self.connection_options.hide()
        self.connection_tools.toggled.connect(self.connection_options.setVisible)
        self.status = _label("Usá Actualizar perfiles para consultar esta cámara.")
        self.status.setAccessibleName("Estado de la consulta de resolución")
        outer.addWidget(self.status)
        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        self.buttons.button(QDialogButtonBox.StandardButton.Close).setText("Cerrar")
        self.buttons.rejected.connect(self.reject)
        outer.addWidget(self.buttons)
        self.profiles.currentIndexChanged.connect(self._profile)
        self.sizes.currentIndexChanged.connect(self._controls)
        self.protocol.currentIndexChanged.connect(self._change_protocol)
        self.port.valueChanged.connect(self._invalidate)
        self._controls()

    def _change_protocol(self, index):
        self.port.setValue(443 if index else 80)
        self._invalidate()

    def _invalidate(self, *_):
        self.modes = []
        self.profiles.clear()
        self._profile()
        self.status.setText("Consultá los perfiles con la dirección de servicio seleccionada.")

    def _current(self):
        i = self.profiles.currentIndex()
        return self.modes[i] if 0 <= i < len(self.modes) else None

    def _size(self):
        i = self.sizes.currentIndex()
        return self.choices[i] if 0 <= i < len(self.choices) else None

    def _profile(self, *_):
        self.choices = []
        self.sizes.clear()
        mode = self._current()
        if mode:
            self.codec.setText(mode.codec or "Sin datos")
            details = [_dimension(mode.width, mode.height)]
            if mode.fps:
                details.append(f"{mode.fps} fps")
            if mode.bitrate:
                details.append(f"{mode.bitrate} kb/s")
            if not _mapped(mode.subtype):
                details.append("No se pudo asociar este perfil a un flujo del visor.")
            self.details.setText(" · ".join(details))
            self.choices = list(mode.sizes)
            for width, height in self.choices:
                self.sizes.addItem(_dimension(width, height))
            current = (mode.width, mode.height)
            self.sizes.setCurrentIndex(
                self.choices.index(current) if current in self.choices else -1
            )
            if not self.choices:
                self.sizes.setPlaceholderText("Sin resoluciones anunciadas")
            else:
                self.sizes.setPlaceholderText("Elegí una resolución anunciada")
        else:
            self.details.clear()
            self.codec.clear()
        self._controls()

    def _controls(self, *_):
        idle = self.pending is None
        for w in (self.protocol, self.port, self.query):
            w.setEnabled(idle)
        self.connection_tools.setEnabled(idle)
        self.profiles.setEnabled(idle and bool(self.modes))
        mode = self._current()
        viewable = bool(idle and mode and _mapped(mode.subtype))
        self.view.setEnabled(viewable)
        self.resize_tools.setEnabled(viewable and bool(self.choices))
        self.sizes.setEnabled(viewable and bool(self.choices))
        wanted = self._size()
        self.apply.setEnabled(bool(viewable and wanted and wanted != (mode.width, mode.height)))
        self.buttons.setEnabled(self.pending != "apply")

    def _populate(self, modes):
        self.modes = list(modes)
        self.profiles.blockSignals(True)
        try:
            self.profiles.clear()
            selected = 0
            for i, mode in enumerate(self.modes):
                names = ", ".join(str(n) for n in mode.profile_names if n) or mode.name or "Perfil"
                dimensions = _dimension(mode.width, mode.height)
                self.profiles.addItem(f"{names[:80]} · {dimensions}")
                if mode.subtype == self.cam.get("quality", 0):
                    selected = i
            self.profiles.setCurrentIndex(selected)
        finally:
            self.profiles.blockSignals(False)
        self._profile()

    def _view(self):
        mode = self._current()
        if self.pending is None and mode and _mapped(mode.subtype):
            self.selected_subtype = mode.subtype
            self.accept()

    def _start(self, operation, action):
        if self.pending is not None:
            return
        self.pending = operation
        port, tls = self.port.value(), bool(self.protocol.currentIndex())
        self.status.setText(
            "Consultando la cámara…"
            if operation == "read"
            else "Aplicando y verificando la resolución en la cámara…"
        )
        self._controls()
        key = "camera." + self.cam["id"]
        out = self.replies

        def work():
            try:
                password = get_secret(key)
                if not password:
                    raise EncoderError(
                        "Completá primero el acceso local de esta cámara en el visor."
                    )
                result = action(password, port, tls)
            except EncoderError as err:
                out.put((False, str(err)))
            except Exception:
                out.put(
                    (
                        False,
                        "No se pudo completar la operación. Revisá el acceso local y la conexión de la cámara.",
                    )
                )
            else:
                out.put((True, result))

        threading.Thread(target=work, daemon=operation == "read", name="ONVIF-perfiles").start()
        self.timer.start(65)

    def _query(self):
        if self.pending is not None:
            return
        self._invalidate()
        cam = self.cam
        self._start(
            "read",
            lambda password, port, tls: get_modes(cam, password, http_port=port, tls=tls),
        )

    def _confirm(self, details):
        msg = QMessageBox(self)
        msg.setWindowTitle("Cambiar la cámara física")
        msg.setIcon(QMessageBox.Icon.Warning)
        msg.setTextFormat(Qt.TextFormat.PlainText)
        msg.setText(details)
        yes = msg.addButton("Cambiar resolución", QMessageBox.ButtonRole.AcceptRole)
        no = msg.addButton("Cancelar", QMessageBox.ButtonRole.RejectRole)
        msg.setDefaultButton(no)
        msg.setEscapeButton(no)
        msg.exec()
        return msg.clickedButton() == yes

    def _apply(self):
        mode = self._current()
        wanted = self._size()
        if not (
            self.pending is None
            and mode
            and _mapped(mode.subtype)
            and wanted in mode.sizes
            and wanted != (mode.width, mode.height)
        ):
            return
        message = (
            f"Vas a cambiar el perfil de {self.cam['name']} de "
            f"{_dimension(mode.width, mode.height)} a {_dimension(*wanted)}. "
            "El cambio queda guardado en la cámara y puede afectar a otras aplicaciones y a las grabaciones que usan este perfil. "
            "Al cambiar la resolución, la cámara también puede ajustar el caudal de video (kb/s). "
            "Antes de aplicar el cambio, el visor comprobará el códec real del flujo. "
            "El video puede interrumpirse unos segundos. ¿Continuar?"
        )
        if not self._confirm(message):
            return
        cam = self.cam
        self._start(
            "apply",
            lambda password, port, tls: set_resolution(
                cam, password, mode, wanted, http_port=port, tls=tls
            ),
        )

    def _poll(self):
        try:
            ok, result = self.replies.get_nowait()
        except queue.Empty:
            return
        op, self.pending = self.pending, None
        self.timer.stop()
        if not ok:
            self._invalidate()
            self.status.setText(result)
        elif op == "read":
            self._populate(result)
            self.status.setText(
                "Elegí un perfil para verlo con su resolución actual."
                if result
                else "La cámara no informó perfiles compatibles."
            )
        else:
            # Only accept a mode that the device returned after the write.
            previous = self._current()
            if (
                previous
                and result.token == previous.token
                and result.subtype == previous.subtype
                and _mapped(result.subtype)
                and (result.width, result.height) == self._size()
            ):
                self.selected_subtype = result.subtype
                self.status.setText("La cámara confirmó la resolución seleccionada.")
                self.accept()
            else:
                self._invalidate()
                self.status.setText(
                    "La respuesta de la cámara no confirma el perfil y la resolución elegidos. Consultá el estado actual."
                )
        self._controls()

    def reject(self):
        if self.pending != "apply":
            self.timer.stop()
            super().reject()

    def closeEvent(self, event):
        if self.pending == "apply":
            event.ignore()
        else:
            self.timer.stop()
            super().closeEvent(event)


def choose_camera_mode(parent, cam) -> int | None:
    """Return the verified RTSP subtype for the profile the user chose to view."""
    if cam.get("kind") != "local":
        return None
    d = _ModeDialog(parent, cam)
    try:
        QTimer.singleShot(0, d, d._query)
        if d.exec() == QDialog.DialogCode.Accepted:
            return d.selected_subtype
        return None
    finally:
        d.timer.stop()
        d.deleteLater()
