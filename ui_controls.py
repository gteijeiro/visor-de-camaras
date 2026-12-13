"""Shared, keyboard-accessible toolbar controls with built-in line icons."""

from functools import lru_cache

from PySide6.QtCore import QByteArray, QSize, Qt
from PySide6.QtGui import QIcon, QPainter, QPixmap
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import QToolButton

# Each path lives on the same 24-unit grid with two units of optical padding.
# SVG data is compiled into this module and never loaded from an external URL.
_PATHS = {
    "more": "M4.5 12h.6m6.6 0h.6m6.6 0h.6",
    "photos": "M6 5h13a2 2 0 0 1 2 2v11a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2V7a2 2 0 0 1 2-2z "
    "M5 17l4.5-4.5 3 3 3.5-4 4.5 5 M10 9a1 1 0 1 1-2 0 1 1 0 1 1 2 0z",
    "history": "M3.2 5v4.5h4.5 M4 9a8.5 8.5 0 1 1 0 6 M12 7.6v4.8l3.2 2",
    "play": "M7 4.5l12 7.5-12 7.5z",
    "stop": "M7 5.5h10A1.5 1.5 0 0 1 18.5 7v10a1.5 1.5 0 0 1-1.5 1.5H7A1.5 1.5 0 0 1 5.5 17V7A1.5 1.5 0 0 1 7 5.5z",
    "pause": "M8 5v14m8-14v14",
    "calendar": "M5.5 5.5h13a2 2 0 0 1 2 2v11a2 2 0 0 1-2 2h-13a2 2 0 0 1-2-2v-11a2 2 0 0 1 2-2z "
    "M7.5 3v5m9-5v5m-13 2h17 M7.5 14h1m3 0h1m3 0h1",
    "list": "M8.5 6H21M8.5 12H21M8.5 18H21M3 6h.8M3 12h.8M3 18h.8",
    "volume": "M3 9h4l5-4v14l-5-4H3z M15.5 8.4a5 5 0 0 1 0 7.2m2.5-10a8.5 8.5 0 0 1 0 12.8",
    "mute": "M3 9h4l5-4v14l-5-4H3z M16 9l5 6m0-6-5 6",
    "settings": "M3 7h4m5 0h9M3 17h10m5 0h3 M12 7a2.5 2.5 0 1 1-5 0 2.5 2.5 0 1 1 5 0z "
    "M18 17a2.5 2.5 0 1 1-5 0 2.5 2.5 0 1 1 5 0z",
    "folder": "M3 7V6a2 2 0 0 1 2-2h5l2 3h7a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z",
    "refresh": "M20 4v5h-5 M19.2 8.8a8 8 0 0 0-14.7.2 M4 20v-5h5m-4.2.2a8 8 0 0 0 14.7-.2",
    "back": "M14.7 5.5L8 12l6.7 6.5",
    "next": "M9.3 5.5L16 12l-6.7 6.5",
    "search": "M17 10.5a6.5 6.5 0 1 1-13 0 6.5 6.5 0 1 1 13 0z M15.3 15.3l5.2 5.2",
    "close": "M6 6l12 12M18 6 6 18",
    "grid": "M3.5 3.5h7v7h-7z M13.5 3.5h7v7h-7z M3.5 13.5h7v7h-7z M13.5 13.5h7v7h-7z",
    "single": "M5 4.5h14a2 2 0 0 1 2 2v11a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-11a2 2 0 0 1 2-2z",
    "fullscreen": "M3.5 9V3.5H9m6 0h5.5V9m0 6v5.5H15m-6 0H3.5V15",
    "exit_fullscreen": "M9 3.5V9H3.5m17 0H15V3.5m0 17V15h5.5m-17 0H9v5.5",
    "live": "M5 5.5h14a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-9a2 2 0 0 1 2-2z "
    "M10 9l5 3-5 3z",
    "cameras": "M4.5 6h10a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2h-10a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2z "
    "M16.5 10l5-3v10l-5-3",
    "plus": "M12 4v16M4 12h16",
    "user": "M16 7.5a4 4 0 1 1-8 0 4 4 0 1 1 8 0z M4 20.5a8 6.5 0 0 1 16 0",
    "edit": "M4 20l4.6-1.2L20 7.4a1.8 1.8 0 0 0 0-2.5l-1-1a1.8 1.8 0 0 0-2.5 0L5 15.3z M14.7 5.7l3.6 3.6",
    "trash": "M3.5 6.5h17M8.5 6.5V4.7a1 1 0 0 1 1-1h5a1 1 0 0 1 1 1v1.8 M5.5 6.5l1 13h11l1-13 "
    "M10 10v6m4-6v6",
    "import": "M12 3v11m-4-4 4 4 4-4 M4 14v5a1 1 0 0 0 1 1h14a1 1 0 0 0 1-1v-5",
    "eye": "M2 12s3.8-7 10-7 10 7 10 7-3.8 7-10 7S2 12 2 12z M15 12a3 3 0 1 1-6 0 3 3 0 1 1 6 0z",
    "expand": "M4.5 9V4.5H9m-4.5 0 5.8 5.8m9.2 4.7v4.5H15m4.5 0-5.8-5.8",
    "fit": "M4 8V4h4m8 0h4v4m0 8v4h-4m-8 0H4v-4 M7.5 8.5h9v7h-9z",
    "check": "M4.5 12.5l4.7 4.7 10.3-10.4",
}
_PATHS["zoom_in"] = _PATHS["search"] + " M7.7 10.5h5.6m-2.8-2.8v5.6"
_PATHS["zoom_out"] = _PATHS["search"] + " M7.7 10.5h5.6"

