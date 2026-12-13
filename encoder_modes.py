"""ONVIF Media1 encoder settings. All calls are scoped to one selected camera.

The encoder configuration is copied from the device with its namespace context.
Only the two Resolution fields are edited. No RTSP URI is exposed or followed.
"""

from __future__ import annotations

import base64
from dataclasses import dataclass, replace
from datetime import datetime, timezone
import hashlib
from http.client import HTTPException
import os
import time
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlsplit
from urllib.request import (
    build_opener,
    HTTPDigestAuthHandler,
    HTTPPasswordMgrWithDefaultRealm,
    HTTPRedirectHandler,
    ProxyHandler,
    Request,
)
from xml.dom import Node, minidom
from xml.parsers.expat import ExpatError
from xml.sax.saxutils import escape

from cameras import clean_host
from stream_codec import StreamCodecError, probe_video_codec

SOAP = "http://www.w3.org/2003/05/soap-envelope"
M = "http://www.onvif.org/ver10/media/wsdl"
D = "http://www.onvif.org/ver10/device/wsdl"
T = "http://www.onvif.org/ver10/schema"
W = "http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-wssecurity-secext-1.0.xsd"
U = "http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-wssecurity-utility-1.0.xsd"
POLICY = "http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-"
XMLNS = "http://www.w3.org/2000/xmlns/"
LIMIT = 512 * 1024


class EncoderError(Exception):
    """Safe to show to the user. Never include network data or URLs."""


class _Unavailable(EncoderError):
    """The camera does not expose this call."""


@dataclass(frozen=True)
class EncoderMode:
    token: str
    name: str
    profile_names: tuple[str, ...]
    codec: str
    width: int
    height: int
    sizes: tuple[tuple[int, int], ...]
    fps: int | None
    bitrate: int | None
    fps_range: tuple[int, int] | None
    bitrate_range: tuple[int, int] | None
    subtype: int | None
    media2: bool = False


def _elements(node):
    return (n for n in node.childNodes if n.nodeType == Node.ELEMENT_NODE) if node else ()


def _children(node, ns, key):
    return [n for n in _elements(node) if n.namespaceURI == ns and n.localName == key]


def _child(node, ns, key):
    items = _children(node, ns, key)
    return items[0] if len(items) == 1 else None


def _value(node):
    return (
        "".join(
            n.data
            for n in node.childNodes
            if n.nodeType in (Node.TEXT_NODE, Node.CDATA_SECTION_NODE)
        ).strip()
        if node
        else ""
    )


def _field(node, key):
    return _value(_child(node, T, key))


def _number(value):
    try:
        return int(value) if len(value) <= 10 and value.isascii() and value.isdecimal() else None
    except ValueError:
        return None


def _size(node):
    return (_number(_field(node, "Width")), _number(_field(node, "Height")))


def _valid_size(s):
    return len(s) == 2 and all(type(v) is int and 0 < v <= 65535 for v in s)


def _fragment(node):
    """Preserve inherited xmlns bindings, including prefixes in QName-valued extensions."""
    result = node.cloneNode(True)
    parent = node.parentNode
    while parent and parent.nodeType == Node.ELEMENT_NODE:
        for att in parent.attributes.values():
            if att.namespaceURI == XMLNS and not result.hasAttribute(att.name):
                result.setAttributeNS(XMLNS, att.name, att.value)
        parent = parent.parentNode
    return result


def _config_signature(node):
    # Ignore only inter-element indentation, XML namespace aliasing, comments and PI.
    attrs = sorted(
        (a.namespaceURI or "", a.localName, a.value)
        for a in node.attributes.values()
        if a.namespaceURI != XMLNS
    )
    return (
        node.namespaceURI,
        node.localName,
        attrs,
        _value(node),
        [_config_signature(n) for n in _elements(node)],
    )


