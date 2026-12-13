"""Read archival service metadata for one local camera. Never opens a media URI."""

from datetime import datetime, timezone
from http.client import HTTPException
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from xml.dom.minidom import parseString
from urllib.request import (
    HTTPPasswordMgrWithDefaultRealm,
    ProxyHandler,
    Request,
    build_opener,
)

from cameras import clean_host
from encoder_modes import (
    D,
    T,
    SOAP,
    LIMIT,
    EncoderError,
    _Digest,
    _NoRedirect,
    _Unavailable,
    _child,
    _children,
    _envelope,
    _field,
    _media_url,
    _number,
    _parse,
    _text_field,
    _value,
)

_ARCHIVE = {s: f"http://www.onvif.org/ver10/{s}/wsdl" for s in ("recording", "search", "replay")}


class _Stop(Exception):
    pass


def _clock(node):
    if node is None:
        return None
    date, clock = _child(node, T, "Date"), _child(node, T, "Time")
    try:
        return datetime(
            *(int(_field(date, f)) for f in ("Year", "Month", "Day")),
            *(int(_field(clock, f)) for f in ("Hour", "Minute", "Second")),
        )
    except (ValueError, OverflowError):
        return None


def _utc(value):
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if dt.tzinfo is not None:
            return dt.astimezone(timezone.utc).isoformat()
    except (ValueError, OverflowError):
        pass
    return None


