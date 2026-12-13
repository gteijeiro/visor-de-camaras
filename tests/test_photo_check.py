from contextlib import ExitStack
from datetime import date, datetime, timedelta
from pathlib import Path
import os
import tempfile
import unittest
from unittest.mock import patch

import photo_check as check
from sd_archive import ClipLease, SDArchiveError, SDClip, SDClips


DAY = date(2026, 12, 4)
START = datetime(2026, 12, 4, 10)
CAM = {"id": "fixture-private", "kind": "local"}


def clip(kind="Movimiento", start=START, length=50):
    return SDClip(start, start + timedelta(seconds=length), kind)


def fixture(valid=True):
    tmp = tempfile.TemporaryDirectory()
    filename = Path(tmp.name) / "clip.dav"
    filename.write_bytes(
        b"YUV4MPEG2 W16 H16 F25:1 Ip A1:1 C420jpeg\n"
        + (b"FRAME\n" + bytes([96]) * 256 + bytes([128]) * 128) * 12
        if valid
        else b"unrecognized test data"
    )
    return ClipLease(tmp, filename)


class CheckEventPreviewTests(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.source = self.stack.enter_context(
            patch("sd_check._source", return_value=(CAM, "fixture-key"))
        )
        self.rows = self.stack.enter_context(patch("sd_archive.list_day", return_value=SDClips([])))
        self.fetch = self.stack.enter_context(patch("sd_archive.fetch_clip"))
        self.stack.enter_context(patch("sd_archive.fetch_snapshot", side_effect=AssertionError))
        self.stack.enter_context(patch("sd_archive.list_snapshots", side_effect=AssertionError))

    def test_invalid_dates_and_access(self):
        self.assertEqual(
            check.check_event_preview("0", "non-date"),
            {"estado": "entrada_invalida", "cuadro": False},
        )
        self.source.assert_not_called()
        with patch("sd_check._application"):
            self.source.return_value = CAM, None
            self.assertEqual(
                check.check_event_preview("1"),
                {"estado": "sin_acceso", "cuadro": False},
            )
            self.rows.assert_not_called()

    def test_catalog_limits_requested_day_time_and_eligibility(self):
        start = START.replace(hour=0)
        self.assertEqual(
            check.event_preview_span(clip(start=start - timedelta(seconds=3), length=5), DAY),
            (start, start + timedelta(seconds=2)),
        )
        end = start + timedelta(days=1)
        self.assertEqual(
            check.event_preview_span(clip(start=end - timedelta(seconds=2)), DAY),
            (end - timedelta(seconds=2), end),
        )
        self.assertIsNone(check.event_preview_span(clip(kind="Continua"), DAY))
        with patch("sd_check._application"):
            for rows, expected in (
                (SDClips([clip("Continua")]), "sin_eventos"),
                (SDClips([], truncated=True), "catalogo_parcial"),
            ):
                self.rows.return_value = rows
                self.assertEqual(
                    check.check_event_preview("2", DAY.isoformat()),
                    {"estado": expected, "cuadro": False},
                )
            self.rows.return_value = SDClips([clip()])
            result = check.check_event_preview("2", "2026-12-04T11:00:00")
            self.assertEqual(result, {"estado": "sin_eventos", "cuadro": False})
            self.rows.side_effect = SDArchiveError("sensitive/filename", code="auth")
            self.assertEqual(
                check.check_event_preview("2"),
                {"estado": "acceso_rechazado", "cuadro": False},
            )
        self.fetch.assert_not_called()

    def test_fetches_once_in_gallery_order_verifies_real_frame_and_cleans_up(self):
        try:
            from PySide6.QtWidgets import QApplication
        except ImportError:
            self.skipTest("Falta Qt para la prueba de decodificación.")
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        self.app = QApplication.instance() or QApplication([])
        self.rows.return_value = SDClips(
            [clip("Continua"), clip("Movimiento"), clip("Alarma", length=20)]
        )
        for valid, stamp in ((True, None), (False, START + timedelta(seconds=48))):
            with self.subTest(valid=valid):
                lease = fixture(valid)
                self.addCleanup(lease.close)
                self.fetch.return_value = lease
                start = stamp or START
                result = check.check_event_preview(
                    "1", stamp.isoformat() if stamp else DAY.isoformat()
                )
                self.assertEqual(
                    result,
                    {
                        "estado": "verificado" if valid else "sin_cuadro",
                        "cuadro": valid,
                    },
                )
                self.fetch.assert_called_once_with(
                    CAM,
                    "fixture-key",
                    start,
                    min(START + timedelta(seconds=50), start + timedelta(seconds=6)),
                )
                self.fetch.reset_mock()
                self.assertFalse(lease.path.parent.exists())
