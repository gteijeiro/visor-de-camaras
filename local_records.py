"""Read-only catalog of recordings from compatible Dahua HTTP API cameras."""

from dataclasses import dataclass, field
from datetime import date, datetime
from http.client import HTTPException
import re
import ssl
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, quote
from urllib.request import (
    build_opener,
    HTTPDigestAuthHandler,
    HTTPPasswordMgrWithDefaultRealm,
    HTTPRedirectHandler,
    ProxyHandler,
)
from cameras import authority, clean_host


class CatalogError(Exception):
    """Safe-to-display status containing no raw server content."""


@dataclass(frozen=True)
class Recording:
    start: datetime
    end: datetime
    events: tuple
    flags: tuple
    file_path: str | None = field(default=None, repr=False)


def _clip_path(value):
    """Recognize local recording paths only, including Dahua's [R][0@0] suffixes."""
    if not isinstance(value, str) or not 1 <= len(value) <= 1024 or not value.startswith("/"):
        return None
    parts = value[1:].split("/")
    if len(parts) < 2 or not re.fullmatch(r"mnt|sd(?:card)?[0-9]*", parts[0]):
        return None
    if not parts[-1].lower().endswith((".dav", ".mp4")):
        return None
    for part in parts:
        if (
            not 1 <= len(part) <= 255
            or part in (".", "..")
            or part != part.strip()
            or not re.fullmatch(r"[\w .@():\[\]+-]+", part, re.ASCII)
        ):
            return None
    return value


def recording_file_url(cam, recording):
    """Build the documented Dahua RTSP file URI from a verified in-memory catalog row."""
    if cam.get("kind") != "local" or not isinstance(recording, Recording):
        return None
    path = _clip_path(recording.file_path)
    if path is None:
        return None
    try:
        target = authority(cam)
    except (AttributeError, KeyError, TypeError, ValueError):
        return None
    # Dahua's file URI starts with '/' followed by the recording's absolute path.
    # Keep both slashes. Never parse the camera-provided filename as a URL.
    return f"rtsp://{target}//" + "/".join(quote(part, safe="") for part in path[1:].split("/"))


@dataclass
class Catalog:
    recordings: list
    truncated: bool


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class _DigestOnce(HTTPDigestAuthHandler):
    def http_error_401(self, req, fp, code, msg, headers):
        if req.has_header("Authorization"):
            return None
        return super().http_error_401(req, fp, code, msg, headers)


def _transport(host, port, tls, username, password):
    host = clean_host(host)
    if not 1 <= port <= 65535:
        raise CatalogError("Revisá el puerto web.")
    if not username or not password:
        raise CatalogError("Guardá primero el usuario y la contraseña local en Editar cámara.")
    addr = f"[{host}]" if ":" in host else host
    url = f"{'https' if tls else 'http'}://{addr}:{port}/cgi-bin/mediaFileFind.cgi"
    passwords = HTTPPasswordMgrWithDefaultRealm()
    passwords.add_password(None, url, username, password)
    opener = build_opener(ProxyHandler({}), _NoRedirect(), _DigestOnce(passwords))

    def read(action, **params):
        query = urlencode({"action": action, **params}, quote_via=quote)
        try:
            with opener.open(url + "?" + query, timeout=4) as response:
                data = response.read(512 * 1024 + 1)
                if len(data) > 512 * 1024:
                    raise CatalogError("La cámara devolvió una página demasiado grande.")
                return data.decode("utf-8", errors="replace").strip()
        except HTTPError as exc:
            exc.close()
            if exc.code in (401, 403):
                raise CatalogError(
                    "Acceso rechazado. Verificá usuario, contraseña y permiso de grabaciones. La cámara debe admitir HTTP Digest."
                ) from None
            if 300 <= exc.code < 400:
                raise CatalogError(
                    "El equipo redirigió la consulta. Elegí el protocolo y el puerto correctos."
                ) from None
            raise CatalogError(
                f"No se pudo consultar el catálogo (HTTP {exc.code}). Verificá compatibilidad, protocolo y puerto."
            ) from None
        except URLError as exc:
            if isinstance(exc.reason, ssl.SSLCertVerificationError):
                raise CatalogError(
                    "No se pudo validar el certificado HTTPS de la cámara."
                ) from None
            raise CatalogError(
                "No hubo conexión. Revisá la red, el protocolo y el puerto web de la cámara."
            ) from None
        except (HTTPException, OSError, ValueError, UnicodeError):
            raise CatalogError(
                "No se pudo leer el catálogo con el protocolo y autenticación seleccionados."
            ) from None

    return read