def _envelope(user, password, namespace, action, body):
    nonce = os.urandom(20)
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    digest = base64.b64encode(
        hashlib.sha1(nonce + now.encode() + password.encode()).digest()
    ).decode()
    enc = base64.b64encode(nonce).decode()
    return (
        f'<s:Envelope xmlns:s="{SOAP}" xmlns:w="{W}" xmlns:u="{U}" xmlns:m="{namespace}" xmlns:tt="{T}">'
        '<s:Header><w:Security s:mustUnderstand="true"><w:UsernameToken>'
        f'<w:Username>{escape(user)}</w:Username><w:Password Type="{POLICY}username-token-profile-1.0#PasswordDigest">'
        f'{digest}</w:Password><w:Nonce EncodingType="{POLICY}soap-message-security-1.0#Base64Binary">{enc}</w:Nonce>'
        f"<u:Created>{now}</u:Created></w:UsernameToken></w:Security></s:Header>"
        f"<s:Body><m:{action}>{body}</m:{action}></s:Body></s:Envelope>"
    ).encode()


def _parse(data, ns, action):
    if (
        not data
        or len(data) > LIMIT
        or b"\0" in data
        or b"<!DOCTYPE" in data.upper()
        or b"<!ENTITY" in data.upper()
    ):
        raise EncoderError("Respuesta ONVIF ilegible o demasiado grande.")
    try:
        doc = minidom.parseString(data)
    except (ValueError, ExpatError, LookupError):
        raise EncoderError("El equipo no devolvió XML ONVIF válido.") from None
    stack = [(doc.documentElement, 0)]
    count = 0
    while stack:
        el, depth = stack.pop()
        count += 1
        if count > 12000 or depth > 48:
            raise EncoderError("Respuesta ONVIF demasiado compleja.")
        stack.extend((child, depth + 1) for child in _elements(el))
    if doc.documentElement.namespaceURI != SOAP or doc.documentElement.localName != "Envelope":
        raise EncoderError("La cámara no devolvió una respuesta SOAP 1.2.")
    body = _child(doc.documentElement, SOAP, "Body")
    fault = _child(body, SOAP, "Fault")
    if fault:
        values = {_value(x).split(":")[-1] for x in fault.getElementsByTagNameNS(SOAP, "Value")}
        if values & {
            "NotAuthorized",
            "FailedAuthentication",
            "InvalidSecurity",
            "MessageExpired",
        }:
            raise EncoderError(
                "Acceso ONVIF rechazado. Revisá los permisos del usuario y la hora de la cámara."
            )
        raise _Unavailable("La cámara rechazó la operación ONVIF o no la admite.")
    result = _child(body, ns, action + "Response")
    if not result:
        raise _Unavailable("La cámara no devolvió la operación ONVIF solicitada.")
    return result


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


class _Digest(HTTPDigestAuthHandler):
    def http_error_401(self, req, fp, code, msg, headers):
        if req.has_header("Authorization"):
            return None
        return super().http_error_401(req, fp, code, msg, headers)


def _media_url(url, host, tls):
    try:
        u = urlsplit(url)
        if (
            u.scheme != ("https" if tls else "http")
            or clean_host(u.hostname or "") != host
            or u.username is not None
            or u.password is not None
            or not u.path.startswith("/")
            or u.fragment
            or u.query
            or u.port == 0
            or "\\" in url
            or any(ord(c) < 33 for c in url)
        ):
            return None
        return u.geturl()
    except ValueError:
        return None


def _subtype(uri, cam):
    try:
        u = urlsplit(uri)
        if (
            u.scheme != "rtsp"
            or clean_host(u.hostname or "") != clean_host(cam["host"])
            or (u.port or 554) != int(cam["port"])
            or u.path != "/cam/realmonitor"
            or u.fragment
        ):
            return None
        q = parse_qs(u.query, keep_blank_values=True, max_num_fields=20)
        subtype = q.get("subtype", [])
        if q.get("channel") == [str(int(cam["channel"]))] and len(subtype) == 1:
            number = _number(subtype[0])
            if number is not None and 0 <= number <= 255:
                return number
    except (ValueError, TypeError, KeyError):
        pass
    return None


