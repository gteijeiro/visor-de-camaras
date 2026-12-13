"""Headless check of one real archive selection. No local dates, paths or video leave the process."""

from dataclasses import dataclass, field
from datetime import datetime, time, timedelta
from types import SimpleNamespace
import time as clock

from sd_check import _application, _failure, _parse, _quiet_native, _source

_CATALOG_SECONDS = 45
_PLAY_SECONDS = 120


@dataclass(frozen=True)
class _Plan:
    selected: datetime
    gap: tuple | None = None  # (end of preceding union, start and end of next union)


def _plan(rows, day, stamp=None):
    begin = datetime.combine(day, time.min)
    end = begin + timedelta(days=1)
    pairs = sorted(
        (max(r.start, begin), min(r.end, end))
        for r in rows
        if r.end > begin and r.start < end
    )
    runs = []
    for a, b in pairs:
        if a >= b:
            continue
        if runs and a <= runs[-1][1]:
            runs[-1] = runs[-1][0], max(runs[-1][1], b)
        else:
            runs.append((a, b))
    if stamp is not None:
        return _Plan(stamp) if any(a <= stamp < b for a, b in runs) else None
    # A partial catalog cannot establish a real gap. Keep the same selection
    # 15 seconds before the gap and ensure a contiguous handoff is possible.
    if getattr(rows, "truncated", False):
        return None
    end_at_start = {}
    for s, e in pairs:
        end_at_start[s] = max(e, end_at_start.get(s, e))
    sample = timedelta(seconds=3)
    for (a, b), (c, d) in zip(runs, runs[1:]):
        selected = b - timedelta(seconds=15)
        if a <= selected and end_at_start[c] - c >= sample:
            covers = [(s, e) for s, e in pairs if s <= selected < e]
            if covers and max(covers)[1] >= selected + timedelta(seconds=12):
                # The timeline uses the most recently started file on a click.
                # It coalesces tails of up to 16 s, otherwise the next cut is at 12 s.
                first_after = end_at_start[c]
                if first_after - c > timedelta(seconds=16):
                    first_after = c + timedelta(seconds=12)
                if b - max(covers)[1] >= sample or d - first_after >= sample:
                    return _Plan(selected, (b, c, d))
    return None


@dataclass
class _Segment:
    start: datetime
    end: datetime
    playing: bool = False
    frames: int = 0
    position: int = 0
    duration: int = 0
    eof: bool = False
    pending: bool = False
    ready: bool = False
    pending_at_end: bool = False
    ready_at_end: bool = False
    first_pts: int | None = None
    pts_range: int = 0
    invalid_frames: int = 0
    prefetch_failed: bool = False
    handoff_ms: int | None = None
    last_frame_at: float | None = None

    @property
    def confirmed(self):
        return self.playing and self.frames >= 2

    def report(self):
        return dict(
            solicitado_ms=int((self.end - self.start).total_seconds() * 1000),
            posicion_qt_ms=self.position,
            duracion_qt_ms=self.duration,
            avance_cuadros_ms=self.pts_range,
            reproduciendo=self.playing,
            cuadros=self.frames,
            cuadros_invalidos_tras_imagen=self.invalid_frames,
            pausa_entre_tramos_ms=self.handoff_ms,
            fin_qt=self.eof,
            precarga_iniciada=self.pending,
            precarga_lista=self.ready,
            precarga_fallida=self.prefetch_failed,
            precarga_al_fin=self.pending_at_end,
            precarga_lista_al_fin=self.ready_at_end,
        )


