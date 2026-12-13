"""Check that locally drawn toolbar actions remain legible and operable."""

import os
import unittest
from unittest.mock import Mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QAccessible, QIcon
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QToolButton, QVBoxLayout, QWidget

from ui_controls import icon_for, tool_action


class ToolbarControlsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_all_supported_assets_draw_transparent_high_dpi_symbols(self):
        names = (
            "more photos history play stop pause calendar list volume settings folder refresh "
            "back next zoom_in zoom_out close grid single fullscreen exit_fullscreen live "
            "cameras plus user edit trash import search eye expand fit check mute"
        ).split()
        shapes = set()
        for name in names:
            with self.subTest(name=name):
                icon = icon_for(name)
                pixmap = icon.pixmap(QSize(20, 20), 2.0)
                self.assertEqual(pixmap.devicePixelRatio(), 2.0)
                self.assertEqual((pixmap.width(), pixmap.height()), (40, 40))
                image = pixmap.toImage()
                self.assertEqual(image.pixelColor(0, 0).alpha(), 0)
                silhouette = bytes(
                    image.pixelColor(x, y).alpha() for y in range(40) for x in range(40)
                )
                self.assertGreater(sum(bool(px) for px in silhouette), 30)
                self.assertNotIn(silhouette, shapes)
                shapes.add(silhouette)

    def test_toggle_and_disabled_states_keep_glyph_distinguishable(self):
        icon = icon_for("volume")
        size = QSize(24, 24)
        normal = icon.pixmap(size, QIcon.Mode.Normal, QIcon.State.Off).toImage()
        on = icon.pixmap(size, QIcon.Mode.Normal, QIcon.State.On).toImage()
        disabled = icon.pixmap(size, QIcon.Mode.Disabled, QIcon.State.Off).toImage()
        self.assertNotEqual(normal, disabled)
        self.assertNotEqual(normal, on)
        other = icon_for("volume")
        previous = other.cacheKey()
        icon.addPixmap(icon_for("play").pixmap(30, 30))
        self.assertEqual(other.cacheKey(), previous)
        self.assertNotEqual(icon.cacheKey(), other.cacheKey())

    def test_icon_only_button_has_a_name_focus_and_a_hit_target(self):
        with self.subTest("solo ícono"):
            root = QWidget()
            self.addCleanup(root.deleteLater)
            self.addCleanup(root.close)
            toolbar = QVBoxLayout(root)
            callback = Mock()
            button = tool_action(root, "Capturas de Demo", "photos", callback)
            toolbar.addWidget(button)
            self.assertIsInstance(button, QToolButton)
            self.assertEqual(button.objectName(), "iconAction")
            self.assertEqual(button.text(), "Capturas de Demo")
            self.assertEqual(button.toolTip(), button.text())
            self.assertEqual(
                QAccessible.queryAccessibleInterface(button).text(QAccessible.Text.Name),
                button.text(),
            )
            self.assertEqual(button.toolButtonStyle(), Qt.ToolButtonStyle.ToolButtonIconOnly)
            self.assertEqual(button.focusPolicy(), Qt.FocusPolicy.StrongFocus)
            self.assertEqual(button.cursor().shape(), Qt.CursorShape.PointingHandCursor)
            self.assertGreaterEqual(button.minimumWidth(), 32)
            self.assertGreaterEqual(button.minimumHeight(), 32)
            root.show()
            button.setFocus()
            QTest.keyClick(button, Qt.Key.Key_Space)
            callback.assert_called_once_with()
            QTest.mouseClick(button, Qt.MouseButton.LeftButton)
            self.assertEqual(callback.call_count, 2)

    def test_labeled_button_can_grow_and_supports_menu_only_actions(self):
        name = "Abrir la galería de la cámara seleccionada"
        button = tool_action(None, name, "photos", None, text=True)
        self.addCleanup(button.deleteLater)
        self.assertEqual(button.text(), name)
        self.assertEqual(button.toolButtonStyle(), Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.assertGreater(button.sizeHint().width(), button.minimumWidth())
        self.assertGreater(button.maximumWidth(), button.sizeHint().width())

    def test_unknown_icon_fails_at_call_site(self):
        with self.assertRaises(KeyError):
            icon_for("not-registered")
