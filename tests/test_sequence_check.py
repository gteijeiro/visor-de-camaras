"""Synthetic catalog and local Qt file checks; no Keychain, device connection or camera video."""

from datetime import datetime, timedelta
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from sequence_check import _Audit, _Plan, _plan, check_sequence
from sd_archive import SDClip, SDClips


class SequenceCheckTests(unittest.TestCase):
    base = datetime(2026, 1, 2, 12)

    def t(self, n):
        return self.base + timedelta(seconds=n)

    def clips(self, *pairs, partial=False):
        return SDClips(
            [SDClip(self.t(a), self.t(b), "Grabación") for a, b in pairs], partial
        )

    def test_plan_uses_real_gap_after_union_and_actual_neighbors(self):
        rows = self.clips((65, 120), (0, 53), (18, 26), (4, 65), (150, 173))
        plan = _plan(rows, self.base.date())
        self.assertEqual(
            plan, _Plan(self.t(105), (self.t(120), self.t(150), self.t(173)))
        )
        self.assertIsNone(_plan(self.clips((0, 10), (15, 30)), self.base.date()))
        self.assertIsNone(
            _plan(self.clips((0, 20), (30, 50), partial=True), self.base.date())
        )
        self.assertIsNone(_plan(rows, self.base.date(), self.t(140)))
        self.assertEqual(_plan(rows, self.base.date(), self.t(37)), _Plan(self.t(37)))
        later = self.clips((0, 60), (75, 90), (115, 137))
        self.assertEqual(
            _plan(later, self.base.date()),
            _Plan(self.t(75), (self.t(90), self.t(115), self.t(137))),
        )
        self.assertIsNone(_plan(self.clips((0, 60), (75, 91)), self.base.date()))

    def test_does_not_pass_only_on_handoff_or_on_preceding_frames(self):
        plan = _Plan(self.t(5), (self.t(20), self.t(80), self.t(120)))
        audit = _Audit(plan, selected=1, eof_signals=2)
        for a, b in ((5, 17), (17, 20), (80, 92)):
            seg = audit.segment((self.t(a), self.t(b), True))
            seg.playing = True
            seg.frames = 3
            seg.eof = a != 80
        self.assertTrue(audit.passes())
        seg.frames = 1
        self.assertFalse(audit.passes())
        seg.frames = 20
        seg.playing = False
        self.assertFalse(audit.passes())
        seg.playing = True
        audit.selected = 2
        self.assertFalse(audit.passes())
        audit.selected = 1
        audit.segments[0].eof = False
        self.assertFalse(audit.passes())
        audit.segments[0].eof = True
        audit.eof_signals = 1
        self.assertFalse(audit.passes())
        self.assertFalse(_Audit(plan, selected=1, segments=audit.segments[1:]).passes())
        doc = json.dumps(audit.report("test"))
        self.assertNotIn("2026", doc)
        self.assertNotIn("12:00", doc)

    def test_single_real_history_selection_decodes_three_files_and_crosses_gap(self):
        day = self.base.date()
        rows = self.clips((0, 60), (25, 43), (75, 102))
        fake = dict(
            id="mock", kind="local", name="private camera", host="private.invalid"
        )
        with TemporaryDirectory() as directory:
            root = Path(directory)
            calls = []

            def sample(cam, password, start, end, *, cancelled):
                self.assertFalse(cancelled())
                calls.append((start, end))
                path = root / f"test{len(calls)}.y4m"
                path.write_bytes(
                    b"YUV4MPEG2 W64 H48 F12:1 Ip A1:1 C420jpeg\n"
                    + b"".join(
                        b"FRAME\n" + bytes([50 + i]) * 3072 + bytes([128]) * 1536
                        for i in range(11)
                    )
                )
                return SimpleNamespace(
                    path=path, close=lambda: path.unlink(missing_ok=True)
                )

            with (
                patch("sequence_check._source", return_value=(fake, "private key")),
                patch("sequence_check._PLAY_SECONDS", 8),
                patch("sd_archive.list_day", return_value=rows) as day_query,
                patch("app.get_secret", return_value="private key"),
                patch("app.fetch_clip", side_effect=sample),
                patch("app.work", side_effect=lambda owner, fn, done, fail: done(fn())),
                patch(
                    "timeline_history.list_person_events", side_effect=AssertionError
                ),
            ):
                result = check_sequence("1", day.isoformat())
            self.assertTrue(result["verificado"], result)
            self.assertEqual(result["selecciones"], 1)
            self.assertGreaterEqual(result["senales_fin"], 2)
            self.assertEqual(result["cambios"], 2)
            self.assertEqual(result["tramos_confirmados"], 3)
            self.assertEqual(
                calls[:3],
                [
                    (self.t(45), self.t(60)),
                    (self.t(75), self.t(87)),
                    (self.t(87), self.t(102)),
                ],
            )
            self.assertTrue(result["tramos"][0]["precarga_lista_al_fin"])
            self.assertTrue(result["tramos"][1]["precarga_lista_al_fin"])
            self.assertTrue(result["tramos"][0]["fin_qt"])
            self.assertGreater(result["tramos"][0]["avance_cuadros_ms"], 0)
            self.assertGreater(result["tramos"][0]["posicion_qt_ms"], 0)
            self.assertFalse(list(root.iterdir()))
            day_query.assert_called_once()
            doc = json.dumps(result)
            for private in ("private", "2026", str(root), ".y4m"):
                self.assertNotIn(private, doc)

    def test_sanitizes_failed_catalog_and_invalid_index(self):
        with (
            patch("sequence_check._source", return_value=({"kind": "local"}, "k")),
            patch(
                "sd_archive.list_day",
                side_effect=RuntimeError("private camera filename"),
            ),
        ):
            result = check_sequence("1", "2026-01-02")
        self.assertEqual(result["etapa"], "catalogo")
        self.assertNotIn("private", json.dumps(result))
        self.assertEqual(check_sequence("-9")["etapa"], "argumentos")
