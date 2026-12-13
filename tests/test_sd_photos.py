import base64
from contextlib import nullcontext
from datetime import date, datetime
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import sd_archive as sd
import sd_check

CAM = {
    "id": "fixture",
    "kind": "local",
    "host": "camera.invalid",
    "channel": 1,
    "username": "mock-user",
}
SECRET = "fixture-only-password"
DAY = date(2026, 12, 11)
TOKEN = "f2" * 32
SECOND = "03" * 32
STAMP = "2026-12-11 08:12:45"


def jpeg():
    from PySide6.QtCore import QBuffer, QIODevice
    from PySide6.QtGui import QImage

    image = QImage(16, 12, QImage.Format.Format_RGB32)
    image.fill(0xFF224466)
    b = QBuffer()
    assert b.open(QIODevice.OpenModeFlag.WriteOnly) and image.save(b, "JPEG")
    return bytes(b.data())


class SnapshotCatalogTests(unittest.TestCase):
    def listing(self, rows, truncated=False):
        with (
            patch.object(sd, "_runtime", return_value="/fixture"),
            patch.object(sd, "_run", return_value=dict(rows=rows, truncated=truncated)) as worker,
        ):
            result = sd.list_snapshots(CAM, SECRET, DAY)
        request = worker.call_args.args[0]
        self.assertEqual(
            (request["operation"], request["start"], request["end"]),
            ("snapshots", "2026-12-11 00:00:00", "2026-12-11 23:59:59"),
        )
        self.assertNotIn("output", request)
        self.assertNotIn("token", request)
        return result

    def test_rows_are_bounded_sorted_in_camera_time_and_do_not_return_remote_paths(self):
        row = dict(time=STAMP, token=TOKEN, remote_path="ignored")
        latest = dict(time="2026-12-11 23:59:59", token=SECOND)
        actual = self.listing([row, latest, row])
        self.assertEqual(
            [(p.time, p.token) for p in actual],
            [
                (datetime(2026, 12, 11, 23, 59, 59), SECOND),
                (datetime(2026, 12, 11, 8, 12, 45), TOKEN),
            ],
        )
        self.assertFalse(actual.truncated)
        for hidden in (TOKEN, SECOND, "ignored"):
            self.assertNotIn(hidden, repr(actual))
        self.assertTrue(self.listing([], True).truncated)
        self.assertEqual(self.listing([]), [])

    def test_invalid_rows_and_conflicting_tokens_never_masquerade_as_photos(self):
        good = dict(time=STAMP, token=TOKEN)
        conflicting = dict(good, time="2026-12-11 10:12:45")
        other = dict(good, token=SECOND)
        for bad in [
            None,
            {},
            dict(good, token="x.jpg"),
            dict(good, token=TOKEN + "/"),
            dict(good, time="2026-12-12 00:00:00"),
        ]:
            with self.assertRaises(sd.SDArchiveError):
                self.listing([bad])
        rows = self.listing([good, conflicting, other])
        self.assertEqual([p.token for p in rows], [SECOND])
        self.assertTrue(rows.truncated)
        for rows, truncated in [(None, False), ([], 1), ([good] * (sd._MAX_ROWS + 1), False)]:
            with self.assertRaises(sd.SDArchiveError):
                self.listing(rows, truncated)

    def test_invalid_selector_day_or_cancellation_does_not_start_helper(self):
        with patch.object(sd, "_base") as configure:
            for day, token in [
                (DAY, TOKEN.upper()),
                (DAY, "../" + TOKEN),
                (DAY, ""),
                ("wrong", TOKEN),
            ]:
                with self.assertRaises(sd.SDArchiveError):
                    sd.fetch_snapshot(CAM, SECRET, day, token)
            with self.assertRaisesRegex(sd.SDArchiveError, "canceló"):
                sd.fetch_snapshot(CAM, SECRET, DAY, TOKEN, cancelled=lambda: True)
            configure.assert_not_called()


