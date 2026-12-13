"""Measure playback from a camera using a catalogued interval and report only aggregate timings."""

from datetime import datetime, timedelta
from time import monotonic

from sd_check import _application, _archive_diagnostic, _parse, _quiet_native, _source


def _frame_span(path):
    from PySide6.QtCore import QEventLoop, QFile, QIODevice, QTimer, QUrl
    from PySide6.QtMultimedia import QMediaPlayer, QVideoSink
    from player import _quiet_decoder_logs

    _quiet_decoder_logs()
    player, sink = QMediaPlayer(), QVideoSink()
    device = QFile(str(path))
    if not device.open(QIODevice.OpenModeFlag.ReadOnly):
        return 0, 0
    loop, timer = QEventLoop(), QTimer(singleShot=True)
    frames = 0
    lo = hi = None

    def frame(f):
        nonlocal frames, lo, hi
        if f.isValid() and min(f.width(), f.height()) > 0:
            frames += 1
            pts = f.startTime()
            if pts >= 0:
                lo = pts if lo is None else min(pts, lo)
                hi = pts if hi is None else max(pts, hi)

    def finish(status):
        if status in (
            QMediaPlayer.MediaStatus.EndOfMedia,
            QMediaPlayer.MediaStatus.InvalidMedia,
        ):
            loop.quit()

    try:
        sink.videoFrameChanged.connect(frame)
        player.mediaStatusChanged.connect(finish)
        player.errorOccurred.connect(loop.quit)
        timer.timeout.connect(loop.quit)
        player.setVideoSink(sink)
        player.setSourceDevice(device, QUrl.fromLocalFile(str(path)))
        player.setPlaybackRate(8)
        timer.start(15000)
        player.play()
        if player.error() == QMediaPlayer.Error.NoError:
            loop.exec()
    finally:
        timer.stop()
        player.stop()
        player.setSource(QUrl())
        player.setVideoSink(None)
        device.close()
    return frames, round((hi - lo) / 1_000_000, 2) if lo is not None else 0


def check(index, rate):
    from sd_archive import SDArchiveError, fetch_clip, list_day

    try:
        offset, day, _ = _parse(index, "")
        if rate not in ("1", "2", "4"):
            return {"estado": "argumentos_invalidos"}
        with _quiet_native():
            app = _application()
            cam, password = _source(offset)
            if not cam or not password:
                return {"estado": "sin_acceso"}
            now = datetime.now()
            length = timedelta(seconds=36)
            rows = list_day(cam, password, day)
            start = next(
                (
                    row.start + timedelta(seconds=4)
                    for row in sorted(rows, key=lambda r: r.start)
                    if row.start.date() == day
                    and row.end < now
                    and row.end - row.start >= length + timedelta(seconds=8)
                ),
                None,
            )
            if start is None:
                return {"estado": "sin_intervalo"}
            began = monotonic()
            with fetch_clip(
                cam,
                password,
                start,
                start + length,
                source_rate=int(rate),
                cancelled=lambda: monotonic() - began > 65,
            ) as clip:
                elapsed = monotonic() - began
                frames, seconds = _frame_span(clip.path)
                app.processEvents()
            return {
                "estado": "con_imagen" if frames else "sin_imagen",
                "velocidad_solicitada": int(rate),
                "segundos_solicitados": int(length.total_seconds()),
                "segundos_transferencia": round(elapsed, 2),
                "cuadros_decodificados": frames,
                "segundos_entre_cuadros_extremos": seconds,
            }
    except SDArchiveError as exc:
        return _archive_diagnostic(exc)
    except Exception:
        return {"estado": "error"}


def _timeline_start(rows, day, cross_file):
    now = datetime.now()
    complete = sorted(
        (r for r in rows if r.start.date() == day and r.end < now),
        key=lambda r: r.start,
    )
    if cross_file:
        for first, second in zip(complete, complete[1:]):
            if (
                first.end == second.start
                and first.end - first.start >= timedelta(seconds=20)
                and second.end - second.start >= timedelta(seconds=50)
            ):
                return first.end - timedelta(seconds=10)
        return None
    longest = max(complete, key=lambda r: r.end - r.start, default=None)
    if longest and longest.end - longest.start > timedelta(seconds=115):
        return longest.start + timedelta(seconds=4)
    return None


