"""Locally verified, device-bound screator licenses."""
from __future__ import annotations

import base64
import binascii
import hashlib
import json
import os
import re
import secrets
import sys
import threading
import time
from urllib.parse import urlsplit

from screator.exceptions import AppError

DAY = 86400
CHECK_INTERVAL = 60
RETRY_INTERVAL = 1800
LABELS = {
    "unactivated": "请输入 screator 激活码。",
    "expired": "授权有效期已结束，请输入新的激活码。",
    "offline_expired": "离线授权已到期，请联网续验。",
    "revoked": "此授权已失效，请输入新的激活码。",
    "credential_error": "无法访问系统凭据存储，请检查系统登录状态。",
}
SERVER_ERRORS = {
    "invalid_code": "激活码无效或已超过兑换期限。",
    "already_activated": "此激活码已绑定另一台设备。",
    "invalid_device": LABELS["revoked"],
    "revoked": LABELS["revoked"],
    "expired": LABELS["expired"],
}


def _decode(value):
    if not re.fullmatch(r"[A-Za-z0-9_-]+", value):
        raise ValueError("invalid base64url")
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


def license_config(url, key):
    url, key = url.strip().rstrip("/"), key.strip()
    if not url and not key:
        return None
    endpoint = urlsplit(url)
    loopback = endpoint.hostname in {"127.0.0.1", "::1", "localhost"}
    local_testing = not getattr(sys, "frozen", False) and loopback
    if ((endpoint.scheme != "https" and not (local_testing and endpoint.scheme == "http"))
            or not endpoint.hostname or endpoint.username or endpoint.password or endpoint.query or endpoint.fragment):
        raise ValueError("SCREATOR_LICENSE_URL must be an HTTPS base URL")
    from Cryptodome.Signature import eddsa
    return url, eddsa.import_public_key(_decode(key))


def _runtime_config():
    if getattr(sys, "frozen", False):
        from _screator_license_build import PUBLIC_KEY, URL
        return license_config(URL, PUBLIC_KEY)
    return license_config(os.environ.get("SCREATOR_LICENSE_URL", ""), os.environ.get("SCREATOR_LICENSE_PUBLIC_KEY", ""))


