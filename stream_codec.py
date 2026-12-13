"""Read the video codec advertised by the selected camera's RTSP DESCRIBE.

No media setup, playback, redirect or URL from the SDP is followed. The RTSP
password stays in memory and is used only for a Digest challenge from the peer.
"""

from __future__ import annotations

import hashlib
import re
import secrets
import socket
import time
from urllib.request import parse_http_list

from cameras import clean_host, live_url


class StreamCodecError(Exception):
    """Safe user-facing failure. Never include untrusted replies or credentials."""


_HEADER_LIMIT = 16 * 1024
_BODY_LIMIT = 64 * 1024
_UNKNOWN = "No se pudo verificar un único códec de video en la descripción RTSP de este perfil."
_PROTOCOL = "La cámara devolvió una respuesta RTSP no válida o demasiado grande."
_AUTH = "El equipo no permitió consultar el video con la autenticación Digest configurada."
_MEDIA = {"H264": "H264", "H265": "H265", "HEVC": "H265", "JPEG": "JPEG", "MP4V-ES": "MPEG4"}
_REPAIR = {"RTX", "RED", "ULPFEC", "FLEXFEC-03"}


def _video_codec(body):
    if not body or len(body) > _BODY_LIMIT or b"\0" in body:
        raise StreamCodecError(_UNKNOWN)
    # SDP's fields of interest are ASCII. Session names and other metadata may not be.
    sections = []
    current = None
    for raw in body.splitlines():
        line = raw.strip().decode("latin1")
        if line.startswith("m="):
            current = None
            fields = line[2:].split()
            if fields[:1] == ["video"]:
                if len(fields) < 4 or fields[2].upper() not in (
                    "RTP/AVP",
                    "RTP/AVPF",
                    "RTP/SAVP",
                    "RTP/SAVPF",
                    "RTP/AVP/TCP",
                    "TCP/RTP/AVP",
                    "TCP/RTP/AVPF",
                ):
                    raise StreamCodecError(_UNKNOWN)
                if any(not re.fullmatch(r"[0-9]{1,3}", pt) or int(pt) > 127 for pt in fields[3:]):
                    raise StreamCodecError(_UNKNOWN)
                current = {int(pt): set() for pt in fields[3:]}
                sections.append(current)
        elif current is not None and line.lower().startswith("a=rtpmap:"):
            match = re.fullmatch(r"a=rtpmap:([0-9]{1,3})\s+([A-Za-z0-9._-]+)/([0-9]+)", line, re.I)
            if not match:
                raise StreamCodecError(_UNKNOWN)
            pt = int(match[1])
            if pt in current:
                if match[3] != "90000":
                    raise StreamCodecError(_UNKNOWN)
                current[pt].add(match[2].upper())
    if len(sections) != 1:
        raise StreamCodecError(_UNKNOWN)
    names = set()
    for pt, mapped in sections[0].items():
        if pt == 26:
            mapped.add("JPEG")  # RFC 3551 static payload type.
        if len(mapped) != 1:
            raise StreamCodecError(_UNKNOWN)
        codec = next(iter(mapped))
        if codec in _REPAIR:
            continue
        if codec not in _MEDIA:
            raise StreamCodecError(_UNKNOWN)
        names.add(_MEDIA[codec])
    if len(names) != 1:
        raise StreamCodecError(_UNKNOWN)
    return names.pop()


def _quoted(value):
    if not value or len(value) > 4096 or any(ord(c) < 32 or ord(c) == 127 for c in value):
        raise StreamCodecError(_AUTH)
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _challenges(headers):
    for raw in headers:
        scheme, params = "", {}
        for token in parse_http_list(raw):
            start = re.fullmatch(r"([A-Za-z][A-Za-z0-9-]*)\s+(.+)", token)
            if start:
                if scheme.lower() == "digest":
                    yield params
                scheme, token = start[1], start[2]
                params = {}
            k, sep, v = token.partition("=")
            if not sep or not k.strip().isascii() or not v.strip():
                scheme = ""
                continue
            key = k.strip().lower()
            val = v.strip()
            if val.startswith('"'):
                if len(val) < 2 or not val.endswith('"'):
                    scheme = ""
                    continue
                val = val[1:-1]  # parse_http_list already unescapes quoted pairs
            if key in params:
                scheme = ""
            params[key] = val
        if scheme.lower() == "digest":
            yield params


def _authorization(headers, user, password, url):
    for p in _challenges(headers):
        algorithm = p.get("algorithm", "MD5").upper()
        base = algorithm.removesuffix("-SESS")
        if (
            base not in {"MD5", "SHA-256", "SHA-512-256"}
            or not p.get("realm")
            or not p.get("nonce")
        ):
            continue
        qops = {x.strip().lower() for x in p.get("qop", "").split(",")}
        if "qop" in p and "auth" not in qops:
            continue
        if p.get("userhash", "false").lower() != "false":
            continue
        family = {"MD5": "md5", "SHA-256": "sha256", "SHA-512-256": "sha512_256"}[base]
        encoding = "utf-8" if p.get("charset", "").upper() == "UTF-8" else "latin1"

        def H(value):
            return hashlib.new(family, value.encode(encoding)).hexdigest()

        realm, nonce, cnonce = p["realm"], p["nonce"], secrets.token_hex(16)
        try:
            a1 = H(f"{user}:{realm}:{password}")
            if algorithm.endswith("-SESS"):
                a1 = H(f"{a1}:{nonce}:{cnonce}")
            a2 = H("DESCRIBE:" + url)
            response = H(
                f"{a1}:{nonce}:00000001:{cnonce}:auth:{a2}"
                if "auth" in qops
                else f"{a1}:{nonce}:{a2}"
            )
        except (UnicodeError, ValueError):
            continue
        args = [
            f"username={_quoted(user)}",
            f"realm={_quoted(realm)}",
            f"nonce={_quoted(nonce)}",
            f"uri={_quoted(url)}",
            f'response="{response}"',
            f"algorithm={algorithm}",
        ]
        if "auth" in qops:
            args += ["qop=auth", "nc=00000001"]
        if "auth" in qops or algorithm.endswith("-SESS"):
            args += [f"cnonce={_quoted(cnonce)}"]
        if "opaque" in p:
            args += [f"opaque={_quoted(p['opaque'])}"]
        return ("Digest " + ", ".join(args)).encode(encoding)
    raise StreamCodecError(_AUTH)