_COLORS = (
    (QIcon.Mode.Normal, QIcon.State.Off, "#dce8ee"),
    (QIcon.Mode.Normal, QIcon.State.On, "#91edd7"),
    (QIcon.Mode.Disabled, QIcon.State.Off, "#85959e"),
    (QIcon.Mode.Disabled, QIcon.State.On, "#85959e"),
)


@lru_cache(maxsize=len(_PATHS))
def _rendered_icon(name):
    path = _PATHS[name]
    icon = QIcon()
    for mode, state, color in _COLORS:
        weight = 2.9 if name in {"more", "pause"} else 1.75
        svg = (
            f'<svg xmlns="http://www.w3.org/2000/svg" width="24" height="24" viewBox="0 0 24 24">'
            f'<path fill="none" stroke="{color}" stroke-width="{weight}" stroke-linecap="round" '
            f'stroke-linejoin="round" d="{path}"/></svg>'
        )
        renderer = QSvgRenderer(QByteArray(svg.encode("ascii")))
        for side in (16, 20, 24, 32, 40, 48, 64):
            pixmap = QPixmap(side, side)
            pixmap.fill(Qt.GlobalColor.transparent)
            painter = QPainter(pixmap)
            try:
                renderer.render(painter)
            finally:
                painter.end()
            icon.addPixmap(pixmap, mode, state)
    return icon


def icon_for(name):
    """Return an independent Qt icon for a known action, ready for Retina displays."""
    return QIcon(_rendered_icon(name))


def tool_action(parent, name, icon, callback, *, text=False):
    """Build a toolbar button. The action name remains available in icon-only mode."""
    button = QToolButton(parent)
    button.setObjectName("iconAction")
    button.setText(name)
    button.setAccessibleName(name)
    button.setToolTip(name)
    button.setIcon(icon_for(icon))
    button.setIconSize(QSize(20, 20))
    button.setToolButtonStyle(
        Qt.ToolButtonStyle.ToolButtonTextBesideIcon
        if text
        else Qt.ToolButtonStyle.ToolButtonIconOnly
    )
    button.setMinimumSize(32, 32)
    button.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
    button.setCursor(Qt.CursorShape.PointingHandCursor)
    if callback is not None:
        button.clicked.connect(lambda _checked=False: callback())
    return button
