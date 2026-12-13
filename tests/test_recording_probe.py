from datetime import datetime, timedelta
import unittest
from unittest.mock import patch, MagicMock

import recording_probe as rp
from cameras import replay_url
from local_records import Recording, recording_file_url


CAM = dict(kind="local", host="cam.invalid", port=8554, channel=2, username="local-user")
START = datetime(2026, 6, 1, 10, 0)
END = START + timedelta(minutes=5)
URL = replay_url(CAM, START, END)
CLIP = Recording(START, END, (), (), "/mnt/sd/2026-06-01/001/dav/10.00.00-10.05.00[R][0@0].dav")
FILE = recording_file_url(CAM, CLIP)
CRED = "fixture-private"
SDP = (200, {"content-type": ["application/sdp"]}, b"v=0\r\ns=name\r\nm=video 0 RTP/AVP 96\r\n")
CHALLENGE = (
    401,
    {"www-authenticate": ['Digest realm="fixture",nonce="nonce-value",qop="auth"']},
    b"",
)


class RecordingProbeTests(unittest.TestCase):
    def run_probe(self, *replies, url=URL, recording=None):
        with (
            patch("recording_probe.socket.create_connection") as dial,
            patch("recording_probe._request", side_effect=replies) as request,
        ):
            result = rp.inspect_replay(CAM, CRED, url, recording=recording)
            self.assertNotIn(CRED, str(result))
            self.assertNotIn("nonce-value", str(result))
            self.assertNotIn("cam.invalid", str(result))
            return result, dial, request

    def test_identifies_video_and_only_describes_camera(self):
        for url, clip in ((URL, None), (FILE, CLIP)):
            out, dial, req = self.run_probe(CHALLENGE, SDP, url=url, recording=clip)
            self.assertEqual((out.status, out.outcome), (200, "ready"))
            self.assertEqual(dial.call_args.args, (("cam.invalid", 8554),))
            self.assertEqual([c.args[1] for c in req.call_args_list], [url, url])
            self.assertIsNone(req.call_args_list[0].args[3])
            self.assertTrue(req.call_args_list[1].args[3].startswith(b"Digest "))
            self.assertNotIn(CRED.encode(), req.call_args_list[1].args[3])
            self.assertEqual(dial.return_value.close.call_count, 1)

    def test_rejects_unauthorized_destination_without_connecting(self):
        other = Recording(START, END, (), (), "/mnt/sd/another.dav")
        for url, clip in (
            (FILE, None),
            (FILE, other),
            (URL, CLIP),
            (URL + "&extra=1", None),
            (URL.replace("8554", "554"), None),
            (URL.replace("cam.invalid", "other.invalid"), None),
            (URL.replace("cam.invalid", "user@cam.invalid"), None),
            (URL.replace("channel=2", "channel=1"), None),
            (URL.replace("/cam/playback", "/playback"), None),
            (URL + "#lost", None),
            (URL.replace("2026_06_01", "2026_15_01"), None),
            (URL + "\r\n", None),
            (FILE.replace("%5B", "%255B"), CLIP),
        ):
            with self.subTest(url=url):
                out, dial, req = self.run_probe(url=url, recording=clip)
                self.assertEqual((out.status, out.outcome), (None, "invalid"))
                dial.assert_not_called()
                req.assert_not_called()
        with patch("recording_probe.socket.create_connection") as dial:
            self.assertEqual(
                rp.inspect_replay({**CAM, "kind": "cloud"}, CRED, URL).outcome, "invalid"
            )
            dial.assert_not_called()

    def test_known_results_are_sanitized(self):
        obj = {
            "www-authenticate": ['Digest realm="fixture",nonce="sensitive"'],
            "location": ["rtsp://remote.invalid/private"],
        }
        for status, kind in (
            (401, "denied"),
            (403, "denied"),
            (404, "not_found"),
            (457, "not_found"),
            (405, "unavailable"),
            (501, "unavailable"),
            (302, "unavailable"),
            (500, "unknown"),
        ):
            out, dial, req = self.run_probe(CHALLENGE, (status, obj, b""))
            self.assertEqual((out.status, out.outcome), (status, kind))
            self.assertNotIn("sensitive", str(out))
            self.assertNotIn("remote.invalid", str(out))
            self.assertEqual(req.call_count, 2)
            self.assertEqual(dial.call_count, 1)

    def test_unknown_challenge_network_and_stale_nonce_allow_normal_player(self):
        for replies in [
            [TimeoutError(CRED)],
            [(401, {"www-authenticate": ['Basic realm="sample"']}, b"")],
            [(401, {}, b"")],
            [(403, {}, b"")],
            [CHALLENGE, TimeoutError(CRED)],
            [
                CHALLENGE,
                (401, {"www-authenticate": ['Digest realm="r",nonce="n",stale=true']}, b""),
            ],
            [(200, SDP[1], b"v=0\r\nm=audio 0 RTP/AVP 0\r\n")],
            [(200, {"content-type": ["text/plain"]}, SDP[2])],
        ]:
            out, dial, req = self.run_probe(*replies)
            self.assertEqual(out.outcome, "unknown")
            self.assertNotIn("no hay", out.message.lower())

    def test_digest_reopens_only_same_peer_when_challenge_closes_connection(self):
        challenge = (401, {**CHALLENGE[1], "connection": ["close"]}, b"")
        a, b = MagicMock(), MagicMock()
        with (
            patch("recording_probe.socket.create_connection", side_effect=[a, b]) as dial,
            patch("recording_probe._request", side_effect=[challenge, SDP]),
        ):
            self.assertEqual(rp.inspect_replay(CAM, CRED, URL).outcome, "ready")
            self.assertEqual([c.args for c in dial.call_args_list], [(("cam.invalid", 8554),)] * 2)
            a.close.assert_called_once()
            b.close.assert_called_once()
