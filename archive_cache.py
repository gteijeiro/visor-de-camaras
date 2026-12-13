"""Local index of microSD metadata. Times are camera-local seconds, never media or URLs.

A complete reply replaces the available listing, keeping vanished rows as local
history. A partial reply can add observations but cannot establish that a file
is gone. No expiry is applied to the history.
"""

from __future__ import annotations

from collections.abc import Mapping
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from datetime import date, datetime, time as wall_time
import hashlib
import json
import math
import os
from pathlib import Path
import re
import sqlite3
import stat
import threading
import time

from cameras import clean_host
from sd_archive import PersonMark, PersonMarks, Photo, Photos, SDClip, SDClips

_TYPES = {"clips": SDClips, "people": PersonMarks, "photos": Photos}
_LABELS = frozenset(
    (
        "Grabación",
        "Continua",
        "Movimiento",
        "Alarma",
        "Evento",
        "Manual",
        "Tarjeta",
        "Analítica",
        "Persona",
    )
)
_MARK_SOURCES = frozenset(("recording", "snapshot"))
_HEX = re.compile(r"[0-9a-f]{64}")
_STAMP_MAX = date.max.toordinal() * 86400 + 86399
_APP_ID = 0x56495343
_VERSION = 1
_SCHEMA = """
CREATE TABLE camera_scope (
    key TEXT PRIMARY KEY, owner TEXT NOT NULL
) WITHOUT ROWID;
CREATE INDEX by_owner ON camera_scope(owner);
CREATE TABLE catalog_day (
    id INTEGER PRIMARY KEY,
    scope TEXT NOT NULL REFERENCES camera_scope(key) ON DELETE CASCADE,
    kind TEXT NOT NULL,
    day INTEGER NOT NULL,
    updated REAL NOT NULL,
    complete_at REAL NOT NULL,
    partial INTEGER NOT NULL CHECK(partial IN (0,1)),
    ever_partial INTEGER NOT NULL CHECK(ever_partial IN (0,1)),
    UNIQUE(scope,kind,day)
);
CREATE TABLE observation (
    day_id INTEGER NOT NULL REFERENCES catalog_day(id) ON DELETE CASCADE,
    start INTEGER NOT NULL, finish INTEGER NOT NULL, detail TEXT NOT NULL,
    seen REAL NOT NULL,
    PRIMARY KEY(day_id,start,finish,detail)
) WITHOUT ROWID;
"""


class ArchiveCacheError(RuntimeError):
    """Display-safe local storage error."""


@dataclass(frozen=True)
class CacheEntry:
    rows: SDClips | PersonMarks | Photos
    updated_at: float


@dataclass(frozen=True)
class Coverage:
    updated_at: float
    truncated: bool
    nonempty: bool


def _digest(parts):
    return hashlib.sha256(
        json.dumps(parts, separators=(",", ":"), ensure_ascii=True).encode("ascii")
    ).hexdigest()


def _owner(cam):
    if not isinstance(cam, Mapping) or not isinstance(cam.get("id"), str) or not cam["id"]:
        raise ValueError("Falta la identidad de la cámara.")
    return _digest(("camera", cam["id"]))


def camera_key(cam):
    """Opaque identity including the local access scope, never the password."""
    try:
        if cam.get("kind") != "local":
            raise ValueError
        username = cam.get("username", "")
        if not isinstance(username, str):
            raise ValueError
        host = clean_host(cam["host"])
        port, channel = int(cam.get("port", 554)), int(cam["channel"])
        if not (1 <= port <= 65535 and 1 <= channel <= 999):
            raise ValueError
        return _digest(("sd-v1", _owner(cam), host, port, channel, username))
    except (AttributeError, KeyError, ValueError, TypeError, OverflowError):
        raise ValueError("Identidad de cámara local inválida.") from None


def _day(day):
    try:
        if isinstance(day, str):
            day = date.fromisoformat(day)
        if type(day) is date:
            return day.toordinal()
    except ValueError:
        pass
    raise ValueError("Fecha de catálogo inválida.")


def _kind(value):
    if not isinstance(value, str) or value not in _TYPES:
        raise ValueError("Tipo de catálogo inválido.")
    return value


