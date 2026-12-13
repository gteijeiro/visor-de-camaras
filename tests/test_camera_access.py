import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import cameras
import camera_access as access


class FakeStore:
    def __init__(self):
        self.entries = {"camera.a": "previous"}
        self.successes_left = None

    def has_secret(self, key):
        return key in self.entries

    def set_secret(self, key, value):
        if self.successes_left == 0:
            raise RuntimeError("private detail")
        self.entries[key] = value
        if self.successes_left is not None:
            self.successes_left -= 1

    def delete_secret(self, key):
        del self.entries[key]


class CameraImportTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "catalog.json"
        self.store = FakeStore()
        self.rows = [
            dict(
                kind="local",
                host="cam-a.invalid",
                channel=1,
                port=554,
                username="u",
                id="a",
                name="First",
                quality=1,
            ),
            dict(kind="cloud", device_id="cam-b", channel=1, id="b", name="Cloud"),
            dict(
                kind="local",
                host="cam-c.invalid",
                channel=1,
                port=554,
                username="w",
                id="c",
                name="Third",
            ),
        ]
        cameras.save(self.path, self.rows)
        self.original = self.path.read_bytes()
        self.req = dict(
            host="cam-a.invalid",
            port=554,
            channel=1,
            username="operator",
            password="synthetic-inbound-value",
        )

    def run_import(self, *records):
        return access._import(self.path, io.BytesIO(json.dumps(records).encode()), self.store)

    def test_updates_match_leaves_other_records_and_preexisting_secret_unchanged(self):
        self.assertEqual(self.run_import(self.req), 1)
        actual, *others = cameras.load(self.path)
        self.assertEqual(others, self.rows[1:])
        self.assertNotEqual(actual["id"], "a")
        self.assertEqual(actual, dict(self.rows[0], username="operator", id=actual["id"]))
        self.assertEqual(
            self.store.entries,
            {"camera.a": "previous", "camera." + actual["id"]: self.req["password"]},
        )
        self.assertNotIn(self.req["password"].encode(), self.path.read_bytes())

    def test_bulk_mismatch_and_duplicate_do_not_mutate_anything(self):
        for extra in [
            dict(self.req),
            dict(self.req, channel=2),
            dict(self.req, port=555),
            dict(self.req, host="cam-b.invalid"),
        ]:
            with self.subTest(extra=extra["host"]), self.assertRaises(access.AccessImportError):
                self.run_import(self.req, extra)
            self.assertEqual(self.store.entries, {"camera.a": "previous"})
            self.assertEqual(self.path.read_bytes(), self.original)

    def test_future_field_preserved_by_refusing_incompatible_catalog(self):
        self.rows[1]["future_setting"] = "keep"
        self.path.write_text(json.dumps(self.rows))
        old = self.path.read_bytes()
        with self.assertRaises(access.AccessImportError):
            self.run_import(self.req)
        self.assertEqual(self.path.read_bytes(), old)
        self.assertEqual(self.store.entries, {"camera.a": "previous"})

    def test_existing_duplicate_match_is_rejected(self):
        cameras.save(self.path, self.rows + [dict(self.rows[0], id="d")])
        with self.assertRaises(access.AccessImportError):
            self.run_import(self.req)
        self.assertEqual(self.store.entries, {"camera.a": "previous"})

    def test_failed_second_keychain_write_rolls_back_first(self):
        self.store.successes_left = 1
        with self.assertRaises(access.AccessImportError) as err:
            self.run_import(self.req, dict(self.req, host="cam-c.invalid"))
        self.assertNotIn("private detail", str(err.exception))
        self.assertEqual(self.store.entries, {"camera.a": "previous"})
        self.assertEqual(self.path.read_bytes(), self.original)

    def test_failed_save_rolls_back_new_item(self):
        with (
            patch.object(cameras, "save", side_effect=OSError("sensitive")),
            self.assertRaises(access.AccessImportError),
        ):
            self.run_import(self.req)
        self.assertEqual(self.store.entries, {"camera.a": "previous"})
        self.assertEqual(self.path.read_bytes(), self.original)

    def test_illegal_input_rejected_and_not_echoed(self):
        for invalid in [
            dict(self.req, password=""),
            dict(self.req, port=True),
            dict(self.req, extra=1),
        ]:
            with self.assertRaises(access.AccessImportError) as err:
                self.run_import(invalid)
            self.assertNotIn(self.req["password"], str(err.exception))
        for d in [b'[{"host":"x","host":"x"}]', b"", b"x" * (access._MAX_BYTES + 1)]:
            with self.assertRaises(access.AccessImportError):
                access._parse_input(io.BytesIO(d))

        class Terminal(io.BytesIO):
            def isatty(self):
                return True

        with self.assertRaises(access.AccessImportError):
            access._parse_input(Terminal(b"[]"))
