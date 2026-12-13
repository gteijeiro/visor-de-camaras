"""Shared microSD metadata catalog. No video, image or password is cached here."""

from __future__ import annotations

from collections import OrderedDict
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
import threading
import time

from archive_cache import ArchiveCacheError, CacheEntry, camera_key
import sd_archive as sd
from vault import get_secret


KINDS = ("clips", "people", "photos")
TODAY_TTL = {"clips": 300, "people": 900, "photos": 900}
HISTORY_TTL = 86400
# All date arithmetic uses the same local calendar as the camera UI.
_FIELDS = ("id", "kind", "host", "port", "channel", "username")
_CACHE_ERRORS = (ArchiveCacheError, OSError)
_UNAVAILABLE = "No se pudo actualizar el catálogo de la cámara."
_CANCEL = "Se canceló la consulta del catálogo."
_AUTH = frozenset(("auth", "denied"))


def _camera(cam):
    result = {k: cam[k] for k in _FIELDS if k in cam}
    return camera_key(result), result


def _day(value):
    if isinstance(value, str):
        value = date.fromisoformat(value)
    if type(value) is not date:
        raise ValueError("Fecha de catálogo inválida.")
    return value


def _copy(entry, *, cached, stale=False, error=None):
    rows = type(entry.rows)(entry.rows, entry.rows.truncated)
    rows.cached_at, rows.from_cache = entry.updated_at, cached
    rows.stale, rows.refresh_error = stale, error
    return rows


@dataclass(eq=False)
class _Task:
    key: tuple
    cam: dict = field(repr=False)
    priority: int = 2  # 0 waiting consumer, 1 stale-while-revalidate, 2 autonomous warmup
    force: bool = False
    back_index: int | None = None
    waiters: int = 0
    cancel: threading.Event = field(default_factory=threading.Event)
    done: bool = False
    entry: CacheEntry | None = None
    cached: bool = False
    retry_stale: bool = False
    covered_nonempty: bool = False
    error: tuple | None = None


@dataclass
class _Camera:
    cam: dict = field(repr=False)
    day: date | None = None
    due: dict = field(default_factory=dict)
    back_index: int = 0
    back_limit: int = 0


