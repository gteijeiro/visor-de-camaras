from contextlib import nullcontext
from datetime import date, datetime, timedelta
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import sd_check as s


class CheckTests(unittest.TestCase):
    def test_events_summary_has_only_allowlisted_categories_and_counts(self):
        from sd_archive import PersonMark, PersonMarks, SDClip, SDClips

        start = datetime(2026, 12, 2, 8, 23)
        clips = SDClips([SDClip(start, start, "Movimiento"), SDClip(start, start, "private-kind")])
        marks = PersonMarks(
            [PersonMark(start, start, "snapshot"), PersonMark(start, start + timedelta(hours=1), "recording")],
            truncated=True,
        )
        with (
            patch("sd_check._application"),
            patch("sd_check._quiet_native", return_value=nullcontext()),
            patch("sd_check._source", return_value=({"id": "private-serial"}, "private-password")),
            patch("sd_archive.list_day", return_value=clips),
            patch("sd_archive.list_person_events", return_value=marks),
            patch("sd_archive.fetch_clip") as fetch,
        ):
            out = s.check_events("1", "2026-12-02")
        self.assertEqual(out["estado"], "parcial")
        self.assertEqual(out["catalogo"]["por_tipo"], {"Movimiento": 1, "Grabación": 1})
        self.assertEqual(out["personas"], {
            "estado": "parcial", "tramos_con_marca": 1, "capturas_con_marca": 1, "parcial": True,
        })
        self.assertNotIn("private", json.dumps(out))
        self.assertNotIn("2026", json.dumps(out))
        fetch.assert_not_called()

    def test_events_empty_unsupported_error_are_distinct_and_no_second_login_on_denial(self):
        from sd_archive import PersonMarks, SDArchiveError, SDClips

        with (
            patch("sd_check._application"),
            patch("sd_check._quiet_native", return_value=nullcontext()),
            patch("sd_check._source", return_value=({"id": "private-serial"}, "private-password")),
            patch("sd_archive.list_day", return_value=SDClips([])) as catalog,
            patch("sd_archive.list_person_events", return_value=PersonMarks([])) as people,
        ):
            self.assertEqual(s.check_events("2")["personas"]["estado"], "sin_eventos")
            people.side_effect = SDArchiveError("private-device", code="unsupported", sdk_status=0x80000001)
            result = s.check_events("2")
            self.assertEqual(result["personas"]["estado"], "no_admitido")
            self.assertEqual(result["personas"]["code"], "unsupported")
            self.assertEqual(result["personas"]["sdk_status"], 0x80000001)
            self.assertNotIn("tramos_con_marca", result["personas"])
            people.side_effect = SDArchiveError("private-device", code="connect", sdk_status="private-detail")
            result = s.check_events("2")
            self.assertEqual(result["personas"]["estado"], "error")
            self.assertEqual(result["personas"]["code"], "connect")
            self.assertNotIn("sdk_status", result["personas"])
            self.assertNotIn("private", json.dumps(result))
            people.side_effect = SDArchiveError("private-device", code="private-detail")
            self.assertEqual(s.check_events("2")["personas"]["code"], "internal")
            people.reset_mock()
            catalog.side_effect = SDArchiveError("private-device", code="auth", sdk_status=0)
            result = s.check_events("2")
            self.assertEqual(result["personas"]["estado"], "no_consultado")
            self.assertEqual(result["catalogo"]["code"], "auth")
            self.assertEqual(result["catalogo"]["sdk_status"], 0)
            people.assert_not_called()
            self.assertNotIn("private", json.dumps(result))

    def test_invalid_inputs_never_read_the_camera(self):
        with patch("sd_check._source") as source:
            for index, stamp in (("0", ""), ("2.5", ""), ("9999", ""), ("2", "wrong")):
                with self.subTest(index=index, stamp=stamp):
                    self.assertEqual(s.check_sd(index, stamp)["estado"], "error")
            source.assert_not_called()
        self.assertEqual(s._parse("23", "2026-12-02"), (22, date(2026, 12, 2), None))
        self.assertEqual(s._parse("1", "2026-12-02T10:00:00"), s._parse("1", "2026-12-02 10:00:00"))

    def test_probe_stays_inside_selected_clip_and_day(self):
        a = datetime(2026, 12, 2, 8)
        b = a + timedelta(seconds=61)
        first = SimpleNamespace(start=a, end=b)
        night = a.replace(hour=23, minute=59, second=55)
        second = SimpleNamespace(start=night, end=night + timedelta(seconds=20))
        rows = [second, first]
        self.assertEqual(
            s._span(rows, a.date(), a + timedelta(seconds=60)), (b - timedelta(seconds=10), b)
        )
        self.assertEqual(s._span(rows, a.date(), None), (night, night + timedelta(seconds=5)))
        self.assertEqual(s._span(rows, a.date() - timedelta(days=1), None), None)
        self.assertEqual(
            s._span(rows, a.date(), a - timedelta(hours=1)), (a, a + timedelta(seconds=10))
        )

    def _run(self, rows, verify, decoder_result=(2, 320, 240), fail=None):
        cam = {"id": "private-id", "name": "Private room"}
        lease = Mock()
        lease.path = Path("/sensitive/example/clip.dav")
        session = Mock()
        session.__enter__ = Mock(return_value=lease)
        session.__exit__ = Mock(return_value=False)
        with (
            patch("sd_check._application"),
            patch("sd_check._quiet_native", return_value=nullcontext()),
            patch("sd_check._source", return_value=(cam, "sensitive-password")),
            patch("sd_archive.list_day", return_value=rows) as listing,
            patch("sd_archive.fetch_clip", return_value=session) as fetch,
            patch("sd_check._decode", return_value=decoder_result, side_effect=fail) as decoder,
        ):
            result = s.check_sd("1", "2026-12-02T08:00:03", verify=verify)
            listing.assert_called_once_with(cam, "sensitive-password", date(2026, 12, 2))
            for secret in ("private-id", "Private room", "sensitive", ".dav", "08:00:03"):
                self.assertNotIn(secret, json.dumps(result))
            return result, fetch, decoder, session

    def test_catalog_does_not_request_video_and_keeps_truncation(self):
        class Rows(list):
            truncated = True

        result, fetch, decoder, _ = self._run(Rows([object()]), False)
        self.assertEqual(result, {"estado": "catálogo", "grabaciones": 1, "parcial": True})
        fetch.assert_not_called()
        decoder.assert_not_called()
        result, fetch, _, _ = self._run([], True)
        self.assertEqual(result["estado"], "sin_grabaciones")
        fetch.assert_not_called()

    def test_verification_requires_two_frames_and_releases_the_lease(self):
        clip = SimpleNamespace(start=datetime(2026, 12, 2, 8), end=datetime(2026, 12, 2, 9))
        for count in range(3):
            with self.subTest(count=count):
                result, fetch, decoder, session = self._run([clip], True, (count, 16, 16))
                self.assertEqual(result["verificado"], count == 2)
                self.assertEqual(result["cuadros"], count)
                self.assertEqual(result.get("ancho"), 16 if count else None)
                self.assertEqual(fetch.call_args.args[-1] - fetch.call_args.args[-2], timedelta(seconds=10))
                decoder.assert_called_once()
                session.__exit__.assert_called_once()
        result, _, _, session = self._run([clip], True, fail=RuntimeError("sensitive/path.dav"))
        self.assertEqual((result["estado"], result["fase"]), ("error", "reproducción"))
        session.__exit__.assert_called_once()

    def test_native_qt_video_sink_decodes_frames_without_window(self):
        try:
            import PySide6  # noqa: F401
        except ImportError:
            self.skipTest("PySide6 no está instalado en este intérprete.")
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication

        _app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "clip.dav"
            # Small, synthetic YUV4MPEG2. The suffix matches the temporary camera file.
            path.write_bytes(
                b"YUV4MPEG2 W16 H16 F25:1 Ip A1:1 C420jpeg\n"
                + (b"FRAME\n" + bytes([96]) * 256 + bytes([128]) * 128) * 12
            )
            with s._quiet_native():
                self.assertEqual(s._decode(path, 5000), (2, 16, 16))
