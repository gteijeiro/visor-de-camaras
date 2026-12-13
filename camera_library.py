"""Camera management page. Device actions are available for the selected row."""

from collections import Counter

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QStyle,
    QStyledItemDelegate,
    QToolButton,
    QVBoxLayout,
    QWidget,
)
from ui_controls import icon_for, tool_action


class CameraRows(QStyledItemDelegate):
    def sizeHint(self, option, index):
        return QSize(180, 64)

    def paint(self, painter, option, index):
        painter.save()
        r = option.rect.adjusted(3, 3, -3, -3)
        selected = bool(option.state & QStyle.StateFlag.State_Selected)
        bg = (
            "#22463f"
            if selected
            else "#192b34"
            if option.state & QStyle.StateFlag.State_MouseOver
            else "#14232d"
        )
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(bg))
        painter.drawRoundedRect(r, 7, 7)
        if selected:
            painter.setBrush(QColor("#77ddbe"))
            painter.drawRoundedRect(r.left() + 1, r.top() + 10, 3, r.height() - 20, 1.5, 1.5)
        badge = r.adjusted(14, 0, 0, 0)
        badge.setTop(r.center().y() - 17)
        badge.setSize(QSize(34, 34))
        painter.setBrush(QColor("#284339"))
        painter.drawRoundedRect(badge, 7, 7)
        icon_for("cameras").paint(painter, badge.adjusted(7, 7, -7, -7))
        painter.setPen(QColor("#edf4f4"))
        font = option.font
        font.setBold(True)
        painter.setFont(font)
        name_rect = r.adjusted(60, 6, -14, -r.height() // 2 + 2)
        name_rect.setHeight(23)
        align = Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft
        painter.drawText(
            name_rect,
            align,
            painter.fontMetrics().elidedText(
                index.data(), Qt.TextElideMode.ElideRight, name_rect.width()
            ),
        )
        font.setBold(False)
        painter.setFont(font)
        painter.setPen(QColor("#b1c4cb"))
        sub = r.adjusted(60, 29, -14, -4)
        painter.drawText(
            sub,
            align,
            painter.fontMetrics().elidedText(
                index.data(Qt.ItemDataRole.AccessibleDescriptionRole) or "",
                Qt.TextElideMode.ElideRight,
                sub.width(),
            ),
        )
        if option.state & QStyle.StateFlag.State_HasFocus:
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QColor("#89e5cb"))
            painter.drawRoundedRect(r.adjusted(1, 1, -1, -1), 7, 7)
        painter.restore()


def _popup(parent, name, symbol, text=False):
    button = tool_action(parent, name, symbol, None, text=text)
    menu = QMenu(button)
    button.setMenu(menu)
    button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
    return button, menu


def build_library(window):
    page = QWidget()
    box = QVBoxLayout(page)
    box.setContentsMargins(18, 15, 18, 14)
    box.setSpacing(10)
    head = QHBoxLayout()
    heading = QLabel("Mis cámaras")
    heading.setObjectName("heading")
    head.addWidget(heading)
    head.addStretch()
    add = tool_action(page, "Agregar cámara", "plus", window.add, text=True)
    add.setProperty("primary", True)
    head.addWidget(add)
    account, menu = _popup(page, "Cuenta Imou", "user", True)
    menu.addAction(icon_for("user"), "Ingresar con Imou…", window.link)
    menu.addAction(icon_for("import"), "Importar cámaras de Imou…", window.open_cloud_import)
    head.addWidget(account)
    box.addLayout(head)
    window.library_hint = QLabel()
    window.library_hint.setObjectName("secondary")
    window.library_hint.setWordWrap(True)
    box.addWidget(window.library_hint)
    window.list = QListWidget()
    window.list.setObjectName("cameraList")
    window.list.setAccessibleName("Cámaras guardadas")
    window.list.setMouseTracking(True)
    window.list.setItemDelegate(CameraRows(window.list))
    box.addWidget(window.list, 1)
    row = QHBoxLayout()
    window.library_edit = tool_action(page, "Editar cámara", "edit", window.edit, text=True)
    row.addWidget(window.library_edit)
    window.library_more, options = _popup(page, "Más opciones de la cámara seleccionada", "more")
    options.addAction(icon_for("trash"), "Quitar del visor…", window.remove)
    row.addWidget(window.library_more)
    row.addStretch()
    box.addLayout(row)
    window.list.currentRowChanged.connect(lambda index: select_row(window, index))
    window.list.itemDoubleClicked.connect(lambda _: window.edit())
    select_row(window, -1)
    return page


def select_row(window, index):
    for button in (window.library_more, window.library_edit):
        button.setEnabled(index >= 0)
        button.setVisible(index >= 0)


def camera_contexts(cameras):
    """Return a short disambiguating label only where display names repeat."""
    names = [cam["name"].strip().casefold() for cam in cameras]
    repeated = Counter(names)
    contexts = []
    for cam, name in zip(cameras, names):
        if repeated[name] < 2:
            contexts.append("")
        elif cam.get("kind") == "local":
            host = cam.get("host", "")
            if ":" in host and not host.startswith("["):
                host = f"[{host}]"
            address = f"{host}:{cam.get('port', 554)}" if host else "Red local"
            contexts.append(f"{address} · Canal {cam.get('channel', 1)}")
        else:
            contexts.append(f"Imou · Canal {cam.get('channel', 0)}")
    groups = list(zip(names, contexts))
    counts = Counter(groups)
    ambiguous = {}
    for i, group in enumerate(groups):
        if counts[group] > 1:
            ambiguous.setdefault(group, []).append(i)
    for indices in ambiguous.values():
        for number, i in enumerate(sorted(indices, key=lambda pos: cameras[pos]["id"]), 1):
            contexts[i] += f" · Entrada {number}"
    return contexts


def populate(window):
    old = window.list.currentItem()
    selected = old.data(Qt.ItemDataRole.UserRole) if old else None
    window.list.clear()
    window.library_hint.setText(
        "Elegí una cámara para editar su acceso."
        if window.cams
        else "Agregá tu primera cámara local o importala desde Cuenta Imou."
    )
    for i, (cam, context) in enumerate(zip(window.cams, camera_contexts(window.cams))):
        item = QListWidgetItem(cam["name"])
        local = cam.get("kind") == "local"
        item.setData(Qt.ItemDataRole.UserRole, cam["id"])
        if context:
            description = ("Red local o VPN · " if local else "") + context
            identity = cam["name"] + " · " + context
            item.setData(Qt.ItemDataRole.AccessibleTextRole, identity)
            item.setToolTip(identity)
        else:
            description = (
                f"Red local o VPN   ·   Canal {cam.get('channel', 1)}" if local else "Cuenta Imou"
            )
        item.setData(Qt.ItemDataRole.AccessibleDescriptionRole, description)
        window.list.addItem(item)
        if selected == cam["id"]:
            window.list.setCurrentRow(i)