@dataclass
class _Audit:
    plan: _Plan
    selected: int = 0
    segments: list = field(default_factory=list)
    label: str = "seleccion"
    media: str = "NoMedia"
    state: str = "StoppedState"
    eof_signals: int = 0
    failed: bool = False
    ui: str = "seleccion"

    def segment(self, span):
        if not span:
            return None
        if (
            not self.segments
            or (self.segments[-1].start, self.segments[-1].end) != span[:2]
        ):
            self.segments.append(_Segment(*span[:2]))
        return self.segments[-1]

    def passes(self):
        if self.selected != 1 or len(self.segments) < 3 or self.eof_signals < 2:
            return False
        chain = self.segments
        if chain[0].start != self.plan.selected or not all(s.confirmed for s in chain):
            return False
        if not all(s.eof for s in chain[:-1]):
            return False
        if any(curr.start < prev.end for prev, curr in zip(chain, chain[1:])):
            return False
        if self.plan.gap:
            left, right, limit = self.plan.gap
            crossed = any(
                a.end == left and b.start == right and b.end <= limit
                for a, b in zip(chain, chain[1:])
            )
            contiguous = any(
                a.end == b.start
                and (b.end <= left or right <= a.start < b.end <= limit)
                for a, b in zip(chain, chain[1:])
            )
            return crossed and contiguous
        return True

    def report(self, reason):
        return dict(
            verificado=self.passes(),
            resultado=reason,
            selecciones=self.selected,
            hueco_planificado=self.plan.gap is not None,
            tramos_confirmados=sum(s.confirmed for s in self.segments),
            cambios=max(0, len(self.segments) - 1),
            senales_fin=self.eof_signals,
            etapa=self.label,
            estado_visor=self.ui,
            estado_qt=self.media,
            transporte_qt=self.state,
            tramos=[s.report() for s in self.segments[:10]],
        )


_MEDIA = {
    "NoMedia",
    "LoadingMedia",
    "LoadedMedia",
    "StalledMedia",
    "BufferingMedia",
    "BufferedMedia",
    "EndOfMedia",
    "InvalidMedia",
}
_STATES = {"StoppedState", "PlayingState", "PausedState"}


def _relative(value):
    return (
        int(value) if isinstance(value, (int, float)) and 0 <= value <= 86400000 else 0
    )


