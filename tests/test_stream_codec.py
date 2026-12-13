"""Fully offline RTSP fixtures. Responses are consumed by a fake socket."""

import hashlib
import unittest
from unittest.mock import patch

import stream_codec as sc

CAM = dict(kind="local", host="unit.test", port=8554, channel=2, username="sample")
URL = "rtsp://unit.test:8554/cam/realmonitor?channel=2&subtype=3"
CHAN = (
    'Digest realm="demo", nonce="randomonce", qop="auth,auth-int", algorithm=SHA-256, opaque="test"'
)
H265 = b"v=0\r\ns=fixture\r\nm=audio 0 RTP/AVP 96\r\na=rtpmap:96 MPEG4-GENERIC/44100/2\r\nm=video 0 RTP/AVP 96\r\na=rtpmap:96 H265/90000\r\n"


def reply(seq, code, headers=(), body=b""):
    header = f"RTSP/1.0 {code} Result\r\nCSeq: {seq}\r\nContent-Length: {len(body)}\r\n"
    return (header + "".join(h + "\r\n" for h in headers) + "\r\n").encode() + body


class Peer:
    def __init__(self, *replies):
        self.replies = list(replies)
        self.current = b""
        self.requests = []
        self.closed = False

    def settimeout(self, t):
        assert 0 < t <= 7

    def sendall(self, data):
        assert self.replies
        self.requests.append(data)
        self.current = self.replies.pop(0)

    def recv(self, n):
        part = self.current[: min(97, n)]
        self.current = self.current[len(part) :]
        return part

    def close(self):
        self.closed = True


class CodecTests(unittest.TestCase):
    def test_digest_authenticated_rtsp_single_retry_and_only_target(self):
        peer = Peer(
            reply(1, 401, ["WWW-Authenticate: Basic realm=demo", "WWW-Authenticate: " + CHAN]),
            reply(
                2,
                200,
                ["Content-Type: application/sdp", "Content-Base: rtsp://ignored.test/"],
                H265,
            ),
        )
        with (
            patch("stream_codec.socket.create_connection", return_value=peer) as dial,
            patch("stream_codec.secrets.token_hex", return_value="c"),
        ):
            self.assertEqual(sc.probe_video_codec(CAM, "demo-password", 3), "H265")
        dial.assert_called_once()
        self.assertEqual(dial.call_args.args, (("unit.test", 8554),))
        self.assertEqual(len(peer.requests), 2)
        req = peer.requests[1].decode()
        h = lambda text: hashlib.sha256(text.encode()).hexdigest()
        a1 = h("sample:demo:demo-password")
        a2 = h("DESCRIBE:" + URL)
        expected = h(f"{a1}:randomonce:00000001:c:auth:{a2}")
        self.assertIn('response="' + expected + '"', req)
        self.assertIn("qop=auth", req)
        self.assertNotIn("demo-password", req)
        self.assertTrue(peer.closed)
        self.assertNotIn(b"Authorization:", peer.requests[0])
        for data in peer.requests:
            self.assertTrue(data.startswith(("DESCRIBE " + URL + " RTSP/1.0\r\n").encode()))

    def test_clean_uri_never_follows_redirect_or_content_base(self):
        peer = Peer(reply(1, 302, ["Location: rtsp://elsewhere.invalid/"]))
        with (
            patch("stream_codec.socket.create_connection", return_value=peer) as dial,
            self.assertRaises(sc.StreamCodecError),
        ):
            sc.probe_video_codec(CAM, "demo-password", 3)
        self.assertEqual(dial.call_count, 1)
        self.assertEqual(len(peer.requests), 1)

    def test_rejected_credentials_tried_exactly_once(self):
        raw = "WWW-Authenticate: " + CHAN
        peer = Peer(reply(1, 401, [raw]), reply(2, 401, [raw]))
        with (
            patch("stream_codec.socket.create_connection", return_value=peer),
            self.assertRaises(sc.StreamCodecError) as caught,
        ):
            sc.probe_video_codec(CAM, "demo-password", 3)
        self.assertEqual(len(peer.requests), 2)
        self.assertNotIn("demo-password", str(caught.exception))
        self.assertNotIn(URL, str(caught.exception))

    def test_static_jpeg_and_video_codecs(self):
        self.assertEqual(sc._video_codec(b"m=video 0 RTP/AVP 26\r\n"), "JPEG")
        for label, expected in [
            ("HEVC", "H265"),
            ("H264", "H264"),
            ("JPEG", "JPEG"),
            ("MP4V-ES", "MPEG4"),
        ]:
            with self.subTest(label=label):
                data = f"m=video 0 RTP/AVP 100 101\r\na=rtpmap:100 {label}/90000\r\na=rtpmap:101 rtx/90000\r\n"
                self.assertEqual(sc._video_codec(data.encode()), expected)

    def test_ambiguous_or_unknown_video_is_refused(self):
        for body in [
            b"m=video 0 RTP/AVP 96",
            H265 + b"m=video 0 RTP/AVP 26\r\n",
            H265.replace(b"H265/90000", b"VP9/90000"),
            H265 + b"a=rtpmap:96 H264/90000\r\n",
            H265.replace(b"video 0 RTP/AVP 96", b"video 0 RTP/AVP 96 26"),
            b"m=audio 0 RTP/AVP 26\r\n",
            b"m=video 0 RTP/AVP 26\r\na=rtpmap:26 H265/90000\r\n",
        ]:
            with self.subTest(body=body), self.assertRaises(sc.StreamCodecError):
                sc._video_codec(body)

    def test_header_and_length_limits_and_cseq(self):
        for response in [
            b"RTSP/1.0 200 OK\r\nX:" + b"V" * 20000,
            reply(3, 200),
            b"RTSP/1.0 200 OK\r\nCSeq: 1\r\nContent-Length: 999999\r\n\r\n",
            b"RTSP/1.0 200 OK\r\nCSeq: 1\r\nContent-Length: 5\r\n\r\nx",
        ]:
            peer = Peer(response)
            with (
                patch("stream_codec.socket.create_connection", return_value=peer),
                self.assertRaises(sc.StreamCodecError),
            ):
                sc.probe_video_codec(CAM, "demo-password", 3)
            self.assertTrue(peer.closed)

    def test_md5_legacy_and_unsupported_auth_refusal(self):
        md = lambda value: hashlib.md5(value.encode()).hexdigest()
        a1 = md("sample:demo:demo-password")
        a2 = md("DESCRIBE:" + URL)
        auth = sc._authorization(
            ['Basic realm="demo", Digest realm="demo", nonce="n"'], "sample", "demo-password", URL
        )
        self.assertIn(md(f"{a1}:n:{a2}").encode(), auth)
        for header in ['Basic realm="demo"', 'Digest nonce="x", realm="r", qop="auth-int"']:
            with self.assertRaises(sc.StreamCodecError):
                sc._authorization([header], "sample", "demo-password", URL)

    def test_invalid_selection_never_connects(self):
        for cam, idx in [
            ({**CAM, "kind": "cloud"}, 3),
            ({**CAM, "host": "unit.test/path"}, 3),
            (CAM, -1),
            (CAM, 256),
        ]:
            with (
                patch("stream_codec.socket.create_connection") as dial,
                self.assertRaises(sc.StreamCodecError),
            ):
                sc.probe_video_codec(cam, "demo-password", idx)
            dial.assert_not_called()
