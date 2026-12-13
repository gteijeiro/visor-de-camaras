"""Offline UI paths for the project's browser/QR authorization dialog."""

import os
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtWidgets import QApplication, QDialog, QMessageBox

from cloud_ui import _CloudSetup
from imou_cloud import CloudError

PROJECT = dict(
    region="or",
    ak="demo",
    sk="demo-key",
    h5="https://open.imoulife.com/fake-consent",
    callback="https://example.test/return",
)


class LoginUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.application = QApplication.instance() or QApplication([])

    def dialog(self, project=None, linked=False):
        store = dict(project=project)
        for name, fn in (
            ("load_project", lambda: store["project"]),
            ("is_linked", lambda: linked),
            ("save_project", lambda project: store.update(project=project)),
        ):
            mocker = patch("cloud_ui." + name, side_effect=fn)
            mocker.start()
            self.addCleanup(mocker.stop)
        dialog = _CloudSetup()

        def close():
            dialog.worker.shutdown(wait=True)
            dialog.close()
            dialog.deleteLater()

        self.addCleanup(close)
        return dialog, store

    def test_initial_home_shows_only_the_possible_action_and_fits_its_contents(self):
        d, _ = self.dialog()
        d.show()
        self.application.processEvents()
        self.assertTrue(d.settings_button.isVisible())
        self.assertFalse(d.import_devices.isVisible())
        self.assertFalse(d.browser.isVisible())
        self.assertFalse(d.mobile.isVisible())
        self.assertFalse(d.account_tools.isVisible())
        home_height = d.height()
        d.settings_button.click()
        self.application.processEvents()
        self.assertTrue(d.region.isVisible())
        self.assertGreater(d.height(), home_height)
        d.show_home()
        self.application.processEvents()
        self.assertEqual(d.height(), home_height)

    def test_linked_home_groups_administration_and_keeps_destructive_confirmation(self):
        d, _ = self.dialog(PROJECT, linked=True)
        d.show()
        self.application.processEvents()
        self.assertTrue(d.import_devices.isVisible())
        self.assertFalse(d.browser.isVisible())
        self.assertFalse(d.clear.isVisible())
        self.assertFalse(d.settings_button.isVisible())
        d.account_tools.click()
        self.assertTrue(d.settings_button.isVisible())
        self.assertTrue(d.clear.isVisible())
        self.assertTrue(d.mobile.isVisible())
        with (
            patch(
                "cloud_ui.QMessageBox.question", return_value=QMessageBox.StandardButton.No
            ) as confirm,
            patch("cloud_ui.forget_cloud") as remove,
        ):
            d.clear.click()
            confirm.assert_called_once()
            remove.assert_not_called()
        d.account_tools.click()
        self.assertFalse(d.clear.isVisible())
        self.assertTrue(d.import_devices.isVisible())

    def test_initial_setup_enables_both_modes_and_hides_saved_secret(self):
        d, store = self.dialog()
        self.assertFalse(d.mobile.isEnabled())
        self.assertFalse(d.browser.isEnabled())
        self.assertFalse(d.settings_button.isHidden())
        d.settings_button.click()
        d.region.setCurrentIndex(d.region.findData("or"))
        for k in ("ak", "sk", "h5", "callback"):
            getattr(d, k).setText(PROJECT[k])
        d.save()
        self.assertEqual(store["project"], PROJECT)
        self.assertIs(d.stack.currentWidget(), d.home)
        self.assertEqual(d.sk.text(), "")
        self.assertTrue(d.browser.isEnabled() and d.mobile.isEnabled())

    def test_qr_shows_authorization_page_and_does_not_trigger_network(self):
        d, _ = self.dialog(PROJECT)
        with (
            patch("cloud_ui.QDesktopServices.openUrl") as browser,
            patch("cloud_ui.authorize") as exchange,
        ):
            d.mobile.click()
            self.assertIs(d.stack.currentWidget(), d.consent)
            self.assertFalse(d.qr.pixmap().isNull())
            d.code.setText("https://other.invalid/return?code=demo")
            d.exchange()
            self.assertIsNone(d.job)
            browser.assert_not_called()
            exchange.assert_not_called()
            d.show_home()
            self.assertEqual(d.code.text(), "")
            self.assertTrue(d.qr.pixmap().isNull())

    def test_browser_exchange_completes_for_import(self):
        d, _ = self.dialog(PROJECT)
        with (
            patch("cloud_ui.QDesktopServices.openUrl", return_value=True) as browser,
            patch("cloud_ui.authorize") as exchange,
        ):
            d.browser.click()
            self.assertEqual(browser.call_args.args[0].toString(), PROJECT["h5"])
            self.assertTrue(d.qr.isHidden())
            d.code.setText("https://example.test/return?code=valid-code")
            d.exchange()
            d.job.result(timeout=2)
            d.poll()
            self.assertEqual(d.result(), QDialog.DialogCode.Accepted)
            exchange.assert_called_once_with(
                "or", "demo", "demo-key", "valid-code", PROJECT["callback"]
            )

    def test_failed_exchange_keeps_form_and_clears_code(self):
        d, _ = self.dialog(PROJECT)
        with patch("cloud_ui.authorize", side_effect=CloudError("Código vencido")):
            d.mobile.click()
            d.code.setText("expired-code")
            d.exchange()
            with self.assertRaises(CloudError):
                d.job.result(timeout=2)
            d.poll()
            self.assertEqual(d.code.text(), "")
            self.assertEqual(d.status.text(), "Código vencido")
            self.assertIs(d.stack.currentWidget(), d.consent)
            self.assertTrue(d.stack.isEnabled())

    def test_existing_link_can_import_without_opening_browser(self):
        d, _ = self.dialog(linked=True)
        self.assertFalse(d.import_devices.isHidden())
        self.assertFalse(d.clear.isHidden())
        d.import_devices.click()
        self.assertEqual(d.result(), QDialog.DialogCode.Accepted)

    def test_linked_grant_protects_project_settings_including_legacy(self):
        for p in (PROJECT, None):
            with self.subTest(project_configured=bool(p)):
                d, store = self.dialog(p, linked=True)
                d.show_settings()
                self.assertFalse(d.save_button.isEnabled())
                self.assertFalse(d.h5.isEnabled())
                d.h5.setText("https://imoulife.com/changed")
                d.save()
                self.assertEqual(store["project"], p)
                self.assertIn("desvincul", d.status.text())

    def test_project_forget_removes_grant_and_config(self):
        d, _ = self.dialog(PROJECT, linked=True)
        with (
            patch("cloud_ui.QMessageBox.question", return_value=QMessageBox.StandardButton.Yes),
            patch("cloud_ui.forget_cloud") as clear_link,
            patch("cloud_ui.forget_project") as clear_project,
        ):
            d.forget(True)
            clear_link.assert_called_once()
            clear_project.assert_called_once()
