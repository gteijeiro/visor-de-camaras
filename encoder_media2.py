"""ONVIF Media2 resolution changes scoped to one verified local RTSP profile.

The Media2 configuration document and advertised combinations are independent
of the Media1 codec label. This module never issues a Media1 write or treats
a list of *compatible* encoders as proof of which one is assigned.
"""

from __future__ import annotations

from dataclasses import replace
import math
import time
from urllib.request import build_opener, HTTPPasswordMgrWithDefaultRealm, ProxyHandler

from cameras import clean_host
import encoder_modes as m
from encoder_modes import EncoderError
from stream_codec import StreamCodecError, probe_video_codec

M2 = "http://www.onvif.org/ver20/media/wsdl"
T = m.T
_NO_MATCH = "Media2 no pudo identificar de forma inequívoca el codificador de este perfil RTSP."
_CHANGED = "El perfil Media2 cambió. Volvé a consultar sus opciones antes de aplicar."
_CODEC = "Media2 y el video RTSP no coinciden en el códec. No se escribió en la cámara."


class Media2Conflict(EncoderError):
    """Media2 found conflicting profile assignments; do not offer a Media1 write."""


class _Media2Client(m._Client):
    """Use the common bounded SOAP transport, but no accounts or alternate XAddrs."""

    def __init__(self, cam, password, http_port, tls):
        if cam.get("kind") != "local" or not cam.get("username") or not password:
            raise EncoderError("Se necesita una cámara local con su usuario y clave ONVIF.")
        try:
            host = self.host = clean_host(cam["host"])
            if type(http_port) is not int or not 1 <= http_port <= 65535:
                raise ValueError()
        except (ValueError, KeyError):
            raise EncoderError("La dirección o el puerto ONVIF no es válido.") from None
        self.cam, self.user, self.password, self.tls = cam, cam["username"], password, tls
        addr = "[" + host + "]" if ":" in host else host
        self.media = f"{'https' if tls else 'http'}://{addr}:{http_port}/onvif/media2_service"
        self.passwords = HTTPPasswordMgrWithDefaultRealm()
        self.opener = build_opener(ProxyHandler({}), m._NoRedirect(), m._Digest(self.passwords))
        self.deadline = time.monotonic() + 45

    def request(self, action, body=""):
        return self.call(M2, action, body)


def _codec(value):
    name = value.upper().strip().removeprefix("VIDEO/")
    return {
        "H264": "H264",
        "H.264": "H264",
        "H265": "H265",
        "H.265": "H265",
        "HEVC": "H265",
        "JPEG": "JPEG",
        "MP4V-ES": "MPEG4",
        "MPEG4": "MPEG4",
    }.get(name)


def _frame_rate(text):
    try:
        n = float(text)
        if math.isfinite(n) and 0 < n <= 1000:
            return int(n) if n.is_integer() else n
    except (ValueError, OverflowError):
        pass
    return None


def _mapping(client, subtype):
    res = client.request("GetProfiles", m._text_field("Type", "VideoEncoder"))
    profiles = m._children(res, M2, "Profiles")
    if not profiles or len(profiles) > 32:
        raise EncoderError(_NO_MATCH)
    records = []
    for profile in profiles:
        ptoken = profile.getAttribute("token")
        config_set = m._child(profile, M2, "Configurations")
        cfg = m._child(config_set, M2, "VideoEncoder")
        if not cfg:
            continue
        encoder = cfg.getAttribute("token")
        if not encoder:
            raise Media2Conflict(_NO_MATCH)
        name = m._value(m._child(profile, M2, "Name")) or "Perfil sin nombre"
        mapped = None
        if ptoken:
            try:
                res = client.request(
                    "GetStreamUri",
                    m._text_field("Protocol", "RTSP") + m._text_field("ProfileToken", ptoken),
                )
                mapped = m._subtype(m._value(m._child(res, M2, "Uri")), client.cam)
            except m._Unavailable:
                pass
        records.append((ptoken, encoder, name, mapped))
    encoders = {enc for _, enc, _, sub in records if sub == subtype}
    if not encoders:
        raise EncoderError(_NO_MATCH)
    if len(encoders) > 1:
        raise Media2Conflict(_NO_MATCH)
    token = next(iter(encoders))
    if any(sub != subtype for _, enc, _, sub in records if enc == token):
        raise Media2Conflict(
            "Este codificador también está asociado a otro flujo o a un perfil sin identificar. "
            "No se puede cambiar sólo la resolución del flujo elegido."
        )
    peers = [(pt, name) for pt, enc, name, _ in records if enc == token]
    if len({pt for pt, _ in peers}) != len(peers):
        raise Media2Conflict(_NO_MATCH)
    return token, peers