class _Client:
    def __init__(self, cam, password, http_port, tls):
        if cam.get("kind") != "local" or not cam.get("username") or not password:
            raise EncoderError("Se necesita una cámara local con su usuario y clave ONVIF.")
        try:
            host = self.host = clean_host(cam["host"])
            if type(http_port) is not int or not 1 <= http_port <= 65535:
                raise ValueError()
        except (ValueError, KeyError):
            raise EncoderError("La dirección o el puerto ONVIF no es válido.") from None
        self.cam, self.user, self.password, self.tls = (
            cam,
            cam["username"],
            password,
            tls,
        )
        origin = f"{'https' if tls else 'http'}://{'[' + host + ']' if ':' in host else host}:{http_port}"
        self.device = origin + "/onvif/device_service"
        self.media = origin + "/onvif/media_service"
        self.passwords = HTTPPasswordMgrWithDefaultRealm()
        self.opener = build_opener(ProxyHandler({}), _NoRedirect(), _Digest(self.passwords))
        self.deadline = time.monotonic() + 45
        try:
            res = self.call(D, "GetCapabilities", "<m:Category>Media</m:Category>")
            cap = _child(res, D, "Capabilities")
            xaddr = _value(_child(_child(cap, T, "Media"), T, "XAddr"))
            self.media = _media_url(xaddr, host, tls) or self.media
        except _Unavailable:
            pass

    def call(self, ns, action, body=""):
        url = self.device if ns == D else self.media
        timeout = min(5, self.deadline - time.monotonic())
        if timeout <= 0:
            raise EncoderError("Se agotó el tiempo de consulta ONVIF.")
        self.passwords.add_password(None, url, self.user, self.password)
        data = _envelope(self.user, self.password, ns, action, body)
        req = Request(
            url,
            data,
            {"Content-Type": f'application/soap+xml; charset=utf-8; action="{ns}/{action}"'},
        )
        try:
            with self.opener.open(req, timeout=timeout) as response:
                return _parse(response.read(LIMIT + 1), ns, action)
        except HTTPError as e:
            try:
                if e.code in (401, 403):
                    raise EncoderError(
                        "Acceso ONVIF rechazado. Revisá el usuario y los permisos."
                    ) from None
                if e.code == 500:
                    _parse(e.read(LIMIT + 1), ns, action)
                if e.code in (404, 405, 501):
                    raise _Unavailable("El servicio ONVIF solicitado no está disponible.") from None
                raise EncoderError(f"El servicio ONVIF devolvió HTTP {e.code}.") from None
            finally:
                e.close()
        except (URLError, OSError, HTTPException, ValueError):
            raise EncoderError(
                "No se pudo contactar el servicio ONVIF. Revisá la red, el puerto y el certificado si usás HTTPS."
            ) from None


def _text_field(name, val):
    return f"<m:{name}>{escape(val)}</m:{name}>"


def _profiles(client):
    profiles = _children(client.call(M, "GetProfiles"), M, "Profiles")
    if len(profiles) > 32:
        raise EncoderError("Hay demasiados perfiles para esta consulta ONVIF.")
    grouped = {}
    for profile in profiles:
        ptoken = profile.getAttribute("token")
        cfg = _child(profile, T, "VideoEncoderConfiguration")
        token = cfg.getAttribute("token") if cfg else ""
        if not token or not ptoken:
            continue
        name = _field(profile, "Name") or "Perfil sin nombre"
        stream = (
            "<m:StreamSetup><tt:Stream>RTP-Unicast</tt:Stream><tt:Transport>"
            "<tt:Protocol>RTSP</tt:Protocol></tt:Transport></m:StreamSetup>"
            + _text_field("ProfileToken", ptoken)
        )
        mapped = None
        try:
            info = _child(client.call(M, "GetStreamUri", stream), M, "MediaUri")
            mapped = _subtype(_field(info, "Uri"), client.cam)
        except _Unavailable:
            pass
        grouped.setdefault(token, []).append((name, ptoken, mapped, cfg))
    refs = {}
    for token, rows in grouped.items():
        for _, _, subtype, _ in rows:
            if subtype is not None:
                refs.setdefault(subtype, set()).add(token)
    return {
        token: [
            (name, pt, sub if sub is not None and len(refs[sub]) == 1 else None, cfg)
            for name, pt, sub, cfg in rows
        ]
        for token, rows in grouped.items()
    }


def _range(blocks, key):
    candidates = set()
    for block in blocks:
        field = _child(block, T, key)
        lo = _number(_field(field, "Min"))
        hi = _number(_field(field, "Max"))
        if lo is not None and hi is not None and lo <= hi:
            candidates.add((lo, hi))
    return next(iter(candidates)) if len(candidates) == 1 else None