def inspect_recording_services(cam, password, *, http_port=80, tls=False, timeout=20):
    """Return JSON-safe observations. URIs and recording tokens stay inside this call.

    'recording_count' counts logical ONVIF recordings, which can each span many clips.
    Time ranges on a recording do not guarantee continuous video between the endpoints.
    Unadvertised standard-path read probes are distinguished from an advertised service.
    """
    report = {"operations": {}, "advertised": [], "legacy_capabilities": []}
    try:
        if cam.get("kind") != "local" or not cam.get("username") or not password:
            raise ValueError()
        host = clean_host(cam["host"])
        if type(http_port) is not int or not 1 <= http_port <= 65535:
            raise ValueError()
        seconds = float(timeout)
        if not 0 < seconds <= 60:
            raise ValueError()
    except (ValueError, TypeError, KeyError):
        report["error"] = "Se requiere una cámara local, usuario, clave y puerto ONVIF válidos."
        return report

    origin = (
        f"{'https' if tls else 'http'}://{'[' + host + ']' if ':' in host else host}:{http_port}"
    )
    paths = {name: f"{origin}/onvif/{name}_service" for name in ("device", *_ARCHIVE)}
    manager = HTTPPasswordMgrWithDefaultRealm()
    opener = build_opener(ProxyHandler({}), _NoRedirect(), _Digest(manager))
    end = time.monotonic() + seconds
    statuses = report["operations"]

    def address(service, value):
        safe = _media_url(value, host, tls)
        if safe and (urlsplit(safe).port or (443 if tls else 80)) == http_port:
            paths[service] = safe

    def soap(service, action, body=""):
        remaining = end - time.monotonic()
        if remaining <= 0:
            report["error"] = "Se agotó el tiempo de consulta."
            raise _Stop()
        ns = D if service == "device" else _ARCHIVE[service]
        url = paths[service]
        manager.add_password(None, url, cam["username"], password)
        req = Request(
            url,
            _envelope(cam["username"], password, ns, action, body),
            {"Content-Type": f'application/soap+xml; charset=utf-8; action="{ns}/{action}"'},
        )
        try:
            try:
                with opener.open(req, timeout=min(3.0, remaining)) as response:
                    raw = response.read(LIMIT + 1)
            except HTTPError as exc:
                with exc:
                    if exc.code in (401, 403):
                        statuses[action] = f"Acceso rechazado (HTTP {exc.code})."
                        raise _Stop() from None
                    if exc.code != 500:
                        statuses[action] = f"HTTP {exc.code}"
                        return None
                    raw = exc.read(LIMIT + 1)
            result = _parse(raw, ns, action)
        except _Unavailable:
            # _parse already validated the size, XML syntax and structural limits.
            document = parseString(raw)
            codes = {
                _value(node).rsplit(":", 1)[-1]
                for node in document.getElementsByTagNameNS(SOAP, "Value")
            }
            if codes & {"ActionNotSupported", "NotImplemented"}:
                statuses[action] = "La cámara no implementa esta operación ONVIF."
            else:
                statuses[action] = "Operación no admitida o rechazada por la cámara."
            return None
        except EncoderError as exc:
            statuses[action] = str(exc)
            if "Acceso ONVIF rechazado" in str(exc):
                raise _Stop() from None
            return None
        except (ValueError, URLError, HTTPException, OSError):
            statuses[action] = "Sin respuesta válida de la cámara."
            return None
        statuses[action] = "OK"
        return result

    def run():
        services = soap("device", "GetServices", "<m:IncludeCapability>false</m:IncludeCapability>")
        for s in _children(services, D, "Service"):
            ns = _value(_child(s, D, "Namespace"))
            for key, namespace in _ARCHIVE.items():
                if ns == namespace:
                    if key not in report["advertised"]:
                        report["advertised"].append(key)
                    address(key, _value(_child(s, D, "XAddr")))
        caps = soap("device", "GetCapabilities", "<m:Category>All</m:Category>")
        if caps:
            for key in _ARCHIVE:
                entries = caps.getElementsByTagNameNS(T, key.capitalize())
                if entries:
                    report["legacy_capabilities"].append(key)
                    address(key, _field(entries[0], "XAddr"))

        reply = soap("device", "GetSystemDateAndTime")
        clock = _child(reply, D, "SystemDateAndTime")
        utc = _clock(_child(clock, T, "UTCDateTime"))
        local = _clock(_child(clock, T, "LocalDateTime"))
        if utc:
            utc = utc.replace(tzinfo=timezone.utc)
            report["device_utc"] = utc.isoformat()
            report["clock_drift_seconds"] = round(
                (utc - datetime.now(timezone.utc)).total_seconds()
            )
        if local:
            report["device_local"] = local.isoformat()

        summary = _child(soap("search", "GetRecordingSummary"), _ARCHIVE["search"], "Summary")
        if summary:
            report["recording_count"] = _number(_field(summary, "NumberRecordings"))
            report["data_from_utc"] = _utc(_field(summary, "DataFrom"))
            report["data_until_utc"] = _utc(_field(summary, "DataUntil"))
        records = soap("recording", "GetRecordings")
        items = _children(records, _ARCHIVE["recording"], "RecordingItem")
        if records:
            report["catalog_items"] = len(items)
        soap("replay", "GetReplayConfiguration")
        if items:
            token = _field(items[0], "RecordingToken")
            if token and len(token) <= 256:
                part = _text_field("RecordingToken", token)
                result = soap("search", "GetRecordingInformation", part)
                info = _child(result, _ARCHIVE["search"], "RecordingInformation")
                if info:
                    report["first_recording_range_utc"] = [
                        _utc(_field(info, f)) for f in ("EarliestRecording", "LatestRecording")
                    ]
                setup = (
                    "<m:StreamSetup><tt:Stream>RTP-Unicast</tt:Stream><tt:Transport>"
                    "<tt:Protocol>RTSP</tt:Protocol></tt:Transport></m:StreamSetup>"
                )
                result = soap("replay", "GetReplayUri", setup + part)
                if result:
                    try:
                        uri = urlsplit(_value(_child(result, _ARCHIVE["replay"], "Uri")))
                        local_replay = (
                            uri.scheme in ("rtsp", "rtsps")
                            and clean_host(uri.hostname or "") == host
                        )
                    except ValueError:
                        local_replay = False
                    report["local_replay_uri_returned"] = local_replay
        # StorageConfigurations can describe network storage, not necessarily a microSD.
        storage = soap("device", "GetStorageConfigurations")
        if storage:
            report["storage_configurations"] = len(_children(storage, D, "StorageConfigurations"))

    try:
        run()
    except _Stop:
        pass
    return report
