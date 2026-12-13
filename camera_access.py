"""Import local camera access through the signed viewer's standard input.

This helper has no network or export operation. The native launcher supplies
the operation selector, with all credential data confined to the inbound pipe
and the local Keychain. Invoke with the interactive viewer closed.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from uuid import uuid4

import cameras
import vault

_MAX_BYTES = 64 * 1024
_MAX_CAMERAS = 32
_FIELDS = frozenset(("host", "port", "channel", "username", "password"))


class AccessImportError(Exception):
    """Safe to show on stderr; contains no supplied or stored field values."""


def _unique_object(pairs):
    result = {}
    for name, value in pairs:
        if name in result:
            raise ValueError
        result[name] = value
    return result


def _endpoint(row):
    if not isinstance(row["host"], str):
        raise ValueError
    port, channel = row["port"], row["channel"]
    if type(port) is not int or type(channel) is not int:
        raise ValueError
    if not 1 <= port <= 65535 or not 1 <= channel <= 999:
        raise ValueError
    return cameras.clean_host(row["host"]), port, channel


def _parse_input(stream):
    if stream.isatty():
        raise AccessImportError("Esta operación requiere una entrada por canal privado.")
    data = stream.read(_MAX_BYTES + 1)
    if not data or len(data) > _MAX_BYTES:
        raise AccessImportError("El tamaño de la entrada no es válido.")
    try:
        records = json.loads(data.decode("utf-8"), object_pairs_hook=_unique_object)
        if not isinstance(records, list) or not 1 <= len(records) <= _MAX_CAMERAS:
            raise ValueError
        by_endpoint = {}
        for row in records:
            if not isinstance(row, dict) or row.keys() != _FIELDS:
                raise ValueError
            key = _endpoint(row)
            if key in by_endpoint:
                raise ValueError
            for field in ("password", "username"):
                v = row[field]
                if not isinstance(v, str) or not v or len(v.encode("utf-8")) > 4096 or "\0" in v:
                    raise ValueError
            by_endpoint[key] = row["username"], row["password"]
        return by_endpoint
    except (TypeError, ValueError, KeyError, RecursionError):
        raise AccessImportError("Los datos de acceso no tienen el formato esperado.") from None


def _import(path, stream, store):
    requested = _parse_input(stream)
    original = cameras.load(path)
    # An older importer must never silently strip fields from a newer catalog.
    if any(row.keys() - cameras.FIELDS for row in original):
        raise AccessImportError("El catálogo contiene campos que esta versión no puede preservar.")
    matches = {}
    in_use = {row["id"] for row in original}
    for i, row in enumerate(original):
        if row["kind"] != "local":
            continue
        key = _endpoint(row)
        if key in requested:
            if key in matches:
                raise AccessImportError("Hay entradas locales ambiguas para una cámara solicitada.")
            matches[key] = i
    if matches.keys() != requested.keys():
        raise AccessImportError("No se encontraron todas las cámaras en el catálogo local.")

    staged = []
    changed = list(original)
    try:
        for key, idx in matches.items():
            username, password = requested[key]
            # Never overwrite an old credential, even if it has no catalog entry.
            for _ in range(8):
                identity = uuid4().hex
                name = "camera." + identity
                if identity not in in_use and not store.has_secret(name):
                    break
            else:
                raise AccessImportError("No se pudo reservar una entrada nueva en el Llavero.")
            store.set_secret(name, password)
            staged.append(name)
            in_use.add(identity)
            changed[idx] = {**original[idx], "id": identity, "username": username}
        # A second viewer might have changed the catalog during a keychain prompt.
        if cameras.load(path) != original:
            raise AccessImportError("El catálogo cambió mientras se guardaban los accesos.")
        cameras.save(path, changed)
    except BaseException:
        rollback_failed = False
        for name in reversed(staged):
            try:
                store.delete_secret(name)
            except Exception:
                rollback_failed = True
        if rollback_failed:
            raise AccessImportError(
                "No se pudo completar la limpieza de las entradas nuevas del Llavero."
            ) from None
        raise AccessImportError("No se actualizaron los accesos de las cámaras.") from None
    return len(staged)


def import_from_stdin() -> int:
    """Return the number imported; callers print only the count, no raw exception."""
    try:
        if not vault.PERSISTENT:
            raise AccessImportError("Se necesita un almacén de credenciales persistente.")
        from PySide6.QtCore import QCoreApplication, QStandardPaths

        app = QCoreApplication.instance() or QCoreApplication([])
        app.setApplicationName("VisorLocal")
        app.setOrganizationName("VisorLocal")
        path = Path(QStandardPaths.writableLocation(QStandardPaths.AppDataLocation))
        return _import(path / "cameras.json", sys.stdin.buffer, vault)
    except AccessImportError:
        raise
    except Exception:
        raise AccessImportError("No se pudo importar el acceso local.") from None
