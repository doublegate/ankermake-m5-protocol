"""Application keys for the OctoPrint-compatible API and the pairing flow (ADR 0014).

An application key is valid only on the OctoPrint-compatible routes, within its scopes. Only
``HMAC-SHA256(secret, key)`` is stored, beside a short random ID, the application name, the
scopes and the creation and last-use data; the key itself is shown once and never again. The
store is a 0600 JSON file in the configuration directory, the HMAC secret a 0600 file of its own.

The pairing flow implements OctoPrint's app-key paths and status codes, but answers only inside
a pairing window that a signed-in user opens, and issues a key only after that user approves the
request in ankerctl's UI. No key is ever issued without that decision.
"""

import contextlib
import hashlib
import hmac
import json
import logging
import os
import secrets
import tempfile
import threading
import time
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

log = logging.getLogger("web")

SCOPES = ("read", "files", "control")
DEFAULT_APPROVAL_SCOPES = ("read", "files")
MAX_KEYS = 32
MAX_NAME_LENGTH = 64

# OctoPrint permission names that /api/currentuser reports for each scope (ADR 0014).
SCOPE_PERMISSIONS = {
    "read": ("STATUS", "CONNECTION", "FILES_LIST", "FILES_DOWNLOAD", "WEBCAM", "SETTINGS_READ"),
    "files": ("FILES_UPLOAD", "FILES_SELECT", "FILES_DELETE"),
    "control": ("PRINT", "CONTROL", "MONITOR_TERMINAL"),
}

# last_used is kept in memory and written at most this often per key (a slicer polling every few
# seconds must not rewrite the file on an SD card each time); a new address is written at once.
_LAST_USE_PERSIST_SEC = 600.0


class AppKeyError(ValueError):
    """An invalid name or scope set, or the store is full."""


def normalize_scopes(scopes: Any) -> tuple[str, ...]:
    """The scopes in canonical order with ``read`` always included; AppKeyError when invalid."""
    if scopes is None:
        scopes = DEFAULT_APPROVAL_SCOPES
    if not isinstance(scopes, (list, tuple)) or not all(isinstance(s, str) for s in scopes):
        raise AppKeyError("scopes must be a list of scope names")
    unknown = sorted(set(scopes) - set(SCOPES))
    if unknown:
        raise AppKeyError(f"unknown scopes: {', '.join(unknown)}")
    chosen = set(scopes) | {"read"}
    return tuple(s for s in SCOPES if s in chosen)


def normalize_name(name: Any) -> str:
    if not isinstance(name, str):
        raise AppKeyError("the application name must be a string")
    cleaned = "".join(ch for ch in name if ch.isprintable()).strip()
    if not cleaned:
        raise AppKeyError("the application name is empty")
    return cleaned[:MAX_NAME_LENGTH]


def permissions_for(scopes: tuple[str, ...] | list[str]) -> list[str]:
    return [perm for scope in SCOPES if scope in scopes for perm in SCOPE_PERMISSIONS[scope]]