def check_timeline(index, rate):
    """Time a single timeline selection, including startup and all playback stalls."""
    from types import SimpleNamespace
    from PySide6.QtCore import QDate, QEventLoop, QTimer
    from app import History
    from sd_archive import SDArchiveError, list_day

    try:
        offset, day, _ = _parse(index, "")
        if rate not in ("2", "4", "2-4", "4-next"):
            return {"estado": "argumentos_invalidos"}
        with _quiet_native():
            app = _application()
            cam, key = _source(offset)
            if not cam or not key:
                return {"estado": "sin_acceso"}
            rows = list_day(cam, key, day)
            del key
            start = _timeline_start(rows, day, rate == "4-next")
            if start is None:
                return {"estado": "sin_intervalo"}
            h = History(SimpleNamespace(cams=[cam]))
            loop = QEventLoop()
            tick = QTimer(interval=100)
            began = monotonic()
            first_frame = first_pos = last_pos = None
            local_stream = False
            count = 0
            changed_at = None
            furthest = 0
            category = "espera"
            max_regression = 0
            sessions = {}
            try:
                h.camera.addItem("", cam)
                h.archive_method.setCurrentIndex(h.archive_method.findData("sd"))
                h.day_archive.date.setDate(QDate(day.year, day.month, day.day))
                h.day_archive.rows = rows
                h.day_archive.track.set_day(day, rows)
                h.playback_speed.setCurrentIndex(
                    h.playback_speed.findData(int(rate[0]))
                )

                def frame(f):
                    nonlocal first_frame, local_stream, count
                    if f.isValid() and min(f.width(), f.height()) > 0:
                        if first_frame is None:
                            first_frame = monotonic()
                        local_stream |= h.player._source.host() == "127.0.0.1"
                        if h._native is not None:
                            sessions[h._native.start] = h._native
                        count += 1

                def poll():
                    nonlocal \
                        last_pos, \
                        first_pos, \
                        furthest, \
                        category, \
                        changed_at, \
                        max_regression
                    now = monotonic()
                    if now - began >= 85:
                        loop.quit()
                        return
                    stamp = h._cursor_second
                    if stamp is None or first_frame is None:
                        return
                    offset_seconds = (stamp - start).total_seconds()
                    if first_pos is None:
                        first_pos = (now, offset_seconds)
                    if offset_seconds >= 0:
                        max_regression = max(max_regression, furthest - offset_seconds)
                        furthest = max(furthest, offset_seconds)
                        last_pos = (now, offset_seconds)
                    if rate == "2-4" and changed_at is None and furthest >= 12:
                        changed_at = now - began
                        h.playback_speed.setCurrentIndex(h.playback_speed.findData(4))
                    if furthest >= 40:
                        category = "reproducido"
                        loop.quit()

                tick.timeout.connect(poll)
                h.player.surface.videoSink().videoFrameChanged.connect(frame)
                began = monotonic()
                h.day_archive.track._choose(
                    start.hour * 3600 + start.minute * 60 + start.second
                )
                tick.start()
                loop.exec()
                speed = 0
                if first_pos and last_pos and last_pos[0] > first_pos[0]:
                    speed = (last_pos[1] - first_pos[1]) / (last_pos[0] - first_pos[0])
                return {
                    "estado": category,
                    "primer_cuadro_s": round(first_frame - began, 2)
                    if first_frame
                    else None,
                    "flujo_progresivo": local_stream,
                    "cuadros": count,
                    "avance_s": furthest,
                    "velocidad_con_esperas": round(speed, 2),
                    "retroceso_maximo_s": max_regression,
                    "cambio_solicitado": changed_at is not None,
                    "sesiones_con_cuadros": len(sessions),
                    "sesiones": [
                        {
                            "pedido_s": int((s.end - s.start).total_seconds()),
                            "visto_s": round(s.elapsed_ms / 1000, 2),
                            "transferido": s.complete.is_set(),
                        }
                        for s in sessions.values()
                    ],
                }
            finally:
                tick.stop()
                h.stop_recording()
                h.close()
                h.deleteLater()
                app.processEvents()
    except SDArchiveError as exc:
        return _archive_diagnostic(exc)
    except Exception:
        return {"estado": "error"}
