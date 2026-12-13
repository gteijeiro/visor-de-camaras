import base64
from dataclasses import replace
import hashlib
import unittest
from unittest.mock import patch
from xml.dom import minidom

import encoder_modes as e

CAM = {
    "kind": "local",
    "host": "camera.invalid",
    "username": "test",
    "port": 8554,
    "channel": 1,
}
HOST = CAM["host"]
PATH = "rtsp://camera.invalid:8554/cam/realmonitor?channel=1&amp;subtype=3"
CONFIG = (
    "<t:Name>Video</t:Name><t:UseCount>1</t:UseCount><t:Encoding>H264</t:Encoding>"
    "<t:Resolution><t:Width>640</t:Width><t:Height>480</t:Height></t:Resolution><t:Quality>3</t:Quality>"
    "<t:RateControl><t:FrameRateLimit>24</t:FrameRateLimit><t:BitrateLimit>900</t:BitrateLimit></t:RateControl>"
    '<t:Extension><x:Feature x:type="x:Format">seen</x:Feature></t:Extension>'
)
SIZES = (
    "<t:ResolutionsAvailable><t:Width>1280</t:Width><t:Height>720</t:Height></t:ResolutionsAvailable>"
    "<t:ResolutionsAvailable><t:Width>640</t:Width><t:Height>480</t:Height></t:ResolutionsAvailable>"
)
OPTIONS = (
    "<m:Options><t:H264>"
    + SIZES
    + "<t:FrameRateRange><t:Min>1</t:Min><t:Max>25</t:Max></t:FrameRateRange>"
    "</t:H264><t:Extension><t:H264><t:BitrateRange><t:Min>100</t:Min><t:Max>3500</t:Max>"
    "</t:BitrateRange></t:H264></t:Extension></m:Options>"
)


def packet(action, body):
    return (
        f'<s:Envelope xmlns:s="{e.SOAP}" xmlns:m="{e.M}" xmlns:t="{e.T}" xmlns:x="urn:vendor">'
        f"<s:Body><m:{action}Response>{body}</m:{action}Response></s:Body></s:Envelope>"
    ).encode()


class Fixture:
    def __init__(self, fail="", duplicate=False):
        self.cam = CAM
        self.fail, self.duplicate = fail, duplicate
        self.config = '<m:Configuration token="a">' + CONFIG + "</m:Configuration>"
        self.writes = []
        self.calls = []

    def call(self, ns, action, body=""):
        self.calls.append(action)
        if action == "GetProfiles":
            content = f'<m:Profiles token="p"><t:Name>A</t:Name><t:VideoEncoderConfiguration token="a">{CONFIG}</t:VideoEncoderConfiguration></m:Profiles>'
            if self.duplicate:
                content += content.replace('token="p"', 'token="q"').replace(
                    'token="a"', 'token="b"'
                )
        elif action == "GetStreamUri":
            content = f"<m:MediaUri><t:Uri>{PATH}</t:Uri></m:MediaUri>"
        elif action == "GetVideoEncoderConfigurationOptions":
            content = OPTIONS
        elif action == "GetVideoEncoderConfiguration":
            content = self.config
        elif action == "SetVideoEncoderConfiguration":
            wrapped = e._parse(packet("Dummy", body), e.M, "Dummy")
            cfg = e._child(wrapped, e.M, "Configuration")
            self.assert_persistence(wrapped)
            self.writes.append(cfg.toxml())
            if self.fail == "reject":
                raise e._Unavailable("Rechazado")
            self.config = cfg.toxml()
            if self.fail == "lost_reply":
                raise e.EncoderError("Timeout")
            if self.fail == "mismatch" and len(self.writes) == 1:
                self.config = self.config.replace(">900<", ">1500<")
            if self.fail in ("no_restore", "other_field") and (
                len(self.writes) == 1 or self.fail == "no_restore"
            ):
                self.config = self.config.replace(">24<", ">14<")
            if self.fail == "no_restore":
                self.config = self.config.replace(">900<", ">1500<")
            content = ""
        else:
            raise AssertionError(action)
        return e._parse(packet(action, content), ns, action)

    @staticmethod
    def assert_persistence(node):
        assert e._value(e._child(node, e.M, "ForcePersistence")) == "true"


