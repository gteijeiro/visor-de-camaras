"""One local Dahua NetSDK archive operation per process. JSON request on stdin.

Only the caller selects a trusted SDK directory and a new or empty local output file.
No remote filename, technical error text or credentials are returned over IPC.
"""

import ctypes as C
from datetime import datetime, timedelta
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import signal
import stat
import sys
import tempfile
import threading
import time


class WorkerError(Exception):
    """A fixed, safe-to-display message with a stable IPC category."""

    def __init__(self, message, code="sdk", sdk_status=None):
        self.code = code
        self.sdk_status = sdk_status
        super().__init__(message)


_TIME_FMT = "%Y-%m-%d %H:%M:%S"
_FORMAT = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2} [0-9]{2}:[0-9]{2}:[0-9]{2}")
_PAGE = 160
_MAX_ROWS = 8192
_MAX_PHOTO = 8 * 1024 * 1024
_WAIT = 4.0
_STOP = threading.Event()
_CALL = getattr(C, "WINFUNCTYPE", C.CFUNCTYPE) if os.name == "nt" else C.CFUNCTYPE
_U32, _I32, _HANDLE, _USER = C.c_uint32, C.c_int32, C.c_int64, C.c_size_t
_PTR = C.POINTER


class NetTime(C.Structure):
    _fields_ = [(s, _U32) for s in ("year", "month", "day", "hour", "minute", "second")]

    @classmethod
    def from_date(cls, dt):
        return cls(dt.year, dt.month, dt.day, dt.hour, dt.minute, dt.second)

    def as_date(self):
        try:
            return datetime(*(getattr(self, key) for key, _ in self._fields_))
        except (ValueError, OverflowError):
            return None


class RecordInfo(C.Structure):
    # dhnetsdk.h NET_RECORDFILE_INFO, also passed BY VALUE to the progress callback.
    _fields_ = [
        ("channel", _U32),
        ("filename", C.c_char * 124),
        ("frames", _U32),
        ("size", _U32),
        ("start", NetTime),
        ("end", NetTime),
        ("drive", _U32),
        ("cluster", _U32),
        ("kind", C.c_ubyte),
        ("important", C.c_ubyte),
        ("hint", C.c_ubyte),
        ("stream", C.c_ubyte),
    ]


# Fixed-width layouts for the NetSDK DH_FILE_QUERY_FILE operation. Both
# structures begin with the ABI size. Directory pointers stay NULL and the SDK
# does not open the returned media files. Only the JPEG operation reads a path.
class _CardQuery(C.Structure):
    _fields_ = [
        ("size", _U32),
        ("kind", _I32),
        ("card", C.c_char * 256),
        ("trade", _I32),
        ("amount", C.c_char * 64),
        ("error", _I32),
        ("count", _I32),
        ("fields", C.c_char * 4096),
        ("change", C.c_char * 32),
    ]


class _EventCondition(C.Structure):
    _fields_ = [
        ("event", _I32),
        ("objects", _I32 * 16),
        ("count", _I32),
        ("reserved", C.c_ubyte * 512),
    ]


class MediaQuery(C.Structure):
    _fields_ = [
        ("size", _U32),
        ("directories", C.c_void_p),
        ("media", _I32),
        ("channel", _I32),
        ("start", NetTime),
        ("end", NetTime),
        ("events", _I32 * 256),
        ("event_count", _I32),
        ("stream", C.c_ubyte),
        ("reserved", C.c_ubyte * 3),
        ("flags", _I32 * 128),
        ("flag_count", _I32),
        ("card_query", _CardQuery),
        ("user_count", _I32),
        ("users", C.c_char * 512),
        ("order", _I32),
        ("by_time", _I32),
        ("combination", _I32),
        ("event_conditions", _EventCondition * 16),
        ("condition_count", _I32),
        ("only_utc", _I32),
        ("utc_start", NetTime),
        ("utc_end", NetTime),
    ]


class MediaFile(C.Structure):
    _fields_ = [
        ("size", _U32),
        ("channel", _I32),
        ("start", NetTime),
        ("end", NetTime),
        ("length", _U32),
        ("media", C.c_ubyte),
        ("old_drive", C.c_ubyte),
        ("partition", C.c_ubyte),
        ("stream", C.c_ubyte),
        ("cluster", _U32),
        ("_path", C.c_char * 260),
        ("events", _I32 * 256),
        ("event_count", _I32),
        ("flags", _I32 * 128),
        ("flag_count", _I32),
        ("drive", _U32),
        ("_synopsis", C.c_char * 512),
        ("max_duration", _I32),
        ("min_duration", _I32),
        ("summary_count", _I32),
        ("_summary", C.c_ubyte * ((64 + 512 + 256) * 32)),
        ("length64", C.c_int64),
        ("frame_count", _U32),
        ("file_state", _I32),
        ("_work_dir", C.c_char * 256),
        ("_thumbnail", C.c_char * 260),
        ("real_utc", _I32),
        ("utc_start", NetTime),
        ("utc_end", NetTime),
        ("key_id_count", _I32),
        ("_key_ids", C.c_char * (8 * 64)),
    ]


