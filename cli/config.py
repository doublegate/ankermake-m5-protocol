import contextlib
import copy
import json
import logging
import os
import re
import tempfile
from collections.abc import Callable, Iterable, Mapping
from contextlib import AbstractContextManager
from datetime import datetime
from pathlib import Path
from typing import Any

from platformdirs import PlatformDirs

from cli.backup import ConfirmationRequired as ConfigExistsError
from libflagship import logincache
from libflagship.httpapi import (
    AnkerHTTPApi,
    AnkerHTTPAppApiV1,
    AnkerHTTPPassportApiV1,
    AnkerHTTPPassportApiV2,
    APIError,
)
from libflagship.megajank import pppp_decode_initstring
from libflagship.util import unhex

from .model import (
    Account,
    Config,
    Printer,
    Serialize,
    default_camera_config,
    default_filament_service_config,
    default_home_assistant_config,
    default_notifications_config,
    default_timelapse_config,
    merge_dict_defaults,
    printer_model_name,
)

log = logging.getLogger(__name__)


class BaseConfigManager:
    def __init__(self, dirs: PlatformDirs, classes: Iterable[type[Serialize]] | None = None) -> None:
        self._dirs = dirs
        self._classes: Mapping[str, type[Serialize]] | list[type[Serialize]]
        if classes:
            self._classes = {t.__name__: t for t in classes}
        else:
            self._classes = []
        # name -> (file identity, parsed value). Requests open the config several times each;
        # parsing it once per change of the file, and copying it out, is ~4x cheaper (T-05.2-01).
        self._cache: dict[str, tuple[tuple[int, int, int], Any]] = {}
        dirs.user_config_path.mkdir(exist_ok=True, parents=True)
        os.chmod(dirs.user_config_path, 0o700)

    @contextlib.contextmanager
    def _borrow(self, value, write, default=None, default_factory=None):
        pr = self.load(value, default, default_factory=default_factory)
        yield pr
        if write:
            self.save(value, pr)

    @property
    def config_root(self) -> Path:
        return self._dirs.user_config_path

    def config_path(self, name: str) -> Path:
        return self.config_root / Path(f"{name}.json")

    def _load_json(self, val):
        if "__type__" not in val:
            return val

        typename = val["__type__"]
        if typename not in self._classes:
            return val

        return self._classes[typename].from_dict(val)

    @staticmethod
    def _save_json(val):
        if not isinstance(val, Serialize):
            return val

        data = val.to_dict()
        data["__type__"] = type(val).__name__
        return data

    def load(self, name: str, default: Any = None, *, default_factory: Callable[[], Any] | None = None) -> Any:
        """The parsed file, or the default when it is missing or corrupt.

        Parsed values are cached per file identity (inode, size, mtime), so a write by this
        process, another process or an editor is seen on the next load. Every call returns its
        own deep copy: callers may change what they get without touching the cache.
        """
        path = self.config_path(name)
        try:
            st = path.stat()
        except FileNotFoundError:
            self._cache.pop(name, None)
            return default_factory() if default_factory is not None else default
        identity = (st.st_ino, st.st_size, st.st_mtime_ns)
        cached = self._cache.get(name)
        if cached is not None and cached[0] == identity:
            return copy.deepcopy(cached[1])

        try:
            with path.open() as f:
                value = json.load(f, object_hook=self._load_json)
            self._cache[name] = (identity, value)
            return copy.deepcopy(value)
        except (json.JSONDecodeError, UnicodeDecodeError) as err:
            self._cache.pop(name, None)
            corrupt_path = path.with_name(f"{path.name}.corrupt-{int(datetime.now().timestamp())}")
            log.critical(f"Config file {path} is corrupt ({err}); moving aside to {corrupt_path} and using defaults")
            try:
                path.rename(corrupt_path)
            except OSError as rename_err:
                log.critical(f"Failed to move aside corrupt config file {path}: {rename_err}")
            return default_factory() if default_factory is not None else default

    def save(self, name: str, value: Any) -> None:
        """Write atomically with mode 0600 from the first byte (SEC-16).

        NamedTemporaryFile creates a unique file (0600) per call, so concurrent saves from
        request threads, which share one PID, no longer write the same temporary file.
        """
        path = self.config_path(name)
        data = json.dumps(value, default=self._save_json, indent=2) + "\n"
        # Opened outside the try so the except below can always unlink it; closed inside.
        tmp = tempfile.NamedTemporaryFile(  # noqa: SIM115
            "w", dir=path.parent, prefix=f".{path.name}.", suffix=".tmp", delete=False
        )
        try:
            with tmp:
                tmp.write(data)
                tmp.flush()
                os.fsync(tmp.fileno())
            os.replace(tmp.name, path)
            self._cache.pop(name, None)  # the next load() sees the new file
        except BaseException:
            # A failed write (a full disk) or replace must not leave a copy of the config behind.
            with contextlib.suppress(OSError):
                os.unlink(tmp.name)
            raise