def _stamp(value):
    if type(value) is not datetime or value.tzinfo is not None or value.microsecond != 0:
        raise ValueError("Hora de cámara inválida.")
    return value.toordinal() * 86400 + value.hour * 3600 + value.minute * 60 + value.second


def _datetime(value):
    if type(value) is not int or not 86400 <= value <= _STAMP_MAX:
        raise ValueError
    ordinal, rem = divmod(value, 86400)
    hour, rem = divmod(rem, 3600)
    minute, second = divmod(rem, 60)
    return datetime.combine(date.fromordinal(ordinal), wall_time(hour, minute, second))


def _encode(kind, rows, day):
    if not isinstance(rows, _TYPES[kind]) or type(rows.truncated) is not bool:
        raise TypeError("La respuesta no es un catálogo válido de la cámara.")
    first = day * 86400
    last = first + 86399
    records = set()
    photo_dates = {}
    for row in rows:
        if kind == "clips" and isinstance(row, SDClip) and row.kind in _LABELS:
            a, b, tag = _stamp(row.start), _stamp(row.end), row.kind
        elif kind == "people" and isinstance(row, PersonMark) and row.source in _MARK_SOURCES:
            a, b, tag = _stamp(row.start), _stamp(row.end), row.source
        elif (
            kind == "photos"
            and isinstance(row, Photo)
            and isinstance(row.token, str)
            and _HEX.fullmatch(row.token)
        ):
            a = b = _stamp(row.time)
            tag = row.token
            if photo_dates.setdefault(tag, a) != a:
                raise ValueError("Hay referencias de captura incompatibles.")
        else:
            raise ValueError("El catálogo contiene datos no admitidos.")
        point = kind == "photos" or (kind == "people" and tag == "snapshot")
        if a > last or b < a or (a == b and not point) or (b <= first and a < first):
            raise ValueError("El registro no corresponde al día de la consulta.")
        records.add((a, b, tag))
    return records


def _row(kind, a, b, tag, day):
    # Validate persisted tags and bounds before returning rows to the UI.
    first = day * 86400
    point = kind == "photos" or (kind == "people" and tag == "snapshot")
    if (
        type(a) is not int
        or type(b) is not int
        or a > first + 86399
        or b < a
        or (b == a and not point)
        or (b <= first and a < first)
    ):
        raise ValueError
    if kind == "clips" and tag in _LABELS:
        return SDClip(_datetime(a), _datetime(b), tag)
    if kind == "people" and tag in _MARK_SOURCES:
        return PersonMark(_datetime(a), _datetime(b), tag)
    if kind == "photos" and isinstance(tag, str) and _HEX.fullmatch(tag) and a == b:
        return Photo(_datetime(a), tag)
    raise ValueError("Registro local inválido.")


def _private_file(path):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if path.parent.is_symlink():
        raise OSError
    for candidate in (path, *(Path(str(path) + ext) for ext in ("-journal", "-wal", "-shm"))):
        try:
            st = candidate.lstat()
        except FileNotFoundError:
            continue
        if not _owned_regular(st):
            raise OSError
    flags = os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
    fd = os.open(path, flags, 0o600)
    try:
        if not _owned_regular(os.fstat(fd)):
            raise OSError
        if os.name == "posix":
            os.fchmod(fd, 0o600)
    finally:
        os.close(fd)


def _owned_regular(st):
    return (
        stat.S_ISREG(st.st_mode)
        and st.st_nlink == 1
        and (not hasattr(os, "getuid") or st.st_uid == os.getuid())
    )


