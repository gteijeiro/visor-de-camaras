"""Personal, local backend for Imou Open Platform end-user OAuth. No consumer login/session access."""

from __future__ import annotations

import base64
from datetime import date
import hashlib
import hmac
import json
import re
import threading
import time
import uuid
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

GUIDE = "https://open.imoulife.com/book/02-concepts/04.oauth-authorization.html"
REGIONS = ("or", "fk", "sg")
KEY = "imou-oauth-personal-v1"
_lock = threading.RLock()
_client = None


class CloudError(RuntimeError):
    """Safe to display, without account identifiers, tokens or media URLs."""


def signature(secret, timestamp, nonce):
    key = hashlib.sha256(secret.encode()).hexdigest().encode()
    message = f"time:{timestamp},nonce:{nonce},appSecret:{secret}".encode()
    return base64.b64encode(hmac.digest(key, message, "sha256")).decode()


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _post(req):
    try:
        with build_opener(_NoRedirect()).open(req, timeout=15) as response:
            data = response.read(2_000_001)
        if len(data) > 2_000_000:
            raise CloudError("La respuesta de Imou es demasiado grande.")
        value = json.loads(data)
        if not isinstance(value, dict):
            raise ValueError()
        return value
    except HTTPError as err:
        err.close()
        raise CloudError(
            f"Imou rechazó la consulta (HTTP {err.code}). Revisá el centro de datos y la autorización."
        ) from None
    except (OSError, URLError, ValueError):
        raise CloudError(
            "No se pudo obtener una respuesta válida de Imou. Revisá la conexión a internet."
        ) from None


def _store(payload):
    from vault import set_secret

    set_secret(KEY, json.dumps(payload))


def _load():
    from vault import get_secret

    raw = get_secret(KEY)
    if not raw:
        raise CloudError("Vinculá tu proyecto OAuth de Imou para ver esta cámara.")
    try:
        payload = json.loads(raw)
        return ImouCloud(
            payload["region"],
            payload["access_key"],
            payload["secret_key"],
            payload.get("refresh", ""),
            payload.get("access", ""),
            payload.get("expires", 0),
        )
    except (ValueError, KeyError, TypeError):
        raise CloudError("Volvé a vincular la cuenta Imou.") from None


def get_cloud():
    global _client
    with _lock:
        if _client is None:
            _client = _load()
        return _client


def authorize(region, access_key, secret_key, code, redirect_uri):
    """Exchange a code for a personal project's own consent grant, then store in vault."""
    global _client
    if not all((access_key, secret_key, code, redirect_uri)):
        raise CloudError("Completá las claves del proyecto, el callback y el código.")
    with _lock:
        candidate = ImouCloud(region, access_key, secret_key)
        candidate._grant(
            {"grant_type": "authorization_code", "code": code, "redirect_uri": redirect_uri}
        )
        if _client is not None:
            _client._retired = True
        _client = candidate


def forget_cloud():
    """Forget the local copy. Provider-side revocation is managed by Imou."""
    global _client
    from vault import set_secret

    with _lock:
        set_secret(KEY, "")
        if _client is not None:
            _client._retired = True
        _client = None