def _read_mode(client, token, profiles):
    cfg = profiles[0][3]
    codec = _field(cfg, "Encoding")
    wh = _size(_child(cfg, T, "Resolution"))
    if not _valid_size(wh):
        raise EncoderError("La cámara no informó la resolución del perfil.")
    # Include extensions for bitrate and additional supported sizes for this codec only.
    name = {"H264": "H264", "JPEG": "JPEG", "MPEG4": "MPEG4"}.get(codec)
    sets = []
    fps_ranges = []
    bit_ranges = []
    for _, ptoken, _, _ in profiles:
        try:
            opts = _child(
                client.call(
                    M,
                    "GetVideoEncoderConfigurationOptions",
                    _text_field("ConfigurationToken", token) + _text_field("ProfileToken", ptoken),
                ),
                M,
                "Options",
            )
        except _Unavailable:
            opts = None
        blocks = (
            [
                b
                for b in (
                    _child(opts, T, name),
                    _child(_child(opts, T, "Extension"), T, name),
                )
                if b
            ]
            if name
            else []
        )
        sets.append(
            {
                s
                for b in blocks
                for r in _children(b, T, "ResolutionsAvailable")
                if _valid_size(s := _size(r))
            }
        )
        fps_ranges.append(_range(blocks, "FrameRateRange"))
        bit_ranges.append(_range(blocks, "BitrateRange"))
    choices = set.intersection(*sets) if sets else set()
    mapped = {p[2] for p in profiles}
    rate = _child(cfg, T, "RateControl")
    return EncoderMode(
        token,
        _field(cfg, "Name") or "Codificador",
        tuple(p[0] for p in profiles),
        codec,
        *wh,
        tuple(sorted(choices, key=lambda s: (s[0] * s[1], s), reverse=True)),
        _number(_field(rate, "FrameRateLimit")),
        _number(_field(rate, "BitrateLimit")),
        fps_ranges[0] if len(set(fps_ranges)) == 1 else None,
        bit_ranges[0] if len(set(bit_ranges)) == 1 else None,
        next(iter(mapped)) if len(mapped) == 1 else None,
    )


def get_modes(cam, password, *, http_port=80, tls=False):
    from encoder_media2 import Media2Conflict, get_media2_mode

    client = _Client(cam, password, http_port, tls)
    modes = []
    for t, profiles in _profiles(client).items():
        mode = _read_mode(client, t, profiles)
        if mode.subtype is not None:
            try:
                mode = get_media2_mode(cam, password, mode, None, http_port=http_port, tls=tls)
            except Media2Conflict:
                # Viewing remains available, but this encoder is shared by
                # streams that cannot be isolated for a physical change.
                mode = replace(mode, sizes=())
            except EncoderError:
                # Old firmware often exposes only Media1. Its advertised sizes
                # remain useful; verify the actual codec before sending any write.
                pass
        modes.append(mode)
    return modes


def _configuration(client, token):
    node = _child(
        client.call(M, "GetVideoEncoderConfiguration", _text_field("ConfigurationToken", token)),
        M,
        "Configuration",
    )
    if not node or node.getAttribute("token") != token:
        raise EncoderError("La configuración obtenida no corresponde al perfil elegido.")
    return _fragment(node)


def _write(client, node):
    client.call(
        M,
        "SetVideoEncoderConfiguration",
        node.toxml() + "<m:ForcePersistence>true</m:ForcePersistence>",
    )


def _applied_mode(actual, requested, mode, size):
    # Cameras may recompute the rate for the chosen resolution. Accept only
    # that numeric change; verify the rest of the complete encoder XML.
    test = actual.cloneNode(True)
    field = _child(_child(test, T, "RateControl"), T, "BitrateLimit")
    desired = _field(_child(requested, T, "RateControl"), "BitrateLimit")
    rate = _number(_value(field))
    if field is not None and rate is not None and rate > 0 and _number(desired) is not None:
        if mode.bitrate_range and not mode.bitrate_range[0] <= rate <= mode.bitrate_range[1]:
            return None
        for ch in tuple(field.childNodes):
            field.removeChild(ch)
        field.appendChild(field.ownerDocument.createTextNode(desired))
    if _config_signature(test) != _config_signature(requested):
        return None
    return replace(mode, width=size[0], height=size[1], bitrate=rate)