class LicenseService:
    def __init__(self, emit, *, config=None, vault=None, clock=time.time):
        self._config = _runtime_config() if config is None else config
        self._emit, self._clock = emit, clock
        self._vault = vault
        self._record = {}
        self._lease = None
        self._storage_error = False
        self._loaded = False
        self._lock = threading.RLock()
        self._network_lock = threading.Lock()
        self._stopped = threading.Event()
        self._next_attempt = 0.0
        self._last_status = None
        if self._config:
            url, key = self._config
            namespace = hashlib.sha256(url.encode() + key.export_key(format="raw")).hexdigest()[:24]
            self._vault_service = "StarDazz.screator.license." + namespace

    def start(self):
        if self._config:
            threading.Thread(target=self._run, name="screator-license", daemon=True).start()

    def close(self):
        self._stopped.set()

    def _run(self):
        while not self._stopped.is_set():
            try:
                self._renew()
            except AppError:
                pass
            self._notify()
            self._stopped.wait(CHECK_INTERVAL)

    def _notify(self):
        if self._stopped.is_set():
            return
        with self._lock:
            status = self.status()
            if status == self._last_status:
                return
            self._last_status = status
        self._emit("license.changed", status)

    def _keyring(self):
        if self._vault is None:
            import keyring
            self._vault = keyring
        return self._vault

    def _load(self):
        if self._loaded:
            return
        try:
            raw = self._keyring().get_password(self._vault_service, "device")
            record = json.loads(raw) if raw else {}
            if not isinstance(record, dict):
                raise ValueError("invalid license record")
            if record and not re.fullmatch(r"[a-f0-9]{64}", record.get("device_secret", "")):
                raise ValueError("invalid device secret")
            self._record = record
            self._storage_error = False
            self._loaded = True
        except Exception:
            self._storage_error = True
            return
        if record.get("token"):
            try:
                self._lease = self._verify(record["token"], record["device_secret"])
            except AppError:
                self._lease = None

    def _save(self, record, lease):
        try:
            self._keyring().set_password(self._vault_service, "device", json.dumps(record, separators=(",", ":")))
        except Exception as exc:
            raise AppError(LABELS["credential_error"]) from exc
        self._record, self._lease = record, lease

    def _verify(self, token, device_secret):
        from Cryptodome.Signature import eddsa
        try:
            if not isinstance(token, str) or len(token) > 1600:
                raise ValueError("invalid token length")
            body, signature = token.split(".")
            eddsa.new(self._config[1], "rfc8032").verify(body.encode("ascii"), _decode(signature))
            lease = json.loads(_decode(body))
            if not isinstance(lease, dict):
                raise ValueError("invalid claims")
            if (type(lease["v"]) is not int or lease["v"] != 1 or lease["product"] != "screator"
                    or not re.fullmatch(r"[0-9a-f-]{36}", lease["license_id"])
                    or lease["device_id"] != hashlib.sha256(device_secret.encode("ascii")).hexdigest()):
                raise ValueError("invalid license identity")
            issued, refresh, expiration, entitlement = (lease[field] for field in
                ("issued_at", "refresh_at", "expires_at", "entitlement_expires_at"))
            if (any(type(value) is not int for value in (issued, refresh, expiration, entitlement))
                    or not issued < refresh <= expiration <= entitlement
                    or refresh - issued > DAY or expiration - issued > 7 * DAY):
                raise ValueError("invalid license dates")
        except (AttributeError, ValueError, TypeError, KeyError, binascii.Error) as exc:
            raise AppError("授权凭证校验失败，请重试。") from exc
        return lease

    def status(self):
        if not self._config:
            return {"required": False, "state": "disabled", "allowed": True}
        with self._lock:
            self._load()
            now = self._clock()
            lease = self._lease
            state = "unactivated"
            if self._storage_error:
                state = "credential_error"
            elif lease:
                if now >= lease["entitlement_expires_at"]:
                    state = "expired"
                elif now >= lease["expires_at"] or now < lease["issued_at"] - 300:
                    state = "offline_expired"
                elif now >= lease["refresh_at"]:
                    state = "offline"
                else:
                    state = "active"
            elif self._record.get("denied") in {"expired", "revoked"}:
                state = self._record["denied"]
            return {
                "required": True, "state": state, "allowed": state in {"active", "offline"},
                "expires_at": lease["entitlement_expires_at"] if lease else None,
                "offline_until": lease["expires_at"] if lease else None,
            }

    def require(self):
        status = self.status()
        if not status["allowed"]:
            raise AppError(LABELS[status["state"]])

    def _request(self, endpoint, params):
        import requests
        try:
            with requests.post(f"{self._config[0]}/{endpoint}", json=params, timeout=(3, 6),
                               allow_redirects=False, stream=True) as response:
                if response.status_code not in (200, 400, 403):
                    raise ValueError("invalid response")
                body = bytearray()
                for chunk in response.iter_content(chunk_size=4096):
                    body.extend(chunk)
                    if len(body) > 8192:
                        raise ValueError("response too large")
                value = json.loads(body)
                if not isinstance(value, dict):
                    raise ValueError("invalid response")
                if response.status_code in (400, 403) and value.get("error") in SERVER_ERRORS:
                    return value
                if response.status_code != 200 or not isinstance(value.get("token"), str):
                    raise ValueError("invalid response")
                return value
        except (requests.RequestException, ValueError, OSError, TypeError) as exc:
            raise AppError("无法连接激活服务，请检查网络后重试。") from exc

    def _accept(self, token, secret):
        lease = self._verify(token, secret)
        now = self._clock()
        if not lease["issued_at"] - 300 <= now < lease["expires_at"]:
            raise AppError("授权时间校验失败，请检查本机系统时间。")
        with self._lock:
            self._save({"device_secret": secret, "token": token}, lease)
            self._next_attempt = 0

    def activate(self, code):
        if not self._config:
            raise AppError("此版本未配置激活服务。")
        if not isinstance(code, str) or not code.strip() or len(code) > 100:
            raise AppError(SERVER_ERRORS["invalid_code"])
        with self._network_lock:
            with self._lock:
                self._load()
                if self._storage_error:
                    raise AppError(LABELS["credential_error"])
                if not self._record:
                    self._save({"device_secret": secrets.token_hex(32)}, None)
                secret = self._record["device_secret"]
            response = self._request("activate", {"code": code.strip(), "device_secret": secret})
            if "error" in response:
                raise AppError(SERVER_ERRORS[response["error"]])
            self._accept(response["token"], secret)
        self._notify()
        return self.status()

    def _renew(self, manual=False):
        if not self._config or not self._network_lock.acquire(blocking=manual):
            return self.status()
        try:
            with self._lock:
                state = self.status()["state"]
                if state not in {"offline", "offline_expired"} or not self._lease:
                    return self.status()
                if not manual and time.monotonic() < self._next_attempt:
                    return self.status()
                self._next_attempt = time.monotonic() + RETRY_INTERVAL
                secret = self._record["device_secret"]
                license_id = self._lease["license_id"]
            response = self._request("refresh", {"license_id": license_id, "device_secret": secret})
            if "error" in response:
                error = response["error"]
                if error not in {"revoked", "expired", "invalid_device"}:
                    raise AppError(SERVER_ERRORS[error])
                with self._lock:
                    denied = "expired" if error == "expired" else "revoked"
                    self._lease = None
                    self._record = {"device_secret": secret, "denied": denied}
                    self._save(self._record, None)
            else:
                self._accept(response["token"], secret)
            return self.status()
        finally:
            self._network_lock.release()
            self._notify()

    def renew(self):
        return self._renew(manual=True)