class PhotoInput(C.Structure):
    _fields_ = [("size", _U32), ("name", C.c_char_p), ("destination", C.c_char_p)]


class PhotoOutput(C.Structure):
    _fields_ = [
        ("size", _U32),
        ("capacity", _U32),
        ("buffer", C.c_void_p),
        ("received", _U32),
        ("reserved", C.c_ubyte * 4),
    ]


# Dahua NetSDK event enumerations, separate from the generic record-file kind.
_HUMAN_EVENTS = (0x279, 0x215)  # EVENT_ALARM_SMARTMOTION_HUMAN, EVENT_IVS_HUMANTRAIT


class DeviceInfo(C.Structure):
    _fields_ = [
        ("serial", C.c_ubyte * 48),
        ("alarm_in", _I32),
        ("alarm_out", _I32),
        ("disks", _I32),
        ("device_type", _I32),
        ("channels", _I32),
        ("limit_login", C.c_ubyte),
        ("left_logins", C.c_ubyte),
        ("reserved", C.c_ubyte * 2),
        ("lock_seconds", _I32),
        ("reserved_tail", C.c_ubyte * 24),
    ]


Disconnect = _CALL(None, _HANDLE, C.c_char_p, _I32, _USER)
Progress = _CALL(None, _HANDLE, _U32, _U32, _I32, RecordInfo, _USER)
_TYPES = {0: "Normal", 1: "Alarma", 2: "Movimiento", 3: "Tarjeta", 5: "Analítica"}


def _date(value):
    if not isinstance(value, str) or not _FORMAT.fullmatch(value):
        raise ValueError()
    return datetime.strptime(value, _TIME_FMT)


def _validate(raw):
    fields = {
        "operation",
        "runtime",
        "host",
        "username",
        "password",
        "port",
        "channel",
        "start",
        "end",
    }
    if not isinstance(raw, dict) or raw.get("operation") not in (
        "list",
        "people",
        "download",
        "replay",
        "stream",
        "snapshots",
        "snapshot",
    ):
        raise ValueError()
    if raw["operation"] in ("download", "replay", "stream", "snapshot"):
        fields.add("output")
    if raw["operation"] in ("replay", "stream"):
        fields.add("rate")
        if type(raw.get("rate")) is not int or raw["rate"] not in (1, 2, 4):
            raise ValueError()
    if raw["operation"] == "snapshot":
        fields.add("token")
        if not isinstance(raw.get("token"), str) or not re.fullmatch(
            "[0-9a-f]{64}", raw["token"]
        ):
            raise ValueError()
    if set(raw) != fields:
        raise ValueError()
    data = dict(raw)
    for key in (
        "runtime",
        "username",
        "password",
        "host",
        *(("output",) if "output" in raw else ()),
    ):
        if (
            not isinstance(raw[key], str)
            or not raw[key]
            or any(ord(c) < 32 or ord(c) == 127 for c in raw[key])
        ):
            raise ValueError()
    if len(raw["username"].encode()) > 63 or len(raw["password"].encode()) > 63:
        raise ValueError()
    # The caller may choose VPN hostnames. Only a host is valid, never a URL.
    host = raw["host"]
    try:
        ip = ipaddress.ip_address(host)
        if ip.is_multicast or ip.is_unspecified or "%" in host:
            raise ValueError()
    except ValueError:
        if (
            len(host) > 253
            or not re.fullmatch(
                r"(?!(?:[0-9.]+)$)[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*", host
            )
            or any(
                len(part) > 63 or part.startswith("-") or part.endswith("-")
                for part in host.split(".")
            )
        ):
            raise ValueError() from None
    if type(raw["port"]) is not int or not 1 <= raw["port"] <= 65535:
        raise ValueError()
    if type(raw["channel"]) is not int or not 1 <= raw["channel"] <= 999:
        raise ValueError()
    for key in ("runtime", *(("output",) if "output" in raw else ())):
        path = Path(raw[key])
        if not path.is_absolute() or ".." in path.parts:
            raise ValueError()
        data[key] = path
    data["start"], data["end"] = _date(raw["start"]), _date(raw["end"])
    if data["start"] >= data["end"]:
        raise ValueError()
    if raw["operation"] == "replay" and data["end"] - data["start"] > timedelta(minutes=2):
        raise ValueError()
    if raw["operation"] == "stream" and data["end"] - data["start"] > timedelta(minutes=10):
        raise ValueError()
    if (
        raw["operation"] in ("snapshots", "snapshot")
        and data["start"].date() != data["end"].date()
    ):
        raise ValueError()
    return data


