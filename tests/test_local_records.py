from dataclasses import replace
from datetime import datetime
from unittest import TestCase
from unittest.mock import Mock, patch
import urllib.request

import local_records as rec


def page(rows):
    lines = [f"found={len(rows)}"]
    for i, row in enumerate(rows):
        lines += [f"items[{i}].{field}={value}" for field, value in row.items()]
    return "\r\n".join(lines)


clip = dict(StartTime="2026-12-10 12:00:12", EndTime="2026-12-10 12:03:14", Type="dav")
clip["Events[0]"] = "VideoMotion"
clip["Flags[0]"] = "Event"


class CatalogTests(TestCase):
    def test_paginated_catalog(self):
        call = Mock(
            side_effect=["result=08371", "OK", page([clip]), page([clip]), page([]), "OK", "OK"]
        )
        result = rec._find(call, "2026-12-10", 1, lambda: False)
        self.assertFalse(result.truncated)
        self.assertEqual(len(result.recordings), 1)
        self.assertEqual(
            result.recordings[0],
            rec.Recording(
                datetime(2026, 12, 10, 12, 0, 12),
                datetime(2026, 12, 10, 12, 3, 14),
                ("VideoMotion",),
                ("Event",),
            ),
        )
        self.assertEqual(
            [a.args[0] for a in call.call_args_list],
            [
                "factory.create",
                "findFile",
                "findNextFile",
                "findNextFile",
                "findNextFile",
                "close",
                "destroy",
            ],
        )
        self.assertEqual(call.call_args_list[1].kwargs["condition.Channel"], 1)
        self.assertEqual(call.call_args_list[1].kwargs["condition.EndTime"], "2026-12-10 23:59:59")
        self.assertEqual(call.call_args_list[-1].kwargs["object"], "08371")

    def test_unsupported_and_release_on_failure(self):
        with self.assertRaises(rec.CatalogError):
            rec._find(Mock(return_value="<html>unsupported</html>"), "2026-12-10", 1, lambda: False)
        call = Mock(side_effect=["result=01", "Error", rec.CatalogError("timeout"), "OK"])
        with self.assertRaises(rec.CatalogError):
            rec._find(call, "2026-12-10", 1, lambda: False)
        self.assertEqual(
            [a.args[0] for a in call.call_args_list],
            ["factory.create", "findFile", "close", "destroy"],
        )

    def test_cancel_releases_handle(self):
        call = Mock(side_effect=["result=1", "OK", "OK", "OK"])
        result = rec._find(call, "2026-12-10", 3, lambda: True)
        self.assertTrue(result.truncated)
        self.assertEqual(result.recordings, [])
        self.assertEqual(
            [a.args[0] for a in call.call_args_list],
            ["factory.create", "findFile", "close", "destroy"],
        )

    def test_only_photos_empty_and_unreadable_results_are_distinct(self):
        self.assertEqual(rec._parse_page(page([])), (0, []))
        self.assertEqual(rec._parse_page(page([dict(clip, Type="jpg")])), (1, []))
        self.assertEqual(rec._parse_page(page([{"FilePath": "/mnt/sd/r.jpg"}])), (1, []))
        for raw in (
            page([dict(clip, Type="jpg"), dict(clip, EndTime=clip["StartTime"]), dict(Type="dav")]),
            page([{"Unrecognized": "x"}]),
            page([dict(clip, Type="unrecognized")]),
            "found=0\nfound=1",
            "found=0\nitems[0].Type=dav",
        ):
            with self.subTest(raw=raw), self.assertRaises(rec.CatalogError):
                rec._parse_page(raw)
        _, mixed = rec._parse_page(page([dict(Type="dav"), clip]))
        self.assertEqual(len(mixed), 1)

    def test_parse_spaced_manual_rows_and_encode_path_as_filename(self):
        path = "/mnt/sd/2026-12-10/001/dav/12/12:00:12 [R][0@0][0].dav"
        raw = (
            "  found = 1\r\nitems [ 0 ] . Type = \"dav\"\r\n"
            ' items[0]. StartTime = "2026-12-10 12:00:12"\r\n'
            "items[0]. EndTime = 2026-12-10 12:03:14 \r\n"
            "items[0]. Events [0] = VideoMotion\r\n"
            f'items[0]. FilePath = "{path}"\r\n'
        )
        found, rows = rec._parse_page(raw)
        self.assertEqual(found, 1)
        (row,) = rows
        self.assertEqual(row.file_path, path)
        self.assertEqual(row.events, ("VideoMotion",))
        self.assertNotIn("mnt", repr(row))
        cam = dict(kind="local", host="example.invalid", port=8554, channel=1, username="user")
        self.assertEqual(
            rec.recording_file_url(cam, row),
            "rtsp://example.invalid:8554//mnt/sd/2026-12-10/001/dav/12/"
            "12%3A00%3A12%20%5BR%5D%5B0%400%5D%5B0%5D.dav",
        )
        self.assertIsNone(rec.recording_file_url(dict(cam, kind="cloud"), row))
        self.assertIsNone(rec.recording_file_url(dict(cam, host="u@other.invalid"), row))
        self.assertEqual(
            rec.recording_file_url(
                dict(cam, host="2001:db8::1"), replace(row, file_path="/sd0/a.MP4")
            ),
            "rtsp://[2001:db8::1]:8554//sd0/a.MP4",
        )

    def test_unsafe_paths_do_not_replace_the_selected_time_span(self):
        cam = dict(kind="local", host="example.invalid", port=554, channel=1)
        for path in (
            None, "/etc/a.dav", "/mnt/../a.dav", "/mnt/./a.dav", "/mnt//a.dav",
            "/mnt/a.dav?x", "/mnt/sub?query/a.dav", "/mnt/sub#frag/a.dav",
            "/mnt/%252e%252e/a.dav", "/sdcard/%2fzz.mp4", "/mnt/sub\\other/a.dav",
            "//other.invalid/mnt/a.dav", "rtsp://other.invalid/mnt/a.dav", "relative.dav",
            "/mnt/SD/" + "a" * 260 + ".dav", "/mnt/sd/x\tclip.dav",
            "/mnt/sd/a.dav\x0bextra", "/mnt/sd/a\u202e.dav", "/mnt/sd/nul\x00.dav",
            "/mnt/record.txt", "/mnt/record.dav/extra",
        ):
            fields = dict(clip, FilePath=path) if path is not None else clip
            (row,) = rec._parse_page(page([fields]))[1]
            with self.subTest(path=path):
                self.assertIsNone(row.file_path)
                self.assertEqual(row.start, datetime(2026, 12, 10, 12, 0, 12))
                self.assertIsNone(rec.recording_file_url(cam, replace(row, file_path=path)))

    def test_files_with_same_span_are_distinct_and_ambiguous_paths_are_ignored(self):
        p1, p2 = "/mnt/sd/a.dav", "/mnt/sd/b.dav"
        raw = page([dict(clip, FilePath=p1), dict(clip, FilePath=p2)])
        search = Mock(side_effect=["result = 001", "OK", raw, page([]), "OK", "OK"])
        catalog = rec._find(search, "2026-12-10", 1, lambda: False)
        self.assertEqual([r.file_path for r in catalog.recordings], [p1, p2])
        self.assertIsNone(rec._parse_page(raw + "\nitems[0]. FilePath=" + p2)[1][0].file_path)

    def test_require_local_camera_and_password(self):
        with patch("local_records.build_opener") as opener:
            for cam, secret in (
                ({"kind": "cloud"}, "password"),
                (
                    {"kind": "local", "host": "example.invalid", "username": "user", "channel": 1},
                    "",
                ),
            ):
                with self.assertRaises(rec.CatalogError):
                    rec.search_recordings(cam, "2026-01-01", 80, False, secret)
            opener.assert_not_called()

    def test_no_redirect_no_proxy_and_no_auth_retry(self):
        self.assertIsNone(
            rec._NoRedirect().redirect_request(None, None, 302, "", {}, "https://example.invalid")
        )
        req = urllib.request.Request("http://camera.local/cgi-bin/mediaFileFind.cgi")
        req.add_unredirected_header("Authorization", "Digest x")
        self.assertIsNone(rec._DigestOnce().http_error_401(req, None, 401, "", {}))
        with patch("local_records.build_opener") as opener:
            rec._transport("cam.local", 443, True, "user", "test")
            proxy, redirect, digest = opener.call_args.args
            self.assertEqual(proxy.proxies, {})
            self.assertIsInstance(redirect, rec._NoRedirect)
            self.assertIsInstance(digest, rec._DigestOnce)