class AnkerConfigManager(BaseConfigManager):
    def modify(self) -> AbstractContextManager[Config]:
        return self._borrow("default", write=True)

    def open(self) -> AbstractContextManager[Config]:
        return self._borrow("default", write=False, default_factory=lambda: Config(account=None, printers=[]))  # type: ignore[arg-type]  # no account yet

    def get_api_key(self) -> str | None:
        """Load the API key from config. Returns None if not set."""
        data = self.load("api_key", None)
        if isinstance(data, dict):
            return data.get("key")
        return None

    def set_api_key(self, key: str) -> None:
        """Save the API key to config."""
        self.save("api_key", {"key": key})

    def remove_api_key(self) -> None:
        """Remove the API key from config."""
        path = self.config_path("api_key")
        if path.exists():
            path.unlink()
        self._cache.pop("api_key", None)


API_KEY_MIN_LENGTH = 16
API_KEY_PATTERN = re.compile(r"^[a-zA-Z0-9_-]+$")
HEX_AUTH_TOKEN_RE = re.compile(r"^[0-9a-f]{47,48}$")


def validate_api_key(key: str) -> tuple[bool, str | None]:
    """Validate API key format. Returns (ok, error_message)."""
    if len(key) < API_KEY_MIN_LENGTH:
        return False, f"API key must be at least {API_KEY_MIN_LENGTH} characters (got {len(key)})"
    if not API_KEY_PATTERN.match(key):
        return False, "API key may only contain letters, digits, dashes and underscores [a-zA-Z0-9_-]"
    return True, None


def resolve_api_key(config: AnkerConfigManager) -> str | None:
    """Resolve API key: ENV var takes precedence over config file."""
    env_key = os.getenv("ANKERCTL_API_KEY")
    if env_key:
        ok, err = validate_api_key(env_key)
        if not ok:
            log.critical(f"ANKERCTL_API_KEY environment variable is invalid: {err}")
            raise SystemExit(1)
        return env_key
    return config.get_api_key()


class CloudRequiredError(Exception):
    """A cloud-only operation was asked of a configuration without a cloud account."""


def configmgr(profile: str = "default") -> AnkerConfigManager:
    return AnkerConfigManager(PlatformDirs("ankerctl"), classes=(Config, Account, Printer))


def load_config_from_api(auth_token: str, region: str, insecure: bool) -> Config:
    log.info("Initializing API..")
    ppapi = AnkerHTTPPassportApiV1(auth_token=auth_token, region=region, verify=not insecure)

    # request profile and printer list
    log.info("Requesting profile data..")
    profile = ppapi.profile()
    appapi = AnkerHTTPAppApiV1(auth_token=auth_token, user_id=profile["user_id"], region=region, verify=not insecure)

    # create config object
    config = Config(
        account=Account(
            auth_token=auth_token,
            region=region,
            user_id=profile["user_id"],
            email=profile["email"],
            country=profile.get("country", {}).get("code", ""),
        ),
        printers=[],
    )

    log.info("Requesting printer list..")
    printers = appapi.query_fdm_list() or []

    log.info("Requesting pppp keys..")
    sns = [pr["station_sn"] for pr in printers]
    dsk_data = appapi.equipment_get_dsk_keys(station_sns=sns) or {}
    dsks = {dsk["station_sn"]: dsk for dsk in dsk_data.get("dsk_keys") or []}

    # populate config object with printer list
    # Sort the list of printers by printer.id
    printers.sort(key=lambda p: p["station_id"])
    for pr in printers:
        station_sn = pr["station_sn"]
        config.printers.append(
            Printer(
                id=pr["station_id"],
                sn=station_sn,
                name=pr["station_name"],
                model=pr["station_model"],
                create_time=datetime.fromtimestamp(pr["create_time"]),
                update_time=datetime.fromtimestamp(pr["update_time"]),
                mqtt_key=unhex(pr["secret_key"]),
                wifi_mac=pr["wifi_mac"],
                ip_addr=pr["ip_addr"],
                api_hosts=pppp_decode_initstring(pr["app_conn"]),
                p2p_hosts=pppp_decode_initstring(pr["p2p_conn"]),
                p2p_duid=pr["p2p_did"],
                p2p_key=dsks[pr["station_sn"]]["dsk_key"],
            )
        )
        log.info(f"Adding printer [{station_sn}]")

    return config