def _load(runtime):
    if C.sizeof(C.c_void_p) != 8:
        raise WorkerError("Se requiere la biblioteca NetSDK de 64 bits.", "runtime")
    root = runtime.resolve()
    if not root.is_dir():
        raise WorkerError("No se encontró la carpeta de NetSDK.", "runtime")
    if sys.platform == "darwin":
        candidates = (
            "libdhnetsdk.dylib",
            "libdhnetsdk.so",
            "libdhnetsdk.framework/libdhnetsdk",
            "dhnetsdk.framework/dhnetsdk",
            "libdhnetsdk",
            "dhnetsdk",
        )
    elif os.name == "nt":
        candidates = ("dhnetsdk.dll",)
    else:
        candidates = ("libdhnetsdk.so",)
    for candidate in candidates:
        path = (root / candidate).resolve()
        if path.is_relative_to(root) and path.is_file():
            try:
                if os.name == "nt":
                    return C.WinDLL(str(path), winmode=0x1100)
                return C.CDLL(str(path), mode=C.RTLD_LOCAL)
            except OSError:
                raise WorkerError(
                    "No se pudo cargar NetSDK o una de sus dependencias.", "runtime"
                ) from None
    raise WorkerError(
        "No se encontró la biblioteca NetSDK en la carpeta indicada.", "runtime"
    )


def _declare(lib, operation=None):
    signatures = {
        "Init": (_I32, [Disconnect, _USER]),
        "Cleanup": (None, []),
        "SetConnectTime": (None, [_I32, _I32]),
        "LoginEx2": (
            _HANDLE,
            [
                C.c_char_p,
                C.c_ushort,
                C.c_char_p,
                C.c_char_p,
                _I32,
                C.c_void_p,
                _PTR(DeviceInfo),
                _PTR(_I32),
            ],
        ),
        "Logout": (_I32, [_HANDLE]),
        "GetLastError": (_U32, []),
        "QueryRecordFile": (
            _I32,
            [
                _HANDLE,
                _I32,
                _I32,
                _PTR(NetTime),
                _PTR(NetTime),
                C.c_char_p,
                _PTR(RecordInfo),
                _I32,
                _PTR(_I32),
                _I32,
                _I32,
            ],
        ),
        "DownloadByTimeEx": (
            _HANDLE,
            [
                _HANDLE,
                _I32,
                _I32,
                _PTR(NetTime),
                _PTR(NetTime),
                C.c_char_p,
                Progress,
                _USER,
                C.c_void_p,
                _USER,
                C.c_void_p,
            ],
        ),
        "StopDownload": (_I32, [_HANDLE]),
    }
    if operation == "snapshot":
        signatures["DownloadRemoteFile"] = (
            _I32,
            [_HANDLE, _PTR(PhotoInput), _PTR(PhotoOutput), _I32],
        )
    if operation in ("people", "snapshots", "snapshot"):
        if hasattr(lib, "CLIENT_GetTotalFileCount"):
            signatures["GetTotalFileCount"] = (
                _I32,
                [_HANDLE, _PTR(_I32), C.c_void_p, _I32],
            )
        signatures.update(
            {
                "FindFileEx": (
                    _HANDLE,
                    [_HANDLE, _I32, _PTR(MediaQuery), C.c_void_p, _I32],
                ),
                "FindNextFileEx": (
                    _I32,
                    [_HANDLE, _I32, _PTR(MediaFile), _I32, C.c_void_p, _I32],
                ),
                "FindCloseEx": (_I32, [_HANDLE]),
            }
        )
    for name, (restype, args) in signatures.items():
        try:
            fn = getattr(lib, "CLIENT_" + name)
        except AttributeError:
            raise WorkerError(
                "Esta versión de NetSDK no tiene las funciones de archivo necesarias.",
                "unsupported",
            ) from None
        fn.restype, fn.argtypes = restype, args


