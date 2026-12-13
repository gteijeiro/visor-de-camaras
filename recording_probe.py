"""Read one RTSP description from the target camera before recording playback.

Only a time interval constructed by the viewer, or the exact file URI of a
supplied catalog entry, may be sent. An inconclusive result permits one normal
player attempt. The probe never requests media or follows RTSP reply URLs.
"""

from dataclasses import dataclass
from datetime import datetime
import re
import socket
import time
from urllib.parse import urlsplit

from cameras import clean_host, replay_url
from local_records import recording_file_url
from stream_codec import StreamCodecError, _authorization, _challenges, _remaining, _request


@dataclass(frozen=True)
class ReplayInspection:
    status: int | None
    outcome: str
    message: str


_INVALID = "La solicitud no coincide con un tramo o un archivo autorizado de esta cámara."
_UNKNOWN = "La consulta RTSP no fue concluyente. Se intentará abrir la grabación."
_DENIED = "La cámara rechazó el acceso a la grabación. Revisá el usuario, la clave y el permiso de reproducción."
_NO_TRAMO = "La cámara no encontró ese tramo o no ofrece grabaciones por esta vía. En Historial, elegí Tarjeta microSD y hacé clic en una franja de la línea de tiempo."
_UNAVAILABLE = "El equipo no admite esta solicitud de grabaciones por RTSP."
_TIMESTAMP = r"[0-9]{4}(?:_[0-9]{2}){5}"


def _authorized(cam, url, recording):
    if not isinstance(cam, dict) or cam.get("kind") != "local":
        return False
    if (
        not isinstance(url, str)
        or not url
        or len(url) > 4096
        or not url.isascii()
        or any(ord(c) < 33 or ord(c) == 127 for c in url)
    ):
        return False
    if recording is not None:
        return url == recording_file_url(cam, recording)
    try:
        parts = urlsplit(url)
        if parts.scheme != "rtsp" or parts.path != "/cam/playback":
            return False
        times = re.fullmatch(
            rf"channel=[0-9]{{1,3}}&starttime=({_TIMESTAMP})&endtime=({_TIMESTAMP})", parts.query
        )
        if not times:
            return False
        start, end = (datetime.strptime(field, "%Y_%m_%d_%H_%M_%S") for field in times.groups())
        return url == replay_url(cam, start, end)
    except (AttributeError, KeyError, TypeError, ValueError):
        return False


def _video_sdp(headers, body):
    mime = headers.get("content-type", [])
    if len(mime) != 1 or mime[0].split(";", 1)[0].strip().lower() != "application/sdp":
        return False
    if b"\0" in body or not body.strip():
        return False
    # A named video track is sufficient: the actual container/codec is the
    # player's job. Unknown codecs are not evidence that an interval is absent.
    return any(
        re.fullmatch(rb"m=video\s+[0-9]+(?:/[0-9]+)?\s+\S+\s+[0-9]+(?:\s+[0-9]+)*", line.strip())
        for line in body.splitlines()
    )


def inspect_replay(cam, password, url, *, recording=None):
    """Return safe UI guidance; never log URLs, SDP, challenges or raw exceptions."""
    if not _authorized(cam, url, recording):
        return ReplayInspection(None, "invalid", _INVALID)
    sock = None
    status = None
    authenticated = False
    deadline = time.monotonic() + 5
    try:
        endpoint = (clean_host(cam["host"]), int(cam["port"]))
        sock = socket.create_connection(endpoint, timeout=_remaining(deadline))
        status, headers, body = _request(sock, url, 1, None, deadline)
        if status == 401:
            if not cam.get("username") or not password:
                return ReplayInspection(status, "unknown", _UNKNOWN)
            auth = _authorization(
                headers.get("www-authenticate", []), cam["username"], password, url
            )
            if any(v.lower() == "close" for v in headers.get("connection", [])):
                sock.close()
                sock = socket.create_connection(endpoint, timeout=_remaining(deadline))
            status, headers, body = _request(sock, url, 2, auth, deadline)
            authenticated = True
        if status == 200:
            if _video_sdp(headers, body):
                return ReplayInspection(
                    status, "ready", "La cámara anunció una pista de video para esta grabación."
                )
        elif status in (401, 403) and authenticated:
            if status != 401 or not any(
                c.get("stale", "").lower() == "true"
                for c in _challenges(headers.get("www-authenticate", []))
            ):
                return ReplayInspection(status, "denied", _DENIED)
        elif status in (404, 457):
            return ReplayInspection(status, "not_found", _NO_TRAMO)
        elif status in (405, 501):
            return ReplayInspection(status, "unavailable", _UNAVAILABLE)
        elif 300 <= status < 400:
            # Do not hand a known redirect to another player with the camera's credentials.
            return ReplayInspection(
                status,
                "unavailable",
                "La cámara redirigió la solicitud. Se omitió esa dirección para proteger el acceso.",
            )
    except (StreamCodecError, AttributeError, KeyError, ValueError, TypeError, OSError):
        pass
    finally:
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass
    return ReplayInspection(status, "unknown", _UNKNOWN)
