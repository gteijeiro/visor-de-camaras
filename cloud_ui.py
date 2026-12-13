"""Link a personal Imou Life account through the project's official consent page."""

from concurrent.futures import ThreadPoolExecutor

from PySide6.QtCore import QTimer, QUrl, Qt
from PySide6.QtGui import QDesktopServices, QPixmap
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from imou_cloud import CloudError, GUIDE, authorize, forget_cloud
from login_callback import auth_code
from login_project import forget_project, is_linked, load_project, official_h5, save_project
from qr_login import qr_image
from ui_controls import icon_for, tool_action
from vault import PERSISTENT


def text_label(text=""):
    label = QLabel(text)
    label.setWordWrap(True)
    label.setTextFormat(Qt.TextFormat.PlainText)
    return label


def button(text, action):
    control = QPushButton(text)
    control.setAutoDefault(False)
    control.clicked.connect(action)
    return control


def secret_field(placeholder=""):
    field = QLineEdit()
    field.setEchoMode(QLineEdit.EchoMode.Password)
    field.setPlaceholderText(placeholder)
    return field


class _PageStack(QStackedWidget):
    """Fit a short account summary independently of the project and QR forms."""

    def sizeHint(self):
        page = self.currentWidget()
        return page.sizeHint() if page is not None else super().sizeHint()

    def minimumSizeHint(self):
        page = self.currentWidget()
        return page.minimumSizeHint() if page is not None else super().minimumSizeHint()

    def heightForWidth(self, width):
        page = self.currentWidget()
        if page is not None and page.hasHeightForWidth():
            return page.heightForWidth(width)
        return self.sizeHint().height()