def fetch_config_by_login(
    email: str,
    password: str,
    region: str | None,
    insecure: bool,
    captcha_id: str | None = None,
    captcha_answer: str | None = None,
) -> Any:
    log.info("Initializing API..")
    if not region:
        region = AnkerHTTPApi.guess_region()
        log.info(f"Using region '{region.upper()}'")
    ppapi = AnkerHTTPPassportApiV2(region=region, verify=not insecure)

    log.info("Logging in..")
    login = ppapi.login(email, password, captcha_id=captcha_id, captcha_answer=captcha_answer)
    return login


def import_config_from_server(config: AnkerConfigManager, login_data: Mapping[str, Any], insecure: bool) -> None:
    # extract auth token
    auth_token = login_data["auth_token"]

    # extract account region
    region = logincache.guess_region(login_data["ab_code"])

    candidate_tokens = [auth_token]
    if isinstance(auth_token, str) and len(auth_token) == 47 and HEX_AUTH_TOKEN_RE.match(auth_token):
        log.info("Detected a truncated eufyMake Studio session token; validating candidate prefixes..")
        candidate_tokens.extend(f"{prefix}{auth_token}" for prefix in "0123456789abcdef")

    cfg = None
    last_error: Exception | None = None
    recovered_token = None
    for candidate_token in candidate_tokens:
        try:
            cfg = load_config_from_api(candidate_token, region, insecure)
            recovered_token = candidate_token
            break
        except APIError as err:
            last_error = err
        except Exception as err:
            last_error = err
            if len(candidate_tokens) == 1:
                log.critical(f"Config import failed: {err}")
                raise

    if cfg is None:
        if isinstance(last_error, APIError):
            log.critical(
                f"Config import failed: {last_error} "
                "(auth token might be expired: try 'ankerctl config login' to refresh)"
            )
        elif last_error is not None:
            log.critical(f"Config import failed: {last_error}")
        raise last_error  # type: ignore[misc]  # set: every candidate failed

    if recovered_token and recovered_token != auth_token:
        log.info("Recovered full auth token from eufyMake Studio session cache.")
        auth_token = recovered_token
        cfg.account.auth_token = recovered_token

    # keep any user preferences and printer IPs
    existing = config.load("default", None)
    printer_ips = get_printer_ips(config)
    cfg = merge_config_preferences(existing, cfg)

    config.save("default", cfg)
    update_empty_printer_ips(config, printer_ips)


def get_printer_ips(config: AnkerConfigManager) -> dict[str, str]:
    try:
        with config.open() as cfg:
            printer_ips = dict([[p.sn, p.ip_addr] for p in cfg.printers if p.ip_addr])
    except KeyError:
        printer_ips = {}

    return printer_ips


def update_empty_printer_ips(config: AnkerConfigManager, printer_ips: Mapping[str, str]) -> None:
    with config.modify() as cfg:
        for printer in cfg.printers:
            if not printer.ip_addr and printer.sn in printer_ips:
                log.debug(f"Updating IP address of printer [{printer.sn}] to {printer_ips[printer.sn]}")
                printer.ip_addr = printer_ips[printer.sn]


_PREFERENCE_SECTIONS = {
    "timelapse": default_timelapse_config,
    "home_assistant": default_home_assistant_config,
    "filament_service": default_filament_service_config,
    "camera": default_camera_config,
}


def _same_kind(value, default):
    """True if a stored value may replace ``default`` (numbers interchange, bools do not)."""
    if default is None:
        return True
    if isinstance(default, bool) or isinstance(value, bool):
        return isinstance(value, bool) and isinstance(default, bool)
    if isinstance(default, (int, float)):
        return isinstance(value, (int, float))
    return isinstance(value, type(default))


