"""Embedded Qt/FFmpeg player. Network URLs and credentials exist only in memory."""

from __future__ import annotations

import ctypes
import ipaddress
import re
import os
import sys
import time
from pathlib import Path

os.environ.setdefault("QT_MEDIA_BACKEND", "ffmpeg")
# Interleave media on the authenticated RTSP TCP connection, including HD feeds.
os.environ.setdefault("QT_FFMPEG_RTSP_TRANSPORT", "tcp")
# RTSP and HLS need nested network transports. Never allow local files or
# filesystem-oriented protocols to be opened by a network playlist.
os.environ["QT_FFMPEG_PROTOCOL_WHITELIST"] = "rtp,udp,tcp,tls,http,https,crypto"
os.environ.pop("QT_FFMPEG_DEBUG", None)

from PySide6.QtCore import QLoggingCategory, QTimer, QUrl, Signal, Slot, QLibraryInfo, QFile, QIODevice
from PySide6.QtNetwork import QTcpSocket, QNetworkProxy
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer, QPlaybackOptions, QVideoFrame, QVideoSink
from PySide6.QtMultimediaWidgets import QVideoWidget
from PySide6.QtWidgets import QWidget, QVBoxLayout


RECORDING_RATES = (1, 2, 4)


def _quiet_decoder_logs():
    # FFmpeg diagnostic output can contain signed URLs. Qt and FFmpeg maintain
    # independent logging facilities. Only load Qt's own bundled libavutil.
    QLoggingCategory.setFilterRules("qt.multimedia*=false")
    path_type = QLibraryInfo.LibraryPath
    dirs = [
        Path(QLibraryInfo.path(path_type.LibrariesPath)),
        Path(QLibraryInfo.path(path_type.BinariesPath)),
    ]
    import PySide6

    dirs.append(Path(PySide6.__file__).resolve().parent)
    glob = (
        "libavutil.*.dylib"
        if sys.platform == "darwin"
        else "avutil-*.dll"
        if sys.platform == "win32"
        else "libavutil.so.*"
    )
    for folder in dirs:
        for lib in sorted(folder.glob(glob), key=lambda path: len(path.name)):
            try:
                fun = ctypes.CDLL(str(lib)).av_log_set_level
                fun.argtypes = [ctypes.c_int]
                fun.restype = None
                fun(-8)  # AV_LOG_QUIET
                return
            except (OSError, AttributeError):
                continue


def _source_url(url: str, username: str = "", password: str = "", live: bool = True) -> QUrl:
    source = QUrl(url)
    if not source.isValid() or url != url.strip():
        raise ValueError("La dirección no es válida.")
    if source.scheme() == "file":
        if live or not source.isLocalFile() or source.host() or username or password:
            raise ValueError("Elegí un archivo local para reproducir una grabación.")
    elif source.scheme() not in ("rtsp", "rtsps", "https", "http") or not source.host():
        raise ValueError("Ingresá una dirección RTSP o HTTP(S) válida.")
    if username:
        source.setUserName(username)
        source.setPassword(password)
    elif password:
        if not source.userName():
            raise ValueError("Ingresá un usuario para esta contraseña.")
        source.setPassword(password)
    return source


def _local_probe_target(url):
    if url.scheme() != "rtsp":
        return None
    host, port = url.host(), url.port(554)
    if not host or not 0 < port <= 65535:
        return None
    try:
        addr = ipaddress.ip_address(host)
        private = addr.is_private or (
            addr.version == 4 and addr in ipaddress.ip_network("100.64.0.0/10")
        )
        if not private or addr.is_multicast or addr.is_unspecified:
            return None
    except ValueError:
        if not re.fullmatch(r"[a-zA-Z0-9_-]+(?:\.[a-zA-Z0-9_-]+)*", host):
            return None
        if "." in host and not host.lower().endswith((".local", ".home.arpa")):
            return None
    return host, port