def _config(client, token):
    res = client.request(
        "GetVideoEncoderConfigurations", m._text_field("ConfigurationToken", token)
    )
    rows = [n for n in m._children(res, M2, "Configurations") if n.getAttribute("token") == token]
    if len(rows) != 1:
        raise EncoderError(_NO_MATCH)
    cfg = m._fragment(rows[0])
    # Get uses Configurations; Set expects a singular Configuration parameter.
    name = (cfg.prefix + ":" if cfg.prefix else "") + "Configuration"
    return cfg.ownerDocument.renameNode(cfg, M2, name)


def _compatible(block, cfg, fps):
    advertised = block.getAttribute("ProfilesSupported").split()
    profile = cfg.getAttribute("Profile")
    if profile and advertised and profile not in advertised:
        return False
    rates = block.getAttribute("FrameRatesSupported").split()
    if rates and fps is not None and fps not in {_frame_rate(x) for x in rates}:
        return False
    gov = m._number(cfg.getAttribute("GovLength"))
    bounds = block.getAttribute("GovLengthRange").split()
    if gov is not None and bounds:
        lohi = [m._number(x) for x in bounds]
        if len(lohi) != 2 or None in lohi or not lohi[0] <= gov <= lohi[1]:
            return False
    return True


def _snapshot(client, mode, actual_codec):
    if (
        not isinstance(mode, m.EncoderMode)
        or type(mode.subtype) is not int
        or not 0 <= mode.subtype <= 255
    ):
        raise EncoderError(_NO_MATCH)
    token, peers = _mapping(client, mode.subtype)
    cfg = _config(client, token)
    codec = _codec(m._field(cfg, "Encoding"))
    if codec is None or (actual_codec is not None and codec != actual_codec):
        raise EncoderError(_CODEC)
    size = m._size(m._child(cfg, T, "Resolution"))
    if not m._valid_size(size):
        raise EncoderError(_NO_MATCH)
    rate = m._child(cfg, T, "RateControl")
    fps = _frame_rate(m._field(rate, "FrameRateLimit"))
    bitrate = m._number(m._field(rate, "BitrateLimit"))
    groups = []
    for ptoken, _ in peers:
        selectors = m._text_field("ConfigurationToken", token)
        if len(peers) > 1:
            selectors += m._text_field("ProfileToken", ptoken)
        opts = client.request("GetVideoEncoderConfigurationOptions", selectors)
        choices = []
        for o in m._children(opts, M2, "Options"):
            if _codec(m._field(o, "Encoding")) != codec or not _compatible(o, cfg, fps):
                continue
            sizes = {
                s
                for field in m._children(o, T, "ResolutionsAvailable")
                if m._valid_size(s := m._size(field))
            }
            bounds = m._range([o], "BitrateRange")
            choices.append(
                (
                    sizes,
                    bounds,
                    tuple(
                        f
                        for x in o.getAttribute("FrameRatesSupported").split()
                        if (f := _frame_rate(x)) is not None
                    ),
                )
            )
        groups.append(choices)
    sizes = set.intersection(*[set().union(*(s for s, _, _ in g)) for g in groups])
    bitrate_ranges = {r for g in groups for _, r, _ in g}
    rates = [{x for _, _, rr in g for x in rr} for g in groups]
    fr = set.intersection(*rates)
    snapshot = replace(
        mode,
        media2=True,
        token=token,
        profile_names=tuple(name for _, name in peers),
        name=m._field(cfg, "Name") or mode.name,
        codec=codec,
        width=size[0],
        height=size[1],
        sizes=tuple(sorted(sizes, key=lambda s: (s[0] * s[1], s), reverse=True)),
        fps=fps,
        bitrate=bitrate,
        bitrate_range=next(iter(bitrate_ranges)) if len(bitrate_ranges) == 1 else None,
        fps_range=(min(fr), max(fr)) if fr else None,
    )
    return snapshot, cfg, groups