def _merge_typed(stored, defaults):
    """Deep-copied merge of ``stored`` over ``defaults``.

    A stored value whose type does not match the default's falls back to the default, so a
    malformed preference cannot reach the services; keys without a default are kept.
    """
    merged = copy.deepcopy(defaults)
    for key, value in stored.items():
        if key not in defaults:
            merged[key] = copy.deepcopy(value)
        elif isinstance(defaults[key], dict):
            if isinstance(value, dict):
                merged[key] = _merge_typed(value, defaults[key])
        elif _same_kind(value, defaults[key]):
            merged[key] = copy.deepcopy(value)
    return merged


def merge_config_preferences(existing: Any, new_config: Config | None) -> Config | None:
    if new_config is None:
        return new_config

    if existing is not None and hasattr(existing, "upload_rate_mbps"):
        new_config.upload_rate_mbps = existing.upload_rate_mbps

    if existing is not None and hasattr(existing, "notifications"):
        new_config.notifications = merge_dict_defaults(
            existing.notifications,
            default_notifications_config(),
        )
    else:
        new_config.notifications = merge_dict_defaults(
            getattr(new_config, "notifications", None),
            default_notifications_config(),
        )

    # The other local sections too: a new login or manual setup replaces the account and
    # printers, not timelapse, Home Assistant, filament (incl. per-printer All-Metal Hotend)
    # or camera settings.
    printer_sns = {p.sn for p in getattr(new_config, "printers", None) or []}
    for section, defaults in _PREFERENCE_SECTIONS.items():
        stored = getattr(existing, section, None) if existing is not None else None
        if isinstance(stored, dict):
            merged = _merge_typed(stored, defaults())
            per_printer = merged.get("per_printer")
            if isinstance(per_printer, dict):
                # Settings of printers no longer in the config would only linger.
                merged["per_printer"] = {sn: v for sn, v in per_printer.items() if sn in printer_sns}
            setattr(new_config, section, merged)

    return new_config


def attempt_config_upgrade(config: AnkerConfigManager, profile: str, insecure: bool) -> None:
    path = config.config_path("default")
    with path.open() as f:
        data = json.load(f)
    account = data.get("account") or {}
    if not account.get("auth_token"):
        raise CloudRequiredError(
            "Refreshing this configuration requires the AnkerMake cloud, and it has no cloud "
            "account (manual setup). Restore a backup or run 'config manual' again instead."
        )
    cfg: Config | None = load_config_from_api(data["account"]["auth_token"], data["account"]["region"], insecure)

    # save config to json file named `ankerctl/default.json`
    existing = config.load("default", None)
    cfg = merge_config_preferences(existing, cfg)
    config.save("default", cfg)
    log.info("Finished import")


# --- Manual configuration, no cloud call (T-03.3-01) ---------------------------------------
#
# After bigminer's `config manual` (fork commit 3546ef9), reimplemented with strict per-field
# validation. Error messages name the field and the expected format, never the value given.

MANUAL_SN_RE = re.compile(r"^[A-Z0-9]{8,32}$")
# Duid: prefix of up to 7 characters, 6-digit serial, check code of up to 5 (libflagship.pppp).
MANUAL_DUID_RE = re.compile(r"^[A-Z0-9]{1,7}-[0-9]{6}-[A-Z0-9]{1,5}$")
MANUAL_MQTT_KEY_RE = re.compile(r"^(?:[0-9a-f]{32}|[0-9a-f]{48}|[0-9a-f]{64})$")  # AES-128/192/256
MANUAL_P2P_KEY_RE = re.compile(r"^[A-Za-z0-9+/=_.-]{8,128}$")
MANUAL_USER_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,128}$")
MANUAL_EMAIL_RE = re.compile(r"^[^@\s]{1,64}@[^@\s]{1,189}$")
MANUAL_NAME_MAX = 64
MANUAL_MODELS = {"M5": "V8111", "M5C": "V8110", "V8111": "V8111", "V8110": "V8110"}


class ManualConfigError(ValueError):
    """An invalid manual-config field. ``field`` names it; the message never holds the value."""

    def __init__(self, field: str, message: str) -> None:
        super().__init__(f"{field}: {message}")
        self.field = field


def _manual_ip(value):
    import ipaddress

    if not value:
        return ""
    try:
        ip = ipaddress.IPv4Address(value)
    except ValueError:
        raise ManualConfigError("ip_addr", "must be the printer's IPv4 address, for example 192.168.1.50") from None
    if ip.is_unspecified or ip.is_multicast or ip.is_loopback or ip.is_reserved or ip.is_link_local:
        raise ManualConfigError("ip_addr", "must be a usable unicast LAN address")
    return str(ip)