def _valid_device(device_id, channel):
    if not isinstance(device_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", device_id):
        raise CloudError("Identificador de cámara inválido.")
    if not isinstance(channel, int) or channel < 0 or channel > 65535:
        raise CloudError("Número de canal inválido.")


class ImouCloud:
    def __init__(
        self, region, access_key, secret_key, refresh="", access="", expires=0, save=_store
    ):
        if region not in REGIONS or not access_key or not secret_key:
            raise CloudError("Revisá el centro de datos y las claves del proyecto OAuth.")
        self._region, self._ak, self._sk = region, access_key, secret_key
        self._refresh, self._access, self._expires = refresh, access, float(expires)
        self._base = f"https://openapi-{region}.easy4ip.com/openapi/"
        self._save = save
        self._retired = False

    def _grant(self, fields):
        basic = base64.b64encode(f"{self._ak}:{self._sk}".encode()).decode()
        result = _post(
            Request(
                self._base + "oauthTokenV2",
                data=urlencode(fields).encode(),
                headers={
                    "Authorization": "Basic " + basic,
                    "Content-Type": "application/x-www-form-urlencoded",
                },
            )
        )
        access = result.get("access_token")
        refresh = result.get("refresh_token")
        expires_in = result.get("expires_in")
        if (
            not isinstance(access, str)
            or not access.startswith("Ot_")
            or not isinstance(refresh, str)
            or not refresh
            or not str(expires_in).isdigit()
        ):
            raise CloudError(
                "Imou no otorgó acceso. Verificá las claves y autorizá nuevamente el proyecto."
            )
        self._access, self._refresh = access, refresh
        self._expires = time.time() + int(expires_in)
        self._save(
            dict(
                region=self._region,
                access_key=self._ak,
                secret_key=self._sk,
                refresh=refresh,
                access=access,
                expires=self._expires,
            )
        )

    def _token(self, invalid_token=None):
        with _lock:
            if self._retired:
                raise CloudError("La vinculación de Imou cambió. Volvé a abrir la cámara.")
            if (
                not self._access
                or time.time() >= self._expires - 60
                or invalid_token == self._access
            ):
                if not self._refresh:
                    raise CloudError("Vinculá nuevamente la cuenta Imou.")
                self._grant({"grant_type": "refresh_token", "refresh_token": self._refresh})
            return self._access

    def _call(self, method, fields):
        token = self._token()
        for attempt in range(2):
            now, nonce = int(time.time()), str(uuid.uuid4())
            body = {
                "system": {
                    "ver": "1.0",
                    "appId": self._ak,
                    "time": now,
                    "nonce": nonce,
                    "sign": signature(self._sk, now, nonce),
                },
                "id": str(uuid.uuid4()),
                "params": dict(fields, token=token),
            }
            response = _post(
                Request(
                    self._base + method,
                    data=json.dumps(body).encode(),
                    headers={"Content-Type": "application/json"},
                )
            )
            result = response.get("result")
            if not isinstance(result, dict):
                raise CloudError("Formato de respuesta inesperado de Imou.")
            code = str(result.get("code"))
            if code == "0" and isinstance(result.get("data"), dict):
                return result["data"]
            if code == "TK1002" and attempt == 0:
                token = self._token(invalid_token=token)
                continue
            hints = {
                "OP1009": "El proyecto no tiene permiso para esta operación.",
                "DV1007": "La cámara está desconectada.",
                "DV1020": "El canal está desconectado.",
                "SN1001": "Revisá las claves del proyecto.",
                "OP1013": "Se alcanzó el límite de llamadas de Imou.",
                "OP1014": "Se alcanzó el límite diario de llamadas de Imou.",
            }
            label = (
                code if re.fullmatch(r"(?:[A-Z]{2,4}[0-9]{4}|[0-9]{1,5})", code) else "sin código"
            )
            raise CloudError(
                f"Imou rechazó la consulta ({label}). "
                + hints.get(code, "Revisá el permiso, el modelo y la autorización.")
            )

    def stream_url(self, device_id, channel=0, stream=0):
        _valid_device(device_id, channel)
        if stream not in (0, 1):
            raise CloudError("Seleccioná el perfil principal o secundario.")
        value = self._call(
            "getStreamUrl", dict(deviceId=device_id, channelId=channel, streamId=stream)
        ).get("url")
        try:
            url = urlsplit(value or "")
            if (
                not isinstance(value, str)
                or url.scheme not in ("rtsp", "rtsps")
                or not url.hostname
                or any(ord(c) < 32 for c in value)
            ):
                raise ValueError()
        except ValueError:
            raise CloudError("Imou no entregó una dirección de video compatible.") from None
        return value

    def devices(self, page=1):
        if not isinstance(page, int) or page < 1:
            raise CloudError("Página de cámaras inválida.")
        data = self._call(
            "v2/device.detail.page", dict(page=page, pageSize=50, source="bindAndShare")
        )
        rows = []
        devices = data.get("deviceList")
        if not isinstance(devices, list):
            raise CloudError("Imou no devolvió la lista de cámaras esperada.")
        for device in devices:
            if not isinstance(device, dict):
                continue
            for channel in device.get("channelList") or []:
                if not isinstance(channel, dict):
                    continue
                try:
                    serial, number = device["deviceId"], int(channel["channelId"])
                    _valid_device(serial, number)
                except (TypeError, ValueError, KeyError, CloudError):
                    continue
                rows.append(
                    dict(
                        device_id=serial,
                        channel=number,
                        name=str(
                            channel.get("channelName") or device.get("deviceName") or "Cámara Imou"
                        ),
                        model=str(device.get("deviceModel") or ""),
                    )
                )
        return rows

    def events(self, device_id, channel, day, cursor=None):
        _valid_device(device_id, channel)
        try:
            stamp = date.fromisoformat(day).strftime("%Y%m%d")
        except (TypeError, ValueError):
            raise CloudError("Usá una fecha válida en la zona horaria de la cámara.") from None
        fields = dict(
            deviceId=device_id,
            channelId=str(channel),
            beginTime=stamp + "T000000",
            endTime=stamp + "T235959",
        )
        if cursor:
            fields["nextAlarmId"] = str(cursor)
        data = self._call("v2/device.message.list", fields)
        messages = data.get("messages")
        if not isinstance(messages, list):
            raise CloudError("Imou no devolvió la lista de eventos esperada.")
        events = [
            {
                "time": str(m.get("localTime") or ""),
                "type": str(m.get("labelType") or m.get("msgType") or "Evento"),
            }
            for m in messages
            if isinstance(m, dict)
        ]
        next_id = data.get("nextAlarmId")
        return {
            "events": events,
            "next": str(next_id) if next_id not in (None, "", "-1", -1, cursor) else None,
        }