class AppKeyStore:
    """The hashed application keys, persisted to ``path`` (0600)."""

    def __init__(self, path: Path | str, secret: str) -> None:
        self._path = Path(path)
        self._secret = secret.encode()
        # Reentrant: held() keeps it across a backup restore and the reload that follows.
        self._lock = threading.RLock()
        self._records: list[dict[str, Any]] = self._load()
        self._persisted_use: dict[str, float] = {}

    @contextlib.contextmanager
    def held(self):
        """Hold every read and write of the store, for a backup restore that replaces its files
        and then reload()s: a use recorded in between would write the old records back."""
        with self._lock:
            yield

    def reload(self, secret_path: Path | str) -> None:
        """Read the store and its secret again (after a backup restore replaced both files)."""
        secret = Path(secret_path).read_text(encoding="utf-8").strip()
        with self._lock:
            self._secret = secret.encode()
            self._records = self._load()
            self._persisted_use = {}
        log.info("OctoPrint application keys reloaded (%d key(s))", len(self._records))

    def _load(self) -> list[dict[str, Any]]:
        try:
            data = json.loads(self._path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return []
        except (OSError, ValueError) as err:
            # A damaged store must not take the web server down; every application key then
            # fails (403) until the keys are created again, and the file is left for inspection.
            log.error(f"OctoPrint application keys could not be read ({err}); none are valid")
            return []
        keys = data.get("keys") if isinstance(data, dict) else None
        return [rec for rec in keys or [] if isinstance(rec, dict) and isinstance(rec.get("hash"), str)]

    def _save(self) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=".octoprint_app_keys.", dir=self._path.parent)
        try:
            os.fchmod(fd, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump({"version": 1, "keys": self._records}, fh, indent=1, sort_keys=True)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, self._path)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise

    def _hash(self, key: str) -> str:
        return hmac.new(self._secret, b"ankerctl-octoprint-app-key-v1:" + key.encode(), hashlib.sha256).hexdigest()

    @staticmethod
    def public(record: dict[str, Any]) -> dict[str, Any]:
        """A record as the UI may see it: everything but the hash."""
        return {k: v for k, v in record.items() if k != "hash"}

    def list_public(self) -> list[dict[str, Any]]:
        with self._lock:
            return [self.public(rec) for rec in self._records]

    def __len__(self) -> int:
        with self._lock:
            return len(self._records)

    def create(self, name: Any, scopes: Any, source: str) -> tuple[dict[str, Any], str]:
        """Create a key; returns (public record, key). The key is not stored and not logged."""
        name = normalize_name(name)
        chosen = normalize_scopes(scopes)
        key = secrets.token_urlsafe(32)
        record = {
            "id": secrets.token_hex(4),
            "name": name,
            "scopes": list(chosen),
            "created": int(time.time()),
            "source": source,
            "last_used": None,
            "last_address": None,
        }
        # Hashed under the lock, with the secret in force when the record is stored (a restore
        # may reload() a new secret in between).
        with self._lock:
            if len(self._records) >= MAX_KEYS:
                raise AppKeyError(f"at most {MAX_KEYS} application keys; revoke one first")
            record["hash"] = self._hash(key)
            self._records.append(record)
            self._save()
        log.info(f"OctoPrint application key {record['id']} created for {name!r} ({source}), scopes {list(chosen)}")
        return self.public(record), key

    def revoke(self, key_id: str) -> bool:
        with self._lock:
            kept = [rec for rec in self._records if rec.get("id") != key_id]
            if len(kept) == len(self._records):
                return False
            removed = next(rec for rec in self._records if rec.get("id") == key_id)
            self._records = kept
            self._save()
        log.info(f"OctoPrint application key {key_id} for {removed.get('name')!r} revoked")
        return True

    def record(self, key_id: str) -> dict[str, Any] | None:
        with self._lock:
            found = next((rec for rec in self._records if rec.get("id") == key_id), None)
            return dict(found) if found else None

    def lookup(self, key: str) -> dict[str, Any] | None:
        """The record of ``key``, or None. Every stored hash is compared in constant time."""
        if not key:
            return None
        found = None
        with self._lock:
            supplied = self._hash(key)
            for rec in self._records:
                if hmac.compare_digest(rec["hash"], supplied):
                    found = rec
        return dict(found) if found else None

    def webcam_token(self, record: dict[str, Any]) -> str:
        """The key's webcam token: valid only for the camera GET routes, dies with the key (ADR 0014)."""
        message = f"ankerctl-octoprint-webcam-v1:{record['id']}:{record['hash']}".encode()
        return hmac.new(self._secret, message, hashlib.sha256).hexdigest()[:32]

    def lookup_webcam_token(self, token: str) -> dict[str, Any] | None:
        if not token:
            return None
        found = None
        with self._lock:
            for rec in self._records:
                if hmac.compare_digest(self.webcam_token(rec), token):
                    found = dict(rec)
        return found

    def touch(self, key_id: str, address: str | None) -> None:
        """Record a use; logs the first use from a new address."""
        now = time.time()
        with self._lock:
            rec = next((r for r in self._records if r.get("id") == key_id), None)
            if rec is None:
                return
            new_address = rec.get("last_address") != address
            rec["last_used"] = int(now)
            rec["last_address"] = address
            due = now - self._persisted_use.get(key_id, 0.0) >= _LAST_USE_PERSIST_SEC
            if new_address or due:
                self._persisted_use[key_id] = now
                try:
                    self._save()
                except OSError as err:
                    log.warning(f"Could not record the use of OctoPrint application key {key_id}: {err}")
        if new_address:
            log.info(f"OctoPrint application key {key_id} for {rec.get('name')!r} used from a new address {address}")


# --- Pairing (OctoPrint's app-key flow, inside a window a signed-in user opens) -------------------

PAIRING_WINDOW_SEC = 300.0
POLL_TIMEOUT_SEC = 5.0  # OctoPrint drops a request that is not polled for 5 s
REQUEST_MAX_AGE_SEC = 300.0
MAX_PENDING = 3
REQUEST_INTERVAL_SEC = 10.0
MAX_REQUEST_BODY = 4096


@dataclass
class PendingRequest:
    app: str
    user: str | None
    address: str | None
    user_agent: str
    app_token: str
    user_token: str
    created: float
    last_poll: float
    created_wall: float = field(default_factory=time.time)
    scopes: tuple[str, ...] | None = None  # set when approved
    denied: bool = False


class PairingError(Exception):
    def __init__(self, status: int, message: str, retry_after: int | None = None) -> None:
        super().__init__(message)
        self.status = status
        self.retry_after = retry_after


