"""Read-only ONVIF archive inspection using SOAP fixtures. No network or vault."""

import io
import json
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError
from xml.dom import minidom

import recording_diag_onvif as diag
from encoder_modes import D, T, SOAP

CAM = {"kind": "local", "host": "example.invalid", "username": "fixture-user"}


class RecordingServicesTest(unittest.TestCase):
    def inspect(self, body_for):
        self.actions, self.urls = [], []

        def open_test(req, timeout):
            self.assertGreater(timeout, 0)
            op = (
                minidom.parseString(req.data)
                .getElementsByTagNameNS(SOAP, "Body")[0]
                .firstChild
            )
            ns, action = op.namespaceURI, op.localName
            self.actions.append(action)
            self.urls.append(req.full_url)
            fragment = body_for(ns, action)
            if isinstance(fragment, bytes):
                return io.BytesIO(fragment)
            if isinstance(fragment, int):
                raise HTTPError(req.full_url, fragment, "test", {}, io.BytesIO())
            env = f'<s:Envelope xmlns:s="{SOAP}" xmlns:m="{ns}" xmlns:t="{T}"><s:Body>'
            return io.BytesIO(
                (
                    env
                    + f"<m:{action}Response>{fragment}</m:{action}Response></s:Body></s:Envelope>"
                ).encode()
            )

        fake = Mock()
        fake.open.side_effect = open_test
        with patch.object(diag, "build_opener", return_value=fake):
            return diag.inspect_recording_services(CAM, "fixture-pw")

    def test_reads_only_metadata_without_disclosing_endpoints_or_credentials(self):
        secret = "test-private-token"

        def bodies(ns, op):
            if op == "GetServices":
                return "".join(
                    f"<m:Service><m:Namespace>{url}</m:Namespace><m:XAddr>http://example.invalid:80/archive/{name}</m:XAddr></m:Service>"
                    for name, url in diag._ARCHIVE.items()
                )
            if op == "GetRecordingSummary":
                return "<m:Summary><t:NumberRecordings>1</t:NumberRecordings><t:DataFrom>2026-12-10T01:00:00Z</t:DataFrom><t:DataUntil>2026-12-11T03:00:00Z</t:DataUntil></m:Summary>"
            if op == "GetRecordings":
                return f"<m:RecordingItem><t:RecordingToken>{secret}</t:RecordingToken></m:RecordingItem>"
            if op == "GetRecordingInformation":
                return "<m:RecordingInformation><t:EarliestRecording>2026-12-10T01:00:00Z</t:EarliestRecording><t:LatestRecording>2026-12-11T03:00:00Z</t:LatestRecording></m:RecordingInformation>"
            if op == "GetReplayUri":
                return f"<m:Uri>rtsp://fixture-user:fixture-pw@example.invalid/recording/{secret}</m:Uri>"
            if op == "GetStorageConfigurations":
                return "<m:StorageConfigurations/>"
            return ""

        report = self.inspect(bodies)
        self.assertEqual(report["recording_count"], 1)
        self.assertEqual(report["catalog_items"], 1)
        self.assertEqual(report["storage_configurations"], 1)
        self.assertTrue(report["local_replay_uri_returned"])
        self.assertEqual(
            report["first_recording_range_utc"],
            [report["data_from_utc"], report["data_until_utc"]],
        )
        self.assertTrue(all(op.startswith("Get") for op in self.actions))
        self.assertTrue(
            all(u.startswith("http://example.invalid:80/") for u in self.urls)
        )
        for protected in (
            secret,
            "example.invalid",
            "fixture-user",
            "fixture-pw",
            "rtsp://",
        ):
            self.assertNotIn(protected, json.dumps(report))

    def test_stops_after_http_forbidden_without_a_second_request(self):
        report = self.inspect(lambda ns, op: 403)
        self.assertEqual(self.actions, ["GetServices"])
        self.assertIn("403", report["operations"]["GetServices"])
        self.assertNotIn("recording_count", report)

    def test_rejects_an_advertised_endpoint_on_another_origin(self):
        def bodies(ns, op):
            if op == "GetServices":
                return f"<m:Service><m:Namespace>{diag._ARCHIVE['search']}</m:Namespace><m:XAddr>http://other.invalid:8080/private</m:XAddr></m:Service>"
            return "" if ns == D else 404

        report = self.inspect(bodies)
        self.assertEqual(report["advertised"], ["search"])
        self.assertIn("HTTP 404", report["operations"]["GetRecordingSummary"])
        self.assertTrue(
            all(url.startswith("http://example.invalid:80/") for url in self.urls)
        )
        self.assertNotIn("recording_count", report)

    def test_rejects_cloud_without_creating_a_transport(self):
        with patch.object(diag, "build_opener", side_effect=AssertionError):
            self.assertIn(
                "error", diag.inspect_recording_services({"kind": "cloud"}, "demo")
            )

    def test_reports_unimplemented_operations_and_stops_after_a_soap_authentication_fault(
        self,
    ):
        def body(ns, operation):
            fault = (
                "ActionNotSupported" if operation == "GetServices" else "NotAuthorized"
            )
            return (
                f'<s:Envelope xmlns:s="{SOAP}"><s:Body><s:Fault><s:Code>'
                f"<s:Value>s:Sender</s:Value><s:Subcode><s:Value>{fault}</s:Value>"
                "</s:Subcode></s:Code></s:Fault></s:Body></s:Envelope>"
            ).encode()

        report = self.inspect(body)
        self.assertEqual(self.actions, ["GetServices", "GetCapabilities"])
        self.assertIn("no implementa", report["operations"]["GetServices"])
        self.assertIn("Acceso ONVIF rechazado", report["operations"]["GetCapabilities"])