class VideoPlayer(QWidget):
    """Reusable widget. Call GUI methods on the Qt main thread."""

    status_changed = Signal(str)
    resolution_changed = Signal(str)
    live_started = Signal()
    duration_changed = Signal(int)
    position_changed = Signal(int)
    ended = Signal()
    retry_requested = Signal()
    failed = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.surface = QVideoWidget(self)
        self.surface.setStyleSheet("background: #101721;")
        self.surface.setMinimumSize(1, 1)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(self.surface)
        self._source = QUrl()
        self._live = True
        self._recording_rate = 1.0
        self._backend = None
        self._engine = None
        self._local_file = None
        self._continuous_local = False
        self._segment_sink = None
        self._attempt = 0
        self._has_connected = False
        self._resolution = ""
        self._last_frame = 0.0
        self._first_frame = False
        self._decode_error_since = None
        self._audio = None
        self._muted = True
        self._retry = QTimer(self)
        self._retry.setSingleShot(True)
        self._retry.timeout.connect(self._retry_now)
        self._external_retry = False
        self._local_recovery = False
        self._probing = False
        self._probe_misses = 0
        self._socket = None
        self._probe_timer = QTimer(self)
        self._probe_timer.setSingleShot(True)
        self._probe_timer.timeout.connect(self._probe_start)
        self._probe_limit = QTimer(self)
        self._probe_limit.setSingleShot(True)
        self._probe_limit.timeout.connect(self._probe_timeout)
        self._watch = QTimer(self)
        self._watch.setInterval(1000)
        self._watch.timeout.connect(self._watchdog)
        self.surface.videoSink().videoFrameChanged.connect(self._on_frame)

    def play(self, url: str, live: bool = True, username: str = "", password: str = "",
             *, continuous_local: bool = False):
        self.stop()
        source = _source_url(url, username, password, live)
        if continuous_local and (live or not source.isLocalFile()):
            raise ValueError("La continuación requiere un archivo de video local.")
        self._source = source
        self._live = live
        self._continuous_local = continuous_local
        if continuous_local:
            self.surface.videoSink().setVideoFrame(QVideoFrame())
        self._connect()

    def play_next_local(self, url: str):
        """Replace the file in the same uninterrupted selection, keeping its visible frame."""
        source = _source_url(url, live=False)
        if not (self._continuous_local and self._source.isLocalFile() and source.isLocalFile()):
            raise ValueError("La continuación requiere archivos de la misma selección.")
        self._source = source
        # The visible frame belongs to the previous file until the next one decodes.
        # It is not evidence that this new file has delivered any frames.
        self._has_connected = False
        self._connect()

    @Slot(QVideoFrame)
    def _present_segment_frame(self, frame):
        # The source-specific sink receives the decoder's blank frame at EOF/stop.
        # Only real frames reach the widget, whose own sink keeps the last one.
        # Queued notifications from a retired source must never repaint a new selection.
        if (self._segment_sink is not None and self.sender() is self._segment_sink
                and self._continuous_local and self._backend is not None
                and not self._source.isEmpty() and frame.isValid()):
            self.surface.videoSink().setVideoFrame(frame)

    def _clear_continuation(self):
        if self._continuous_local:
            self._continuous_local = False
            self.surface.videoSink().setVideoFrame(QVideoFrame())

    def _connect(self):
        if self._source.isEmpty():
            return
        self._release()
        if self._engine is None:
            QLoggingCategory.setFilterRules("qt.multimedia*=false")
            # One backend and QIODevice per tile, with matching lifetimes. Never
            # queue a player's deletion while its tile may also be destroyed.
            self._engine = QMediaPlayer(self)
            self._local_file = QFile(self._engine)
            _quiet_decoder_logs()
            opts = QPlaybackOptions()
            opts.setNetworkTimeout(10000)
            self._engine.setPlaybackOptions(opts)
            self._engine.errorOccurred.connect(self._engine_error)
            self._engine.mediaStatusChanged.connect(self._engine_status)
            self._engine.positionChanged.connect(self._position)
            self._engine.durationChanged.connect(self._duration)
        p = self._backend = self._engine
        if not self._muted:
            self._enable_audio(p)
        if self._continuous_local:
            # Share the renderer with the native video widget for GPU-backed/YUV
            # frames. No CPU copy, screenshot, or persistent buffer is needed.
            sink = self._segment_sink = QVideoSink(self)
            sink.setRhi(self.surface.videoSink().rhi())
            sink.videoFrameChanged.connect(self._present_segment_frame)
            p.setVideoSink(sink)
        else:
            p.setVideoOutput(self.surface)
        self._last_frame = time.monotonic()
        self._first_frame = False
        self._decode_error_since = None
        self.status_changed.emit("Conectando…" if self._live else "Abriendo grabación…")
        self._watch.start()
        if self._source.isLocalFile():
            device = self._local_file
            device.setFileName(self._source.toLocalFile())
            if not device.open(QIODevice.OpenModeFlag.ReadOnly):
                self._failed("No se pudo leer el archivo.", can_retry=False)
                return
            p.setSourceDevice(device, self._source)
        else:
            p.setSource(self._source)
        p.setPlaybackRate(1.0 if self._live else self._recording_rate)
        p.play()

    def set_external_retry(self, enabled: bool):
        """Request a fresh signed URL from the tile owner after disconnect."""
        self._external_retry = bool(enabled)

    def set_local_recovery(self, enabled: bool):
        """Opt in for TCP-only reachability checks on local live cameras."""
        self._local_recovery = bool(enabled)
        if not enabled:
            self._cancel_probes()

    def _probe_after_failure(self):
        if not (
            self._local_recovery
            and self._live
            and not self._external_retry
            and not self._has_connected
            and _local_probe_target(self._source)
        ):
            return False
        if not self._probing:
            self._probing = True
            self._probe_misses = 0
            self._watch.stop()
            self.status_changed.emit("Comprobando acceso a la red de la cámara…")
            self._probe_timer.start(0)
        return True

    def _close_probe_socket(self):
        self._probe_limit.stop()
        sock, self._socket = self._socket, None
        if sock is not None:
            sock.blockSignals(True)
            sock.abort()
            sock.deleteLater()

    def _cancel_probes(self):
        self._probing = False
        self._probe_misses = 0
        self._probe_timer.stop()
        self._close_probe_socket()

    def _probe_start(self):
        target = _local_probe_target(self._source)
        if not self._probing or not target:
            return
        self._release()
        sock = self._socket = QTcpSocket(self)
        sock.setProxy(QNetworkProxy(QNetworkProxy.ProxyType.NoProxy))
        sock.connected.connect(self._probe_connected)
        sock.errorOccurred.connect(self._probe_failed)
        self._probe_limit.start(3000)
        sock.connectToHost(*target)

    def _probe_connected(self):
        if self.sender() is self._socket:
            self._probe_result(True)

    def _probe_failed(self, _error):
        if self.sender() is self._socket:
            self._probe_result(False)

    def _probe_timeout(self):
        if self._socket is not None:
            self._probe_result(False)

    def _probe_result(self, reachable):
        if not self._probing:
            return
        self._close_probe_socket()
        if not reachable:
            self._probe_misses += 1
            seconds = min(30, 5 * 2 ** min(self._probe_misses - 1, 3))
            self.status_changed.emit(f"Cámara sin conexión. Nueva comprobación en {seconds} s.")
            self._probe_timer.start(seconds * 1000)
            return
        was_offline = self._probe_misses > 0
        self._cancel_probes()
        if was_offline:
            self._connect()
        else:
            self._failed(
                "La cámara responde. Revisá el acceso o reintentá el video.", can_retry=False
            )

    def _retry_now(self):
        if self._source.isEmpty():
            return
        if self._external_retry:
            self._release()
            self.retry_requested.emit()
        else:
            self._connect()

    def _release(self):
        old_sink, self._segment_sink = self._segment_sink, None
        p, self._backend = self._backend, None
        if p is not None:
            # Let FFmpeg shut down its renderer before detaching outputs.
            # Detaching an active audio sink can block the Qt GUI thread.
            p.stop()
            p.setSource(QUrl())
            if self._audio is not None and p.audioOutput() is not None:
                p.setAudioOutput(None)
            if old_sink is not None:
                # setVideoSink() does not populate videoOutput(). Clearing that
                # property alone leaves Qt attached to the retired decoder sink.
                p.setVideoSink(None)
            else:
                p.setVideoOutput(None)
            if self._local_file.isOpen():
                self._local_file.close()
        if old_sink is not None:
            old_sink.deleteLater()

    def has_frames(self):
        return self._has_connected

    def stop(self):
        self._source = QUrl()
        self._cancel_probes()
        self._retry.stop()
        self._watch.stop()
        self._release()
        self._clear_continuation()
        self._attempt = 0
        self._resolution = ""
        self._has_connected = False
        self.position_changed.emit(0)
        self.duration_changed.emit(0)
        self.resolution_changed.emit("")
        self.status_changed.emit("Detenido")

    def _enable_audio(self, player):
        if self._audio is None:
            self._audio = QAudioOutput(self)
        if player.audioOutput() is None:
            player.setAudioOutput(self._audio)
        self._audio.setMuted(False)

    def set_muted(self, muted: bool):
        self._muted = bool(muted)
        if self._muted:
            if self._audio is not None:
                self._audio.setMuted(True)
        elif self._backend is not None:
            self._enable_audio(self._backend)

    def set_playback_rate(self, rate: float):
        if rate not in RECORDING_RATES:
            raise ValueError("Elegí una velocidad de 1×, 2× o 4×.")
        self._recording_rate = float(rate)
        if self._backend is not None and not self._live:
            self._backend.setPlaybackRate(self._recording_rate)

    def toggle_pause(self):
        p = self._backend
        if p and not self._live:
            if p.playbackState() == QMediaPlayer.PlaybackState.PlayingState:
                p.pause()
                self.status_changed.emit("En pausa")
            else:
                self._first_frame = False
                self._last_frame = time.monotonic()
                self._watch.start()
                p.play()

    def seek(self, milliseconds: int):
        p = self._backend
        if p and not self._live and p.isSeekable():
            p.setPosition(max(0, min(milliseconds, p.duration())))

    def _on_frame(self, frame):
        if (
            self._backend is None
            or self._source.isEmpty()
            or self._retry.isActive()
            or self._probing
            or not frame.isValid()
        ):
            return
        self._last_frame = time.monotonic()
        size = frame.size()
        dims = f"{size.width()} × {size.height()}"
        if dims != self._resolution:
            self._resolution = dims
            self.resolution_changed.emit(dims)
        if not self._first_frame or self._decode_error_since is not None:
            first_live = self._live and not self._first_frame
            self._decode_error_since = None
            self._first_frame = True
            self._has_connected = True
            self._attempt = 0
            self.status_changed.emit("En vivo" if self._live else "Reproduciendo")
            if first_live:
                self.live_started.emit()

    def _position(self, value):
        if self._backend is not None:
            self.position_changed.emit(value)

    def _duration(self, value):
        if self._backend is not None:
            self.duration_changed.emit(value)

    def _recorded_rtsp(self):
        return not self._live and self._source.scheme() in ("rtsp", "rtsps")

    def _recording_error(self, err, detail):
        """Map backend hints to plain static text; raw diagnostics can contain credentials."""
        if err == QMediaPlayer.Error.AccessDeniedError or re.search(
            r"\b(?:401(?:\s+unauthori[sz]ed)?|403(?:\s+forbidden)?|unauthori[sz]ed|forbidden|access denied|authorization failed)\b",
            detail,
        ):
            return "Acceso denegado a las grabaciones. Revisá el usuario, la clave y el permiso de reproducción."
        if any(x in detail for x in ("timed out", "timeout", "time-out", "tiempo de espera")):
            return "Se agotó el tiempo de espera para recibir la grabación por RTSP. Revisá la conexión con la cámara y volvé a probar."
        if any(
            x in detail
            for x in (
                "connection refused",
                "connection reset",
                "host unreachable",
                "network is unreachable",
                "no route to host",
                "host not found",
            )
        ):
            return "No se pudo conectar con el servicio RTSP de la cámara. Revisá la red y el puerto de video."
        if re.search(
            r"\b(?:404(?:\s+not found)?|457(?:\s+invalid range)?|invalid range)\b", detail
        ):
            return "El servicio RTSP no entregó el tramo solicitado. Comprobá el horario local del equipo en el catálogo de grabaciones."
        if re.search(
            r"\b(?:405 method not allowed|461 unsupported transport|501 not implemented|method not supported)\b",
            detail,
        ):
            return "El equipo no aceptó esta solicitud de reproducción por RTSP. Revisá la compatibilidad del servicio de grabaciones."
        if detail.startswith("cannot create codec") or "decoder not found" in detail:
            return "No hay un decodificador compatible para el video de esta grabación."
        if err == QMediaPlayer.Error.NetworkError:
            return "Falló la comunicación con la cámara al reproducir la grabación. Comprobá la conexión de red."
        if self._has_connected:
            return "Se interrumpió la reproducción de la grabación por RTSP. Podés volver a abrir el tramo."
        return (
            "No se pudo abrir el tramo por RTSP. Revisá la conexión, la hora local de la cámara "
            "y si el equipo permite reproducir sus grabaciones por RTSP."
        )

    def _engine_error(self, err, details):
        if self._backend is None or err == QMediaPlayer.Error.NoError:
            return
        # Do not classify status numbers or words that occur within a media URL.
        detail = re.sub(r"[a-z][a-z0-9+.-]*://[^\s]+", "", details.lower())
        if self._recorded_rtsp():
            self._failed(self._recording_error(err, detail), can_retry=False)
            return
        explicit_auth = err == QMediaPlayer.Error.AccessDeniedError or any(
            marker in detail
            for marker in (
                "unauthorized",
                "forbidden",
                "401 ",
                "403 ",
                "access denied",
                "authorization failed",
            )
        )
        if explicit_auth:
            self._cancel_probes()
            self._failed("Acceso denegado. Revisá el usuario y la contraseña.", can_retry=False)
        elif self._probing:
            return
        elif (
            err in (QMediaPlayer.Error.NetworkError, QMediaPlayer.Error.ResourceError)
            or (err == QMediaPlayer.Error.FormatError and detail.startswith("could not open"))
        ) and self._probe_after_failure():
            return
        elif err == QMediaPlayer.Error.FormatError:
            # Qt/FFmpeg also emits FormatError from avcodec_receive_frame for
            # an individual bad packet. It then continues decoding the stream.
            # Never display raw diagnostics, which can contain signed URLs.
            if self._live and detail.startswith("could not open file"):
                self._failed("No se pudo abrir la transmisión. Revisá la conexión con la cámara.")
                return
            incompatible = detail.startswith("cannot create codec") or (
                "decoder not found" in detail
            )
            if (
                self._live
                and not incompatible
                and (
                    self._first_frame
                    or detail == "invalid data found when processing input"
                    or "error in the external library" in detail
                    or "error in external library" in detail
                    or "error in an external library" in detail
                )
            ):
                if (
                    not self._source.isEmpty()
                    and not self._retry.isActive()
                    and self._decode_error_since is None
                ):
                    self._decode_error_since = time.monotonic()
                    self.status_changed.emit("Esperando el próximo cuadro…")
                return
            self._failed("Formato de video incompatible.", can_retry=False)
        else:
            self._failed("No se pudo abrir el video. Revisá la conexión y el acceso.")

    def _engine_status(self, status):
        if self._backend is None or self._probing or self._source.isEmpty():
            return
        if (
            self._live
            and self._local_recovery
            and not self._first_frame
            and not self._has_connected
            and not self._source.isEmpty()
            and status
            in (
                QMediaPlayer.MediaStatus.LoadedMedia,
                QMediaPlayer.MediaStatus.BufferingMedia,
                QMediaPlayer.MediaStatus.BufferedMedia,
            )
            and self._backend.hasVideo()
        ):
            # The RTSP server has already accepted access and provided a video track.
            # A slow camera may now take a full keyframe interval before painting.
            self._has_connected = True
            self._last_frame = time.monotonic()
            self.status_changed.emit("Video autorizado. Esperando la primera imagen…")
        if status == QMediaPlayer.MediaStatus.EndOfMedia:
            if self._live:
                self._failed("Se cortó la transmisión.")
            elif self._recorded_rtsp() and not self._has_connected:
                self._failed(
                    "La reproducción RTSP terminó sin mostrar video. Verificá en el catálogo "
                    "que haya una grabación para el horario local elegido.",
                    can_retry=False,
                )
            else:
                self._watch.stop()
                self.status_changed.emit("Fin de grabación")
                self.ended.emit()

    def _failed(self, message: str, can_retry: bool = True):
        if self._source.isEmpty() or self._retry.isActive():
            return
        self._watch.stop()
        self._decode_error_since = None
        if self._resolution:
            self._resolution = ""
            self.resolution_changed.emit("")
        # Qt/FFmpeg sometimes reports an authentication rejection as a generic
        # resource error. An unverified credential gets exactly one connection
        # attempt. Once video has actually arrived, keep recovering from outages.
        if self._live and can_retry and self._has_connected:
            seconds = min(30, 2 ** min(self._attempt + 1, 5))
            self._attempt += 1
            self._retry.start(seconds * 1000)
            self.status_changed.emit(f"{message} Reintento en {seconds} s.")
        else:
            self._source = QUrl()
            self._clear_continuation()
            QTimer.singleShot(0, self, self._release_if_idle)
            self.status_changed.emit(message)
            self.failed.emit()

    def _release_if_idle(self):
        if self._source.isEmpty():
            self._release()

    def _watchdog(self):
        p = self._backend
        if not p or p.playbackState() == QMediaPlayer.PlaybackState.PausedState:
            return
        if self._decode_error_since is not None:
            if time.monotonic() - self._decode_error_since >= 8:
                self._failed("No se pudieron recuperar los cuadros de video.")
            return
        # Independent of media status: certain servers stay connected and stop
        # sending frames, especially after the Mac sleeps or changes networks.
        timeout = 20 if self._first_frame else (60 if self._local_recovery else 35)
        if time.monotonic() - self._last_frame > timeout:
            if self._recorded_rtsp():
                self._failed(
                    "Se agotó el tiempo de espera para recibir más video de la grabación."
                    if self._has_connected
                    else "Se agotó el tiempo de espera antes de recibir la primera imagen de la grabación. "
                    "Revisá la conexión y el tramo elegido.",
                    can_retry=False,
                )
                return
            if not self._first_frame and self._probe_after_failure():
                return
            self._failed(
                "La cámara dejó de enviar video."
                if self._first_frame
                else "La cámara no entregó la primera imagen a tiempo."
            )

    def closeEvent(self, event):
        self.stop()
        super().closeEvent(event)
