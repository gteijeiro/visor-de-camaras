"""Offline concurrency, caching and scheduling tests. No camera, keychain or Qt."""

from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, time, timedelta
from pathlib import Path
import tempfile
import threading
from time import monotonic, sleep
import unittest
from unittest.mock import Mock, patch

from archive_cache import ArchiveCache
from archive_service import ArchiveService, KINDS
import sd_archive as sd


CAM = dict(id="a", kind="local", host="a.invalid", username="viewer", port=554, channel=1)
CAM2 = dict(CAM, id="b", host="b.invalid")
DAY = date(2026, 2, 15)
STAMP = datetime.combine(DAY, time(14)).timestamp()


def listing(day, kind, value=0):
    start = datetime.combine(day, time(2, 10, value))
    end = start + timedelta(seconds=8)
    if kind == "clips":
        return sd.SDClips([sd.SDClip(start, end, "Movimiento")])
    if kind == "people":
        return sd.PersonMarks([sd.PersonMark(start, end, "recording")])
    return sd.Photos([sd.Photo(start, "0" * 64)])


def wait(predicate, timeout=3):
    until = monotonic() + timeout
    while monotonic() < until:
        if predicate():
            return
        sleep(0.005)
    raise AssertionError("La operación no terminó a tiempo.")


class ServiceTests(unittest.TestCase):
    def make(self, loader=None, store=None, **opts):
        self.calls = []
        self.secret = Mock(return_value="private-fixture")
        self.now = STAMP

        def one(kind):
            def scan(cam, pw, day, *, cancelled):
                self.calls.append((cam["id"], day, kind))
                return loader(kind, cam, day, cancelled) if loader else listing(day, kind)

            return scan

        self.store = store if store is not None else ArchiveCache()
        self.service = ArchiveService(
            self.store,
            clock=lambda: self.now,
            today=lambda: DAY,
            secret_reader=self.secret,
            loaders={kind: one(kind) for kind in KINDS},
            **opts,
        )
        self.addCleanup(self._close, self.service)
        return self.service

    def _close(self, service):
        service.close()
        self.assertTrue(service.wait_closed(3))

    def test_ram_reads_are_defensive_and_do_not_touch_db_keychain_or_network(self):
        service = self.make()
        first = service.get(CAM, DAY, "clips")
        self.assertFalse(first.from_cache)
        first.clear()
        with patch.object(self.store, "read", side_effect=AssertionError("disk read")):
            again = service.get(CAM, DAY, "clips")
        self.assertTrue(again.from_cache)
        self.assertFalse(again.stale)
        self.assertEqual(again, listing(DAY, "clips"))
        self.assertEqual(again.cached_at, STAMP)
        self.assertEqual((len(self.calls), self.secret.call_count), (1, 1))

    def test_fresh_sqlite_catalog_survives_restart_and_reads_without_remote_access(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        path = Path(folder) / "index.sqlite"
        first = self.make(store=ArchiveCache(path))
        first.get(CAM, DAY, "clips")
        first.close()
        self.assertTrue(first.wait_closed(3))
        second = self.make(store=ArchiveCache(path))
        self.assertTrue(second.get(CAM, DAY, "clips").from_cache)
        self.assertFalse(self.calls)
        self.secret.assert_not_called()

    def test_join_concurrent_waiters_one_cancel_does_not_end_remaining_reader(self):
        started, release, abandon = (threading.Event() for _ in range(3))

        def held(kind, cam, day, cancelled):
            started.set()
            self.assertTrue(release.wait(3))
            self.assertFalse(cancelled())
            return listing(day, kind)

        service = self.make(held)
        with ThreadPoolExecutor(2) as pool:
            one = pool.submit(service.get, CAM, DAY, "people", cancelled=abandon.is_set)
            self.assertTrue(started.wait(2))
            two = pool.submit(service.get, CAM, DAY, "people")
            wait(lambda: service._running.waiters == 2)
            abandon.set()
            with self.assertRaises(sd.SDArchiveError):
                one.result(2)
            release.set()
            self.assertEqual(len(two.result(2)), 1)
        self.assertEqual(len(self.calls), 1)

    def test_stale_read_returns_before_refresh_and_all_waiters_share_it(self):
        entered, allow = threading.Event(), threading.Event()

        def newer(kind, cam, day, cancelled):
            entered.set()
            self.assertTrue(allow.wait(2))
            return listing(day, kind, 1)

        service = self.make(newer)
        self.store.write(CAM, DAY, "clips", listing(DAY, "clips"), updated_at=STAMP - 310)
        result = service.get(CAM, DAY, "clips")
        self.assertTrue(result.stale and result.from_cache)
        self.assertEqual(result.cached_at, STAMP - 310)
        self.assertTrue(entered.wait(2))
        self.assertTrue(service.get(CAM, DAY, "clips").stale)
        with ThreadPoolExecutor(1) as pool:
            forced = pool.submit(service.get, CAM, DAY, "clips", force=True)
            wait(lambda: service._running.waiters == 1)
            allow.set()
            self.assertEqual(forced.result(2), listing(DAY, "clips", 1))
        self.assertFalse(service.get(CAM, DAY, "clips").stale)
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(
            service.observed(CAM, DAY, "clips"),
            sorted(
                [*listing(DAY, "clips"), *listing(DAY, "clips", 1)],
                key=lambda x: x.start,
                reverse=True,
            ),
        )
        self.assertEqual(service.retired(CAM, DAY, "clips"), listing(DAY, "clips"))
        self.assertEqual(service.observed_days(CAM), (DAY,))

    def test_offline_fallback_retains_last_success_and_auth_blocks_until_new_credentials(self):
        error = ["connect"]

        def offline(kind, cam, day, cancelled):
            if error[0]:
                raise sd.SDArchiveError("No disponible", code=error[0])
            return listing(day, kind)

        service = self.make(offline)
        self.store.write(CAM, DAY, "clips", listing(DAY, "clips"), updated_at=STAMP - 3600)
        data = service.get(CAM, DAY, "clips", force=True)
        self.assertTrue(data.stale and data.from_cache)
        self.assertEqual(data.refresh_error, "No disponible")
        self.assertTrue(service.get(CAM, DAY, "clips").stale)
        self.assertEqual(len(self.calls), 1)
        error[0] = "auth"
        with self.assertRaises(sd.SDArchiveError):
            service.get(CAM, DAY, "clips", force=True)
        with self.assertRaises(sd.SDArchiveError):
            service.get(CAM, DAY, "photos", force=True)
        self.assertEqual(len(self.calls), 2)
        error[0] = None
        service.credentials_changed(CAM)
        self.assertEqual(service.get(CAM, DAY, "photos"), listing(DAY, "photos"))

    def test_foreground_preempts_unrelated_speculative_read(self):
        started = threading.Event()

        def scan(kind, cam, day, cancelled):
            if cam["id"] == CAM["id"]:
                started.set()
                wait(cancelled)
                raise sd.SDArchiveError("Cancelado", code="cancelled")
            return listing(day, kind)

        service = self.make(scan, initial_delay=0, live_gap=10)
        service.activate(CAM)
        self.assertTrue(started.wait(2))
        rows = service.get(CAM2, DAY, "people")
        self.assertEqual(rows, listing(DAY, "people"))
        self.assertEqual(self.calls[:2], [("a", DAY, "clips"), ("b", DAY, "people")])

    def test_nested_media_priority_keeps_manual_requests_and_pauses_only_speculation(self):
        service = self.make(
            initial_delay=0, live_gap=0, history_gap=0, backfill_days=0, media_grace=0
        )
        service.pause_background(True)
        with service.media_priority():
            with service.media_priority():
                service.activate(CAM)
                service.pause_background(False)
                self.assertEqual(service.get(CAM2, DAY, "clips"), listing(DAY, "clips"))
            service.tick()
            self.assertEqual(self.calls, [("b", DAY, "clips")])
        wait(lambda: len(self.calls) >= 4)
        self.assertEqual(self.calls[1:], [("a", DAY, k) for k in KINDS])

    def test_activated_cameras_share_one_worker_and_all_today_lists_have_priority(self):
        live, count = Counter(), 0

        def scan(kind, cam, day, cancelled):
            nonlocal count
            count += 1
            live["max"] = max(count, live["max"])
            sleep(0.002)
            count -= 1
            return listing(day, kind)

        service = self.make(
            scan, initial_delay=0, live_gap=0, history_gap=0, backfill_days=1, max_backfill_days=1
        )
        service.pause_background(True)
        for cam in (CAM, CAM2, CAM, CAM2):
            service.activate(cam)
        service.pause_background(False)
        wait(lambda: len(self.calls) == 12)
        self.assertEqual(live["max"], 1)
        self.assertEqual(set(self.calls[:6]), {(c, DAY, k) for c in ("a", "b") for k in KINDS})
        self.assertTrue(all(k == "clips" for _, _, k in self.calls[:2]))
        self.assertTrue(all(d == DAY - timedelta(days=1) for _, d, _ in self.calls[6:]))

    def test_recent_days_extend_automatically_until_empty_edge(self):
        covered = DAY - timedelta(days=1)

        def scan(kind, cam, day, cancelled):
            if day == covered and kind == "people":
                return listing(day, kind)
            return type(listing(day, kind))([])

        service = self.make(
            scan, initial_delay=0, live_gap=0, history_gap=0, backfill_days=2, max_backfill_days=6
        )
        service.activate(CAM)
        wait(lambda: len(self.calls) >= 15)
        self.assertEqual({d for _, d, _ in self.calls}, {DAY - timedelta(days=n) for n in range(5)})
        # An older isolated recording is reachable on demand even outside that window.
        service.get(CAM, DAY - timedelta(days=1100), "clips")
        self.assertIn(DAY - timedelta(days=1100), service.observed_days(CAM))

    def test_removed_camera_cannot_repopulate_after_cancellation_and_cache_is_private_per_scope(
        self,
    ):
        entered = threading.Event()

        def scan(kind, cam, day, cancelled):
            if kind == "people":
                entered.set()
                wait(cancelled)
            return listing(day, kind)

        service = self.make(scan)
        service.retain([CAM, CAM2])
        service.get(CAM, DAY, "clips")
        service.get(CAM2, DAY, "clips")
        with ThreadPoolExecutor(1) as pool:
            pending = pool.submit(service.get, CAM, DAY, "people")
            self.assertTrue(entered.wait(2))
            service.remove(CAM)
            with self.assertRaises(sd.SDArchiveError):
                pending.result(2)
        self.assertIsNone(self.store.read_known(CAM, DAY, "clips"))
        self.assertIsNone(self.store.read_known(CAM, DAY, "people"))
        self.assertTrue(service.get(CAM2, DAY, "clips").from_cache)
        service.retain([CAM2])
        with self.assertRaises(sd.SDArchiveError):
            service.get(CAM, DAY, "clips")

    def test_midnight_finalizes_previous_day_and_shutdown_interrupts_inflight_work(self):
        entered = threading.Event()

        def wait_close(kind, cam, day, cancelled):
            entered.set()
            wait(cancelled)
            return listing(day, kind)

        service = self.make(wait_close)
        yesterday = DAY - timedelta(days=1)
        self.store.write(
            CAM, yesterday, "clips", listing(yesterday, "clips"), updated_at=STAMP - 86400
        )
        self.assertTrue(service.get(CAM, yesterday, "clips").stale)
        self.assertTrue(entered.wait(2))
        service.close()
        self.assertTrue(service.wait_closed(2))
        with self.assertRaises(sd.SDArchiveError):
            service.get(CAM, yesterday, "clips")

    def test_new_password_cancels_old_rejection_without_relocking_camera(self):
        entered, release = threading.Event(), threading.Event()

        def fails_once(kind, cam, day, cancelled):
            if len(self.calls) == 1:
                entered.set()
                self.assertTrue(release.wait(2))
                raise sd.SDArchiveError("Acceso rechazado", code="auth")
            return listing(day, kind)

        service = self.make(fails_once)
        with ThreadPoolExecutor(1) as pool:
            old = pool.submit(service.get, CAM, DAY, "clips")
            self.assertTrue(entered.wait(2))
            service.credentials_changed(CAM)
            release.set()
            with self.assertRaises(sd.SDArchiveError):
                old.result(2)
        self.assertEqual(service.get(CAM, DAY, "clips"), listing(DAY, "clips"))
        self.assertEqual(len(self.calls), 2)

    def test_media_pauses_stale_revalidation_resumes_without_viewer_and_preserves_manual_force(
        self,
    ):
        running = threading.Event()

        def interrupted(kind, cam, day, cancelled):
            if len(self.calls) == 1:
                running.set()
                wait(cancelled)
                raise sd.SDArchiveError("Cancelado", code="cancelled")
            return listing(day, kind, 2)

        service = self.make(interrupted, media_grace=0)
        self.store.write(CAM, DAY, "clips", listing(DAY, "clips"), updated_at=STAMP - 7200)
        self.assertTrue(service.get(CAM, DAY, "clips").stale)
        self.assertTrue(running.wait(2))
        with service.media_priority():
            wait(lambda: service._running is None)
            self.assertTrue(service.get(CAM, DAY, "clips").stale)
            self.assertEqual(len(self.calls), 1)
            self.assertEqual(service.get(CAM, DAY, "photos", force=True), listing(DAY, "photos", 2))
            self.assertEqual(len(self.calls), 2)
        wait(lambda: len(self.calls) == 3 and service._running is None)
        self.assertFalse(service.get(CAM, DAY, "clips").stale)

    def test_backfill_transient_failure_retries_the_interrupted_date_and_kind(self):
        timer = [0.0]
        counts = Counter()

        def fails(kind, cam, day, cancelled):
            counts[(kind, day)] += 1
            if day < DAY and kind == "clips" and counts[(kind, day)] == 1:
                raise sd.SDArchiveError("Sin conexión", code="connect")
            return listing(day, kind)

        service = self.make(
            fails,
            monotonic=lambda: timer[0],
            initial_delay=0,
            live_gap=0,
            history_gap=0,
            backfill_days=1,
            max_backfill_days=1,
        )
        service.activate(CAM)
        yesterday = DAY - timedelta(days=1)
        wait(lambda: service._blocked(next(iter(service._active)), "clips") is not None)
        self.assertEqual(counts[("clips", yesterday)], 1)
        timer[0] = 65
        service.tick()
        wait(lambda: counts[("photos", yesterday)] == 1)
        self.assertEqual(counts[("clips", yesterday)], 2)

    def test_copy_survives_disk_failure_and_camera_removal_can_be_rolled_back(self):
        from archive_cache import ArchiveCacheError

        service = self.make()
        service.retain([CAM])
        with patch.object(self.store, "write", side_effect=ArchiveCacheError("Privado")):
            self.assertFalse(service.get(CAM, DAY, "clips").from_cache)
        self.assertTrue(service.get(CAM, DAY, "clips").from_cache)
        self.assertTrue(service.storage_warning)
        service.get(CAM, DAY, "photos")
        with patch.object(self.store, "remove", side_effect=ArchiveCacheError("Índice ocupado")):
            with self.assertRaises(ArchiveCacheError):
                service.remove(CAM)
        service.retain([CAM])
        self.assertTrue(service.get(CAM, DAY, "photos").from_cache)
        self.assertEqual(len(self.calls), 2)

    def test_old_coverage_skips_network_disk_rows_and_does_not_evict_hot_metadata(self):
        service = self.make(
            initial_delay=0, live_gap=0, history_gap=0, backfill_days=2, max_backfill_days=2
        )
        old = DAY - timedelta(days=2)
        # Stale to a foreground viewer, but already scanned after the day closed.
        stamp = datetime.combine(old + timedelta(days=1), time.min).timestamp()
        for kind in KINDS:
            self.store.write(CAM, old, kind, listing(old, kind), updated_at=stamp)
        covered = threading.Event()
        read = self.store.read
        coverage = self.store.coverage

        def real_read(cam, day, kind):
            self.assertNotEqual(day, old)
            return read(cam, day, kind)

        def summary(cam, day, kind):
            if day == old and kind == "photos":
                covered.set()
            return coverage(cam, day, kind)

        with (
            patch.object(self.store, "read", side_effect=real_read),
            patch.object(self.store, "coverage", side_effect=summary),
        ):
            service.activate(CAM)
            self.assertTrue(covered.wait(3))
        self.assertFalse(any(day == old for _, day, _ in self.calls))
        self.assertTrue(service.get(CAM, old, "clips").stale)
        wait(lambda: ("a", old, "clips") in self.calls)