class ArchiveCache:
    """One shared SQLite connection, serialized briefly for local reads and writes."""

    def __init__(self, path=":memory:"):
        self._lock = threading.RLock()
        self._db = None
        try:
            target = os.fspath(path)
            if target != ":memory:":
                _private_file(Path(target))
            db = self._db = sqlite3.connect(target, check_same_thread=False, timeout=3.0)
            # Every metadata row is under 256 bytes. Do not materialize large unknown blobs
            # if a damaged file is supplied as the index.
            if hasattr(db, "setlimit"):
                db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, 1024 * 1024)
            db.execute("PRAGMA trusted_schema=OFF")
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("PRAGMA temp_store=MEMORY")
            db.execute("PRAGMA secure_delete=ON")
            with db:
                # Reserve the write transaction so concurrent viewer instances initialize once.
                db.execute("BEGIN IMMEDIATE")
                version = db.execute("PRAGMA user_version").fetchone()[0]
                app = db.execute("PRAGMA application_id").fetchone()[0]
                if (
                    version == 0
                    and app == 0
                    and not db.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone()
                ):
                    for statement in _SCHEMA.split(";"):
                        if statement.strip():
                            db.execute(statement)
                    db.execute(f"PRAGMA application_id={_APP_ID}")
                    db.execute(f"PRAGMA user_version={_VERSION}")
                elif version != _VERSION or app != _APP_ID:
                    raise ArchiveCacheError("El formato del índice local no es compatible.")
        except (OSError, sqlite3.Error, ArchiveCacheError) as exc:
            if self._db is not None:
                with suppress(sqlite3.Error):
                    self._db.close()
                self._db = None
            if isinstance(exc, ArchiveCacheError):
                raise
            raise ArchiveCacheError("No se pudo abrir el índice local.") from None

    @contextmanager
    def _session(self):
        with self._lock:
            if self._db is None:
                raise ArchiveCacheError("El índice local está cerrado.")
            try:
                with self._db as db:
                    yield db
            except sqlite3.Error:
                raise ArchiveCacheError("No se pudo consultar o guardar el índice local.") from None

    def close(self):
        with self._lock:
            if self._db is not None:
                self._db.close()
                self._db = None

    def read(self, cam, day, kind):
        """Latest available rows. None means never queried; an empty catalog is a hit."""
        return self._read_view(cam, day, kind, "available")

    def read_known(self, cam, day, kind):
        """All rows observed since indexing began. Availability must be checked separately."""
        return self._read_view(cam, day, kind, "known")

    def read_retired(self, cam, day, kind):
        """Remembered rows whose availability the last complete listing did not confirm."""
        return self._read_view(cam, day, kind, "retired")

    def _read_view(self, cam, day, kind, view):
        params = (camera_key(cam), _kind(kind), _day(day))
        with self._session() as db:
            return self._entry(db, params, view)

    @staticmethod
    def _entry(db, params, view):
        key, kind, day = params
        filter_sql = {
            "available": " AND o.seen>=d.complete_at",
            "retired": " AND o.seen<d.complete_at",
            "known": "",
        }[view]
        # A single SQLite statement keeps the timestamp, completeness and all its rows
        # consistent even while another viewer process refreshes this day.
        data = db.execute(
            "SELECT d.updated,d.partial,d.ever_partial,o.start,o.finish,o.detail "
            "FROM catalog_day AS d LEFT JOIN observation AS o ON o.day_id=d.id"
            + filter_sql
            + " WHERE d.scope=? AND d.kind=? AND d.day=? ORDER BY o.start DESC,o.finish DESC,o.detail DESC",
            (key, kind, day),
        )
        first = data.fetchone()
        if first is None:
            return None
        try:
            updated = float(first[0])
            partial = first[1] if view == "available" else first[2]
            if partial not in (0, 1) or not math.isfinite(updated) or updated < 0:
                raise ValueError
            rows = _TYPES[kind]([], bool(partial))
            if first[3] is not None:
                rows.append(_row(kind, *first[3:], day))
                rows.extend(_row(kind, *record[3:], day) for record in data)
            return CacheEntry(rows, updated)
        except (TypeError, ValueError, OverflowError):
            raise ArchiveCacheError("El índice local contiene un registro no válido.") from None

    def write(self, cam, day, kind, rows, *, updated_at=None):
        scope, ordinal, kind = camera_key(cam), _day(day), _kind(kind)
        updated = float(time.time() if updated_at is None else updated_at)
        if not math.isfinite(updated) or updated <= 0:
            raise ValueError("Marca de actualización inválida.")
        records = _encode(kind, rows, ordinal)
        partial = int(rows.truncated)
        params = (scope, kind, ordinal)
        with self._session() as db:
            db.execute(
                "INSERT OR IGNORE INTO camera_scope(key,owner) VALUES(?,?)", (scope, _owner(cam))
            )
            # A partial reply never advances complete_at. A later complete reply makes
            # older, unconfirmed observations historical without deleting their metadata.
            # Tracking the maximum time per row also handles delayed responses correctly.
            db.execute(
                "INSERT INTO catalog_day(scope,kind,day,updated,complete_at,partial,ever_partial) "
                "VALUES(?,?,?,?,?,?,?) ON CONFLICT(scope,kind,day) DO UPDATE SET "
                "partial=CASE WHEN excluded.updated>=updated THEN excluded.partial ELSE partial END,"
                "updated=max(updated,excluded.updated),complete_at=max(complete_at,excluded.complete_at),"
                "ever_partial=max(ever_partial,excluded.ever_partial)",
                (*params, updated, 0 if partial else updated, partial, partial),
            )
            day_id = db.execute(
                "SELECT id FROM catalog_day WHERE scope=? AND kind=? AND day=?", params
            ).fetchone()[0]
            db.executemany(
                "INSERT INTO observation(day_id,start,finish,detail,seen) VALUES(?,?,?,?,?) "
                "ON CONFLICT(day_id,start,finish,detail) DO UPDATE SET seen=max(seen,excluded.seen)",
                ((day_id, *record, updated) for record in records),
            )
            return self._entry(db, params, "available")

    def coverage(self, cam, day, kind):
        """Summarize the current listing without deserializing rows or reading metadata into RAM."""
        params = (camera_key(cam), _kind(kind), _day(day))
        with self._session() as db:
            result = db.execute(
                "SELECT d.updated,d.partial,EXISTS(SELECT 1 FROM observation o "
                "WHERE o.day_id=d.id AND o.seen>=d.complete_at) "
                "FROM catalog_day d WHERE d.scope=? AND d.kind=? AND d.day=?",
                params,
            ).fetchone()
            if result is None:
                return None
            try:
                updated = float(result[0])
                if result[1] not in (0, 1) or not math.isfinite(updated) or updated < 0:
                    raise ValueError
                return Coverage(updated, bool(result[1]), bool(result[2]))
            except (TypeError, ValueError, OverflowError):
                raise ArchiveCacheError("El índice local contiene un registro no válido.") from None

    def known_days(self, cam, kind):
        params = (camera_key(cam), _kind(kind))
        with self._session() as db:
            try:
                return tuple(
                    date.fromordinal(r[0])
                    for r in db.execute(
                        "SELECT day FROM catalog_day WHERE scope=? AND kind=? ORDER BY day DESC",
                        params,
                    )
                )
            except (ValueError, TypeError, OverflowError):
                raise ArchiveCacheError("El índice local contiene una fecha no válida.") from None

    def invalidate(self, cam, day=None, kind=None):
        """Mark matched entries stale, preserving observations and offline availability."""
        conditions = ["scope=?"]
        params = [camera_key(cam)]
        if day is not None:
            conditions.append("day=?")
            params.append(_day(day))
        if kind is not None:
            conditions.append("kind=?")
            params.append(_kind(kind))
        with self._session() as db:
            db.execute("UPDATE catalog_day SET updated=0 WHERE " + " AND ".join(conditions), params)

    def remove(self, cam):
        """Forget every endpoint/access scope of a single explicitly removed camera ID."""
        owner = _owner(cam)
        with self._session() as db:
            db.execute("DELETE FROM camera_scope WHERE owner=?", (owner,))

    def purge(self, active_cameras):
        """Forget removed camera IDs. Call only with a complete, authoritative inventory."""
        owners = {_owner(cam) for cam in active_cameras}
        with self._session() as db:
            # Acquire the writer lock before comparing against other active viewer processes.
            db.execute("BEGIN IMMEDIATE")
            unknown = [
                r
                for r in db.execute("SELECT DISTINCT owner FROM camera_scope")
                if r[0] not in owners
            ]
            db.executemany("DELETE FROM camera_scope WHERE owner=?", unknown)
