"""Metadata-only catalog tests. These use local synthetic rows and no camera or network."""

from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
import os
from pathlib import Path
import sqlite3
import stat
import tempfile
import threading
import unittest

from archive_cache import ArchiveCache, ArchiveCacheError, Coverage, camera_key
from sd_archive import PersonMark, PersonMarks, Photo, Photos, SDClip, SDClips


CAM = dict(
    kind="local",
    name="private name",
    id="test-camera-id",
    host="fixture.invalid",
    username="fixture-user",
    channel=1,
    port=554,
    password="fixture-password",
)
DAY = date(2026, 12, 10)
BASE = datetime(2026, 12, 10, 8, 0)
A = SDClip(BASE, BASE + timedelta(seconds=10), "Movimiento")
B = SDClip(BASE + timedelta(seconds=80), BASE + timedelta(seconds=85), "Alarma")
C = SDClip(BASE - timedelta(hours=9), BASE + timedelta(seconds=1), "Continua")


class ArchiveCacheTests(unittest.TestCase):
    def make(self, path=":memory:"):
        cache = ArchiveCache(path)
        self.addCleanup(cache.close)
        return cache

    def test_all_typed_views_roundtrip_dedup_order_midnight_and_empty(self):
        cache = self.make()
        for kind, records in [
            ("clips", SDClips([A, B, A, C])),
            (
                "people",
                PersonMarks(
                    [
                        PersonMark(A.start, A.end, "recording"),
                        PersonMark(B.start, B.start, "snapshot"),
                    ]
                ),
            ),
            ("photos", Photos([Photo(A.start, "a" * 64), Photo(B.start, "b" * 64)])),
        ]:
            with self.subTest(kind=kind):
                self.assertIsNone(cache.read(CAM, DAY, kind))
                entry = cache.write(CAM, DAY, kind, records, updated_at=12)
                self.assertIs(type(entry.rows), type(records))
                self.assertFalse(entry.rows.truncated)
                self.assertEqual(set(entry.rows), set(records))
                self.assertEqual(len(entry.rows), len(set(records)))
                self.assertEqual(entry.updated_at, 12)
                ordering = [r.time if kind == "photos" else r.start for r in entry.rows]
                self.assertEqual(ordering, sorted(ordering, reverse=True))
                entry.rows.clear()
                self.assertGreater(len(cache.read(CAM, DAY.isoformat(), kind).rows), 0)
                cache.write(CAM, DAY, kind, type(records)([]), updated_at=13)
                self.assertEqual(cache.read(CAM, DAY, kind).rows, [])
                self.assertEqual(set(cache.read_retired(CAM, DAY, kind).rows), set(records))
                self.assertEqual(set(cache.read_known(CAM, DAY, kind).rows), set(records))
                self.assertEqual(cache.known_days(CAM, kind), (DAY,))
        self.assertIsNone(cache.read(CAM, DAY + timedelta(days=1), "clips"))

    def test_lightweight_coverage_describes_available_rows_without_decoding_them(self):
        from unittest.mock import patch

        cache = self.make()
        self.assertIsNone(cache.coverage(CAM, DAY, "clips"))
        cache.write(CAM, DAY, "clips", SDClips([A]), updated_at=10)
        with patch("archive_cache._row", side_effect=AssertionError("unexpected row decoding")):
            self.assertEqual(cache.coverage(CAM, DAY, "clips"), Coverage(10, False, True))
        cache.write(CAM, DAY, "clips", SDClips([], True), updated_at=11)
        self.assertEqual(cache.coverage(CAM, DAY, "clips"), Coverage(11, True, True))
        cache.write(CAM, DAY, "clips", SDClips([]), updated_at=12)
        self.assertEqual(cache.coverage(CAM, DAY, "clips"), Coverage(12, False, False))
        self.assertEqual(cache.read_known(CAM, DAY, "clips").rows, [A])
        cache.invalidate(CAM)
        self.assertEqual(cache.coverage(CAM, DAY, "clips"), Coverage(0, False, False))

    def test_rotated_history_and_late_replies_do_not_corrupt_current_availability(self):
        cache = self.make()
        cache.write(CAM, DAY, "clips", SDClips([A]), updated_at=10)
        cache.write(CAM, DAY, "clips", SDClips([B], True), updated_at=12)
        self.assertEqual(set(cache.read(CAM, DAY, "clips").rows), {A, B})
        cache.write(CAM, DAY, "clips", SDClips([B]), updated_at=14)
        cache.write(CAM, DAY, "clips", SDClips([A, C], True), updated_at=11)
        self.assertEqual(cache.read(CAM, DAY, "clips").rows, [B])
        self.assertFalse(cache.read(CAM, DAY, "clips").rows.truncated)
        self.assertEqual(set(cache.read_retired(CAM, DAY, "clips").rows), {A, C})
        cache.write(CAM, DAY, "clips", SDClips([], True), updated_at=15)
        self.assertEqual(cache.read(CAM, DAY, "clips").rows, [B])
        self.assertTrue(cache.read(CAM, DAY, "clips").rows.truncated)
        cache.write(CAM, DAY, "clips", SDClips([A], True), updated_at=18)
        # A late complete listing at 16 retires B but cannot retire A observed at 18.
        cache.write(CAM, DAY, "clips", SDClips([C]), updated_at=16)
        self.assertEqual(set(cache.read(CAM, DAY, "clips").rows), {A, C})
        self.assertEqual(cache.read(CAM, DAY, "clips").updated_at, 18)

    def test_endpoint_identity_and_explicit_forgetting(self):
        cache = self.make()
        self.assertEqual(
            camera_key(CAM), camera_key(dict(CAM, name="renamed", password="another", quality=1))
        )
        for modification in (
            dict(port=565),
            dict(username="other"),
            dict(channel=2),
            dict(host="other.invalid"),
            dict(id="new"),
        ):
            self.assertNotEqual(camera_key(CAM), camera_key(dict(CAM, **modification)))
        updated = dict(CAM, host="other.invalid")
        unrelated = dict(CAM, id="other-id")
        for cam in (CAM, updated, unrelated):
            cache.write(cam, DAY, "clips", SDClips([A]), updated_at=1)
        cache.write(CAM, DAY, "people", PersonMarks([]), updated_at=3)
        cache.invalidate(CAM, day=DAY, kind="clips")
        self.assertEqual(cache.read(CAM, DAY, "clips").updated_at, 0)
        self.assertEqual(cache.read_known(CAM, DAY, "clips").rows, [A])
        self.assertEqual(cache.read(CAM, DAY, "people").updated_at, 3)
        cache.purge([CAM, updated])
        self.assertIsNone(cache.read(unrelated, DAY, "clips"))
        self.assertIsNotNone(cache.read(updated, DAY, "clips"))
        cache.remove(updated)
        self.assertIsNone(cache.read(CAM, DAY, "clips"))
        self.assertEqual(cache.known_days(updated, "clips"), ())

    def test_metadata_survives_restart_and_no_access_material_persisted(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "index" / "archive.sqlite3"
            cache = ArchiveCache(path)
            cam = dict(CAM, url="http://not-saved.invalid/secret-token")
            try:
                cache.write(cam, DAY, "clips", SDClips([A]), updated_at=12)
                cache.write(cam, DAY, "photos", Photos([Photo(BASE, "ab" * 32)]), updated_at=13)
            finally:
                cache.close()
                cache.close()
            with self.assertRaises(ArchiveCacheError):
                cache.read(cam, DAY, "clips")
            if os.name == "posix":
                self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
                self.assertEqual(stat.S_IMODE(path.parent.stat().st_mode), 0o700)
            data = path.read_bytes()
            for key in ("id", "host", "username", "password", "name", "url"):
                self.assertNotIn(cam[key].encode(), data)
            self.assertIn(b"Movimiento", data)
            self.assertIn(b"ab" * 32, data)
            reopened = self.make(path)
            self.assertEqual(reopened.read(cam, DAY, "clips").rows, [A])
            self.assertEqual(reopened.read(cam, DAY, "photos").rows, [Photo(BASE, "ab" * 32)])
            self.assertEqual([p.name for p in path.parent.iterdir()], [path.name])

    def test_rejects_untrusted_types_dates_labels_and_does_not_replace_previous_day(self):
        cache = self.make()
        cache.write(CAM, DAY, "clips", SDClips([A]), updated_at=22)
        for kind, values in [
            ("clips", [A]),
            ("clips", SDClips([SDClip(A.start, A.end, "http://private.invalid/secret")])),
            ("clips", SDClips([SDClip(A.end, A.start, "Alarma")])),
            (
                "clips",
                SDClips([SDClip(A.start - timedelta(days=1), A.end - timedelta(days=1), "Alarma")]),
            ),
            ("people", PersonMarks([PersonMark(A.start, A.end, "raw URL")])),
            ("photos", Photos([Photo(BASE, "raw file.jpg")])),
            ("photos", Photos([Photo(BASE, "a" * 64), Photo(B.start, "a" * 64)])),
        ]:
            with (
                self.subTest(kind=kind, case=type(values).__name__),
                self.assertRaises((ValueError, TypeError)),
            ):
                cache.write(CAM, DAY, kind, values, updated_at=23)
        self.assertEqual(cache.read(CAM, DAY, "clips").rows, [A])
        with self.assertRaises(ValueError):
            cache.read(CAM, datetime.now(), "clips")
        with self.assertRaises(ValueError):
            cache.write(CAM, DAY, "clips", SDClips([]), updated_at=float("nan"))

    def test_cross_thread_and_reopened_connection_merge_cannot_drop_partial_rows(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "index.sqlite3"
            caches = [self.make(path), self.make(path)]
            barrier = threading.Barrier(4)

            def store(i):
                camera_cache = caches[i % 2]
                barrier.wait()
                clip = SDClip(
                    BASE + timedelta(seconds=i), BASE + timedelta(seconds=i + 5), "Movimiento"
                )
                camera_cache.write(CAM, DAY, "clips", SDClips([clip], True), updated_at=i + 10)
                self.assertIsNotNone(camera_cache.read(CAM, DAY, "clips"))
                return clip

            with ThreadPoolExecutor(max_workers=4) as pool:
                expected = list(pool.map(store, range(4)))
            self.assertEqual(set(caches[0].read(CAM, DAY, "clips").rows), set(expected))
            self.assertTrue(caches[0].read(CAM, DAY, "clips").rows.truncated)

    def test_refuses_unrelated_database_symlink_and_malformed_persisted_records(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            other = root / "other.sqlite3"
            db = sqlite3.connect(other)
            db.execute("CREATE TABLE important(data TEXT)")
            db.commit()
            db.close()
            with self.assertRaises(ArchiveCacheError):
                ArchiveCache(other)
            if os.name == "posix":
                link = root / "symlink.sqlite3"
                link.symlink_to(other)
                with self.assertRaises(ArchiveCacheError):
                    ArchiveCache(link)
                hard = root / "hard.sqlite3"
                os.link(other, hard)
                with self.assertRaises(ArchiveCacheError):
                    ArchiveCache(hard)
            path = root / "index.sqlite3"
            cache = self.make(path)
            cache.write(CAM, DAY, "clips", SDClips([A]))
            db = sqlite3.connect(path)
            db.execute("UPDATE observation SET detail='not a media tag'")
            db.commit()
            db.close()
            with self.assertRaisesRegex(ArchiveCacheError, "registro no válido"):
                cache.read(CAM, DAY, "clips")