def _check(cancel, offline, end):
    if cancel.is_set():
        raise WorkerError("Operación cancelada.", "cancelled")
    if offline.is_set():
        raise WorkerError("Se perdió la conexión con la cámara.", "connect")
    if time.monotonic() >= end:
        raise WorkerError("Se agotó el tiempo de la operación.", "timeout")


def _sdk_error(lib, prefix, default="sdk"):
    # NetSDK error codes are unsigned immediates, never host-controlled text.
    raw = lib.CLIENT_GetLastError() & 0xFFFFFFFF
    number = raw & 0x7FFFFFFF
    code = {
        23: "unsupported",
        24: "no_video",
        25: "auth",
        79: "unsupported",
        86: "auth",
        100: "auth",
        101: "auth",
        102: "timeout",
        104: "auth",
        105: "auth",
    }.get(number, default)
    return WorkerError(f"{prefix} (SDK {raw:#010x}).", code, raw)


def _list(lib, login, data, cancel, offline):
    deadline = time.monotonic() + 60
    start, end = data["start"], data["end"]
    pending = [(start, end)]
    unique = {}
    truncated = False
    while pending:
        _check(cancel, offline, deadline)
        first, last = pending.pop()
        left, right = NetTime.from_date(first), NetTime.from_date(last)
        rows = (RecordInfo * _PAGE)()
        count = _I32(0)
        ok = lib.CLIENT_QueryRecordFile(
            login,
            data["channel"] - 1,
            0,
            C.byref(left),
            C.byref(right),
            None,
            rows,
            C.sizeof(rows),
            C.byref(count),
            max(1, int(1000 * min(_WAIT, deadline - time.monotonic()))),
            0,
        )
        _check(cancel, offline, deadline)
        if not ok:
            failure = _sdk_error(lib, "La cámara no pudo consultar las grabaciones")
            if failure.code == "no_video":
                continue
            raise failure
        if not 0 <= count.value <= _PAGE:
            raise WorkerError(
                "La cámara devolvió una cantidad de grabaciones inválida."
            )
        for i in range(count.value):
            f = rows[i]
            a, b = f.start.as_date(), f.end.as_date()
            if (
                f.channel != data["channel"] - 1
                or f.kind == 4
                or a is None
                or b is None
                or not (a < b and a <= end and b >= start)
            ):
                continue
            unique[a, b, f.kind] = dict(
                start=a.strftime(_TIME_FMT),
                end=b.strftime(_TIME_FMT),
                kind=_TYPES.get(f.kind, "Otra"),
            )
            if len(unique) >= _MAX_ROWS:
                break
        if len(unique) >= _MAX_ROWS:
            truncated = True
            break
        # This API returns up to capacity, without a cursor. Split saturated
        # windows into two inclusive, disjoint ranges and merge repeated files.
        if count.value == _PAGE:
            delta = int((last - first).total_seconds())
            if delta == 0:
                truncated = True
            else:
                mid = first + timedelta(seconds=delta // 2)
                pending.extend([(mid + timedelta(seconds=1), last), (first, mid)])
    return {
        "ok": True,
        "rows": [unique[k] for k in sorted(unique)],
        "truncated": truncated,
    }


def _people(lib, login, data, cancel, offline):
    deadline = time.monotonic() + 48
    filtered, seen = _people_index(
        lib, login, data, cancel, offline, deadline, _HUMAN_EVENTS, _MAX_ROWS
    )
    if seen or filtered["truncated"]:
        return filtered
    # Some devices index event codes on the individual files but do not
    # implement the index by event. Inspect at most 48 file headers in the
    # requested interval. No additional login, download or snapshot.
    unfiltered, _ = _people_index(lib, login, data, cancel, offline, deadline, (), 48)
    return unfiltered


def _people_index(lib, login, data, cancel, offline, deadline, event_filter, limit):
    q = MediaQuery()
    q.size = C.sizeof(q)
    q.channel = data["channel"] - 1
    q.start, q.end = NetTime.from_date(data["start"]), NetTime.from_date(data["end"])
    q.card_query.size = C.sizeof(_CardQuery)
    q.event_count = len(event_filter)
    q.events[: q.event_count] = event_filter

    def wait_ms():
        _check(cancel, offline, deadline)
        return max(1, int(1000 * min(_WAIT, deadline - time.monotonic())))

    handle = lib.CLIENT_FindFileEx(login, 4, C.byref(q), None, wait_ms())
    if not handle:
        failure = _sdk_error(lib, "No se pudo consultar el índice de eventos")
        if failure.code == "no_video":
            return {"ok": True, "rows": [], "truncated": False}, 0
        raise failure
    found = {}
    seen = tagged = 0
    truncated = False
    total = None
    try:
        get_total = getattr(lib, "CLIENT_GetTotalFileCount", None)
        if get_total is not None:
            value = _I32(-1)
            if get_total(handle, C.byref(value), None, wait_ms()):
                if value.value >= 0:
                    total = value.value
            else:
                failure = _sdk_error(lib, "No se pudo contar el índice de eventos")
                if failure.code == "auth":
                    raise failure
        # Fetch one result per call: versions of NetSDK append fields to the
        # result structure, so avoid making assumptions about an array stride.
        while seen < limit:
            if total is not None and seen >= total:
                break
            if seen and time.monotonic() >= deadline:
                truncated = True
                break
            row = MediaFile()
            row.size = C.sizeof(row)
            count = lib.CLIENT_FindNextFileEx(
                handle, 1, C.byref(row), C.sizeof(row), None, wait_ms()
            )
            if cancel.is_set() or offline.is_set():
                _check(cancel, offline, deadline)
            if count < 0:
                failure = _sdk_error(lib, "No se pudo leer el índice de eventos")
                if failure.code == "no_video":
                    truncated = total is not None and seen < total
                    break
                if failure.sdk_status == 0 and seen:
                    # The documented result for exhaustion is a short page.
                    # Preserve already tagged entries without promising completeness.
                    truncated = True
                    break
                raise failure
            if count == 0:
                truncated = total is not None and seen < total
                break
            if count != 1 or not 0 <= row.event_count <= len(row.events):
                raise WorkerError("La cámara devolvió metadatos de eventos inválidos.")
            seen += 1
            if row.channel != q.channel or row.media not in (1, 2):
                continue
            a, b = row.start.as_date(), row.end.as_date()
            if a is None:
                continue
            if row.media == 1:
                if not data["start"] <= a <= data["end"]:
                    continue
                b = a  # A snapshot timestamp is a point, not a clip duration.
            elif b is None or not (a < b and a <= data["end"] and b >= data["start"]):
                continue
            # Zero is unset and 1 is EVENT_IVS_ALL, a query wildcard.
            events = {code for code in row.events[: row.event_count] if code > 1}
            if not events:
                continue
            tagged += 1
            if events.isdisjoint(_HUMAN_EVENTS):
                continue
            source = "snapshot" if row.media == 1 else "recording"
            found[a, b, source] = dict(
                start=a.strftime(_TIME_FMT),
                end=b.strftime(_TIME_FMT),
                kind="Persona",
                source=source,
            )
        else:
            truncated = total is None or seen < total
    finally:
        if not lib.CLIENT_FindCloseEx(handle) and sys.exc_info()[0] is None:
            raise _sdk_error(lib, "No se pudo cerrar la consulta de eventos")
    if seen and not tagged and not truncated:
        raise WorkerError(
            "La cámara no devolvió etiquetas de evento verificables.", "unsupported"
        )
    return (
        {"ok": True, "rows": [found[k] for k in sorted(found)], "truncated": truncated},
        seen,
    )


def _photo_name(path):
    # Never dereference a URL, directory traversal, escaped path, or a
    # non-terminated 260-byte field. Preserve the exact bytes for the SDK.
    if not 1 <= len(path) < 260 or not path.lower().endswith((b".jpg", b".jpeg")):
        return False
    if any(b < 32 or b == 127 for b in path) or any(
        char in path for char in (b"\\", b"%", b"?", b"#", b"//")
    ):
        return False
    if re.match(rb"[A-Za-z][A-Za-z0-9+.\-]*:", path):
        return False
    return all(
        part not in (b"", b".", b"..") for part in path.removeprefix(b"/").split(b"/")
    )


def _photo_token(data, stamp, path):
    parts = (
        b"visor-jpeg-v1",
        data["host"].lower().encode("ascii"),
        str(data["port"]).encode("ascii"),
        str(data["channel"]).encode("ascii"),
        stamp.strftime(_TIME_FMT).encode("ascii"),
        path,
    )
    return hashlib.sha256(b"\0".join(parts)).hexdigest()


def _snapshots(lib, login, data, cancel, offline):
    requested = data.get("token")
    before = _target_state(data["output"]) if requested else None
    deadline = time.monotonic() + 48

    def wait_ms():
        _check(cancel, offline, deadline)
        return max(1, int(1000 * min(_WAIT, deadline - time.monotonic())))

    q = MediaQuery()
    q.size, q.media, q.channel, q.by_time = C.sizeof(q), 1, data["channel"] - 1, 1
    q.start, q.end = NetTime.from_date(data["start"]), NetTime.from_date(data["end"])
    q.card_query.size = C.sizeof(_CardQuery)
    found = {}
    ambiguous = set()
    chosen = None
    partial = rejected = False
    handle = lib.CLIENT_FindFileEx(login, 4, C.byref(q), None, wait_ms())
    if not handle:
        err = _sdk_error(lib, "No se pudo consultar el índice de capturas")
        if err.code != "no_video":
            raise err
    else:
        try:
            # Count only verified records, one ABI-sized result per call.
            # A reported total corroborates exhaustion. It is never itself a
            # JPEG count and never causes us to skip fetching the next page.
            total = None
            get_total = getattr(lib, "CLIENT_GetTotalFileCount", None)
            if get_total is not None:
                tally = _I32(-1)
                if get_total(handle, C.byref(tally), None, wait_ms()):
                    if tally.value >= 0:
                        total = tally.value
                else:
                    failure = _sdk_error(lib, "No se pudo contar el índice de capturas")
                    if failure.code == "auth":
                        raise failure
            for i in range(_MAX_ROWS):
                if i and time.monotonic() >= deadline:
                    partial = True
                    break
                item = MediaFile()
                item.size = C.sizeof(item)
                n = lib.CLIENT_FindNextFileEx(
                    handle, 1, C.byref(item), C.sizeof(item), None, wait_ms()
                )
                if cancel.is_set() or offline.is_set():
                    _check(cancel, offline, deadline)
                if n == 0:
                    partial = total is not None and i != total
                    break
                if n < 0:
                    err = _sdk_error(lib, "No se pudo leer el índice de capturas")
                    if err.code == "no_video":
                        partial = total is not None and i != total
                        break
                    if err.sdk_status == 0 and total == i:
                        # Some firmwares use -1/status 0 even for an empty
                        # index. This is an end only with a corroborating count.
                        break
                    if i and err.sdk_status == 0:
                        partial = True
                        break
                    raise err
                if n != 1:
                    raise WorkerError(
                        "El índice de capturas devolvió un resultado inválido."
                    )
                stamp = item.start.as_date()
                if (
                    item.media != 1
                    or item.channel != q.channel
                    or stamp is None
                    or not data["start"] <= stamp <= data["end"]
                    or not _photo_name(item._path)
                ):
                    rejected = True
                    continue
                path = item._path
                token = _photo_token(data, stamp, path)
                if path in found and found[path] != (token, stamp):
                    ambiguous.add(path)
                else:
                    found[path] = token, stamp
                if token == requested:
                    chosen = (
                        path,
                        max(item.length64, item.length, chosen[1] if chosen else 0),
                    )
                # DownloadRemoteFile receives only a path. Continue to EOF so a
                # later record cannot silently identify another photo by that path.
            else:
                partial = True
        finally:
            if not lib.CLIENT_FindCloseEx(handle) and sys.exc_info()[0] is None:
                raise _sdk_error(lib, "No se pudo cerrar el índice de capturas")
    if requested is not None:
        if partial or rejected or (chosen and chosen[0] in ambiguous):
            raise WorkerError(
                "No se pudo identificar la captura de forma única en el índice completo.",
                "unsupported",
            )
        if chosen:
            path, size = chosen
            if size > _MAX_PHOTO:
                raise WorkerError("La captura supera el límite de 8 MiB.", "output")
            return _get_photo(
                lib, login, path, data["output"], before, cancel, offline, deadline
            )
        raise WorkerError(
            "La captura ya no figura en el índice de la tarjeta.", "no_photo"
        )
    for path in ambiguous:
        found.pop(path, None)
    if (rejected or ambiguous) and not found and not partial:
        raise WorkerError(
            "El índice no devolvió entradas JPEG verificables.", "unsupported"
        )
    return dict(
        ok=True,
        rows=[
            dict(time=stamp.strftime(_TIME_FMT), token=token)
            for token, stamp in sorted(found.values(), key=lambda r: (r[1], r[0]))
        ],
        truncated=bool(partial or rejected or ambiguous),
    )


def _get_photo(lib, login, name, target, before, cancel, offline, deadline):
    _check(cancel, offline, deadline)
    with tempfile.TemporaryDirectory(prefix=".visor-photo-", dir=target.parent) as temp:
        partial = Path(temp) / "snapshot.jpg"
        # Some SDK versions write the output buffer and others use the file.
        # File mode is used only on POSIX, where main enforces a hard size cap.
        src = PhotoInput(
            C.sizeof(PhotoInput),
            name,
            os.fsencode(partial) if os.name == "posix" else None,
        )
        buf = C.create_string_buffer(_MAX_PHOTO)
        dst = PhotoOutput()
        dst.size, dst.capacity, dst.buffer = C.sizeof(dst), _MAX_PHOTO, C.addressof(buf)
        ok = lib.CLIENT_DownloadRemoteFile(
            login,
            C.byref(src),
            C.byref(dst),
            max(1, int(1000 * min(8, deadline - time.monotonic()))),
        )
        if not ok:
            failure = _sdk_error(lib, "No se pudo obtener la captura de la tarjeta")
            if failure.code == "no_video":
                failure.code = "no_photo"
            raise failure
        _check(cancel, offline, deadline)
        if dst.received > _MAX_PHOTO:
            raise WorkerError("La captura supera el límite de 8 MiB.", "output")
        if dst.received:
            picture = bytes(memoryview(buf)[: dst.received])
        elif os.name == "posix" and partial.exists():
            with os.fdopen(
                os.open(partial, os.O_RDONLY | os.O_NOFOLLOW), "rb"
            ) as handle:
                st = os.fstat(handle.fileno())
                if (
                    not stat.S_ISREG(st.st_mode)
                    or st.st_nlink != 1
                    or not 0 < st.st_size <= _MAX_PHOTO
                ):
                    raise WorkerError(
                        "La cámara no devolvió una captura de tamaño válido.", "output"
                    )
                picture = handle.read(_MAX_PHOTO + 1)
        else:
            picture = b""
        if not (
            5 <= len(picture) <= _MAX_PHOTO
            and picture.startswith(b"\xff\xd8\xff")
            and picture.endswith(b"\xff\xd9")
        ):
            raise WorkerError("La cámara no devolvió una imagen JPEG válida.", "output")
        checked = Path(temp) / "checked.jpg"
        with checked.open("xb") as out:
            os.chmod(checked, 0o600)
            out.write(picture)
        _check(cancel, offline, deadline)
        if _target_state(target) != before:
            raise WorkerError(
                "El archivo de destino cambió durante la descarga.", "output"
            )
        if before is None:
            os.link(checked, target)
        else:
            os.replace(checked, target)
    return {"ok": True}


def _target_state(path):
    try:
        st = path.lstat()
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(st.st_mode) or st.st_size or st.st_nlink != 1:
        raise WorkerError("Se requiere un archivo de destino nuevo o vacío.", "output")
    return st.st_dev, st.st_ino, st.st_mtime_ns


def _download(lib, login, data, cancel, offline):
    target = data["output"]
    before = _target_state(target)
    with tempfile.TemporaryDirectory(prefix=".visor-clip-", dir=target.parent) as tmp:
        partial = Path(tmp) / "clip.dav"
        left, right = NetTime.from_date(data["start"]), NetTime.from_date(data["end"])
        completed = threading.Event()
        write_failed = threading.Event()

        @Progress
        def progress(_handle, _total, position, _index, _record, _user):
            if position == 0xFFFFFFFE:
                write_failed.set()
            if position in (0xFFFFFFFF, 0xFFFFFFFE):
                completed.set()

        deadline = time.monotonic() + 900
        last_change = time.monotonic()
        previous_size = 0
        _check(cancel, offline, deadline)
        transfer = lib.CLIENT_DownloadByTimeEx(
            login,
            data["channel"] - 1,
            0,
            C.byref(left),
            C.byref(right),
            os.fsencode(partial),
            progress,
            0,
            None,
            0,
            None,
        )
        if not transfer:
            raise _sdk_error(lib, "La cámara no pudo iniciar la descarga")
        try:
            while not completed.wait(0.2):
                try:
                    size = partial.stat().st_size
                except FileNotFoundError:
                    size = 0
                if size > previous_size:
                    previous_size = size
                    last_change = time.monotonic()
                _check(cancel, offline, min(deadline, last_change + 90))
            _check(cancel, offline, deadline)
            if write_failed.is_set():
                raise WorkerError("NetSDK no pudo escribir la grabación.", "output")
        finally:
            # Native progress callbacks may run on SDK threads. Do not call
            # StopDownload inside a callback or release its function object early.
            if not lib.CLIENT_StopDownload(transfer):
                raise _sdk_error(lib, "No se pudo cerrar la descarga")
        if not partial.is_file() or not partial.stat().st_size:
            raise WorkerError(
                "La cámara no entregó datos para ese intervalo.", "no_video"
            )
        os.chmod(partial, 0o600)
        if _target_state(target) != before:
            raise WorkerError(
                "El archivo de destino cambió durante la descarga.", "output"
            )
        if before is None:
            os.link(partial, target)
        else:
            os.replace(partial, target)
    return {"ok": True}


def _run(data, lib, cancel):
    offline = threading.Event()

    @Disconnect
    def disconnected(_handle, _address, _port, _user):
        offline.set()

    if cancel.is_set():
        raise WorkerError("Operación cancelada.", "cancelled")
    if not lib.CLIENT_Init(disconnected, 0):
        raise _sdk_error(lib, "No se pudo iniciar NetSDK")
    login = 0
    try:
        lib.CLIENT_SetConnectTime(4000, 1)
        error = _I32(0)
        info = DeviceInfo()
        login = lib.CLIENT_LoginEx2(
            data["host"].encode("ascii"),
            data["port"],
            data["username"].encode(),
            data["password"].encode(),
            0,
            None,
            C.byref(info),
            C.byref(error),
        )
        if not login:
            if error.value in (1, 2, 5, 6):
                raise WorkerError(
                    "Acceso rechazado o cuenta bloqueada. No se volvió a intentar.",
                    "auth",
                    lib.CLIENT_GetLastError() & 0xFFFFFFFF,
                )
            raise _sdk_error(lib, "La cámara no aceptó el inicio de sesión", "connect")
        if data["operation"] == "people":
            return _people(lib, login, data, cancel, offline)
        if data["operation"] in ("snapshots", "snapshot"):
            return _snapshots(lib, login, data, cancel, offline)
        if data["operation"] == "list":
            return _list(lib, login, data, cancel, offline)
        if data["operation"] in ("replay", "stream"):
            import runpy
            replay = runpy.run_path(str(Path(__file__).with_name("native_replay.py")))["replay"]
            return replay(sys.modules[__name__], lib, login, data, cancel, offline)
        return _download(lib, login, data, cancel, offline)
    finally:
        try:
            if login:
                lib.CLIENT_Logout(login)
        finally:
            lib.CLIENT_Cleanup()


def _unique_pairs(items):
    d = {}
    for k, v in items:
        if k in d:
            raise ValueError()
        d[k] = v
    return d


def main():
    # Preserve the JSON pipe and silence vendor code, including C-library logging.
    out = os.fdopen(os.dup(1), "w", encoding="utf8")
    with open(os.devnull, "wb") as null:
        os.dup2(null.fileno(), 1)
        os.dup2(null.fileno(), 2)
    os.umask(0o077)
    if os.name == "posix":
        import resource

        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: _STOP.set())
    try:
        line = sys.stdin.buffer.read(16385)
        if len(line) > 16384:
            raise ValueError()
        req = _validate(json.loads(line, object_pairs_hook=_unique_pairs))
        if req["operation"] in ("download", "replay", "stream", "snapshot"):
            _target_state(req["output"])
        if req["operation"] == "snapshot" and os.name == "posix":
            previous_limit, hard = resource.getrlimit(resource.RLIMIT_FSIZE)
            limits = [
                n
                for n in (previous_limit, hard, _MAX_PHOTO)
                if n != resource.RLIM_INFINITY
            ]
            resource.setrlimit(resource.RLIMIT_FSIZE, (min(limits), min(limits)))
            # Return EFBIG to the native writer so cleanup and JSON reporting run.
            signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
        with tempfile.TemporaryDirectory(prefix="visor-netsdk-") as tmp:
            previous = Path.cwd()
            try:
                os.chdir(tmp)
                lib = _load(req["runtime"])
                _declare(lib, req["operation"])
                reply = _run(req, lib, _STOP)
            finally:
                os.chdir(previous)
    except WorkerError as exc:
        reply = {"ok": False, "error": str(exc), "code": exc.code}
        if exc.sdk_status is not None:
            reply["sdk_status"] = exc.sdk_status
    except (ValueError, TypeError, KeyError, UnicodeError):
        reply = {
            "ok": False,
            "code": "invalid",
            "error": "La solicitud de grabaciones no es válida.",
        }
    except OSError:
        reply = {
            "ok": False,
            "code": "output",
            "error": "No se pudo acceder al archivo local.",
        }
    except Exception:
        reply = {
            "code": "internal",
            "ok": False,
            "error": "No se pudo completar la operación local de grabaciones.",
        }
    with out:
        out.write(json.dumps(reply, ensure_ascii=True) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