class Pairing:
    """The pairing window and the pending app-key requests (in memory only)."""

    def __init__(self, clock=time.monotonic) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self._open_until = 0.0
        self._pending: dict[str, PendingRequest] = {}
        self._last_request_by_address: dict[str, float] = {}

    def _expire(self, now: float) -> None:
        if self._open_until and now >= self._open_until:
            self._open_until = 0.0
            log.info("OctoPrint pairing window closed (timed out)")
        for token, req in list(self._pending.items()):
            if now - req.last_poll > POLL_TIMEOUT_SEC or now - req.created > REQUEST_MAX_AGE_SEC:
                del self._pending[token]
                if req.scopes is None and not req.denied:
                    log.info(f"OctoPrint app-key request from {req.app!r} ({req.address}) expired")
                elif req.scopes is not None:
                    log.info(f"Approved OctoPrint app-key request from {req.app!r} expired before delivery")

    def is_open(self) -> bool:
        with self._lock:
            self._expire(self._clock())
            return bool(self._open_until)

    def open(self, by_address: str | None) -> float:
        with self._lock:
            self._open_until = self._clock() + PAIRING_WINDOW_SEC
        log.info(f"OctoPrint pairing window opened from {by_address} for {int(PAIRING_WINDOW_SEC)} s")
        return PAIRING_WINDOW_SEC

    def close(self, by_address: str | None, reason: str = "closed") -> None:
        with self._lock:
            was_open = bool(self._open_until)
            self._open_until = 0.0
            # Undecided requests die with the window; an approved one may still be collected.
            for token, req in list(self._pending.items()):
                if req.scopes is None:
                    del self._pending[token]
        if was_open:
            log.info(f"OctoPrint pairing window {reason} (from {by_address})")

    def status(self) -> dict[str, Any]:
        with self._lock:
            now = self._clock()
            self._expire(now)
            return {
                "open": bool(self._open_until),
                "expires_in": max(0, int(self._open_until - now)) if self._open_until else 0,
                "pending": [
                    {
                        "user_token": req.user_token,
                        "app": req.app,
                        "user": req.user,
                        "address": req.address,
                        "user_agent": req.user_agent,
                        "received": int(req.created_wall),
                    }
                    for req in self._pending.values()
                    if req.scopes is None and not req.denied
                ],
            }

    def request(self, app: Any, user: Any, address: str | None, user_agent: str) -> PendingRequest:
        app_name = normalize_name(app)
        user_name = normalize_name(user) if isinstance(user, str) and user.strip() else None
        with self._lock:
            now = self._clock()
            self._expire(now)
            if not self._open_until:
                raise PairingError(403, "Pairing is not open. Open it in ankerctl: Setup -> OctoPrint apps.")
            last = self._last_request_by_address.get(address or "?")
            if last is not None and now - last < REQUEST_INTERVAL_SEC:
                raise PairingError(429, "Too many pairing requests", retry_after=int(REQUEST_INTERVAL_SEC))
            if len(self._pending) >= MAX_PENDING:
                raise PairingError(429, "Too many pending pairing requests", retry_after=int(POLL_TIMEOUT_SEC))
            self._last_request_by_address[address or "?"] = now
            if len(self._last_request_by_address) > 1024:
                self._last_request_by_address.pop(next(iter(self._last_request_by_address)))
            req = PendingRequest(
                app=app_name,
                user=user_name,
                address=address,
                user_agent=str(user_agent or "")[:200],
                app_token=secrets.token_urlsafe(32),
                user_token=secrets.token_urlsafe(32),
                created=now,
                last_poll=now,
            )
            self._pending[req.app_token] = req
        log.info(f"OctoPrint app-key request from {app_name!r} at {address} (User-Agent {req.user_agent!r})")
        return req

    def poll(self, app_token: str) -> PendingRequest | None:
        """The pending request (its last poll renewed), or None when unknown, expired or denied.

        An approved request is returned once and removed: the caller issues the key then.
        """
        with self._lock:
            now = self._clock()
            self._expire(now)
            req = self._pending.get(app_token)
            if req is None:
                return None
            if req.denied or req.scopes is not None:
                del self._pending[app_token]
                return None if req.denied else req
            req.last_poll = now
            # A snapshot: an approval that lands after this lock is released must not turn this
            # poll into a delivery (the next poll consumes the approved request exactly once).
            return replace(req)

    def decide(self, user_token: str, approve: bool, scopes: Any, by_address: str | None) -> PendingRequest:
        chosen = normalize_scopes(scopes) if approve else None
        with self._lock:
            self._expire(self._clock())
            req = next(
                (
                    r
                    for r in self._pending.values()
                    if secrets.compare_digest(r.user_token, user_token or "") and r.scopes is None and not r.denied
                ),
                None,
            )
            if req is None:
                raise PairingError(404, "No such pending request")
            if approve:
                req.scopes = chosen
                # One key per window: the window closes and the other undecided requests go.
                self._open_until = 0.0
                for token, other in list(self._pending.items()):
                    if other is not req and other.scopes is None:
                        del self._pending[token]
            else:
                req.denied = True
        if approve:
            log.info(
                f"OctoPrint app-key request from {req.app!r} approved from {by_address}, scopes {list(chosen or ())}"
            )
        else:
            log.info(f"OctoPrint app-key request from {req.app!r} denied from {by_address}")
        return req
