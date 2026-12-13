"""Read-only support command for a camera already configured in this viewer."""

from datetime import datetime, timedelta
from pathlib import Path


def check_history(index, when=""):
    from PySide6.QtCore import QCoreApplication, QStandardPaths
    from cameras import load, replay_url
    from recording_probe import inspect_replay
    from stream_codec import StreamCodecError, probe_video_codec
    from vault import get_secret

    if not index.isascii() or not index.isdigit() or not 1 <= int(index) <= 999:
        return {"error": "Índice de cámara inválido."}
    try:
        start = (
            datetime.strptime(when, "%Y-%m-%dT%H:%M:%S")
            if when
            else datetime.now().replace(microsecond=0) - timedelta(hours=1)
        )
        end = start + (timedelta(seconds=10) if when else timedelta(minutes=10))
    except (ValueError, OverflowError):
        return {"error": "Ingresá la fecha y hora local en formato AAAA-MM-DDTHH:MM:SS."}
    app = QCoreApplication.instance() or QCoreApplication([])
    app.setApplicationName("VisorLocal")
    app.setOrganizationName("VisorLocal")
    directory = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.AppDataLocation)
    cameras = [c for c in load(Path(directory) / "cameras.json") if c.get("kind") == "local"]
    if int(index) > len(cameras):
        return {"error": "No hay una cámara local en esa posición."}
    cam = cameras[int(index) - 1]
    password = get_secret("camera." + cam["id"])
    if not password:
        return {"error": "No se encontró el acceso de esta cámara."}
    result = {}
    try:
        result["vivo"] = probe_video_codec(cam, password, 0)
    except StreamCodecError as exc:
        result["vivo"] = str(exc)
        return result
    check = inspect_replay(cam, password, replay_url(cam, start, end))
    result["historial"] = check.outcome
    result["estado_rtsp"] = check.status
    if check.outcome != "denied":
        from recording_diag_onvif import inspect_recording_services

        result["servicios"] = inspect_recording_services(cam, password)
    return result