class ArchiveService:
    """A single native metadata transfer across all cameras, with foreground priority.

    The first activation starts a daemon. Work never enters Qt's GUI thread.
    Fresh reads never touch the keychain or network. A stale read returns its
    timestamp immediately and schedules a background update. An explicit forced
    read waits for the new listing. Historical media may have expired since then.
    """

    def __init__(
        self,
        store,
        *,
        secret_reader=None,
        loaders=None,
        clock=time.time,
        monotonic=time.monotonic,
        today=date.today,
        backfill_days=30,
        max_backfill_days=366,
        media_grace=3.0,
        initial_delay=2.5,
        live_gap=2.0,
        history_gap=20.0,
    ):
        self.store = store
        self._secret = secret_reader if secret_reader is not None else get_secret
        self._loaders = (
            loaders
            if loaders is not None
            else {
                "clips": sd.list_day,
                "people": sd.list_person_events,
                "photos": sd.list_snapshots,
            }
        )
        self._clock, self._mono, self._today = clock, monotonic, today
        self._backfill_days = max(0, int(backfill_days))
        self._max_backfill = max(self._backfill_days, int(max_backfill_days))
        self._media_count = 0
        self._media_grace = max(0.0, media_grace)
        self._initial_delay = max(0.0, initial_delay)
        self._live_gap, self._history_gap = max(0.0, live_gap), max(0.0, history_gap)
        self._cv = threading.Condition()
        self._io = threading.Lock()
        self._closed = self._paused = False
        self._thread = self._running = None
        self._terminated = threading.Event()
        self._pending = {}
        self._active = OrderedDict()
        self._eligible = None
        self._removed = set()
        self._hot = OrderedDict()
        self._row_count = 0
        self._failures = {}
        self._next_live = self._next_history = self._media_until = 0.0
        self.storage_warning = ""

    def _start(self):
        if self._thread is None:
            self._thread = threading.Thread(
                target=self._loop, name="Catálogo local de cámaras", daemon=True
            )
            self._thread.start()
        self._cv.notify_all()

    def _permitted(self, scope):
        return (
            not self._closed
            and scope not in self._removed
            and (self._eligible is None or scope in self._eligible)
        )

    def activate(self, cam):
        if not cam or cam.get("kind") != "local":
            return
        scope, cam = _camera(cam)
        with self._cv:
            if self._permitted(scope) and scope not in self._active:
                if not self._active:
                    self._next_live = self._mono() + self._initial_delay
                self._active[scope] = _Camera(cam)
                self._start()

    def retain(self, cameras):
        """Set eligible access scopes, without deleting historical observations."""
        allowed = {camera_key(c) for c in cameras if c.get("kind") == "local"}
        with self._cv:
            self._eligible = allowed
            self._removed.difference_update(allowed)
            for scope in set(self._active) - allowed:
                del self._active[scope]
            for job in self._pending.values():
                if job.key[0] not in allowed:
                    job.cancel.set()
            self._cv.notify_all()

    def credentials_changed(self, cam):
        scope, _ = _camera(cam)
        with self._cv:
            for job in self._pending.values():
                if job.key[0] == scope:
                    job.retry_stale = False
                    job.cancel.set()
            for key in list(self._failures):
                if key[0] == scope:
                    del self._failures[key]
            if scope in self._active:
                self._active[scope].due.clear()
            self._cv.notify_all()

    def remove(self, cam):
        scope, safe_cam = _camera(cam)
        with self._io:
            with self._cv:
                self._removed.add(scope)
                self._active.pop(scope, None)
                for job in self._pending.values():
                    if job.cam["id"] == safe_cam["id"]:
                        job.cancel.set()
                # Other cached scopes may belong to an earlier configuration of this ID.
                self._hot.clear()
                self._row_count = 0
                self._cv.notify_all()
            self.store.remove(safe_cam)

    def _interrupt_speculation(self):
        job = self._running
        if job and job.priority > 0 and not job.cancel.is_set():
            job.retry_stale = job.priority == 1
            job.cancel.set()

    def pause_background(self, paused):
        with self._cv:
            self._paused = bool(paused)
            if paused:
                self._interrupt_speculation()
            self._cv.notify_all()

    @contextmanager
    def media_priority(self):
        """Suppress speculative scans while the UI transfers an actual recording or JPEG."""
        with self._cv:
            self._media_count += 1
            self._interrupt_speculation()
            self._cv.notify_all()
        try:
            yield
        finally:
            with self._cv:
                self._media_count -= 1
                if not self._media_count:
                    self._media_until = self._mono() + self._media_grace
                self._cv.notify_all()

    def tick(self):
        """Optional wake-up on clock changes, resume, or in deterministic tests."""
        with self._cv:
            self._cv.notify_all()

    def close(self):
        """Request cancellation without waiting in a GUI close event."""
        with self._cv:
            if self._closed:
                return
            self._closed = True
            for job in self._pending.values():
                job.cancel.set()
            self._cv.notify_all()
            idle = self._thread is None
        if idle:
            self._close_store()

    def _close_store(self):
        try:
            with self._io:
                self.store.close()
        finally:
            self._terminated.set()

    def wait_closed(self, timeout=5):
        return self._terminated.wait(timeout)

    def _remember(self, key, entry):
        old = self._hot.pop(key, None)
        if old is not None:
            self._row_count -= len(old.rows)
        self._hot[key] = entry
        self._row_count += len(entry.rows)
        while len(self._hot) > 120 or self._row_count > 50_000 and len(self._hot) > 1:
            _, old = self._hot.popitem(last=False)
            self._row_count -= len(old.rows)

    def _read(self, key, cam):
        with self._cv:
            entry = self._hot.get(key)
            if entry is not None:
                self._hot.move_to_end(key)
                return entry
        with self._io:
            with self._cv:
                if not self._permitted(key[0]):
                    raise sd.SDArchiveError(_CANCEL, code="cancelled")
            try:
                entry = self.store.read(cam, key[1], key[2])
            except _CACHE_ERRORS:
                self.storage_warning = "El índice en disco no está disponible."
                return None
            if entry is not None:
                with self._cv:
                    self._remember(key, entry)
            return entry

    def _store(self, job, rows):
        with self._io:
            with self._cv:
                if job.cancel.is_set() or not self._permitted(job.key[0]):
                    raise sd.SDArchiveError(_CANCEL, code="cancelled")
            stamp = self._clock()
            try:
                entry = self.store.write(job.cam, job.key[1], job.key[2], rows, updated_at=stamp)
            except _CACHE_ERRORS:
                self.storage_warning = (
                    "No se pudo guardar el índice en disco. Se conserva en memoria."
                )
                entry = CacheEntry(rows, stamp)
            with self._cv:
                self._remember(job.key, entry)
            return entry

    def _remaining(self, key, entry):
        if entry is None:
            return 0
        age = self._clock() - entry.updated_at
        day, kind = key[1:]
        if age < 0 or entry.updated_at <= 0:
            return 0
        if day < self._today() and datetime.fromtimestamp(entry.updated_at).date() <= day:
            return 0  # Crossed midnight since indexing a still-open day.
        ttl = TODAY_TTL[kind] if day >= self._today() else HISTORY_TTL
        if entry.rows.truncated and day < self._today():
            ttl = 4 * 3600
        return max(0, ttl - age)

    def _blocked(self, scope, kind):
        now = self._mono()
        for key in ((scope, None), (scope, kind)):
            record = self._failures.get(key)
            if record and record[0] > now:
                return record
        return None

    def _remember_failure(self, job, error):
        code, _ = error
        if code == "cancelled":
            return
        scope, _, kind = job.key
        area = (scope, kind if code in ("denied", "unsupported") else None)
        attempts = self._failures.get(area, (0, 0))[1] + 1
        delay = (
            float("inf")
            if code == "auth"
            else 12 * 3600
            if code in ("denied", "unsupported")
            else min(60 * 2 ** min(attempts - 1, 5), 1800)
        )
        self._failures[area] = self._mono() + delay, attempts, error

    def _schedule(self, key, cam, priority, force=False, back_index=None):
        job = self._pending.get(key)
        if job is None or job.cancel.is_set():
            job = _Task(key, cam, priority, force, back_index)
            self._pending[key] = job
        else:
            job.priority = min(job.priority, priority)
            job.force |= force
        if priority == 0 and self._running is not None and self._running is not job:
            self._interrupt_speculation()
        self._start()
        return job

    def get(self, cam, day, kind, *, force=False, cancelled=None):
        if kind not in KINDS:
            raise ValueError("Tipo de catálogo inválido.")
        scope, cam = _camera(cam)
        key = scope, _day(day), kind
        with self._cv:
            if not self._permitted(scope) or cancelled and cancelled():
                raise sd.SDArchiveError(_CANCEL, code="cancelled")
        entry = self._read(key, cam)
        with self._cv:
            if not self._permitted(scope) or cancelled and cancelled():
                raise sd.SDArchiveError(_CANCEL, code="cancelled")
            blocked = self._blocked(scope, kind)
            if blocked and blocked[2][0] in _AUTH:
                code, message = blocked[2]
                raise sd.SDArchiveError(message, code=code)
            if entry and not force and self._remaining(key, entry) > 0:
                return _copy(entry, cached=True)
            if blocked and not force:
                code, message = blocked[2]
                if entry:
                    return _copy(entry, cached=True, stale=True, error=message)
                raise sd.SDArchiveError(message, code=code)
            if entry and not force:
                self._schedule(key, cam, 1)
                return _copy(entry, cached=True, stale=True)
            job = self._schedule(key, cam, 0, force)
            job.waiters += 1
            try:
                while not job.done:
                    if self._closed or job.cancel.is_set() or cancelled and cancelled():
                        raise sd.SDArchiveError(_CANCEL, code="cancelled")
                    self._cv.wait(0.1)
                if cancelled and cancelled() or not self._permitted(scope):
                    raise sd.SDArchiveError(_CANCEL, code="cancelled")
                if job.error:
                    code, message = job.error
                    if entry and code not in (*_AUTH, "cancelled"):
                        return _copy(entry, cached=True, stale=True, error=message)
                    raise sd.SDArchiveError(message, code=code)
                return _copy(job.entry, cached=job.cached)
            finally:
                job.waiters -= 1
                if not job.waiters and not job.done and job.priority == 0:
                    job.cancel.set()
                self._cv.notify_all()

    def _history_view(self, cam, day, kind, retired):
        scope, cam = _camera(cam)
        day = _day(day)
        with self._io:
            with self._cv:
                if not self._permitted(scope):
                    return None
            reader = self.store.read_retired if retired else self.store.read_known
            entry = reader(cam, day, kind)
        return None if entry is None else _copy(entry, cached=True)

    def observed(self, cam, day, kind):
        return self._history_view(cam, day, kind, False)

    def retired(self, cam, day, kind):
        return self._history_view(cam, day, kind, True)

    def observed_days(self, cam):
        scope, cam = _camera(cam)
        with self._io:
            with self._cv:
                if not self._permitted(scope):
                    return ()
            return tuple(
                sorted(
                    {day for kind in KINDS for day in self.store.known_days(cam, kind)},
                    reverse=True,
                )
            )

    def _background(self):
        now, today = self._mono(), self._today()
        if self._paused or self._media_count or now < max(self._media_until, self._next_live):
            return None
        for state in self._active.values():
            if state.day != today:
                state.day, state.due, state.back_index = today, {}, 0
                state.back_limit = self._backfill_days
        # Bring today's recording lists to all cameras before the more costly analytics and JPEG lists.
        for kind in KINDS:
            for scope, state in list(self._active.items()):
                if state.due.get(kind, 0) <= now and not self._blocked(scope, kind):
                    self._active.move_to_end(scope)
                    return self._schedule((scope, today, kind), state.cam, 2)
        if now < self._next_history:
            return None
        for scope, state in list(self._active.items()):
            if self._blocked(scope, None):
                continue
            while state.back_index < len(KINDS) * state.back_limit:
                idx = state.back_index
                state.back_index += 1
                kind = KINDS[idx % len(KINDS)]
                if not self._blocked(scope, kind):
                    day = today - timedelta(days=1 + idx // len(KINDS))
                    self._active.move_to_end(scope)
                    return self._schedule((scope, day, kind), state.cam, 2, back_index=idx)
        return None

    def _loop(self):
        try:
            while True:
                with self._cv:
                    while not self._closed:
                        speculative = not (
                            self._paused or self._media_count or self._mono() < self._media_until
                        )
                        ready = (
                            j
                            for j in self._pending.values()
                            if j.priority == 0 or j.cancel.is_set() or speculative
                        )
                        job = min(ready, key=lambda j: j.priority, default=None)
                        if job is None:
                            job = self._background()
                        if job is not None:
                            self._running = job
                            break
                        self._cv.wait(
                            1.0
                            if (self._active or self._pending)
                            and not (self._paused or self._media_count)
                            else None
                        )
                    else:
                        return
                self._execute(job)
        finally:
            self._close_store()

    def _covered_history(self, job):
        # The autonomous backfill needn't read the rows or fetch them again once
        # this day has already been scanned after midnight. Opening an old day
        # still offers normal stale-while-revalidate and an explicit refresh.
        scope, day, kind = job.key
        if job.priority != 2 or job.back_index is None or day >= self._today() - timedelta(days=1):
            return False
        with self._io:
            if job.cancel.is_set():
                return False
            try:
                info = self.store.coverage(job.cam, day, kind)
            except _CACHE_ERRORS:
                return False
        if (
            info is None
            or info.updated_at <= 0
            or datetime.fromtimestamp(info.updated_at).date() <= day
        ):
            return False
        with self._cv:
            if job.priority != 2 or self._pending.get(job.key) is not job:
                return False
            del self._pending[job.key]  # A simultaneous new viewer must obtain actual rows.
            job.covered_nonempty = info.nonempty
            return True

    def _execute(self, job):
        scope, day, kind = job.key
        contacted = False
        try:
            if job.cancel.is_set():
                raise sd.SDArchiveError(_CANCEL, code="cancelled")
            if self._covered_history(job):
                return
            entry = self._read(job.key, job.cam)
            with self._cv:
                blocked = self._blocked(scope, kind)
                if blocked and (not job.force or blocked[2][0] in _AUTH):
                    code, message = blocked[2]
                    job.error = (code, message)
                    return
                fresh = not job.force and self._remaining(job.key, entry) > 0
            if fresh:
                job.entry, job.cached = entry, True
                return
            if job.cancel.is_set():
                raise sd.SDArchiveError(_CANCEL, code="cancelled")
            contacted = True
            try:
                pw = self._secret("camera." + job.cam["id"])
            except RuntimeError:
                raise sd.SDArchiveError(
                    "No se pudo leer el acceso local guardado.", code="auth"
                ) from None
            if not pw:
                raise sd.SDArchiveError("Falta la clave local de la cámara.", code="auth")
            try:
                rows = self._loaders[kind](job.cam, pw, day, cancelled=job.cancel.is_set)
            finally:
                del pw
            job.entry = self._store(job, rows)
            with self._cv:
                self._failures.pop((scope, None), None)
                self._failures.pop((scope, kind), None)
        except sd.SDArchiveError as exc:
            code = "cancelled" if job.cancel.is_set() else (exc.code or "sdk")
            job.error = (code, _CANCEL if code == "cancelled" else str(exc))
        except Exception:
            job.error = ("internal", _UNAVAILABLE)
        finally:
            with self._cv:
                now = self._mono()
                state = self._active.get(scope)
                if job.cancel.is_set():
                    job.error = ("cancelled", _CANCEL)
                    if state and job.back_index is not None and state.day == self._today():
                        state.back_index = min(state.back_index, job.back_index)
                elif job.error:
                    if contacted:
                        self._remember_failure(job, job.error)
                    if (
                        state
                        and job.back_index is not None
                        and state.day == self._today()
                        and job.error[0] in ("connect", "timeout", "sdk", "internal")
                    ):
                        state.back_index = min(state.back_index, job.back_index)
                elif job.entry and state and day == self._today():
                    state.due[kind] = now + max(1, self._remaining(job.key, job.entry))
                elif (
                    state
                    and job.back_index is not None
                    and (job.covered_nonempty or (job.entry and job.entry.rows))
                ):
                    # Extend by one block when the card still contains entries near
                    # the oldest date in scope. A sparse older date can always be requested.
                    offset = (state.day - day).days
                    edge = min(7, self._backfill_days)
                    if state.back_limit - edge < offset <= state.back_limit:
                        state.back_limit = min(
                            self._max_backfill, state.back_limit + self._backfill_days
                        )
                if contacted and self._active:
                    self._next_live = now + self._live_gap
                    if day != self._today():
                        self._next_history = now + self._history_gap
                if self._pending.get(job.key) is job:
                    del self._pending[job.key]
                self._running = None
                if job.retry_stale and self._permitted(scope) and job.key not in self._pending:
                    self._schedule(job.key, job.cam, 1)
                job.done = True
                self._cv.notify_all()
