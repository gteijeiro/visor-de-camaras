from datetime import date, datetime, timedelta
import os
from types import SimpleNamespace
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import QDate, QPoint, QPointF, Qt
from PySide6.QtGui import QWheelEvent, QPalette
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
from sd_archive import SDClip, SDClips
from sd_timeline import SDTimeline


BASE = datetime(2026, 1, 2)


def at(seconds):
    return BASE + timedelta(seconds=seconds)


def clip(start, end, kind="Continua"):
    return SDClip(at(start), at(end), kind)


class DayTimelineTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.widget = w = SDTimeline()
        w.resize(800, 160)
        w.show()
        self.app.processEvents()
        self.log = []
        w.selection_changed.connect(lambda idx, when: self.log.append((idx, when)))

    def tearDown(self):
        self.widget.close()
        self.widget.deleteLater()

    def click_second(self, second):
        canvas = self.widget.canvas
        x = round(canvas._pixel(second))
        QTest.mouseClick(canvas, Qt.MouseButton.LeftButton, pos=QPoint(x, 18))
        return self.log[-1]

    def test_click_reports_recorded_or_gap_at_actual_click_time(self):
        w = self.widget
        w.set_day("2026-01-02", [clip(15 * 3600, 18 * 3600), clip(10 * 3600, 12 * 3600)])
        idx, moment = self.click_second(11 * 3600)
        self.assertEqual(idx, 1)
        self.assertTrue(at(10 * 3600) < moment < at(12 * 3600))
        idx, gap = self.click_second(14 * 3600)
        self.assertEqual(idx, -1)
        self.assertTrue(at(12 * 3600) < gap < at(15 * 3600))
        self.assertIn("no figura ningún tramo", w.detail.text())
        self.assertEqual(len(self.log), 2)
        self.assertIn("24:00", w.scale_label.text())

    def test_keyboard_navigates_original_row_indices_and_clipped_day(self):
        w = self.widget
        w.set_day(
            QDate(2026, 1, 2),
            [clip(86380, 86420), clip(-540, 120), clip(120, 240), clip(100000, 100200)],
        )
        for key in [
            Qt.Key.Key_Home,
            Qt.Key.Key_Right,
            Qt.Key.Key_Right,
            Qt.Key.Key_End,
            Qt.Key.Key_Left,
        ]:
            QTest.keyClick(w.canvas, key)
        self.assertEqual(
            self.log, [(1, at(0)), (2, at(120)), (0, at(86380)), (0, at(86399)), (2, at(120))]
        )
        w.set_selected(1)
        self.assertEqual(len(self.log), 5)
        w._choose(120)
        self.assertEqual(self.log[-1], (2, at(120)))
        self.assertEqual(w._runs, [(0, 240), (86380, 86400)])

    def test_clock_follows_replay_across_a_gap_without_starting_another_fetch(self):
        w = self.widget
        w.set_day(BASE.date(), [clip(3600, 3700), clip(28000, 29000)])
        w.set_selected(0)
        for _ in range(6):
            w.more_button.click()
        w.set_cursor(at(3620))
        w.set_cursor(at(28000))
        self.assertLessEqual(w._origin, 28000)
        self.assertLess(28000, w._origin + w._width)
        self.assertIn("07:46:40", w.play_clock.text())
        self.assertEqual(self.log, [])
        w.set_cursor(None)
        self.assertEqual(w.play_clock.text(), "")

    def test_sync_playhead_and_zoom_do_not_select_or_follow_after_manual_pan(self):
        w = self.widget
        w.set_day(BASE.date(), [clip(3600, 7200), clip(80000, 80100)])
        w.set_selected(0)
        for _ in range(6):
            w.more_button.click()
        w.next_button.click()
        before = (w._origin, w._width, w._index, w._second)
        w.set_cursor(at(82000))
        self.assertEqual(before, (w._origin, w._width, w._index, w._second))
        self.assertEqual(w._cursor, 82000)
        self.assertEqual(self.log, [])
        # Render out-of-view playhead safely in the current zoom.
        self.assertFalse(w.canvas.grab().isNull())
        w.set_cursor(None)
        self.assertIsNone(w._cursor)
        w.show_day()
        self.assertEqual((w._origin, w._width), (0, 86400))
        w.set_day(date(2026, 1, 3), [])
        self.assertIsNone(w._cursor)
        self.assertEqual(w._index, -1)
        self.assertEqual(self.log, [])

    def test_person_overlays_and_motion_never_create_recordings(self):
        w = self.widget
        w.set_day(
            BASE, [clip(0, 5, "Movimiento"), clip(10, 15, "Analítica"), clip(20, 25, "Sin persona")]
        )
        self.assertFalse(w._people)
        self.assertIn("Movimiento", w.detail.text())
        self.assertNotIn("Persona ·", w.detail.text())
        w.more_button.click()
        before = (w._origin, w._width, w._index)
        w.set_person_events(
            [
                SimpleNamespace(start=at(3600), end=at(5400), source="recording"),
                SimpleNamespace(start=at(3601), end=at(3603), source="snapshot"),
                SimpleNamespace(start=at(-1), end=at(2), source="snapshot"),
                SimpleNamespace(start=at(200), end=at(220), source="motion"),
            ]
        )
        self.assertEqual(w._people, [(3600, 5400)])
        self.assertEqual(w._points, [3601])
        self.assertEqual(before, (w._origin, w._width, w._index))
        self.assertIn("dentro del tramo", w.detail.text())
        self.assertIn("hora de la captura", w.detail.text())
        self.assertEqual(self.log, [])
        w._choose(3601)
        self.assertEqual(self.log[-1], (-1, at(3601)))
        self.assertFalse(w.canvas.grab().isNull())
        w.set_day(BASE, [])
        self.assertEqual((w._people, w._points, w._movement), ([], [], []))

    def test_many_clips_scale_keyboard_and_wheel(self):
        w = self.widget
        rows = SDClips([clip(s, s + 60) for s in reversed(range(0, 86400, 60))], True)
        w.set_day(BASE, rows)
        self.assertEqual(w._runs, [(0, 86400)])
        w.set_selected(570)
        QTest.keyClick(w.canvas, Qt.Key.Key_Right)
        self.assertEqual(self.log[-1][0], 569)
        self.assertIn("parcial", w.detail.text())
        for _ in range(15):
            w.more_button.click()
        self.assertEqual(w._width, 60)
        self.assertFalse(w.more_button.isEnabled())
        pos = QPointF(w.canvas.width() / 2, 18)

        def wheel(pixels, angle, mods=Qt.KeyboardModifier.NoModifier):
            event = QWheelEvent(
                pos,
                pos,
                pixels,
                angle,
                Qt.MouseButton.NoButton,
                mods,
                Qt.ScrollPhase.ScrollUpdate,
                False,
            )
            QApplication.sendEvent(w.canvas, event)

        old = w._origin
        wheel(QPoint(-50, 0), QPoint())
        self.assertGreater(w._origin, old)
        wheel(QPoint(), QPoint(0, -120), Qt.KeyboardModifier.ControlModifier)
        self.assertGreater(w._width, 60)
        self.assertEqual(len(self.log), 1)

    def test_drag_previews_only_and_emits_one_exact_selection_on_release(self):
        w = self.widget
        w.set_day(BASE, [clip(0, 86400)])
        canvas = w.canvas

        def point(second):
            return QPoint(round(canvas._pixel(second)), 18)

        QTest.mouseMove(canvas, point(3600))
        self.assertTrue(w.pointer_time.text())
        self.assertEqual(self.log, [])
        QTest.mousePress(canvas, Qt.MouseButton.LeftButton, pos=point(7200))
        for sec in [10800, 14400, 21600]:
            p = point(sec)
            QTest.mouseMove(canvas, p)
            self.assertEqual(
                w.pointer_time.text(), at(canvas._second_at(p.x())).strftime("%H:%M:%S")
            )
        self.assertEqual(self.log, [])
        self.assertEqual(w._index, -1)
        last = point(21945)
        QTest.mouseRelease(canvas, Qt.MouseButton.LeftButton, pos=last)
        self.assertEqual(self.log, [(0, at(canvas._second_at(last.x())))])
        QTest.mousePress(canvas, Qt.MouseButton.LeftButton, pos=point(30000))
        QTest.keyClick(canvas, Qt.Key.Key_Escape)
        QTest.mouseRelease(canvas, Qt.MouseButton.LeftButton, pos=point(35000))
        self.assertEqual(len(self.log), 1)

    def test_color_and_shape_contrast_in_actual_visor_theme(self):
        from viewer_theme import STYLE

        w = self.widget
        w.setStyleSheet(STYLE)
        w.set_day(BASE, [clip(0, 86400, "Movimiento")])
        w.set_person_events([SimpleNamespace(start=at(1000), end=at(70000), source="recording")])
        self.app.processEvents()

        def luminance(color):
            vals = [color.redF(), color.greenF(), color.blueF()]

            def linear(v):
                return v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4

            return sum(c * linear(v) for c, v in zip((0.2126, 0.7152, 0.0722), vals))

        bg = w.detail.palette().color(QPalette.ColorRole.Window)
        fg = w.detail.palette().color(QPalette.ColorRole.WindowText)
        self.assertGreater((luminance(fg) + 0.05) / (luminance(bg) + 0.05), 4.5)
        canvas = w.canvas
        x = round(canvas._pixel(36000))
        pix = canvas.grab()
        image, dpr = pix.toImage(), pix.devicePixelRatioF()
        colors = [image.pixelColor(round(x * dpr), round(y * dpr)) for y in (4, 17, 27)]
        self.assertEqual(len({color.rgb() for color in colors}), 3)
        for color in colors:
            self.assertGreater((luminance(color) + 0.05) / (luminance(bg) + 0.05), 3)
