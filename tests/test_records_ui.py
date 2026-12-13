import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
import unittest
from datetime import datetime
from unittest.mock import patch
from PySide6.QtWidgets import QApplication, QDialog, QPushButton, QTableWidget
from PySide6.QtCore import QTimer
from local_records import Recording, Catalog
from records_ui import choose_recording


class RecordingDialogTest(unittest.TestCase):
    def test_search_selects_interval(self):
        app = QApplication.instance() or QApplication([])
        start, end = datetime(2026, 1, 1, 8, 23), datetime(2026, 1, 1, 8, 25)
        cam = {"id": "fake", "name": "Prueba", "kind": "local", "host": "camera.invalid"}

        def trigger():
            dialog = app.activeModalWidget()
            if not isinstance(dialog, QDialog):
                return
            buttons = {b.text(): b for b in dialog.findChildren(QPushButton)}
            self.assertIn("Volver a consultar", buttons)

            def select_result():
                table = dialog.findChild(QTableWidget)
                if table.rowCount() and buttons["Reproducir"].isEnabled():
                    buttons["Reproducir"].click()
                else:
                    QTimer.singleShot(20, select_result)

            QTimer.singleShot(10, select_result)
            QTimer.singleShot(2000, dialog, dialog.reject)

        result = Catalog([Recording(start, end, ("VideoMotion",), ("Event",))], False)
        with (
            patch("records_ui.get_secret", return_value="fake") as key,
            patch("records_ui.search_recordings", return_value=result) as find,
        ):
            QTimer.singleShot(10, trigger)
            self.assertEqual(choose_recording(None, cam, "2026-01-01"), result.recordings[0])
            key.assert_called_once_with("camera.fake")
            self.assertEqual(find.call_args.args[:5], (cam, "2026-01-01", 80, False, "fake"))
