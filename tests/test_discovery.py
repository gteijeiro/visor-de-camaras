import socket
import unittest
from unittest.mock import MagicMock, patch
import xml.etree.ElementTree as ET

import discovery as d

HOST = "192.0.2.42"
MSG = "uuid:00000000-0000-0000-0000-000000000001"


def packet(scopes="onvif://www.onvif.org/name/C%C3%A1mara%20uno", msg=MSG):
    return f'''<s:Envelope xmlns:s="{d._SOAP}" xmlns:a="{d._WSA}" xmlns:d="{d._WSD}">
    <s:Header><a:RelatesTo>{msg}</a:RelatesTo></s:Header>
    <s:Body><d:ProbeMatches><d:ProbeMatch><d:Scopes>{scopes}</d:Scopes>
    <d:XAddrs>http://example.invalid/onvif</d:XAddrs></d:ProbeMatch></d:ProbeMatches></s:Body></s:Envelope>'''.encode()


class DiscoveryTest(unittest.TestCase):
    def test_probe(self):
        self.assertEqual(ET.fromstring(d._probe(MSG)).findtext(f".//{{{d._WSA}}}MessageID"), MSG)

    def test_parsing(self):
        self.assertEqual(d._camera(packet(), HOST, MSG), {"host": HOST, "name": "Cámara uno"})
        self.assertEqual(
            d._camera(packet("onvif://www.onvif.org/hardware/Q2"), HOST, MSG)["name"], "Q2"
        )
        self.assertIn(HOST, d._camera(packet(""), HOST, MSG)["name"])

    def test_skip_bad_packets(self):
        for raw in (packet(msg="unrelated"), b"not xml", b"<!DOCTYPE a>" + packet(), b"X" * 60000):
            self.assertIsNone(d._camera(raw, HOST, MSG))

    @patch("discovery.uuid.uuid4", return_value=MSG[5:])
    @patch("discovery.socket.socket")
    def test_single_request_deduplicated(self, factory, unused):
        sock = MagicMock()
        factory.return_value.__enter__.return_value = sock
        sock.recvfrom.side_effect = [
            (packet(), (HOST, 3702)),
            (packet(), (HOST, 3702)),
            socket.timeout(),
        ]
        self.assertEqual(d.discover(), [{"host": HOST, "name": "Cámara uno"}])
        sock.sendto.assert_called_once_with(d._probe(MSG), ("239.255.255.250", 3702))