def _manual_match(field: str, value: str, pattern: "re.Pattern[str]", message: str) -> str:
    if not pattern.match(value):
        raise ManualConfigError(field, message)
    return value


def _manual_model_and_name(model: str | None, name: str | None) -> tuple[str, str]:
    model_code = MANUAL_MODELS.get((model or "").strip().upper())
    if model_code is None:
        raise ManualConfigError("model", "must be M5 or M5C")
    name = (name or "").strip() or printer_model_name(model_code)
    if len(name) > MANUAL_NAME_MAX or not name.isprintable():
        raise ManualConfigError("name", f"must be printable and at most {MANUAL_NAME_MAX} characters")
    return model_code, name


def build_manual_config(
    *,
    sn: str | None,
    mqtt_key: str | None,
    p2p_duid: str | None,
    p2p_key: str | None,
    ip_addr: str | None = "",
    user_id: str | None = "",
    email: str | None = "",
    region: str | None = "us",
    name: str | None = "",
    model: str | None = "V8111",
) -> Config:
    """Build a Config from values the user already holds, with no AnkerMake API call.

    ``auth_token`` stays empty: that marks the config as having no cloud account. ``user_id``
    and ``email`` are optional; Anker's MQTT broker needs both (they are the MQTT username and
    password) and live video needs ``user_id``. ``ip_addr`` is optional because LAN search
    finds the printer by its DUID.
    """
    sn = _manual_match(
        "sn", (sn or "").strip().upper(), MANUAL_SN_RE, "must be the printer serial number: 8 to 32 letters and digits"
    )
    key = _manual_match(
        "mqtt_key",
        (mqtt_key or "").strip().lower(),
        MANUAL_MQTT_KEY_RE,
        "must be the MQTT key as 32, 48 or 64 hexadecimal digits",
    )
    duid = _manual_match(
        "p2p_duid",
        (p2p_duid or "").strip().upper(),
        MANUAL_DUID_RE,
        "must look like PREFIX-123456-CHECK (7-6-5 characters)",
    )
    p2p_key = _manual_match(
        "p2p_key",
        (p2p_key or "").strip(),
        MANUAL_P2P_KEY_RE,
        "must be the PPPP key: 8 to 128 characters without spaces",
    )
    ip_addr = _manual_ip((ip_addr or "").strip())
    user_id = (user_id or "").strip()
    if user_id:
        _manual_match("user_id", user_id, MANUAL_USER_ID_RE, "may only contain letters, digits, '-' and '_'")
    email = (email or "").strip()
    if email:
        _manual_match("email", email, MANUAL_EMAIL_RE, "must be an email address")
    region = (region or "").strip().lower()
    if region not in ("us", "eu"):
        raise ManualConfigError("region", "must be 'us' or 'eu'")
    model_code, name = _manual_model_and_name(model, name)

    now = datetime.now()
    return Config(
        account=Account(auth_token="", region=region, user_id=user_id, email=email, country=""),
        printers=[
            Printer(
                id="",
                sn=sn,
                name=name,
                model=model_code,
                create_time=now,
                update_time=now,
                wifi_mac="",
                ip_addr=ip_addr,
                mqtt_key=unhex(key),
                api_hosts=[],
                p2p_hosts=[],
                p2p_duid=duid,
                p2p_key=p2p_key,
                p2p_did=duid,
            )
        ],
    )


def save_manual_config(config: AnkerConfigManager, cfg: Config, overwrite: bool = False) -> Path | None:
    """Save a manual config; keep preferences and the replaced state (see cli.backup).

    Raises ConfigExistsError when a configuration exists and ``overwrite`` is false. Returns the
    path of the archive holding the replaced state, or None.
    """
    from cli import backup

    existing_path = config.config_path("default")
    previous = None
    if existing_path.exists():
        if not overwrite:
            raise ConfigExistsError("A configuration already exists; confirm to replace it")
        previous = backup.save_previous_state(config.config_root)
    try:
        existing = config.load("default", None)
    except (KeyError, TypeError, ValueError, AttributeError):
        existing = None  # an outdated schema: nothing to carry over (it is in the safety copy)
    config.save("default", merge_config_preferences(existing, cfg))
    return previous