class _CloudSetup(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Ingresar con Imou")
        self.setMinimumWidth(465)
        self.project = None
        self.job = None
        self.linked = False
        self.worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="Imou-OAuth")
        self.timer = QTimer(self, timeout=self.poll)
        self.stack = _PageStack()
        layout = QVBoxLayout(self)
        layout.addWidget(self.stack)
        self.home, self.home_layout = self.page("Tu cuenta Imou Life")
        self.settings, self.settings_layout = self.page("Configurar proyecto de Imou")
        self.consent, self.consent_layout = self.page("Autorizar al visor")
        self.build_home()
        self.build_settings()
        self.build_consent()
        self.status = text_label()
        layout.addWidget(self.status)
        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        self.buttons.button(QDialogButtonBox.StandardButton.Close).setText("Cerrar")
        self.buttons.rejected.connect(self.reject)
        layout.addWidget(self.buttons)
        self.stack.currentChanged.connect(self._fit_page)
        self.reload()

    def _fit_page(self, *_):
        self.stack.updateGeometry()
        if self.isVisible():
            self.layout().activate()
            margins = self.layout().contentsMargins()
            width = max(1, self.width() - margins.left() - margins.right())
            page = self.stack.currentWidget()
            page_height = (
                page.heightForWidth(width) if page.hasHeightForWidth() else page.sizeHint().height()
            )
            chrome = self.layout().minimumSize().height() - self.stack.minimumSizeHint().height()
            if self.status.hasHeightForWidth():
                chrome += max(
                    0, self.status.heightForWidth(width) - self.status.minimumSizeHint().height()
                )
            self.resize(self.width(), chrome + max(page.minimumSizeHint().height(), page_height))

    def showEvent(self, event):
        super().showEvent(event)
        self._fit_page()

    def page(self, title):
        page = QWidget()
        layout = QVBoxLayout(page)
        heading = text_label(title)
        heading.setObjectName("heading")
        layout.addWidget(heading)
        self.stack.addWidget(page)
        return page, layout

    def build_home(self):
        box = self.home_layout
        self.summary = text_label()
        box.addWidget(self.summary)
        self.import_devices = button("Importar mis cámaras", self.accept)
        self.import_devices.setIcon(icon_for("cameras"))
        box.addWidget(self.import_devices)
        self.browser = button("Ingresar en el navegador", lambda: self.begin(False))
        self.mobile = button("Mostrar QR para el celular", lambda: self.begin(True))
        self.primary_login = QVBoxLayout()
        self.primary_login.addWidget(self.browser)
        self.primary_login.addWidget(self.mobile)
        box.addLayout(self.primary_login)

        self.account_tools = tool_action(
            self.home, "Administrar vínculo", "settings", None, text=True
        )
        self.account_tools.setCheckable(True)
        self.account_tools.toggled.connect(self._account_actions)
        box.addWidget(self.account_tools)
        self.settings_button = button("Configurar proyecto…", self.show_settings)
        box.addWidget(self.settings_button)
        self.account_options = QWidget()
        self.linked_actions = QVBoxLayout(self.account_options)
        self.linked_actions.setContentsMargins(0, 0, 0, 0)
        self.clear = button("Desvincular cuenta de este visor…", self.forget)
        self.linked_actions.addWidget(self.clear)
        box.addWidget(self.account_options)
        box.addStretch()

    def build_settings(self):
        box = self.settings_layout
        box.addWidget(
            text_label(
                "Esta configuración se hace una vez con un proyecto OAuth personal aprobado. "
                "Necesitás la URL de autorización y un receptor que pueda recibir de Imou "
                "el código de vinculación. El uso de video puede consumir cuota del proyecto."
            )
        )
        box.addWidget(
            button("Abrir la guía oficial de Imou ↗", lambda: QDesktopServices.openUrl(QUrl(GUIDE)))
        )
        form = QFormLayout()
        box.addLayout(form)
        self.region = QComboBox()
        self.region.addItem("Elegí el de tu consola…", "")
        for key, name in (
            ("or", "América occidental"),
            ("fk", "Europa central"),
            ("sg", "Asia oriental"),
        ):
            self.region.addItem(f"{name} ({key})", key)
        self.ak = QLineEdit()
        self.sk = secret_field("Secret Key del proyecto personal")
        self.h5 = QLineEdit()
        self.h5.setPlaceholderText("User Authorization H5 Page")
        self.callback = QLineEdit()
        self.callback.setPlaceholderText("URL registrada para recibir el código")
        for title, field in (
            ("Centro de datos", self.region),
            ("Access Key", self.ak),
            ("Secret Key", self.sk),
            ("Página de autorización", self.h5),
            ("Callback del proyecto", self.callback),
        ):
            form.addRow(title, field)
        box.addWidget(
            text_label(
                "La configuración se guarda en el Llavero de esta Mac."
                if PERSISTENT
                else "La configuración permanece en memoria mientras el visor está abierto."
            )
        )
        self.save_button = button("Guardar proyecto", self.save)
        box.addWidget(self.save_button)
        self.delete_project = button("Olvidar proyecto y autorización…", lambda: self.forget(True))
        box.addWidget(self.delete_project)
        box.addWidget(button("Volver", self.show_home))
        box.addStretch()

    def build_consent(self):
        box = self.consent_layout
        self.instructions = text_label()
        box.addWidget(self.instructions)
        self.qr = QLabel()
        self.qr.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.qr.setAccessibleName("QR de la página de autorización oficial de Imou")
        box.addWidget(self.qr)
        box.addWidget(
            text_label(
                "Cuando confirmes el acceso, Imou enviará el código al callback del proyecto. "
                "Copiá el código o la URL de retorno que muestre tu receptor y pegalo aquí."
            )
        )
        self.code = secret_field("Código o URL de retorno")
        self.code.setAccessibleName("Código de autorización o URL de retorno del proyecto")
        box.addWidget(self.code)
        self.submit = button("Completar ingreso", self.exchange)
        self.code.returnPressed.connect(self.exchange)
        box.addWidget(self.submit)
        box.addWidget(button("Volver", self.show_home))
        box.addStretch()

    def reload(self):
        errors = []
        try:
            self.project = load_project()
        except (CloudError, RuntimeError):
            self.project = None
            errors.append("No se pudo leer la configuración del proyecto.")
        try:
            self.linked = is_linked()
        except (CloudError, RuntimeError):
            self.linked = False
            errors.append("No se pudo consultar el vínculo guardado.")
        self.show_home()
        self.status.setText(" ".join(errors))

    def show_home(self):
        self.code.clear()
        self.qr.clear()
        self.sk.clear()
        self.status.clear()
        self.stack.setCurrentWidget(self.home)
        self.account_tools.setChecked(False)
        self._account_actions()
        if self.linked:
            self.summary.setText(
                "Tu cuenta ya está vinculada. Elegí las cámaras que querés agregar al visor."
            )
        elif self.project:
            self.summary.setText(
                "Elegí dónde iniciar sesión. Tus credenciales se ingresan en la página oficial de Imou."
            )
        else:
            self.summary.setText(
                "Para vincular tu cuenta de Imou Life, configurá primero un proyecto aprobado de Imou. "
                "Las cámaras que agregaste por red local funcionan sin vincular la cuenta."
            )

    def _account_actions(self, *_):
        ready = bool(self.project)
        more = self.account_tools.isChecked()
        self.import_devices.setVisible(self.linked)
        self.account_tools.setVisible(ready or self.linked)
        self.settings_button.setVisible((not ready and not self.linked) or more)
        destination = self.linked_actions if self.linked else self.primary_login
        for index, login in enumerate((self.browser, self.mobile)):
            if destination.indexOf(login) < 0:
                destination.insertWidget(index, login)
            login.setEnabled(ready)
            login.setVisible(ready and (not self.linked or more))
        self.clear.setVisible(self.linked)
        self.account_options.setVisible(more and self.linked)
        self.delete_project.setVisible(ready)
        self._fit_page()

    def show_settings(self):
        p = self.project or {}
        self.region.setCurrentIndex(max(0, self.region.findData(p.get("region", ""))))
        for key, field in (
            ("ak", self.ak),
            ("sk", self.sk),
            ("h5", self.h5),
            ("callback", self.callback),
        ):
            field.setText(p.get(key, ""))
        for field in (self.region, self.ak, self.sk, self.h5, self.callback, self.save_button):
            field.setEnabled(not self.linked)
        self.status.setText(
            "Para cambiar el proyecto, primero desvinculá la cuenta de este visor."
            if self.linked
            else ""
        )
        self.stack.setCurrentWidget(self.settings)

    def save(self):
        if self.linked:
            self.status.setText(
                "Para cambiar el proyecto, primero desvinculá la cuenta de este visor."
            )
            return
        project = dict(
            region=self.region.currentData(),
            ak=self.ak.text().strip(),
            sk=self.sk.text().strip(),
            h5=self.h5.text().strip(),
            callback=self.callback.text().strip(),
        )
        try:
            save_project(project)
        except CloudError as exc:
            self.status.setText(str(exc))
            return
        except RuntimeError:
            self.status.setText("No se pudo guardar el proyecto en el almacén local.")
            return
        self.reload()
        if self.project:
            self.status.setText("Proyecto guardado. Ya podés iniciar sesión.")

    def begin(self, mobile):
        p = self.project
        if not p or not official_h5(p["h5"]):
            self.status.setText("Configurá la página oficial de autorización del proyecto.")
            return
        self.code.clear()
        self.status.clear()
        if mobile:
            try:
                img = qr_image(p["h5"])
                self.qr.setPixmap(QPixmap.fromImage(img))
            except (ValueError, CloudError) as exc:
                self.status.setText(str(exc))
                return
            self.instructions.setText(
                "Escaneá el QR con la cámara del celular. En la página de Imou, "
                "iniciá sesión y autorizá al visor. Luego volvé a esta ventana."
            )
        else:
            if not QDesktopServices.openUrl(QUrl(p["h5"])):
                self.status.setText(
                    "No se pudo abrir el navegador. Podés usar el QR para el celular."
                )
                return
            self.instructions.setText(
                "Ingresá en la página de Imou que se abrió en el navegador. "
                "Autorizá al visor para acceder a los equipos de tu cuenta."
            )
        self.qr.setVisible(mobile)
        self.stack.setCurrentWidget(self.consent)

    def exchange(self):
        if self.job is not None or not self.project:
            return
        p = self.project
        try:
            code = auth_code(self.code.text().strip(), p["callback"])
        except CloudError as exc:
            self.status.setText(str(exc))
            return
        self.code.clear()
        self.status.setText("Verificando la autorización con Imou…")
        self.stack.setEnabled(False)
        self.buttons.setEnabled(False)
        self.job = self.worker.submit(authorize, p["region"], p["ak"], p["sk"], code, p["callback"])
        self.timer.start(100)

    def poll(self):
        if not self.job or not self.job.done():
            return
        job, self.job = self.job, None
        self.timer.stop()
        self.stack.setEnabled(True)
        self.buttons.setEnabled(True)
        try:
            job.result()
        except CloudError as exc:
            self.status.setText(str(exc))
        except Exception:
            self.status.setText(
                "No se pudo completar la vinculación o guardar el acceso en este equipo."
            )
        else:
            self.accept()

    def forget(self, project=False):
        question = (
            "¿Borrar tanto la autorización como la configuración del proyecto en este equipo?"
            if project
            else "¿Desvincular la cuenta Imou en este equipo? Podés volver a ingresar con el mismo proyecto."
        )
        if (
            QMessageBox.question(
                self,
                "Cuenta Imou",
                question + " La revocación del permiso en Imou se administra desde la plataforma.",
            )
            != QMessageBox.StandardButton.Yes
        ):
            return
        try:
            forget_cloud()
            if project:
                forget_project()
        except (CloudError, RuntimeError):
            self.reload()
            self.status.setText("No se pudo completar el borrado en el almacén local.")
            return
        self.reload()
        self.status.setText(
            "Se borraron el proyecto y el vínculo local."
            if project
            else "Cuenta desvinculada en este equipo."
        )

    def reject(self):
        if self.job is None:
            super().reject()

    def closeEvent(self, event):
        if self.job is not None:
            event.ignore()
        else:
            super().closeEvent(event)


def configure_cloud(parent=None):
    """True if the user wants to import their now-authorized devices."""
    dialog = _CloudSetup(parent)
    try:
        return dialog.exec() == QDialog.DialogCode.Accepted
    finally:
        dialog.worker.shutdown(wait=False)
        dialog.deleteLater()
