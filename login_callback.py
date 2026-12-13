"""Validate manually transferred OAuth codes from the project owner's Imou callback.

Imou documents a notification to the registered server. The viewer does not open
a port, poll another system, or assume that the browser will redirect to the Mac.
Local checks only recognize the callback destination and syntax. The official
token endpoint validates the grant against the project and its registered URI.
"""

from __future__ import annotations

import ipaddress
import re
from collections import Counter
from urllib.parse import parse_qsl, urlsplit

from imou_cloud import CloudError

_MAX_URL = 8192
_MAX_CODE = 4096
_CALLBACK_HINT = (
    "Ingresá la URL HTTPS registrada en Imou que recibe el código de autorización. "
    "El servicio de Imou debe poder acceder a ella desde internet."
)
_CODE_HINT = "Pegá el código de autorización o la URL completa recibida por el callback registrado."


def _parse_url(value):
    """Only inspect a value locally. No resolution, requests or logging."""
    if (
        not isinstance(value, str)
        or not value
        or len(value) > _MAX_URL
        or any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in value)
        or "\\" in value
        or "#" in value
        or re.search(r"%(?![a-fA-F0-9]{2})", value)
    ):
        raise ValueError()
    parts = urlsplit(value)
    host = parts.hostname
    if (
        not host
        or parts.scheme != "https"
        or parts.username is not None
        or parts.password is not None
    ):
        raise ValueError()
    # Parsing .port may itself fail if malformed.
    port = parts.port if parts.port is not None else 443
    if not 1 <= port <= 65535:
        raise ValueError()
    try:
        literal = ipaddress.ip_address(host)
    except ValueError:
        host = host.rstrip(".").encode("idna").decode("ascii").lower()
        labels = host.split(".")
        if (
            len(labels) < 2
            or len(host) > 253
            or labels[-1].isdigit()
            or host.endswith((".localhost", ".local", ".internal", ".home.arpa"))
            or any(not re.fullmatch(r"[a-z0-9](?:[-a-z0-9]{0,61}[a-z0-9])?", s) for s in labels)
        ):
            raise ValueError() from None
    else:
        if not literal.is_global or literal.is_multicast or "%" in host:
            raise ValueError()
        host = literal.compressed
    query = parse_qsl(
        parts.query, keep_blank_values=True, strict_parsing=True, max_num_fields=64, errors="strict"
    )
    return (parts.scheme, host, port, parts.path or "/"), query


def validate_callback(callback: str) -> str:
    """Return the exact registered string, so the token exchange can use it unchanged."""
    try:
        _, query = _parse_url(callback)
        if any(key in {"code", "error"} for key, _ in query):
            raise ValueError()
    except (TypeError, ValueError):
        raise CloudError(_CALLBACK_HINT) from None
    return callback


def auth_code(value: str, callback: str) -> str:
    """Recognize an opaque code or extract one from the registered destination."""
    validate_callback(callback)
    try:
        if not isinstance(value, str) or len(value) > _MAX_URL:
            raise ValueError()
        if "://" in value:
            source, fields = _parse_url(value)
            target, expected = _parse_url(callback)
            if source != target:
                raise ValueError()
            codes = [v for k, v in fields if k == "code"]
            if len(codes) != 1 or any(k == "error" for k, _ in fields):
                raise ValueError()
            # Preserve even repeated parameters that identify the registered callback.
            keys = {k for k, _ in expected}
            if Counter((k, v) for k, v in fields if k in keys) != Counter(expected):
                raise ValueError()
            value = codes[0]
        if (
            not value
            or len(value) > _MAX_CODE
            or not all(33 <= ord(c) <= 126 for c in value)
            or any(c in value for c in "?#&\\")
            or value.startswith(("code=", "access_token=", "refresh_token="))
        ):
            raise ValueError()
    except (TypeError, ValueError):
        raise CloudError(_CODE_HINT) from None
    return value


extract_code = auth_code
