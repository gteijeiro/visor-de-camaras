"""Camera identities in the actual Qt gallery list, accessibility tree and history selector."""

import os
from unittest import TestCase
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import Qt
from PySide6.QtGui import QAccessible
from PySide6.QtWidgets import QApplication
from app import History
from camera_library import build_library, populate


class CameraIdentityTests(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qt = QApplication.instance() or QApplication([])

    def setUp(self):
        self.owner = Mock()

        def local(key, host, port=554, channel=1, name="Entrada"):
            return dict(name=name, id=key, kind="local", host=host, port=port, channel=channel)

        def cloud(key, channel):
            return dict(
                name="Entrada", id=key, device_id="fixture-" + key, kind="cloud", channel=channel
            )

        self.owner.cams = [
            local("a", "camera.invalid"),
            local("b", "camera.invalid", 8554),
            local("c", "2001:db8::1", channel=2),
            cloud("d", 1),
            cloud("e", 1),
            cloud("f", 2),
            local("g", "unique.invalid", name="Demo"),
        ]
        self.page = build_library(self.owner)
        self.addCleanup(self.page.deleteLater)
        self.addCleanup(self.page.close)
        self.enterContext(patch("app.work"))
        self.enterContext(patch("app.runtime_installed", return_value=True))

    def test_list_model_and_screen_reader_can_distinguish_homonyms(self):
        populate(self.owner)
        self.page.show()
        self.qt.processEvents()
        listing = self.owner.list
        model = listing.model()
        role = Qt.ItemDataRole
        descriptions = [
            model.index(i, 0).data(role.AccessibleDescriptionRole) for i in range(model.rowCount())
        ]
        self.assertEqual(len(set(descriptions[:6])), 6)
        self.assertIn("camera.invalid:554", descriptions[0])
        self.assertIn("camera.invalid:8554", descriptions[1])
        self.assertIn("[2001:db8::1]:554", descriptions[2])
        self.assertIn("Canal 2", descriptions[2])
        self.assertNotIn("fixture-", " ".join(descriptions))
        self.assertNotIn("unique.invalid", descriptions[-1])
        interface = QAccessible.queryAccessibleInterface(listing)
        spoken = [
            interface.child(i).text(QAccessible.Text.Name) for i in range(interface.childCount())
        ]
        self.assertEqual(len(set(spoken)), len(self.owner.cams))
        self.assertEqual(spoken[-1], "Demo")

    def test_history_shows_the_same_context_and_selection_persists_by_id(self):
        h = History(self.owner)
        self.addCleanup(h.deleteLater)
        self.addCleanup(h.close)
        h.refresh()
        selector = h.camera
        populate(self.owner)
        for i in range(len(self.owner.cams) - 1):
            self.assertEqual(
                selector.itemText(i),
                self.owner.list.item(i).data(Qt.ItemDataRole.AccessibleTextRole),
            )
            self.assertEqual(
                selector.itemData(i, Qt.ItemDataRole.ToolTipRole), selector.itemText(i)
            )
        self.assertEqual(selector.itemText(6), "Demo")
        by_id = {selector.itemData(i)["id"]: selector.itemText(i) for i in range(selector.count())}
        selector.setCurrentIndex(1)
        self.owner.list.setCurrentRow(1)
        self.owner.cams.reverse()
        h.refresh()
        populate(self.owner)
        self.assertEqual(selector.currentData()["id"], "b")
        self.assertEqual(
            by_id,
            {selector.itemData(i)["id"]: selector.itemText(i) for i in range(selector.count())},
        )
        self.assertEqual(self.owner.list.currentItem().data(Qt.ItemDataRole.UserRole), "b")
