"""The recording screens share cached metadata without touching media or device credentials."""

from datetime import datetime, timedelta
import os
import time
import unittest
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import QDate
from PySide6.QtTest import QSignalSpy, QTest
from PySide6.QtWidgets import QApplication, QVBoxLayout, QWidget

from archive_view_data import catalog_note, service_for
from photos_ui import PhotoGallery
from sd_archive import SDArchiveError, SDClip, SDClips, PersonMark, PersonMarks, Photos
from sd_archive_ui import _SDDialog
from timeline_history import DayArchive


class ViewCacheTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.cam = dict(id="fixture", name="Demo de prueba", kind="local", host="camera.invalid")
        self.date = QDate.currentDate()
        self.day = self.date.toPython()
        t0 = datetime.combine(self.day, datetime.min.time()) + timedelta(hours=9)
        self.clips = SDClips([SDClip(t0, t0 + timedelta(seconds=35), "Movimiento")])
        self.marks = PersonMarks([PersonMark(t0, t0, "snapshot")], truncated=True)
        self.photos = Photos([])
        for rows in (self.clips, self.marks, self.photos):
            rows.from_cache = rows.stale = True
            rows.cached_at = 1780000000
            rows.refresh_error = None
        self.source = Mock()

        def local(cam, day, kind, *, force=False, cancelled=None):
            self.assertEqual((cam, day), (self.cam, self.day))
            self.assertFalse(cancelled())
            return {"clips": self.clips, "people": self.marks, "photos": self.photos}[kind]

        self.source.get.side_effect = local
        self.owner = QWidget()
        self.owner.archive_service = self.source
        self.layout = QVBoxLayout(self.owner)
        self.addCleanup(self.owner.deleteLater)
        self.addCleanup(self.owner.close)
        for site in ("timeline_history", "photos_ui", "sd_archive_ui"):
            self.enterContext(patch(site + ".get_secret", side_effect=AssertionError("vault")))
            self.enterContext(patch(site + ".list_day", side_effect=AssertionError("device")))
        self.enterContext(
            patch("timeline_history.list_person_events", side_effect=AssertionError("device"))
        )
        self.enterContext(patch("photos_ui.list_snapshots", side_effect=AssertionError("device")))
        self.enterContext(patch("photos_ui.fetch_clip", side_effect=AssertionError("media")))

    def run_query(self, owner, fn, done, fail):
        try:
            rows = fn()
        except SDArchiveError as exc:
            fail(str(exc))
        else:
            done(rows)

    def timeline(self):
        w = DayArchive(self.run_query, self.owner)
        self.layout.addWidget(w)
        w.configure(self.cam)
        self.owner.show()
        self.app.processEvents()
        return w

    def drain(self, dialog):
        deadline = time.monotonic() + 2
        while dialog.timer.isActive() and time.monotonic() < deadline:
            QTest.qWait(30)
        self.assertFalse(dialog.timer.isActive())

    def test_all_views_request_metadata_from_the_same_service_without_reading_a_password(self):
        timeline = self.timeline()
        self.assertIs(service_for(timeline), self.source)
        self.assertEqual(timeline.rows, self.clips)
        self.assertIn("Copia local", timeline.info.text())
        self.assertIn("parcial", timeline.info.text())

        gallery = PhotoGallery(timeline, self.cam, self.date)
        self.addCleanup(gallery.deleteLater)
        self.addCleanup(gallery.reject)
        gallery._task = lambda fn, done: done(fn(lambda: False))
        self.app.processEvents()
        self.assertIn("Copia local", gallery.status.text())
        self.assertEqual(gallery.rows, self.clips)
        gallery.source.setCurrentIndex(1)
        self.assertIn("Copia local", gallery.status.text())
        self.assertEqual(gallery.rows, [])

        dialog = _SDDialog(timeline, self.cam, self.date.toString("yyyy-MM-dd"))
        self.addCleanup(dialog.deleteLater)
        self.addCleanup(dialog.reject)
        dialog._load()
        self.drain(dialog)
        self.assertEqual(dialog.selected(), self.clips[0])
        self.assertIn("Copia local", dialog.status.text())

        self.assertEqual(
            [c.args[2] for c in self.source.get.call_args_list],
            ["clips", "people", "clips", "photos", "clips"],
        )
        self.assertTrue(all(not c.kwargs["force"] for c in self.source.get.call_args_list))

    def test_timeline_refresh_preserves_rows_during_failure_and_does_not_stop_playback(self):
        timeline = self.timeline()
        stop = QSignalSpy(timeline.stop_requested)
        jobs = []
        timeline._work = lambda *args: jobs.append(args)
        timeline.reload.click()
        self.assertEqual(timeline.rows, self.clips)
        self.assertEqual(stop.count(), 0)
        self.source.get.side_effect = SDArchiveError("Cámara sin conexión.")
        self.run_query(*jobs.pop())
        self.assertIn("Se conserva", timeline.info.text())
        self.assertEqual(self.source.get.call_args.kwargs["force"], True)
        self.assertEqual(timeline.rows, self.clips)
        timeline.date.setDate(self.date.addDays(-2))
        self.assertFalse(timeline.rows)

    def test_gallery_refresh_keeps_existing_list_until_new_results(self):
        gallery = PhotoGallery(self.owner, self.cam, self.date)
        self.addCleanup(gallery.deleteLater)
        self.addCleanup(gallery.reject)
        gallery._task = lambda fn, done: done(fn(lambda: False))
        self.app.processEvents()
        tasks = []
        gallery._task = lambda fn, done: tasks.append((fn, done))
        gallery.refresh.click()
        self.assertEqual(gallery.listing.count(), 1)
        self.clips.refresh_error = "La tarjeta no responde."
        fn, done = tasks.pop()
        done(fn(lambda: False))
        self.assertIn("No se pudo actualizar", gallery.status.text())
        self.assertTrue(self.source.get.call_args.kwargs["force"])
        self.assertEqual(gallery.listing.currentRow(), 0)
        gallery.day.setDate(self.date.addDays(-1))
        self.assertEqual(gallery.listing.count(), 0)

    def test_selector_keeps_previous_list_when_force_refresh_fails(self):
        dialog = _SDDialog(self.owner, self.cam, self.date.toString("yyyy-MM-dd"))
        self.addCleanup(dialog.deleteLater)
        self.addCleanup(dialog.reject)
        dialog._load()
        self.drain(dialog)
        self.source.get.side_effect = SDArchiveError("Sin conexión")
        dialog.reload.click()
        self.assertEqual(dialog.table.rowCount(), 1)
        self.drain(dialog)
        self.assertTrue(self.source.get.call_args.kwargs["force"])
        self.assertEqual(dialog.selected(), self.clips[0])
        self.assertIn("Se conserva", dialog.status.text())

    def test_note_never_echoes_external_error_details(self):
        self.clips.refresh_error = "fake sensitive detail"
        self.assertNotIn("sensitive", catalog_note(self.clips))
        self.clips.from_cache = False
        self.assertEqual(catalog_note(self.clips), "")
