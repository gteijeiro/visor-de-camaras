from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import sd_archive as sd

CAM = dict(id="fixture", kind="local", channel=1, host="cam.invalid", username="fake-user")
SECRET = "fake-pass / example"
START = datetime(2026, 1, 2, 12)
END = START + timedelta(minutes=1)


class ArchiveTests(unittest.TestCase):
    def _people(self, raw, truncated=False):
        with (
            patch.object(sd, "_runtime", return_value=Path("/fixture")),
            patch.object(sd, "_run", return_value={"rows": raw, "truncated": truncated}) as run,
        ):
            marks = sd.list_person_events(CAM, SECRET, "2026-01-02")
        request = run.call_args.args[0]
        self.assertEqual(request["operation"], "people")
        self.assertNotIn("output", request)
        self.assertEqual(request["start"], "2026-01-02 00:00:00")
        self.assertEqual(request["end"], "2026-01-02 23:59:59")
        return marks

    def test_explicit_person_marks_keep_source_interval_and_original_bounds(self):
        video = dict(
            start="2026-01-01 23:59:05", end="2026-01-02 00:13:26",
            source="recording", kind="Persona",
        )
        still = dict(
            start="2026-01-02 23:59:59", end="2026-01-02 23:59:59",
            source="snapshot", kind="Persona",
        )
        marks = self._people([video, still, video])
        self.assertFalse(marks.truncated)
        self.assertEqual(
            marks,
            [
                sd.PersonMark(datetime(2026, 1, 2, 23, 59, 59), datetime(2026, 1, 2, 23, 59, 59), "snapshot"),
                sd.PersonMark(datetime(2026, 1, 1, 23, 59, 5), datetime(2026, 1, 2, 0, 13, 26), "recording"),
            ],
        )
        self.assertTrue(self._people([video], truncated=True).truncated)
        empty = self._people([])
        self.assertEqual(empty, [])
        self.assertFalse(empty.truncated)
        self.assertTrue(self._people([], truncated=True).truncated)

    def test_unlabelled_generic_dates_and_invalid_metadata_cannot_become_person(self):
        row = dict(start="2026-01-02 12:00:00", end="2026-01-02 12:01:00",
                   source="recording", kind="Persona")
        bad_rows = [
            {}, {"time": row["start"]}, dict(row, kind="Movimiento"), dict(row, kind="Analítica"),
            dict(row, source=SECRET), dict(row, end=row["start"]), dict(row, end="2026-01-02 10:00:00"),
            dict(row, start="2026-01-01 10:00:00", end="2026-01-02 00:00:00"),
            dict(row, start="2026-01-03 12:00:00", end="2026-01-03 12:00:01"),
            dict(row, end="2026-02-29 12:00:00"), dict(row, start=row["start"] + "+03:00"),
        ]
        for bad in bad_rows:
            with self.subTest(bad=bad), self.assertRaises(sd.SDArchiveError) as exc:
                self._people([bad])
            self.assertNotIn(SECRET, str(exc.exception))
        marks = self._people([row, *bad_rows])
        self.assertTrue(marks.truncated)
        self.assertEqual(len(marks), 1)
        for raw, partial in [(None, False), ([], "true"), ([row] * (sd._MAX_ROWS + 1), False)]:
            with self.assertRaises(sd.SDArchiveError):
                self._people(raw, partial)
        with patch.object(sd, "_run") as run:
            with self.assertRaises(sd.SDArchiveError):
                sd.list_person_events(CAM, SECRET, "yesterday")
            with self.assertRaisesRegex(sd.SDArchiveError, "canceló"):
                sd.list_person_events(CAM, SECRET, START.date(), cancelled=lambda: True)
            run.assert_not_called()

    def test_catalog_is_typed_sorted_filtered_and_truncation_preserved(self):
        def worker(request, *_):
            self.assertEqual(request["port"], 37777)
            self.assertEqual(request["end"], "2026-01-02 23:59:59")
            self.assertEqual(request["operation"], "list")
            self.assertEqual(request["runtime"], "/runtime")
            self.assertNotIn("output", request)
            clip = dict(start="2026-01-02 12:00:00", end="2026-01-02 12:01:00", kind="Movimiento")
            return dict(
                ok=True,
                truncated=True,
                rows=[
                    clip,
                    clip,
                    dict(clip, start="2026-01-02 11:55:11", kind=SECRET),
                    {},
                    dict(clip, end="2026-01-01 12:00:00"),
                ],
            )

        with (
            patch.object(sd, "_runtime", return_value=Path("/runtime")),
            patch.object(sd, "_run", side_effect=worker),
        ):
            rows = sd.list_day({**CAM, "runtime": "/evil", "port": 123}, SECRET, "2026-01-02")
        self.assertEqual(len(rows), 2)
        self.assertTrue(rows.truncated)
        self.assertEqual(rows[0], sd.SDClip(START, END, "Movimiento"))
        self.assertNotIn(SECRET, str(rows))

    def test_rejects_bad_input_without_executing(self):
        with patch.object(sd, "_run") as run:
            for cam, pw, day in [
                (dict(CAM, kind="cloud"), SECRET, "2026-01-02"),
                (dict(CAM, host="file:///etc"), SECRET, "2026-01-02"),
                (CAM, "", "2026-01-02"),
                (CAM, SECRET, "no"),
            ]:
                with self.assertRaises(sd.SDArchiveError):
                    sd.list_day(cam, pw, day)
            for start, end in [
                (END, START),
                (START.replace(tzinfo=timezone.utc), END),
                (START, START + timedelta(days=2)),
            ]:
                with self.assertRaises(sd.SDArchiveError):
                    sd.fetch_clip(CAM, SECRET, start, end)
            with self.assertRaisesRegex(sd.SDArchiveError, "canceló"):
                sd.fetch_clip(CAM, SECRET, START, END, cancelled=lambda: True)
            run.assert_not_called()

    def test_runtime_checked_against_installed_manifest(self):
        with tempfile.TemporaryDirectory() as home, tempfile.TemporaryDirectory() as mods:
            root = Path(home) / sd._RUNTIME
            folder = root / "Frameworks"
            folder.mkdir(parents=True)
            lib = folder / "libdhnetsdk.so"
            lib.write_bytes(b"mock")
            manifest = Path(mods) / "netsdk-runtime-sha256.json"
            manifest.write_text(json.dumps({lib.name: hashlib.sha256(b"mock").hexdigest()}))
            with (
                patch.object(sd.sys, "platform", "darwin"),
                patch.object(sd.Path, "home", return_value=Path(home)),
                patch.object(sd, "_MODULES", Path(mods)),
            ):
                self.assertTrue(sd.runtime_installed())
                self.assertEqual(sd._runtime(), folder)
                lib.write_bytes(b"changed")
                with self.assertRaisesRegex(sd.SDArchiveError, "integridad"):
                    sd._runtime()
                lib.write_bytes(b"mock")
                extra = folder / "another.dylib"
                extra.write_bytes(b"extra")
                with self.assertRaisesRegex(sd.SDArchiveError, "integridad"):
                    sd._runtime()
                extra.unlink()
                fake = root / "not-installed"
                fake.write_bytes(b"mock")
                lib.unlink()
                lib.symlink_to(fake)
                with self.assertRaisesRegex(sd.SDArchiveError, "integridad"):
                    sd._runtime()

    def test_isolated_helper_gets_only_stdin_and_leases_private_file(self):
        with tempfile.TemporaryDirectory() as mods:
            script = Path(mods) / "netsdk_worker.py"
            script.write_text("""import json,os,sys
from pathlib import Path
req=json.load(sys.stdin)
assert req['password'] == 'fake-pass / example'
assert all(req['password'] not in a for a in sys.argv)
assert all(req['password'] not in v for v in os.environ.values())
assert req['username'] not in str(dict(os.environ)) and len(sys.argv)==1
assert req['operation']=='download' and req['channel']==1
p=Path(req['output'])
assert p.parent==Path.cwd() and p.parent.stat().st_mode & 0o077 == 0
p.write_bytes(b'fixture')
print(json.dumps({'ok':True}))
""")
            with (
                patch.object(sd, "_MODULES", Path(mods)),
                patch.object(sd, "_runtime", return_value="/fixture"),
            ):
                lease = sd.fetch_clip(CAM, SECRET, START, END)
            with lease as clip:
                self.assertEqual(clip.path.read_bytes(), b"fixture")
                self.assertEqual(clip.path.stat().st_mode & 0o077, 0)
            self.assertFalse(lease.path.parent.exists())
            lease.close()

    def test_failed_download_always_cleans_files_and_does_not_echo_worker(self):
        called = []

        def fake(request, folder, *_):
            called.append(folder)
            Path(request["output"]).write_bytes(b"partial")
            raise sd.SDArchiveError("No se pudo consultar")

        with (
            patch.object(sd, "_runtime", return_value="/fixture"),
            patch.object(sd, "_run", side_effect=fake),
            self.assertRaises(sd.SDArchiveError),
        ):
            sd.fetch_clip(CAM, SECRET, START, END)
        self.assertFalse(called[0].exists())
        with tempfile.TemporaryDirectory() as tmp:
            for reply, msg in [
                ({"ok": False, "error": SECRET, "code": "auth"}, "rechazó"),
                ({"ok": False, "error": SECRET, "code": "unsupported", "sdk_status": 0x80000001},
                 "no admite"),
                ({"ok": False, "error": SECRET}, "no pudo completar"),
            ]:
                command = [
                    sys.executable,
                    "-I",
                    "-c",
                    "import sys; sys.stdin.read(); print(" + repr(json.dumps(reply)) + ")",
                ]
                with (
                    patch.object(sd, "_command", return_value=command),
                    self.assertRaisesRegex(sd.SDArchiveError, msg) as exc,
                ):
                    sd._run({"password": SECRET}, Path(tmp), None)
                self.assertNotIn(SECRET, str(exc.exception))
                self.assertEqual(exc.exception.code, reply.get("code"))
                self.assertEqual(exc.exception.sdk_status, reply.get("sdk_status"))

    def test_sdk_status_accepts_only_unsigned_32_bit_integer(self):
        for value in (None, SECRET, "8192", "0x80000001", True, False, -1, 2**32, 2.0, [], {}):
            with self.subTest(value=value):
                err = sd.SDArchiveError("Error", code=SECRET, sdk_status=value)
                self.assertIsNone(err.sdk_status)
                self.assertIsNone(err.code)
        for value in (0, 1, 0x80000001, 0xFFFFFFFF):
            self.assertEqual(sd.SDArchiveError("Error", sdk_status=value).sdk_status, value)

    def test_timeout_size_and_cancel_bound_the_child(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)
            sleepy = [sys.executable, "-I", "-c", "import time; time.sleep(30)"]
            with (
                patch.object(sd, "_command", return_value=sleepy),
                patch.object(sd, "_LIST_TIMEOUT", 0.05),
                self.assertRaisesRegex(sd.SDArchiveError, "demasiado"),
            ):
                sd._run({}, path, None)
            checks = iter([False, False, True])
            with (
                patch.object(sd, "_command", return_value=sleepy),
                self.assertRaisesRegex(sd.SDArchiveError, "canceló"),
            ):
                sd._run({}, path, lambda: next(checks, True))
            media = path / "clip.dav"
            media.write_bytes(b"x" * 128)
            with (
                patch.object(sd, "_MAX_MEDIA", 64),
                self.assertRaisesRegex(sd.SDArchiveError, "límite"),
            ):
                sd._monitor(path, media)
            media.unlink()
            partial = path / ".visor-clip-temporal"
            partial.mkdir()
            (partial / "clip.dav").write_bytes(b"x" * 128)
            with (
                patch.object(sd, "_MAX_MEDIA", 64),
                self.assertRaisesRegex(sd.SDArchiveError, "límite"),
            ):
                sd._monitor(path, media)
            with (
                patch.object(
                    sd, "_command", return_value=[sys.executable, "-I", "-c", "print('x'*4096)"]
                ),
                patch.object(sd, "_MAX_REPLY", 64),
                self.assertRaisesRegex(sd.SDArchiveError, "límite"),
            ):
                sd._run({}, path, None)
