"""Camera catalog. Passwords and ephemeral URLs never enter the catalog."""

import ipaddress
import json
import os
import re
import tempfile
from datetime import datetime
from pathlib import Path


def clean_host(raw):
    host = raw.strip().removeprefix("[").removesuffix("]")
    try:
        addr = ipaddress.ip_address(host)
        if addr.is_unspecified or addr.is_multicast or "%" in host:
            raise ValueError()
        return addr.compressed
    except ValueError:
        if (
            not re.fullmatch(
                r"(?=.{1,253}$)(?![.\d]+$)[a-zA-Z0-9](?:[\w.-]*[a-zA-Z0-9])?", host, re.ASCII
            )
            or ".." in host
        ):
            raise ValueError(
                "Ingresá una IP o un nombre de equipo, sin usuario, puerto ni ruta."
            ) from None
        return host.lower()


def authority(cam):
    host = clean_host(cam["host"])
    port = int(cam["port"])
    if not 1 <= port <= 65535 or not 1 <= int(cam["channel"]) <= 999:
        raise ValueError("Puerto o canal inválido.")
    return f"[{host}]:{port}" if ":" in host else f"{host}:{port}"


def live_url(cam, quality):
    if type(quality) is not int or not 0 <= quality <= 255:
        raise ValueError("Perfil de video inválido.")
    return (
        f"rtsp://{authority(cam)}/cam/realmonitor?channel={int(cam['channel'])}&subtype={quality}"
    )


def replay_url(cam, start: datetime, end: datetime):
    if end <= start:
        raise ValueError("El final debe ser posterior al inicio.")
    fmt = "%Y_%m_%d_%H_%M_%S"
    return f"rtsp://{authority(cam)}/cam/playback?channel={int(cam['channel'])}&starttime={start:{fmt}}&endtime={end:{fmt}}"


FIELDS = {"id", "name", "kind", "host", "port", "channel", "username", "device_id", "quality"}


def save(path: Path, cams):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with tempfile.NamedTemporaryFile(
        mode="w", dir=path.parent, delete=False, encoding="utf8"
    ) as out:
        tmp = Path(out.name)
        try:
            json.dump(
                [{k: v for k, v in cam.items() if k in FIELDS} for cam in cams],
                out,
                ensure_ascii=False,
                indent=2,
            )
            out.flush()
            os.fsync(out.fileno())
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise
    try:
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def load(path):
    if not path.exists():
        return []
    data = json.loads(path.read_text(encoding="utf8"))
    if not isinstance(data, list):
        raise ValueError("Catálogo inválido")
    for cam in data:
        if (
            not isinstance(cam, dict)
            or cam.get("kind") not in ("local", "cloud")
            or not all(isinstance(cam.get(k), str) and cam[k] for k in ["id", "name"])
        ):
            raise ValueError("Entrada inválida")
        if cam["kind"] == "local":
            authority(cam)
        elif not cam.get("device_id"):
            raise ValueError("Falta el identificador de la cámara")
    return data
