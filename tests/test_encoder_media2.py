"""Media2 codec and resolution checks with synthetic SOAP/RTSP replies only."""

import unittest
from unittest.mock import patch
from xml.dom import minidom

import encoder_media2 as s
import encoder_modes as m
from stream_codec import StreamCodecError

CAM = {"host": "example.invalid", "port": 8554, "channel": 2, "kind": "local", "username": "test"}
MODE = m.EncoderMode(
    "media1-different",
    "Preview",
    ("preview",),
    "H264",
    640,
    480,
    ((640, 480), (1280, 720)),
    24,
    2000,
    None,
    None,
    5,
)
FORM = (
    "<t:Name>Camera</t:Name><t:UseCount>1</t:UseCount><t:Encoding>H265</t:Encoding>"
    "<t:Resolution><t:Width>640</t:Width><t:Height>480</t:Height></t:Resolution>"
    '<t:RateControl ConstantBitRate="true"><t:FrameRateLimit>24</t:FrameRateLimit>'
    "<t:BitrateLimit>2000</t:BitrateLimit></t:RateControl><t:Quality>3</t:Quality>"
    '<v:Feature v:kind="v:F">mode-X</v:Feature>'
)


def size(w, h):
    return f"<t:ResolutionsAvailable><t:Width>{w}</t:Width><t:Height>{h}</t:Height></t:ResolutionsAvailable>"


def root(name, body):
    return minidom.parseString(
        f'<r:{name} xmlns:r="{s.M2}" xmlns:t="{m.T}" xmlns:v="urn:vendor">{body}</r:{name}>'
    ).documentElement


class Device:
    def __init__(self, fault=""):
        self.cam = CAM
        self.fault = fault
        self.writes = []
        self.calls = []
        self.cfg = (
            '<r:Configurations token="enc-2" GovLength="50" Profile="Main">'
            + FORM
            + "</r:Configurations>"
        )

    def request(self, action, body=""):
        self.calls.append(action)
        if action == "GetProfiles":
            assert "VideoEncoder" in body
            content = '<r:Profiles token="liveB"><r:Name>Preview</r:Name><r:Configurations><r:VideoEncoder token="enc-2"/></r:Configurations></r:Profiles>'
            if self.fault == "ambiguous":
                content += content.replace("liveB", "other").replace("enc-2", "conflicting")
            if self.fault.startswith("shared"):
                content += content.replace("liveB", "other").replace("Preview", "Peer")
        elif action == "GetStreamUri":
            assert "RTSP" in body
            content = (
                "<r:Uri>rtsp://example.invalid:8554/cam/realmonitor?channel=2&amp;subtype=5</r:Uri>"
            )
            if self.fault == "wrong_target":
                content = content.replace("example.invalid", "other.invalid")
            if ">other<" in body:
                if self.fault == "shared_other":
                    content = content.replace("subtype=5", "subtype=6")
                if self.fault == "shared_unmapped":
                    content = content.replace("/cam/realmonitor", "/unmapped")
                if self.fault == "shared_unavailable":
                    raise m._Unavailable("URI no disponible")
        elif action == "GetVideoEncoderConfigurations":
            assert "enc-2" in body
            content = self.cfg
        elif action == "GetVideoEncoderConfigurationOptions":
            assert "enc-2" in body

            def option(codec, sizes, lower, upper):
                return (
                    f'<r:Options ProfilesSupported="Main" FrameRatesSupported="25 24 23" GovLengthRange="25 150">'
                    f"<t:Encoding>{codec}</t:Encoding>"
                    + "".join(size(w, h) for w, h in sizes)
                    + f"<t:BitrateRange><t:Min>{lower}</t:Min><t:Max>{upper}</t:Max></t:BitrateRange></r:Options>"
                )

            low, high = (2500, 6000) if self.writes and self.fault == "auto" else (800, 2100)
            content = option("H265", [(640, 480), (1280, 720)], low, high) + option(
                "H264", [(1280, 720), (4000, 2000)], 100, 99000
            )
        elif action == "SetVideoEncoderConfiguration":
            standalone = minidom.parseString(body).documentElement
            assert standalone.localName == "Configuration" and standalone.namespaceURI == s.M2
            assert standalone.getAttribute("token") == "enc-2"
            self.writes.append(standalone)
            self.cfg = body.replace(":Configuration ", ":Configurations ").replace(
                ":Configuration>", ":Configurations>"
            )
            if self.fault == "bad_cfg" and len(self.writes) == 1:
                self.cfg = self.cfg.replace("mode-X", "mode-Y")
            if self.fault == "auto" and len(self.writes) == 1:
                self.cfg = self.cfg.replace(">2000<", ">4000<")
            content = ""
        else:
            raise AssertionError(action)
        return root(action + "Response", content)


