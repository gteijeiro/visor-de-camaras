"""Settings for the owner's personal OAuth project on this computer.

Keep project credentials and the provider's full authorization URL out of
preferences, the camera catalog, logs and version control.
"""

from __future__ import annotations

import json
from urllib.parse import urlsplit

from imou_cloud import CloudError, REGIONS, KEY as AUTHORIZATION_KEY
from login_callback import validate_callback
import vault

PROJECT_KEY = "imou-personal-project-v1"
FIELDS = ("region", "ak", "sk", "h5", "callback")


def official_h5(value: str) -> bool:
    """Allow official HTTPS pages, including Imou's hash-routed web pages."""
    if (
        not isinstance(value, str)
        or not value
        or len(value.encode("utf-8", errors="replace")) > 8192
    ):
        return False
    if not value.isascii() or any(ord(ch) < 33 or ord(ch) == 127 or ch == "\\" for ch in value):
        return False
    try:
        uri = urlsplit(value)
        host = uri.hostname or ""
        return (
            uri.scheme == "https"
            and uri.port in (None, 443)
            and uri.username is None
            and uri.password is None
            and not host.startswith(".")
            and ".." not in host
            and all(
                p and p[0].isalnum() and p[-1].isalnum() and all(c.isalnum() or c == "-" for c in p)
                for p in host.split(".")
            )
            and any(
                host == base or host.endswith("." + base)
                for base in ("imoulife.com", "easy4ip.com", "imou.com")
            )
        )
    except (ValueError, UnicodeError):
        return False


def _validated(raw):
    if not isinstance(raw, dict) or not all(
        isinstance(raw.get(k), str) and raw[k].strip() for k in FIELDS
    ):
        raise CloudError("Completá los cinco datos del proyecto que figuran en la consola de Imou.")
    result = {k: raw[k].strip() for k in FIELDS}
    if result["region"] not in REGIONS:
        raise CloudError("Elegí el centro de datos que figura en tu proyecto.")
    if not official_h5(result["h5"]):
        raise CloudError("Copiá el enlace HTTPS de autorización de la consola oficial de Imou.")
    if ":" in result["ak"] or any(
        len(result[k]) > 4096 or any(ch.isspace() or not ch.isprintable() for ch in result[k])
        for k in ("ak", "sk")
    ):
        raise CloudError("Revisá ambas claves del proyecto en la consola de Imou.")
    result["callback"] = validate_callback(result["callback"])
    return result


def is_linked() -> bool:
    """Whether a grant is stored. Its server-side validity is checked on use."""
    try:
        return vault.has_secret(AUTHORIZATION_KEY)
    except RuntimeError:
        raise CloudError("No se pudo consultar el almacén local de credenciales.") from None


def load_project():
    try:
        raw = vault.get_secret(PROJECT_KEY)
        return _validated(json.loads(raw)) if raw else None
    except (ValueError, RuntimeError):
        raise CloudError("No se pudo leer la configuración guardada del proyecto Imou.") from None


def save_project(project):
    config = _validated(project)
    try:
        vault.set_secret(PROJECT_KEY, json.dumps(config))
    except RuntimeError:
        raise CloudError(
            "No se pudo guardar el proyecto en el almacén local de credenciales."
        ) from None


def forget_project():
    try:
        vault.delete_secret(PROJECT_KEY)
    except RuntimeError:
        raise CloudError(
            "No se pudo quitar la configuración del proyecto de este equipo."
        ) from None