def get_media2_mode(cam, password, mode, actual_codec=None, *, http_port=80, tls=False):
    """Read the selected encoder and its supported sizes; a supplied RTSP codec must match."""
    client = _Media2Client(cam, password, http_port, tls)
    return _snapshot(client, mode, actual_codec)[0]


def _probe(cam, password, subtype):
    try:
        return probe_video_codec(cam, password, subtype)
    except StreamCodecError as exc:
        raise EncoderError(str(exc)) from None


def _set_size(cfg, size):
    out = cfg.cloneNode(True)
    res = m._child(out, T, "Resolution")
    for key, value in zip(("Width", "Height"), size):
        el = m._child(res, T, key)
        for n in tuple(el.childNodes):
            el.removeChild(n)
        el.appendChild(el.ownerDocument.createTextNode(str(value)))
    return out


def _rate_allowed(groups, size, rate):
    return rate is None or all(
        any(
            size in sizes and (bounds is None or bounds[0] <= rate <= bounds[1])
            for sizes, bounds, _ in group
        )
        for group in groups
    )


def set_media2_resolution(cam, password, mode, size, actual_codec, *, http_port=80, tls=False):
    """Write only resolution, verify Media2 XML and a fresh RTSP DESCRIBE, or restore."""
    if not isinstance(size, tuple) or not m._valid_size(size) or not actual_codec:
        raise EncoderError("Faltan una resolución válida y el códec verificado del video.")
    client = _Media2Client(cam, password, http_port, tls)
    current, old, _ = _snapshot(client, mode, actual_codec)
    if (mode.width, mode.height) != (current.width, current.height) or (
        mode.media2
        and (mode.token, mode.codec, mode.profile_names)
        != (current.token, current.codec, current.profile_names)
    ):
        raise EncoderError(_CHANGED)
    if size not in current.sizes:
        raise EncoderError(
            "La cámara no anuncia esa resolución para el códec y el perfil Media2 actuales."
        )
    if _probe(cam, password, current.subtype) != actual_codec:
        raise EncoderError(_CODEC)
    if (current.width, current.height) == size:
        return current
    new = _set_size(old, size)
    base = m._config_signature(old)
    client.deadline = time.monotonic() + 20

    def write(node):
        client.request("SetVideoEncoderConfiguration", node.toxml())

    try:
        write(new)
    except EncoderError:
        # Check what was committed even when the network dropped the reply.
        pass
    try:
        observed = _config(client, current.token)
    except EncoderError:
        observed = None
    if observed is not None:
        # Some cameras advertise bitrate ranges for their *active* size and then select a
        # new bitrate after resizing. Permit only that specific numeric adjustment, and
        # only after a fresh options query verifies the bound for the new size.
        result = m._applied_mode(observed, new, replace(current, bitrate_range=None), size)
        if result and result.bitrate != current.bitrate:
            try:
                fresh, fresh_cfg, fresh_groups = _snapshot(client, current, actual_codec)
                if (
                    fresh.token != current.token
                    or m._config_signature(fresh_cfg) != m._config_signature(observed)
                    or not _rate_allowed(fresh_groups, size, result.bitrate)
                ):
                    result = None
                else:
                    result = fresh
            except EncoderError:
                result = None
        if result:
            try:
                live = _probe(cam, password, current.subtype)
            except EncoderError:
                raise EncoderError(
                    "Media2 confirmó la resolución. No se pudo verificar el códec tras reiniciar el video. Volvé a abrir el perfil."
                ) from None
            if live == actual_codec:
                return result
        elif m._config_signature(observed) == base:
            if _probe(cam, password, current.subtype) == actual_codec:
                raise EncoderError(
                    "No se aplicó el cambio. Se verificó la configuración Media2 original."
                )
    try:
        client.deadline = time.monotonic() + 15
        write(old)
        if (
            m._config_signature(_config(client, current.token)) != base
            or _probe(cam, password, current.subtype) != actual_codec
        ):
            raise EncoderError()
    except EncoderError:
        raise EncoderError(
            "No se pudo confirmar la restauración del perfil Media2. Revisá la resolución y el códec desde la cámara."
        ) from None
    raise EncoderError(
        "No se pudo confirmar el cambio. Se restauraron y verificaron el perfil Media2 y su códec original."
    )