class Media2Tests(unittest.TestCase):
    def get(self, cam, mode=MODE, actual=None):
        with patch("encoder_media2._Media2Client", return_value=cam):
            return s.get_media2_mode(CAM, "fixture", mode, actual)

    def apply(self, device, size=(1280, 720), mode=MODE, probes=("H265", "H265"), actual="H265"):
        with (
            patch("encoder_media2._Media2Client", return_value=device),
            patch("encoder_media2.probe_video_codec", side_effect=probes),
        ):
            return s.set_media2_resolution(CAM, "fixture", mode, size, actual)

    def test_reads_codec_specific_sizes_and_trustworthy_token(self):
        dev = Device()
        result = self.get(dev)
        self.assertTrue(result.media2)
        self.assertEqual(result.token, "enc-2")
        self.assertEqual(result.codec, "H265")
        self.assertEqual(result.sizes, ((1280, 720), (640, 480)))
        self.assertEqual(
            (result.fps, result.bitrate, result.bitrate_range), (24, 2000, (800, 2100))
        )
        self.assertFalse(dev.writes)

    def test_write_preserves_full_xml_and_verifies_h265(self):
        dev = Device()
        result = self.apply(dev)
        self.assertEqual(
            (result.width, result.height, result.codec, result.bitrate), (1280, 720, "H265", 2000)
        )
        self.assertEqual(len(dev.writes), 1)
        write = dev.writes[0]
        self.assertEqual(write.getAttribute("xmlns:v"), "urn:vendor")
        self.assertEqual(write.getAttribute("GovLength"), "50")
        self.assertEqual(m._field(write, "Encoding"), "H265")
        self.assertEqual(
            write.getElementsByTagNameNS("urn:vendor", "Feature")[0].getAttributeNS(
                "urn:vendor", "kind"
            ),
            "v:F",
        )

    def test_verify_auto_bitrate_with_new_active_option_range(self):
        dev = Device("auto")
        out = self.apply(dev)
        self.assertEqual(out.bitrate, 4000)
        self.assertEqual(out.bitrate_range, (2500, 6000))
        self.assertEqual(len(dev.writes), 1)

    def test_never_write_incoherent_or_unoffered_combination(self):
        for dev, wanted, codec, probes in [
            (Device(), (4000, 2000), "H265", []),
            (Device(), (1280, 720), "H264", []),
            (Device(), (1280, 720), "H265", ["H264"]),
            (Device("ambiguous"), (1280, 720), "H265", []),
            (Device("wrong_target"), (1280, 720), "H265", []),
        ]:
            with self.subTest(type=dev.fault, size=wanted, codec=codec, probes=probes):
                with self.assertRaises(m.EncoderError):
                    self.apply(dev, wanted, actual=codec, probes=probes)
                self.assertFalse(dev.writes)

    def test_shared_encoder_only_writable_if_every_peer_is_same_verified_stream(self):
        for fault in ("shared_other", "shared_unmapped", "shared_unavailable", "ambiguous"):
            dev = Device(fault)
            with self.subTest(fault=fault), self.assertRaises(s.Media2Conflict):
                self.apply(dev, probes=[])
            self.assertFalse(dev.writes)
        dev = Device("shared_same")
        output = self.apply(dev)
        self.assertEqual(output.profile_names, ("Preview", "Peer"))
        self.assertEqual(len(dev.writes), 1)

    def test_rollback_on_mismatched_config_or_rtsp_codec(self):
        for fault, probes in [("bad_cfg", ["H265", "H265"]), ("", ["H265", "H264", "H265"])]:
            dev = Device(fault)
            with (
                self.subTest(fault=fault),
                self.assertRaisesRegex(m.EncoderError, "Se restauraron"),
            ):
                self.apply(dev, probes=probes)
            self.assertEqual(len(dev.writes), 2)
            self.assertEqual(m._field(dev.writes[1], "Encoding"), "H265")
            self.assertEqual(m._size(m._child(dev.writes[1], m.T, "Resolution")), (640, 480))

    def test_backend_temporarily_offline_is_not_reported_verified(self):
        dev = Device()
        with self.assertRaisesRegex(m.EncoderError, "No se pudo verificar"):
            self.apply(dev, probes=["H265", StreamCodecError("Sin respuesta")])
        self.assertEqual(len(dev.writes), 1)

    def test_media2_service_always_uses_explicit_host_scheme_port(self):
        with patch("encoder_media2.build_opener"):
            c = s._Media2Client(CAM, "fixture", 8443, True)
        self.assertEqual(c.media, "https://example.invalid:8443/onvif/media2_service")