def _observe(history, plan, deadline, qt_app):
    from PySide6.QtCore import QEventLoop, QTimer

    player = history.player
    loop = QEventLoop()
    poll = QTimer()
    poll.setInterval(100)
    audit = _Audit(plan)
    engine = None
    connected = []
    reason = "tiempo_agotado"
    started = clock.monotonic()

    def bind(signal, slot):
        signal.connect(slot)
        connected.append((signal, slot))

    def media(status):
        if status.name in _MEDIA:
            audit.media = status.name
        if status.name == "EndOfMedia" and audit.segments:
            audit.segments[-1].eof = True

    def state(status):
        if status.name in _STATES:
            audit.state = status.name

    def attach():
        nonlocal engine
        if engine is None and player._engine is not None:
            engine = player._engine
            bind(engine.mediaStatusChanged, media)
            bind(engine.playbackStateChanged, state)
            media(engine.mediaStatus())
            state(engine.playbackState())

    def prefetch(seg):
        nxt = history._next_fetch
        if seg is not None and nxt is not None:
            seg.pending = True
            seg.ready |= nxt.ready
            seg.prefetch_failed |= bool(nxt.error)

    def status(text):
        attach()
        span = history._timeline_span
        seg = (
            audit.segment(span)
            if text in ("Abriendo grabación…", "Reproduciendo", "Fin de grabación")
            else None
        )
        if text == "Abriendo grabación…":
            audit.label = "apertura"
        elif text == "Reproduciendo" and seg:
            seg.playing = True
            audit.label = "reproduccion"
        elif text == "Fin de grabación" and seg:
            audit.label = "fin"
            prefetch(seg)
            seg.pending_at_end = history._next_fetch is not None
            seg.ready_at_end = seg.pending_at_end and history._next_fetch.ready

    def frame(f):
        if not (f.isValid() and f.width() > 0 and f.height() > 0):
            if audit.segments and audit.segments[-1].frames:
                audit.segments[-1].invalid_frames += 1
            return
        seg = audit.segment(history._timeline_span)
        if (
            seg
            and player._backend is not None
            and player._source.isLocalFile()
            and seg.playing
        ):
            now = clock.monotonic()
            if not seg.frames and len(audit.segments) >= 2:
                previous = audit.segments[-2].last_frame_at
                if previous is not None:
                    seg.handoff_ms = _relative(1000 * (now - previous))
            seg.last_frame_at = now
            seg.frames += 1
            pts = f.startTime()
            if pts >= 0:
                if seg.first_pts is None:
                    seg.first_pts = pts
                seg.pts_range = max(
                    seg.pts_range, _relative((pts - seg.first_pts) // 1000)
                )
            prefetch(seg)

    def position(value):
        seg = audit.segment(history._timeline_span) if value > 0 else None
        if seg:
            seg.position = max(seg.position, _relative(value))

    def duration(value):
        seg = audit.segment(history._timeline_span) if value > 0 else None
        if seg:
            seg.duration = max(seg.duration, _relative(value))

    def ended():
        audit.eof_signals += 1

    def failed():
        audit.failed = True

    def picked(*_):
        audit.selected += 1

    def tick():
        nonlocal reason
        attach()
        seg = audit.segment(history._timeline_span)
        prefetch(seg)
        # The visible label can contain a clock or a vendor message. Only a
        # fixed category leaves the process.
        label = history.status.text()
        for prefix, category in (
            ("Preparando el video", "preparando_archivo"),
            ("Abriendo grabación", "abriendo_archivo"),
            ("Reproduciendo", "reproduciendo"),
            ("Esperando el siguiente", "esperando_precarga"),
            ("Fin de grabación", "fin_de_grabacion"),
            ("El archivo terminó sin mostrar", "sin_imagen"),
            ("La lista cambió", "catalogo_modificado"),
            ("Detenido", "detenido"),
        ):
            if label.startswith(prefix):
                audit.ui = category
                break
        else:
            audit.ui = "mensaje_del_visor"
        if seg and engine is not None:
            position(engine.position())
            duration(engine.duration())
        if audit.passes():
            reason = "verificado"
        elif audit.failed:
            reason = "error_reproduccion"
        elif clock.monotonic() >= deadline:
            reason = "tiempo_agotado"
        elif len(audit.segments) >= 10 or audit.selected > 1:
            reason = "secuencia_inesperada"
        elif (
            clock.monotonic() - started > 2
            and history._current_fetch is None
            and history._next_fetch is None
            and not history._timeline_span
        ):
            reason = "detenido"
        else:
            return
        loop.quit()

    try:
        track = history.day_archive.track
        bind(track.selection_changed, picked)
        bind(player.surface.videoSink().videoFrameChanged, frame)
        bind(player.status_changed, status)
        bind(player.position_changed, position)
        bind(player.duration_changed, duration)
        bind(player.ended, ended)
        bind(player.failed, failed)
        bind(poll.timeout, tick)
        # Same selection handler used by the timeline canvas on mouse release.
        track._choose(
            int(
                (
                    plan.selected - datetime.combine(plan.selected.date(), time.min)
                ).total_seconds()
            )
        )
        poll.start()
        loop.exec()
        return audit.report(reason)
    finally:
        poll.stop()
        for signal, slot in reversed(connected):
            signal.disconnect(slot)
        history.day_archive.shutdown()
        history.stop_recording()
        qt_app.processEvents()


def check_sequence(index, when=""):
    """Return aggregates for the packaged --verify-sequence INDEX [DATE|DATETIME]."""
    try:
        offset, day, stamp = _parse(index, when)
    except ValueError as exc:
        return {"verificado": False, "etapa": "argumentos", "error": str(exc)}
    phase = "acceso"
    try:
        with _quiet_native():
            from app import History
            from sd_archive import list_day
            from PySide6.QtCore import QDate

            app = _application()
            cam, password = _source(offset)
            if cam is None or not password:
                return {
                    "verificado": False,
                    "etapa": phase,
                    "error": "No se encontró el acceso local solicitado.",
                }
            phase = "catalogo"
            limit = clock.monotonic() + _CATALOG_SECONDS
            rows = list_day(
                cam, password, day, cancelled=lambda: clock.monotonic() >= limit
            )
            del password
            plan = _plan(rows, day, stamp)
            counts = {
                "grabaciones": len(rows),
                "catalogo_parcial": bool(getattr(rows, "truncated", False)),
            }
            if plan is None:
                return dict(
                    counts,
                    verificado=False,
                    etapa=phase,
                    resultado="sin_punto_de_prueba",
                )
            phase = "reproduccion"
            # A hidden standalone History has no live tiles, cloud or auxiliary
            # event lookup. Install the same rows already obtained from list_day.
            history = History(SimpleNamespace(cams=[cam]))
            try:
                history.archive_method.setCurrentIndex(
                    history.archive_method.findData("sd")
                )
                history.day_archive.date.setDate(QDate(day.year, day.month, day.day))
                history.camera.addItem("", cam)
                history.day_archive.rows = rows
                history.day_archive.track.set_day(day, rows)
                history.player.set_muted(True)
                return dict(
                    counts,
                    **_observe(history, plan, clock.monotonic() + _PLAY_SECONDS, app),
                )
            finally:
                history.day_archive.shutdown()
                history.close()
                history.deleteLater()
                app.processEvents()
    except Exception as exc:
        return {"verificado": False, "etapa": phase, "error": _failure(exc)}