class SnapshotFileTests(unittest.TestCase):
    def test_real_helper_is_limited_to_8mib_and_lease_sanitizes_resolved_file(self):
        image = jpeg()
        encoded = base64.b64encode(image).decode()
        stub = (
            """import base64, json, os, resource, sys
from pathlib import Path
r=json.load(sys.stdin)
assert r["operation"]=="snapshot" and r["start"]=="2026-12-11 00:00:00" and r["end"]=="2026-12-11 23:59:59"
assert r["token"] not in repr(sys.argv) and r["password"] not in repr(sys.argv)+repr(dict(os.environ))
assert (r["host"],r["channel"],r["port"])==("camera.invalid",1,37777)
assert resource.getrlimit(resource.RLIMIT_FSIZE)==(8*1024*1024,8*1024*1024)
p=Path(r["output"]); assert p.parent==Path.cwd() and p.stat().st_mode & 0o077 == 0 and p.parent.stat().st_mode & 0o077 == 0
p.write_bytes(base64.b64decode(%r))
print('{"ok":true}')
"""
            % encoded
        )
        with tempfile.TemporaryDirectory() as mods:
            (Path(mods) / "netsdk_worker.py").write_text(stub)
            with (
                patch.object(sd, "_runtime", return_value="/fixture"),
                patch.object(sd, "_MODULES", Path(mods)),
            ):
                lease = sd.fetch_snapshot(CAM, SECRET, DAY, TOKEN)
            with lease:
                self.assertEqual(lease.path.read_bytes(), image)
                self.assertEqual(lease.path.stat().st_mode & 0o777, 0o600)
            self.assertFalse(lease.path.parent.exists())

    def test_fake_truncated_nonjpeg_corrupt_permissions_and_oversize_are_discarded(self):
        for content, mode in [
            (b"", 0o600),
            (b"not jpeg", 0o600),
            (b"\xff\xd8\xffinvalid\xff\xd9", 0o600),
            (jpeg()[:-2], 0o600),
            (jpeg(), 0o644),
            (b"x" * (sd._MAX_PHOTO + 1), 0o600),
        ]:
            folders = []

            def submit(req, folder, cb, path):
                folders.append(folder)
                path.write_bytes(content)
                path.chmod(mode)

            with (
                patch.object(sd, "_runtime", return_value="/fixture"),
                patch.object(sd, "_run", side_effect=submit),
                self.assertRaises(sd.SDArchiveError) as error,
            ):
                sd.fetch_snapshot(CAM, SECRET, DAY, TOKEN)
            self.assertTrue(folders and not folders[0].exists())
            self.assertNotIn(TOKEN, str(error.exception))

    def test_file_size_monitor_checks_partial_and_final_and_rejects_link(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(sd, "_MAX_PHOTO", 16):
            folder = Path(tmp)
            final = folder / "captura.jpg"
            final.touch(0o600)
            part = folder / ".visor-photo-test"
            part.mkdir()
            p = part / "snapshot.jpg"
            p.write_bytes(bytes(16))
            sd._monitor(folder, final, photo=True)
            p.write_bytes(bytes(17))
            with self.assertRaisesRegex(sd.SDArchiveError, "8 MiB"):
                sd._monitor(folder, final, photo=True)
            p.unlink()
            final.unlink()
            final.symlink_to(folder / "elsewhere")
            with self.assertRaises(sd.SDArchiveError):
                sd._monitor(folder, final, photo=True)


class SnapshotDiagnosticTests(unittest.TestCase):
    def test_counts_only_no_fetch_or_camera_details(self):
        with (
            patch("sd_check._application"),
            patch("sd_check._source", return_value=(CAM, SECRET)),
            patch("sd_check._quiet_native", return_value=nullcontext()),
            patch("sd_archive.list_snapshots") as listing,
            patch("sd_archive.fetch_snapshot") as fetch,
        ):
            listing.return_value = sd.Photos([sd.Photo(datetime.fromisoformat(STAMP), TOKEN)], True)
            result = sd_check.check_snapshots("1", "2026-12-11")
            self.assertEqual(result, dict(estado="parcial", capturas=1, parcial=True))
            listing.assert_called_once_with(CAM, SECRET, DAY)
            for hidden in [STAMP, TOKEN, SECRET, CAM["host"], "2026"]:
                self.assertNotIn(hidden, json.dumps(result))
            listing.return_value = sd.Photos([])
            self.assertEqual(
                sd_check.check_snapshots("1"),
                dict(estado="sin_capturas", capturas=0, parcial=False),
            )
            listing.side_effect = sd.SDArchiveError(SECRET, code="unsupported")
            result = sd_check.check_snapshots("1")
            self.assertEqual(result["estado"], "no_admitido")
            self.assertNotIn("capturas", result)
            self.assertNotIn(SECRET, json.dumps(result))
            fetch.assert_not_called()
        with patch("sd_check._source") as read:
            self.assertEqual(sd_check.check_snapshots("0", "yesterday")["estado"], "error")
            read.assert_not_called()
