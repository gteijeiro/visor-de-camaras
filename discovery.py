"""Find cameras on the current IPv4 LAN using one ONVIF WS-Discovery probe."""

import ipaddress
import socket
import time
import uuid
import xml.etree.ElementTree as ET
from urllib.parse import unquote

_WSD = "http://schemas.xmlsoap.org/ws/2005/04/discovery"
_WSA = "http://schemas.xmlsoap.org/ws/2004/08/addressing"
_SOAP = "http://www.w3.org/2003/05/soap-envelope"


def _probe(message_id):
    return f'''<s:Envelope xmlns:s="{_SOAP}" xmlns:a="{_WSA}" xmlns:d="{_WSD}"
        xmlns:dn="http://www.onvif.org/ver10/network/wsdl">
        <s:Header><a:MessageID>{message_id}</a:MessageID>
        <a:To>urn:schemas-xmlsoap-org:ws:2005:04:discovery</a:To>
        <a:Action>{_WSD}/Probe</a:Action></s:Header>
        <s:Body><d:Probe><d:Types>dn:NetworkVideoTransmitter</d:Types></d:Probe></s:Body>
        </s:Envelope>'''.encode("ascii")


def _camera(packet, host, message_id):
    # Use the responding peer. Never fetch URLs advertised by other hosts.
    if len(packet) > 49152 or b"<!" in packet or b"\x00" in packet:
        return None
    try:
        host = str(ipaddress.IPv4Address(host))
        doc = ET.fromstring(packet)
    except (ValueError, ET.ParseError):
        return None
    related = doc.findtext(f"{{{_SOAP}}}Header/{{{_WSA}}}RelatesTo", "").strip()
    if related != message_id:
        return None
    match = doc.find(f"{{{_SOAP}}}Body/{{{_WSD}}}ProbeMatches/{{{_WSD}}}ProbeMatch")
    if match is None:
        return None
    scopes = match.findtext(f"{{{_WSD}}}Scopes", "").split()
    name = ""
    for kind in ("name", "hardware"):
        prefix = f"onvif://www.onvif.org/{kind}/"
        for scope in scopes:
            if scope.startswith(prefix):
                name = "".join(c for c in unquote(scope[len(prefix) :]) if c.isprintable()).strip()[
                    :80
                ]
                if name:
                    return {"host": host, "name": name}
    return {"host": host, "name": f"Cámara ONVIF ({host})"}


def discover():
    """Return a list of {host, name}. Raises OSError if LAN access fails."""
    message_id = f"uuid:{uuid.uuid4()}"
    devices = {}
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 1)
        sock.sendto(_probe(message_id), ("239.255.255.250", 3702))
        deadline = time.monotonic() + 3
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            sock.settimeout(remaining)
            try:
                packet, (host, _) = sock.recvfrom(65535)
            except socket.timeout:
                break
            if host not in devices:
                camera = _camera(packet, host, message_id)
                if camera:
                    devices[host] = camera
    return sorted(
        devices.values(), key=lambda c: (c["name"].casefold(), ipaddress.ip_address(c["host"]))
    )
