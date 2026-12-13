import unittest
from unittest.mock import patch
import login_project as project
from imou_cloud import CloudError


class ProjectTests(unittest.TestCase):
    def setUp(self):
        self.store = {}
        for name, method in (
            ("get_secret", lambda key: self.store.get(key, "")),
            ("set_secret", self.store.__setitem__),
            ("delete_secret", lambda key: self.store.pop(key, None)),
            ("has_secret", self.store.__contains__),
        ):
            p = patch.object(project.vault, name, side_effect=method)
            p.start()
            self.addCleanup(p.stop)
        self.config = dict(
            region="or",
            ak="example",
            sk="example-only",
            h5="https://open.imoulife.com/#/authorize?project=test",
            callback="https://project.example.org/oauth/return",
        )

    def test_roundtrip_with_single_allowlisted_record(self):
        self.assertIsNone(project.load_project())
        project.save_project({**self.config, "code": "unused"})
        self.assertEqual(project.load_project(), self.config)
        self.assertEqual(list(self.store), [project.PROJECT_KEY])
        self.assertFalse(project.is_linked())
        self.store[project.AUTHORIZATION_KEY] = "saved"
        self.assertTrue(project.is_linked())
        project.forget_project()
        self.assertIsNone(project.load_project())

    def test_preserves_old_config_on_invalid_edit(self):
        project.save_project(self.config)
        for bad in [
            "https://open.imoulife.com@unrelated.example",
            "https://unrelated.example/open.imoulife.com",
            "https://open.imoulife.com.evil.example",
            "http://open.imoulife.com",
            "https://open.imoulife.com:1443/oauth",
            "https://evil.example\\@open.imoulife.com",
            "https://open.imoulife.com/\na",
            "https://@open.imoulife.com",
        ]:
            with self.subTest(bad=bad):
                self.assertFalse(project.official_h5(bad))
                with self.assertRaises(CloudError):
                    project.save_project({**self.config, "h5": bad})
                self.assertEqual(project.load_project(), self.config)

    def test_store_failure_is_redacted(self):
        with patch.object(project.vault, "set_secret", side_effect=RuntimeError("PRIVATE")):
            with self.assertRaises(CloudError) as caught:
                project.save_project(self.config)
        self.assertNotIn("PRIVATE", str(caught.exception))