class EncoderModesTests(unittest.TestCase):
    def list(self, client):
        with (
            patch("encoder_modes._Client", return_value=client),
            patch(
                "encoder_media2.get_media2_mode",
                side_effect=e.EncoderError("Solo Media1"),
            ),
        ):
            return e.get_modes(CAM, "test")

    def apply(self, client, mode, codecs=None):
        with (
            patch("encoder_modes._Client", return_value=client),
            patch(
                "encoder_modes.probe_video_codec",
                side_effect=codecs,
                return_value="H264",
            ),
        ):
            return e.set_resolution(CAM, "test", mode, (1280, 720))

    def test_read_only_supported_sizes_without_subtype_assumptions(self):
        client = Fixture()
        mode = self.list(client)[0]
        self.assertEqual(mode.subtype, 3)
        self.assertEqual((mode.width, mode.height), (640, 480))
        self.assertEqual(mode.sizes, ((1280, 720), (640, 480)))
        self.assertEqual((mode.fps, mode.bitrate), (24, 900))
        self.assertEqual((mode.fps_range, mode.bitrate_range), ((1, 25), (100, 3500)))
        self.assertEqual(client.writes, [])

    def test_conflicting_subtype_empty_and_shared_names(self):
        modes = self.list(Fixture(duplicate=True))
        self.assertEqual(len(modes), 2)
        self.assertEqual([m.subtype for m in modes], [None, None])

    def test_write_one_resolution_preserves_vendor_namespace_and_data(self):
        client = Fixture()
        mode = self.list(client)[0]
        out = self.apply(client, mode)
        self.assertEqual((out.width, out.height), (1280, 720))
        self.assertEqual(len(client.writes), 1)
        standalone = minidom.parseString(client.writes[0]).documentElement
        self.assertEqual(standalone.getAttribute("xmlns:x"), "urn:vendor")
        self.assertEqual(
            standalone.getElementsByTagNameNS("urn:vendor", "Feature")[0].getAttributeNS(
                "urn:vendor", "type"
            ),
            "x:Format",
        )
        self.assertEqual(e._field(standalone, "Encoding"), "H264")
        self.assertEqual(e._field(e._child(standalone, e.T, "RateControl"), "BitrateLimit"), "900")

    def test_write_with_lost_reply_but_good_readback_keeps_requested_size(self):
        client = Fixture("lost_reply")
        mode = self.list(client)[0]
        outcome = self.apply(client, mode)
        self.assertEqual((outcome.width, outcome.height), (1280, 720))
        self.assertEqual(len(client.writes), 1)

    def test_only_bitrate_may_be_normalized_and_actual_is_returned(self):
        c = Fixture("mismatch")
        self.assertEqual(self.apply(c, self.list(c)[0]).bitrate, 1500)
        self.assertEqual(len(c.writes), 1)

    def test_misreported_or_unavailable_rtsp_codec_prevents_any_write(self):
        for codec in ("H265", e.StreamCodecError("Sin respuesta RTSP.")):
            c = Fixture()
            with self.assertRaises(e.EncoderError):
                self.apply(c, self.list(c)[0], [codec])
            self.assertEqual(c.writes, [])

    def test_unexpected_codec_after_write_restores_original(self):
        c = Fixture()
        with self.assertRaisesRegex(e.EncoderError, "Se restauró"):
            self.apply(c, self.list(c)[0], ["H264", "H265", "H264"])
        self.assertEqual(len(c.writes), 2)

    def test_encoder_restart_does_not_trigger_unverified_writes(self):
        c = Fixture()
        with self.assertRaisesRegex(e.EncoderError, "confirmó 1280"):
            self.apply(c, self.list(c)[0], ["H264", e.StreamCodecError("Sin conexión")])
        self.assertEqual(len(c.writes), 1)

    def test_rollback_if_other_field_changes_or_device_rejects(self):
        for state, msg, writes in [
            ("other_field", "Se restauró", 2),
            ("reject", "Se verificó", 1),
            ("no_restore", "No se pudo confirmar la restauración", 2),
        ]:
            with self.subTest(state=state):
                client = Fixture(state)
                mode = self.list(client)[0]
                with self.assertRaisesRegex(e.EncoderError, msg):
                    self.apply(client, mode)
                self.assertEqual(len(client.writes), writes)

    def test_stale_or_unadvertised_choices_never_written(self):
        client = Fixture()
        mode = self.list(client)[0]
        for invalid in [
            replace(mode, subtype=None),
            replace(mode, width=10),
            replace(mode, sizes=()),
        ]:
            with self.assertRaises(e.EncoderError):
                self.apply(client, invalid)
        self.assertFalse(client.writes)

    def test_stream_and_xaddr_stay_on_explicit_camera(self):
        base = "rtsp://camera.invalid:8554/cam/realmonitor?channel=1&subtype=3"
        for url in [
            base.replace("8554", "554"),
            base.replace("camera.invalid", "other.invalid"),
            base.replace("channel=1", "channel=2"),
            base + "&subtype=1",
            base.replace("subtype=3", "subtype=256"),
            base.replace("realmonitor", "other"),
        ]:
            self.assertIsNone(e._subtype(url, CAM))
        for url in [
            "http://other.invalid/onvif",
            "http://name@camera.invalid/onvif",
            "https://camera.invalid/onvif?x=y",
            "http://camera.invalid/onvif",
        ]:
            self.assertIsNone(e._media_url(url, HOST, True))
        self.assertEqual(
            e._media_url("https://camera.invalid:8843/onvif/media", HOST, True),
            "https://camera.invalid:8843/onvif/media",
        )

    def test_prefers_mapped_media2_profiles_and_checks_rtsp_before_write(self):
        a = Fixture()
        legacy = self.list(a)[0]
        h265 = replace(legacy, media2=True, codec="H265", token="encoder-2")
        with (
            patch("encoder_modes._Client", return_value=a),
            patch("encoder_media2.get_media2_mode", return_value=h265),
        ):
            self.assertEqual(e.get_modes(CAM, "test"), [h265])
        with (
            patch("encoder_modes.probe_video_codec", return_value="H264"),
            patch("encoder_media2.set_media2_resolution") as native,
        ):
            with self.assertRaisesRegex(e.EncoderError, "difiere"):
                e.set_resolution(CAM, "test", h265, (1280, 720))
            native.assert_not_called()
        with (
            patch("encoder_modes.probe_video_codec", return_value="H265"),
            patch("encoder_media2.set_media2_resolution", return_value=h265) as native,
        ):
            e.set_resolution(CAM, "test", h265, (1280, 720))
            native.assert_called_once_with(
                CAM, "test", h265, (1280, 720), "H265", http_port=80, tls=False
            )
        self.assertFalse(a.writes)

    def test_shared_media2_encoder_never_falls_back_to_media1_write(self):
        from encoder_media2 import Media2Conflict

        a = Fixture()
        with patch("encoder_modes._Client", return_value=a), patch(
            "encoder_media2.get_media2_mode", side_effect=Media2Conflict("Perfiles compartidos")
        ):
            mode = e.get_modes(CAM, "test")[0]
        self.assertEqual(mode.sizes, ())
        self.assertEqual(mode.subtype, 3)
        with self.assertRaises(e.EncoderError):
            self.apply(a, mode)
        self.assertEqual(a.writes, [])

    def test_xml_limits(self):
        for data in [
            b"<!DOCTYPE test><test/>",
            b"\0",
            b"<xml>" + b"*" * (e.LIMIT + 1),
            packet("X", "<t:X>" * 100 + "</t:X>" * 100),
        ]:
            with self.assertRaises(e.EncoderError):
                e._parse(data, e.M, "X")

    def test_username_token_digest_without_cleartext_password(self):
        data = e._envelope("x<&", "fixture-secret", e.M, "GetProfiles", "")
        self.assertNotIn(b"fixture-secret", data)
        dom = minidom.parseString(data)
        get = lambda tag, ns: e._value(dom.getElementsByTagNameNS(ns, tag)[0])
        nonce = base64.b64decode(get("Nonce", e.W))
        stamp = get("Created", e.U)
        self.assertEqual(get("Username", e.W), "x<&")
        self.assertEqual(
            base64.b64decode(get("Password", e.W)),
            hashlib.sha1(nonce + stamp.encode() + b"fixture-secret").digest(),
        )
