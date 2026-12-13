"""Offline rendering tests for public synthetic consent links."""

import unittest

from qr_login import qr_image
from qrcodegen import QrCode


class QrImageTest(unittest.TestCase):
    url = "https://open.imoulife.com/authorize?project=sample%20label&lang=es"

    def test_pixels_preserve_matrix_and_quiet_zone_with_uneven_fit(self):
        size = 299
        image = qr_image(self.url, size)
        self.assertEqual(image.width(), size)
        self.assertEqual(image.height(), size)
        code = QrCode.encode_text(self.url, QrCode.Ecc.MEDIUM)
        width = code.get_size()
        pitch = size // (width + 8)
        margin = (size - width * pitch) // 2
        self.assertGreaterEqual(margin, 4 * pitch)
        for i in range(size):
            for x, y in [(i, margin - 1), (margin - 1, i), (size - margin, i), (i, size - margin)]:
                self.assertEqual(image.pixelColor(x, y).name(), "#ffffff")
        for y in range(width):
            for x in range(width):
                expected = "#000000" if code.get_module(x, y) else "#ffffff"
                self.assertEqual(
                    image.pixelColor(margin + x * pitch, margin + y * pitch).name(), expected
                )
                self.assertEqual(
                    image.pixelColor(
                        margin + (x + 1) * pitch - 1, margin + (y + 1) * pitch - 1
                    ).name(),
                    expected,
                )

    def test_reject_untrusted_or_oversized_links(self):
        for value in [
            "https://imoulife.com.example.org/",
            "http://imoulife.com/path",
            "https://user:password@imoulife.com/",
            "https://imoulife.com/" + "x" * 4500,
        ]:
            with self.subTest(value=value[:20]), self.assertRaises(ValueError):
                qr_image(value)

    def test_clamp_requested_allocations(self):
        for size in [0, 10000]:
            with self.subTest(size=size), self.assertRaises(ValueError):
                qr_image(self.url, size)
