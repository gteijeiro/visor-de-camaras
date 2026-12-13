import itertools
import unittest

from monitor_layout import fullscreen_rects


WIDE = 16 / 9
TALL = 9 / 16


def area(cell, ratio=WIDE, header=26):
    _, _, w, h = cell
    scale = min(w / ratio, max(0, h - header))
    return ratio * scale**2


class MonitorLayoutTests(unittest.TestCase):
    def test_single_unknown_and_empty(self):
        self.assertEqual(fullscreen_rects(301, 199, []), [])
        self.assertEqual(fullscreen_rects(301, 199, [None]), [(0, 0, 301, 199)])
        self.assertEqual(
            fullscreen_rects(801, 599, [None, (0, 100), float("nan"), float("inf")]),
            fullscreen_rects(801, 599, [(1920, 1080), WIDE, WIDE, WIDE]),
        )
        with self.assertRaises(ValueError):
            fullscreen_rects(301, 199, [WIDE] * 5)

    def test_integer_bounds_no_overlap_and_full_coverage_without_gaps(self):
        for w, h, n, gap in itertools.product(
            (0, 1, 3, 141, 511), (0, 2, 5, 107), range(1, 5), (0, 7, 40)
        ):
            with self.subTest(w=w, h=h, n=n, gap=gap):
                cells = fullscreen_rects(w, h, ([TALL, None, (4, 3), WIDE])[:n], gap=gap)
                self.assertEqual(len(cells), n)
                for x, y, cw, ch in cells:
                    self.assertTrue(all(type(v) is int for v in (x, y, cw, ch)))
                    self.assertTrue(0 <= x <= x + cw <= w and 0 <= y <= y + ch <= h)
                for (x, y, cw, ch), (xx, yy, ww, hh) in itertools.combinations(cells, 2):
                    dx = min(x + cw, xx + ww) - max(x, xx)
                    dy = min(y + ch, yy + hh) - max(y, yy)
                    self.assertFalse(dx > 0 and dy > 0)
                if gap == 0:
                    self.assertEqual(sum(cw * ch for _, _, cw, ch in cells), w * h)
        self.assertEqual(fullscreen_rects(1, 3, [WIDE] * 3), [(0, i, 1, 1) for i in range(3)])

    def test_two_cameras_use_actual_video_area_and_reserve_header(self):
        for w, h, stacked in ((1512, 982, True), (1920, 1080, False), (1080, 1920, True)):
            a, b = fullscreen_rects(w, h, [WIDE, WIDE])
            with self.subTest(w=w):
                if stacked:
                    self.assertEqual((a[2], b[2], b[0], b[1]), (w, w, 0, a[3] + 4))
                    alt = [(0, 0, (w - 4) // 2, h)] * 2
                else:
                    self.assertEqual((a[3], b[3], b[0], b[1]), (h, h, a[2] + 4, 0))
                    alt = [(0, 0, w, (h - 4) // 2)] * 2
                self.assertGreater(sum(map(area, (a, b))), sum(map(area, alt)))
        # These two orientations are close enough that two title bars change the winner.
        self.assertEqual(fullscreen_rects(1700, 1000, [WIDE] * 2, header=0)[0][2], 1700)
        self.assertEqual(fullscreen_rects(1700, 1000, [WIDE] * 2, header=26)[0][3], 1000)

    def test_three_cameras_use_whole_screen_with_first_cell_largest(self):
        for w, h, hero_top in [(1512, 982, True), (1920, 1080, False), (3440, 1440, False)]:
            main, a, b = cells = fullscreen_rects(w, h, [WIDE] * 3)
            with self.subTest(w=w):
                self.assertEqual(main[:2], (0, 0))
                if hero_top:
                    self.assertEqual(main[2], w)
                    self.assertEqual(a[:2], (0, main[3] + 4))
                    self.assertEqual(b[:2], (a[2] + 4, a[1]))
                    self.assertGreaterEqual(a[3], (h - 4) * 0.32)
                    gaps = 4 * (w + a[3])
                else:
                    self.assertEqual(main[3], h)
                    self.assertEqual(a[:2], (main[2] + 4, 0))
                    self.assertEqual(b[:2], (a[0], a[3] + 4))
                    self.assertGreaterEqual(a[2], (w - 4) * 0.32)
                    gaps = 4 * (h + a[2])
                self.assertEqual((b[0] + b[2], b[1] + b[3]), (w, h))
                self.assertEqual(sum(cw * ch for _, _, cw, ch in cells), w * h - gaps)
                self.assertGreater(area(main), max(area(a), area(b)))
                self.assertGreater(min(area(a), area(b)), area(main) * 0.25)
                old_quarter = (0, 0, (w - 4) // 2, (h - 4) // 2)
                self.assertGreater(sum(map(area, cells)), 3 * area(old_quarter) * 1.05)

    def test_three_respond_to_lenses_and_keep_given_order(self):
        w, h = 1512, 982
        a, b, c = fullscreen_rects(w, h, [TALL, WIDE, WIDE])
        self.assertEqual(a[3], h)
        self.assertEqual(b[0], c[0])
        self.assertLess(b[1], c[1])
        a, b, c = fullscreen_rects(w, h, [WIDE, TALL, WIDE])
        self.assertEqual(a[2], w)
        self.assertLess(b[2], c[2])
        a, b, c = fullscreen_rects(w, h, [WIDE, WIDE, TALL])
        self.assertGreater(b[2], c[2])

    def test_three_in_a_line_only_on_extreme_screens_when_useful(self):
        for w, h in [(1080, 1920), (7680, 1080)]:
            main, b, c = cells = fullscreen_rects(w, h, [WIDE] * 3)
            axis = 1 if h > w else 0
            self.assertTrue(all(rect[3 - axis] == (w if axis else h) for rect in cells))
            self.assertGreater(main[2 + axis], b[2 + axis])
            self.assertEqual(b[axis] + b[2 + axis] + 4, c[axis])
            self.assertGreater(min(map(area, cells)), max(map(area, cells)) * 0.85)
        # In portrait the T is retained for portrait cameras when it fits better.
        self.assertEqual(fullscreen_rects(1080, 1920, [TALL] * 3)[0][3], 1920)

    def test_four_default_to_row_major_grid_or_one_line_on_extreme_screens(self):
        a, b, c, d = fullscreen_rects(1512, 982, [WIDE] * 4)
        self.assertEqual((a[:2], b[:2], c[:2], d[:2]), ((0, 0), (758, 0), (0, 493), (758, 493)))
        self.assertTrue(all(r[2] == 1080 for r in fullscreen_rects(1080, 1920, [WIDE] * 4)))
        self.assertTrue(all(r[3] == 1080 for r in fullscreen_rects(7680, 1080, [WIDE] * 4)))