def _remaining(deadline):
    left = deadline - time.monotonic()
    if left <= 0:
        raise StreamCodecError("La consulta de códec RTSP tardó demasiado.")
    return left


def _read_reply(sock, seq, deadline):
    data = bytearray()
    while b"\r\n\r\n" not in data:
        sock.settimeout(_remaining(deadline))
        chunk = sock.recv(4096)
        if not chunk:
            raise StreamCodecError(_PROTOCOL)
        data.extend(chunk)
        if len(data.split(b"\r\n\r\n", 1)[0]) > _HEADER_LIMIT:
            raise StreamCodecError(_PROTOCOL)
    header, body = data.split(b"\r\n\r\n", 1)
    first, *lines = header.decode("latin1").split("\r\n")
    m = re.fullmatch(r"RTSP/1\.0 ([0-9]{3})(?: [^\r\n]*)?", first)
    if not m or len(lines) > 100:
        raise StreamCodecError(_PROTOCOL)
    status = int(m[1])
    headers = {}
    for line in lines:
        k, colon, v = line.partition(":")
        if (
            not colon
            or not re.fullmatch("[A-Za-z0-9-]+", k)
            or any(ord(c) < 32 and c != "\t" or ord(c) == 127 for c in v)
        ):
            raise StreamCodecError(_PROTOCOL)
        headers.setdefault(k.lower(), []).append(v.strip())
    if headers.get("cseq") != [str(seq)]:
        raise StreamCodecError(_PROTOCOL)
    lengths = headers.get("content-length", ["0"])
    if (
        len(lengths) != 1
        or not re.fullmatch("[0-9]{1,8}", lengths[0])
        or int(lengths[0]) > _BODY_LIMIT
        or "transfer-encoding" in headers
    ):
        raise StreamCodecError(_PROTOCOL)
    length = int(lengths[0])
    if len(body) > length:
        raise StreamCodecError(_PROTOCOL)
    while len(body) < length:
        sock.settimeout(_remaining(deadline))
        chunk = sock.recv(min(8192, length - len(body)))
        if not chunk:
            raise StreamCodecError(_PROTOCOL)
        body.extend(chunk)
    return status, headers, bytes(body)


def _request(sock, url, seq, auth, deadline):
    head = (
        f"DESCRIBE {url} RTSP/1.0\r\nCSeq: {seq}\r\nAccept: application/sdp\r\n"
        "User-Agent: VisorLocal\r\n"
    ).encode("ascii")
    if auth:
        head += b"Authorization: " + auth + b"\r\n"
    sock.settimeout(_remaining(deadline))
    sock.sendall(head + b"\r\n")
    return _read_reply(sock, seq, deadline)


def probe_video_codec(cam: dict, password: str, subtype: int) -> str:
    """Return H264/H265/JPEG/MPEG4 for a single verifiable video track or raise StreamCodecError."""
    if cam.get("kind") != "local":
        raise StreamCodecError("Elegí una cámara local para comprobar el códec.")
    sock = None
    deadline = time.monotonic() + 7
    try:
        url = live_url(cam, subtype)
        endpoint = (clean_host(cam["host"]), int(cam["port"]))
        sock = socket.create_connection(endpoint, timeout=_remaining(deadline))
        status, headers, body = _request(sock, url, 1, None, deadline)
        if status == 401:
            if not cam.get("username") or not password:
                raise StreamCodecError(_AUTH)
            auth = _authorization(
                headers.get("www-authenticate", []), cam["username"], password, url
            )
            if any(v.lower() == "close" for v in headers.get("connection", [])):
                sock.close()
                sock = socket.create_connection(endpoint, timeout=_remaining(deadline))
            status, headers, body = _request(sock, url, 2, auth, deadline)
        if status in (401, 403):
            raise StreamCodecError(_AUTH)
        if status != 200:
            raise StreamCodecError("El equipo rechazó la descripción RTSP de este perfil.")
        types = headers.get("content-type", [])
        if len(types) != 1 or types[0].split(";", 1)[0].lower().strip() != "application/sdp":
            raise StreamCodecError(_UNKNOWN)
        return _video_codec(body)
    except (KeyError, ValueError, TypeError, OSError, UnicodeError):
        raise StreamCodecError(
            "No se pudo comprobar el códec en el puerto RTSP de esta cámara."
        ) from None
    finally:
        if sock is not None:
            sock.close()
