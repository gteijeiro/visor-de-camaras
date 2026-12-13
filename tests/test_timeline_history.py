import os
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from datetime import datetime, timedelta
import unittest

from PySide6.QtWidgets import QApplication
from PySide6.QtTest import QSignalSpy
from sd_archive import SDClip
from timeline_history import DayArchive


class DayHistoryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.jobs = []
        self.panel = DayArchive(lambda *args: self.jobs.append(args))
        self.today = self.panel.date.date().toPython()
        self.start = datetime.combine(self.today, datetime.min.time()) + timedelta(hours=10)
        self.rows = [SDClip(self.start, self.start + timedelta(minutes=6), "Movimiento")]
        self.panel.configure({"id":"test", "kind":"local"})
        self.panel.show()
        self.app.processEvents()

    def tearDown(self):
        self.panel.shutdown()
        self.panel.close()
        self.panel.deleteLater()
        self.app.processEvents()

    def test_camera_and_day_staleness(self):
        self.assertEqual(len(self.jobs), 1)
        previous = self.jobs[0]
        self.panel.date.setDate(self.panel.date.date().addDays(-1))
        previous[2](self.rows)
        self.assertEqual(self.panel.rows, [])
        self.assertEqual(len(self.jobs), 2)
        self.jobs[1][2]([])
        self.assertEqual(len(self.jobs), 3)
        self.jobs[2][3]("El equipo no admite esta búsqueda.")
        self.assertIn("Sin grabaciones", self.panel.info.text())
        self.assertIn("no disponibles", self.panel.info.text())

    def test_play_from_clicked_second_and_snap_unrecorded_selection_forward(self):
        self.jobs[0][2](self.rows)
        sent = QSignalSpy(self.panel.play_requested)
        stop = QSignalSpy(self.panel.stop_requested)
        moment = self.start + timedelta(seconds=17)
        self.panel.track.selection_changed.emit(0, moment)
        self.assertEqual(sent.count(), 0)
        self.panel._play_pending()
        self.assertEqual(sent.at(0), [moment, moment + timedelta(seconds=12)])
        self.panel.track.selection_changed.emit(0, moment + timedelta(seconds=1))
        self.panel.track.selection_changed.emit(-1, self.start - timedelta(seconds=1))
        self.panel._play_pending()
        self.assertEqual(sent.count(), 2)
        self.assertEqual(sent.at(1), [self.start, self.start + timedelta(seconds=12)])
        self.assertEqual(stop.count(), 3)
        self.assertEqual(self.panel.next_span(moment), (moment, moment + timedelta(seconds=12)))
        self.assertIsNone(self.panel.next_span(self.rows[0].end))
        self.panel.rows.append(SDClip(self.rows[0].end, self.rows[0].end + timedelta(seconds=15), "Normal"))
        self.assertEqual(self.panel.next_span(self.rows[0].end), (self.rows[1].start, self.rows[1].end))

    def test_gaps_overlap_and_last_clip_of_day(self):
        s = self.start
        rows = self.panel.rows = [
            SDClip(s + timedelta(minutes=1), s + timedelta(minutes=2), "Movimiento"),
            SDClip(s, s + timedelta(seconds=15), "Continua"),
            SDClip(s + timedelta(seconds=3), s + timedelta(seconds=10), "Continua"),
        ]
        self.assertEqual(self.panel.next_span(s + timedelta(seconds=10)),
                         (s + timedelta(seconds=10), rows[1].end))
        self.assertEqual(self.panel.next_span(rows[1].end),
                         (rows[0].start, rows[0].start + timedelta(seconds=12)))
        self.assertIsNone(self.panel.next_span(rows[0].end))
        midnight = s.replace(hour=0) + timedelta(days=1)
        self.panel.rows.append(SDClip(midnight - timedelta(seconds=3), midnight + timedelta(minutes=4), "Continua"))
        self.assertEqual(self.panel.next_span(midnight - timedelta(seconds=2)),
                         (midnight - timedelta(seconds=2), midnight))
        self.assertIsNone(self.panel.next_span(midnight))

    def test_click_after_last_available_video_stops_instead_of_restarting(self):
        self.panel.rows = self.rows
        play = QSignalSpy(self.panel.play_requested)
        notice = QSignalSpy(self.panel.notice)
        self.panel._select(-1, self.rows[0].end + timedelta(seconds=20))
        self.panel._play_pending()
        self.assertEqual(play.count(), 0)
        self.assertIn("No queda", notice.at(0)[0])

    def test_absorb_short_tail_without_reading_past_cataloged_end(self):
        s = self.start
        clip = SDClip(s, s + timedelta(seconds=15), "Continua")
        self.panel.rows = [clip]
        play = QSignalSpy(self.panel.play_requested)
        self.panel._select(0, s)
        self.panel._play_pending()
        self.assertEqual(play.at(0), [s, clip.end])
        self.assertEqual(self.panel.next_span(s), (s, clip.end))
        self.panel.rows = [SDClip(s, s + timedelta(seconds=17), "Continua")]
        self.assertEqual(self.panel.next_span(s), (s, s + timedelta(seconds=12)))

    def test_initial_selection_stays_short_and_fast_prefetch_respects_file_and_day_boundaries(self):
        s = self.start
        file_end = s + timedelta(seconds=75)
        self.panel.rows = [SDClip(s, file_end, "Continua")]
        play = QSignalSpy(self.panel.play_requested)
        self.panel._select(-1, s - timedelta(seconds=5))  # jump from a gap
        self.panel._play_pending()
        self.assertEqual(play.at(0), [s, s + timedelta(seconds=12)])
        for rate in (2, 4):
            with self.subTest(rate=rate):
                cut = s + timedelta(seconds=12 * rate)
                self.assertEqual(self.panel.next_span(s, rate), (s, cut))
                last_cut = file_end - timedelta(seconds=12 * rate + 3)
                self.assertEqual(self.panel.next_span(last_cut, rate), (last_cut, file_end))
        midnight = datetime.combine(self.today + timedelta(days=1), datetime.min.time())
        before = midnight - timedelta(seconds=14)
        self.panel.rows = [SDClip(before, midnight + timedelta(minutes=2), "Continua")]
        self.panel._select(0, before)
        self.panel._play_pending()
        self.assertEqual(play.at(play.count() - 1), [before, midnight])
        self.assertEqual(self.panel.next_span(before, 4), (before, midnight))
