import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import unittest
from threading import Event
from unittest.mock import Mock, patch
from types import SimpleNamespace
from PySide6.QtCore import QEventLoop, QTimer
from PySide6.QtWidgets import QApplication, QDialog
from modes_ui import _ModeDialog, choose_camera_mode, EncoderError


def mode(subtype=0, width=1920, height=1080, sizes=((1920, 1080), (1280, 720))):
    return SimpleNamespace(
        name="Video",
        profile_names=("Main",),
        token="conf-" + str(subtype),
        width=width,
        height=height,
        fps=20,
        bitrate=2048,
        codec="H264",
        subtype=subtype,
        sizes=sizes,
    )


class ModeDialogTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.cam = dict(id="qa", kind="local", name="Cámara de prueba", quality=0)
        self.d = _ModeDialog(None, self.cam)
        self.addCleanup(self.d.deleteLater)
        self.addCleanup(self.d.reject)
        self.key = patch("modes_ui.get_secret", return_value="fixture").start()
        self.get = patch("modes_ui.get_modes").start()
        self.set = patch("modes_ui.set_resolution").start()
        self.addCleanup(patch.stopall)

    def wait(self):
        loop = QEventLoop()
        watch = QTimer()
        watch.setInterval(10)
        watch.timeout.connect(lambda: loop.quit() if self.d.pending is None else None)
        watch.start()
        timeout = QTimer()
        timeout.setSingleShot(True)
        timeout.timeout.connect(loop.quit)
        timeout.start(1800)
        if self.d.pending is not None:
            loop.exec()
        watch.stop()
        timeout.stop()
        self.assertIsNone(self.d.pending)

    def load(self, *rows):
        self.get.return_value = list(rows)
        self.d.query.click()
        self.wait()

    def test_technical_options_and_device_writes_stay_collapsed_until_requested(self):
        d = self.d
        d.show()
        self.app.processEvents()
        self.assertFalse(d.protocol.isVisible())
        self.assertFalse(d.port.isVisible())
        self.assertFalse(d.apply.isVisible())
        d.connection_tools.click()
        self.assertTrue(d.protocol.isVisible())
        self.assertTrue(d.port.isVisible())
        d.connection_tools.click()
        self.get.assert_not_called()
        self.key.assert_not_called()
        self.load(mode())
        self.assertTrue(d.view.isVisible() and d.view.isEnabled())
        self.assertFalse(d.apply.isVisible())
        d.resize_tools.click()
        self.assertTrue(d.sizes.isVisible())
        self.assertTrue(d.apply.isVisible())
        self.set.assert_not_called()

    def test_switch_profile_only_reads_actual_sizes(self):
        self.d.protocol.setCurrentIndex(1)
        self.d.port.setValue(8443)
        self.load(mode(), mode(4, 640, 360, ((640, 360),)))
        self.get.assert_called_once_with(self.cam, "fixture", http_port=8443, tls=True)
        self.key.assert_called_once_with("camera.qa")
        self.d.profiles.setCurrentIndex(1)
        self.assertIn("640 × 360", self.d.details.text())
        self.assertEqual(self.d.codec.accessibleName(), "Códec informado por ONVIF")
        self.assertEqual(self.d.codec.text(), "H264")
        self.assertEqual(self.d.choices, [(640, 360)])
        self.assertFalse(self.d.apply.isEnabled())
        self.d._confirm = Mock(side_effect=AssertionError("Ver un perfil no requiere confirmación"))
        self.d.view.click()
        self.assertEqual(self.d.selected_subtype, 4)
        self.assertEqual(self.d.result(), QDialog.DialogCode.Accepted)
        self.set.assert_not_called()

    def test_change_requires_confirmation_and_correct_readback(self):
        m = mode()
        self.load(m)
        self.d.sizes.setCurrentIndex(1)
        self.assertTrue(self.d.apply.isEnabled())
        self.d._confirm = Mock(return_value=False)
        self.d.apply.click()
        self.assertIn("grabaciones", self.d._confirm.call_args.args[0])
        self.assertIn("1280 × 720", self.d._confirm.call_args.args[0])
        self.assertIn("ajustar el caudal de video", self.d._confirm.call_args.args[0])
        self.assertIn("comprobará el códec real", self.d._confirm.call_args.args[0])
        self.set.assert_not_called()
        self.d._confirm.return_value = True
        self.set.return_value = mode(width=1280, height=720)
        self.d.apply.click()
        self.wait()
        self.set.assert_called_once_with(
            self.cam, "fixture", m, (1280, 720), http_port=80, tls=False
        )
        self.assertEqual(self.d.selected_subtype, 0)
        self.assertEqual(self.d.result(), QDialog.DialogCode.Accepted)

    def test_rejected_write_stays_open_and_drops_stale_rows(self):
        self.load(mode())
        self.d.sizes.setCurrentIndex(1)
        self.d._confirm = lambda *_: True
        self.set.side_effect = EncoderError("La cámara rechazó el cambio.")
        self.d.apply.click()
        self.wait()
        self.assertIn("rechazó", self.d.status.text())
        self.assertIsNone(self.d.selected_subtype)
        self.assertFalse(self.d.view.isEnabled())

    def test_stale_or_mismatching_readback_fails(self):
        self.load(mode())
        self.d.sizes.setCurrentIndex(1)
        self.d._confirm = lambda *_: True
        self.set.return_value = mode(width=640, height=480)
        self.d.apply.click()
        self.wait()
        self.assertIn("no confirma", self.d.status.text())
        self.assertIsNone(self.d.selected_subtype)

    def test_unmapped_or_changed_endpoint_cannot_write(self):
        self.load(mode(None), mode(0))
        self.d.profiles.setCurrentIndex(0)
        self.assertFalse(self.d.view.isEnabled())
        self.assertFalse(self.d.sizes.isEnabled())
        self.assertFalse(self.d.apply.isEnabled())
        self.d.profiles.setCurrentIndex(1)
        self.d.port.setValue(8080)
        self.assertFalse(self.d.view.isEnabled())
        self.assertFalse(self.d.apply.isEnabled())
        self.set.assert_not_called()

    def test_no_advertised_sizes_can_view_but_cannot_reconfigure(self):
        self.load(mode(sizes=()))
        self.assertTrue(self.d.view.isEnabled())
        self.assertFalse(self.d.sizes.isEnabled())
        self.assertFalse(self.d.apply.isEnabled())

    def test_missing_key_does_not_send_request(self):
        self.key.return_value = ""
        self.load(mode())
        self.assertIn("acceso local", self.d.status.text())
        self.get.assert_not_called()

    def test_dialog_autoloads_and_cancel_during_slow_read_returns_immediately(self):
        entered, release, completed = Event(), Event(), Event()

        def wait_for_release(*_, **__):
            entered.set()
            release.wait(4)
            completed.set()
            return []

        self.get.side_effect = wait_for_release
        initial = []

        def close():
            dlg = self.app.activeModalWidget()
            if not isinstance(dlg, _ModeDialog):
                return
            if not entered.is_set():
                QTimer.singleShot(10, dlg, close)
                return
            initial.append(dlg.pending)
            dlg.reject()

        QTimer.singleShot(35, close)
        # Ensure an implementation regression reports a failure instead of a hung test.
        fallback = QTimer()
        fallback.setSingleShot(True)
        fallback.timeout.connect(
            lambda: self.app.activeModalWidget().reject() if self.app.activeModalWidget() else None
        )
        fallback.start(1500)
        try:
            value = choose_camera_mode(None, self.cam)
            self.assertEqual(initial, ["read"])
            self.assertIsNone(value)
            self.assertFalse(completed.is_set())
            self.set.assert_not_called()
        finally:
            fallback.stop()
            release.set()
            completed.wait(1)

    def test_nonlocal_returns_without_reading_anything(self):
        self.assertIsNone(choose_camera_mode(None, {"kind": "cloud"}))
        self.key.assert_not_called()