def set_resolution(cam, password, mode, size, *, http_port=80, tls=False):
    if (
        not isinstance(mode, EncoderMode)
        or mode.subtype is None
        or not isinstance(size, tuple)
        or not _valid_size(size)
        or size not in mode.sizes
    ):
        raise EncoderError("Elegí una resolución anunciada por un perfil identificado.")
    if mode.media2:
        from encoder_media2 import set_media2_resolution

        try:
            actual = probe_video_codec(cam, password, mode.subtype)
        except StreamCodecError as exc:
            raise EncoderError(f"{exc} No se escribió en la cámara.") from None
        if actual != mode.codec:
            raise EncoderError(
                "El códec del video difiere del perfil consultado. Volvé a consultar la cámara."
            )
        return set_media2_resolution(
            cam, password, mode, size, actual, http_port=http_port, tls=tls
        )
    client = _Client(cam, password, http_port, tls)
    profiles = _profiles(client).get(mode.token)
    if not profiles:
        raise EncoderError("El perfil cambió. Volvé a consultar las opciones.")
    current = _read_mode(client, mode.token, profiles)
    if (
        current.subtype,
        current.codec,
        current.width,
        current.height,
        current.profile_names,
    ) != (
        mode.subtype,
        mode.codec,
        mode.width,
        mode.height,
        mode.profile_names,
    ) or size not in current.sizes:
        raise EncoderError("Las opciones del perfil cambiaron. Volvé a consultar antes de aplicar.")
    old = _configuration(client, mode.token)
    if _field(old, "Encoding") != current.codec or _size(_child(old, T, "Resolution")) != (
        current.width,
        current.height,
    ):
        raise EncoderError("La configuración del codificador cambió. Consultá de nuevo.")
    if (current.width, current.height) == size:
        return current
    try:
        original_codec = probe_video_codec(cam, password, current.subtype)
    except StreamCodecError as exc:
        raise EncoderError(f"{exc} No se escribió en la cámara.") from None
    if original_codec != current.codec:
        raise EncoderError(
            f"El video usa {original_codec} y ONVIF informa {current.codec}. "
            "Para conservar el códec, cambiá la resolución en la app del fabricante. "
            "Podés ver ambos perfiles desde el visor."
        )
    new = old.cloneNode(True)
    res = _child(new, T, "Resolution")
    for field, number in zip(("Width", "Height"), size):
        node = _child(res, T, field)
        for ch in tuple(node.childNodes):
            node.removeChild(ch)
        node.appendChild(node.ownerDocument.createTextNode(str(number)))
    base = _config_signature(old)
    client.deadline = time.monotonic() + 20
    try:
        _write(client, new)
    except EncoderError:
        # Even a timed out write can have reached the camera. Check before
        # considering another change to the device.
        pass
    try:
        observed = _configuration(client, mode.token)
    except EncoderError:
        observed = None
    if observed is not None:
        applied = _applied_mode(observed, new, current, size)
        if applied:
            try:
                if probe_video_codec(cam, password, current.subtype) == original_codec:
                    return applied
            except StreamCodecError:
                # A camera may briefly take RTSP offline to restart the encoder.
                # The management read confirmed the requested configuration.
                raise EncoderError(
                    f"La cámara confirmó {size[0]} × {size[1]}, pero todavía no se pudo "
                    "verificar el códec del video. Volvé a ver el perfil para comprobar la imagen."
                ) from None
        elif _config_signature(observed) == base:
            raise EncoderError("No se aplicó el cambio. Se verificó la configuración original.")
    try:
        client.deadline = time.monotonic() + 15
        _write(client, old)
        if (
            _config_signature(_configuration(client, mode.token)) != base
            or probe_video_codec(cam, password, current.subtype) != original_codec
        ):
            raise EncoderError()
    except (EncoderError, StreamCodecError):
        raise EncoderError(
            "No se pudo confirmar la restauración. Revisá el perfil en la cámara antes de volver a cambiarlo."
        ) from None
    raise EncoderError(
        "No se pudo confirmar el cambio. Se restauró y verificó la configuración original."
    ) from None