def _parse_page(data):
    counts = re.findall(r"^[ \t]*found[ \t]*=[ \t]*([0-9]{1,3})[ \t]*\r?$", data, re.M)
    if len(counts) != 1 or int(counts[0]) > 100:
        raise CatalogError("El equipo no devolvió una lista de grabaciones compatible.")
    found = int(counts[0])
    entries = {}
    for line in data.split("\n"):
        match = re.fullmatch(
            r"items[ \t]*\[[ \t]*([0-9]{1,3})[ \t]*\][ \t]*\.[ \t]*([a-zA-Z]+)"
            r"(?:[ \t]*\[[ \t]*[0-9]{1,3}[ \t]*\])?[ \t]*=[ \t]*(.*)",
            line.removesuffix("\r").strip(" \t"),
        )
        if not match:
            continue
        i, field, value = match.groups()
        if field not in ("Type", "Events", "Flags", "StartTime", "EndTime", "FilePath"):
            continue
        value = value.strip(" \t")
        if len(value) >= 2 and value[0] in ('"', "'") and value[-1] == value[0]:
            value = value[1:-1]
        if field != "FilePath":
            value = "".join(c for c in value if c.isprintable()).strip()[:128]
        item = entries.setdefault(int(i), {})
        item.setdefault(field, []).append(value)
    rows = []
    photos = 0
    for item in entries.values():
        paths = set(item.get("FilePath", []))
        path = next(iter(paths)) if len(paths) == 1 else None
        inferred = path.rsplit(".", 1)[-1].lower() if path and "." in path else "dav"
        kind = item.get("Type", [inferred])[0].lower()
        if kind in ("jpg", "jpeg", "png", "bmp"):
            photos += 1
            continue
        if kind not in ("dav", "mp4"):
            continue
        try:
            start, end = (
                datetime.strptime(item[k][0], "%Y-%m-%d %H:%M:%S") for k in ("StartTime", "EndTime")
            )
        except (ValueError, KeyError):
            continue
        if start < end:
            rows.append(
                Recording(
                    start,
                    end,
                    tuple(filter(None, item.get("Events", []))),
                    tuple(filter(None, item.get("Flags", []))),
                    _clip_path(path),
                )
            )
    if (not found and entries) or (found and not rows and not (photos == found == len(entries))):
        raise CatalogError(
            "La cámara informó archivos, pero el visor no pudo interpretar la lista de grabaciones."
        )
    return found, rows


def _find(read, day, channel, cancelled):
    day = date.fromisoformat(day).isoformat()
    if not 1 <= channel <= 999:
        raise CatalogError("Canal inválido.")
    token = re.fullmatch(r"[ \t]*result[ \t]*=[ \t]*([0-9]{1,32})[ \t]*", read("factory.create"))
    if not token:
        raise CatalogError(
            "Este equipo no expuso el catálogo compatible de Dahua. Podés probar la reproducción por hora."
        )
    obj = {"object": token[1]}
    unique = set()
    truncated = False
    try:
        if read(
            "findFile",
            **obj,
            **{
                "condition.Channel": channel,
                "condition.StartTime": day + " 00:00:00",
                "condition.EndTime": day + " 23:59:59",
                "condition.Types[0]": "dav",
                "condition.Types[1]": "mp4",
            },
        ).upper() not in ("OK", "TRUE"):
            raise CatalogError(
                "El equipo rechazó la búsqueda. Revisá el canal y si la microSD o el grabador tienen material."
            )
        deadline = time.monotonic() + 30
        for _ in range(100):
            if cancelled() or time.monotonic() >= deadline:
                truncated = True
                break
            found, rows = _parse_page(read("findNextFile", **obj, count=100))
            if not found:
                break
            unique.update(rows)
        else:
            truncated = True
    finally:
        # Release only the temporary search handle. No operation changes a recording.
        for action in ("close", "destroy"):
            try:
                read(action, **obj)
            except CatalogError:
                pass
    return Catalog(
        sorted(unique, key=lambda r: (r.start, r.end, r.events, r.flags, r.file_path or "")),
        truncated,
    )


def search_recordings(cam, day, port, tls, password, cancelled=lambda: False):
    if cam.get("kind") != "local":
        raise CatalogError("Elegí primero una cámara local.")
    read = _transport(cam["host"], port, tls, cam["username"], password)
    return _find(read, day, int(cam["channel"]), cancelled)
