import json
import logging
import os
import typing
from collections.abc import Mapping
from dataclasses import MISSING, Field, dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING, Any, ClassVar, Self

from platformdirs import PlatformDirs

from cli.env import CONFIG_TRUE_WORDS, env_bool, env_float, env_int
from libflagship.util import enhex, unhex

log = logging.getLogger(__name__)

DEFAULT_UPLOAD_RATE_MBPS = 10
UPLOAD_RATE_MBPS_CHOICES = (5, 10, 25, 50, 100)
MQTT_CA_CERT_ENVVAR = "ANKERCTL_MQTT_CA_CERT"
HOTEND_STANDARD_NOZZLE_MAX_C = 260
HOTEND_ALL_METAL_NOZZLE_MAX_C = 300
HOTEND_BED_MAX_C = 100

# Printer.model holds Anker's hardware code (the cloud's station_model), not the product name.
PRINTER_MODEL_NAMES = {"V8111": "M5", "V8110": "M5C"}
# Models whose stock hotend is all-metal, so they get the 300 C ceiling without the
# per-printer All-Metal Hotend setting.
ALL_METAL_HOTEND_MODELS = frozenset({"V8110"})


def printer_model_name(model: str | None) -> str:
    """Return the product name ("M5", "M5C") for a hardware code; unknown codes pass through."""
    if not model:
        return "M5"
    return PRINTER_MODEL_NAMES.get(model, model)


def default_apprise_config() -> dict[str, Any]:
    return {
        "enabled": False,
        "server_url": "",
        "key": "",
        "tag": "",
        "events": {
            "print_started": True,
            "print_finished": True,
            "print_failed": True,
            "gcode_uploaded": True,
            "print_progress": True,
        },
        "progress": {
            "interval_percent": 25,
            "include_image": False,
            "snapshot_quality": "hd",
            "snapshot_fallback": True,
        },
        "templates": {
            "print_started": "Print started: {filename}",
            "print_finished": "Print finished: {filename} ({duration})",
            "print_failed": "Print failed: {filename} ({reason})",
            "gcode_uploaded": "Upload complete: {filename} ({size})",
            "print_progress": "Progress: {percent}% - {filename}",
        },
    }


def _config_flag(name, default):
    """A config-default flag: true/1/yes is true, every other set value false."""
    return env_bool(name, default, true_values=CONFIG_TRUE_WORDS, false_values=None)


def default_notifications_config() -> dict[str, Any]:
    return {
        "apprise": default_apprise_config(),
    }


def default_timelapse_config() -> dict[str, Any]:
    return {
        "enabled": _config_flag("TIMELAPSE_ENABLED", False),
        "interval": env_int("TIMELAPSE_INTERVAL_SEC", 30),
        "max_videos": env_int("TIMELAPSE_MAX_VIDEOS", 10),
        "save_persistent": _config_flag("TIMELAPSE_SAVE_PERSISTENT", True),
        "output_dir": os.getenv(
            "TIMELAPSE_CAPTURES_DIR",
            os.path.join(str(PlatformDirs("ankerctl").user_config_path), "captures"),
        ),
        "light": os.getenv("TIMELAPSE_LIGHT", None),
        "camera_source": os.getenv("TIMELAPSE_CAMERA_SOURCE", "follow"),
        "per_printer": {},
    }


def default_home_assistant_config() -> dict[str, Any]:
    return {
        "enabled": _config_flag("HA_MQTT_ENABLED", False),
        "mqtt_host": os.getenv("HA_MQTT_HOST", "localhost"),
        "mqtt_port": env_int("HA_MQTT_PORT", 1883),
        "mqtt_username": os.getenv("HA_MQTT_USER", ""),
        "mqtt_password": os.getenv("HA_MQTT_PASSWORD", ""),
        "discovery_prefix": os.getenv("HA_MQTT_DISCOVERY_PREFIX", "homeassistant"),
        "node_id": "ankermake_m5",
        "ha_base_url": os.getenv("HA_BASE_URL", ""),
        "ha_token": os.getenv("HA_TOKEN", ""),
        # TLS to the Home Assistant MQTT broker (SEC-14); off by default for compatibility.
        "mqtt_tls": _config_flag("HA_MQTT_TLS", False),
        "mqtt_ca_cert": os.getenv("HA_MQTT_CA_CERT", ""),
    }


def default_filament_service_config() -> dict[str, Any]:
    return {
        "allow_legacy_swap": _config_flag("FILAMENT_ALLOW_LEGACY_SWAP", False),
        "manual_swap_preheat_temp_c": env_int("FILAMENT_MANUAL_SWAP_PREHEAT_TEMP_C", 180),
        "quick_move_length_mm": env_float("FILAMENT_QUICK_MOVE_LENGTH_MM", 40),
        "swap_prime_length_mm": env_float("FILAMENT_SWAP_PRIME_LENGTH_MM", 10),
        "swap_unload_length_mm": env_float("FILAMENT_SWAP_UNLOAD_LENGTH_MM", 40),
        "swap_load_length_mm": env_float("FILAMENT_SWAP_LOAD_LENGTH_MM", 120),
        "swap_home_pause_s": env_float(
            "FILAMENT_SWAP_HOME_PAUSE_S",
            env_float("FILAMENT_SWAP_HOME_SETTLE_S", 70),
        ),
        "per_printer": {},
    }


def default_camera_config() -> dict[str, Any]:
    return {
        "per_printer": {},
    }


def default_mqtt_ca_cert() -> str | None:
    value = os.getenv(MQTT_CA_CERT_ENVVAR)
    return value or None


def merge_dict_defaults(data: object, defaults: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(data, dict):
        return defaults

    merged = {}
    for key, default_value in defaults.items():
        if isinstance(default_value, dict):
            merged[key] = merge_dict_defaults(data.get(key), default_value)
        else:
            merged[key] = data.get(key, default_value)

    for key, value in data.items():
        if key not in merged:
            merged[key] = value

    return merged


# Opt-in switch: when truthy, an explicitly set environment variable wins over
# the value stored in the config file for the settings listed below. Off by
# default; the default flips in v2.0.0.
ENV_OVERRIDES_CONFIG_ENVVAR = "ANKERCTL_ENV_OVERRIDES_CONFIG"

# Config section -> key -> (kind, env var names in lookup order). These are the
# settings whose default_*_config() factory reads the environment. HA_BASE_URL
# and HA_TOKEN are not listed: the Home Assistant service already prefers them
# over the config file.
CONFIG_ENV_VARS: dict[str, dict[str, tuple[str, tuple[str, ...]]]] = {
    "timelapse": {
        "enabled": ("bool", ("TIMELAPSE_ENABLED",)),
        "interval": ("int", ("TIMELAPSE_INTERVAL_SEC",)),
        "max_videos": ("int", ("TIMELAPSE_MAX_VIDEOS",)),
        "save_persistent": ("bool", ("TIMELAPSE_SAVE_PERSISTENT",)),
        "output_dir": ("str", ("TIMELAPSE_CAPTURES_DIR",)),
        "light": ("str", ("TIMELAPSE_LIGHT",)),
        "camera_source": ("str", ("TIMELAPSE_CAMERA_SOURCE",)),
    },
    "home_assistant": {
        "enabled": ("bool", ("HA_MQTT_ENABLED",)),
        "mqtt_host": ("str", ("HA_MQTT_HOST",)),
        "mqtt_port": ("int", ("HA_MQTT_PORT",)),
        "mqtt_username": ("str", ("HA_MQTT_USER",)),
        "mqtt_password": ("str", ("HA_MQTT_PASSWORD",)),
        "discovery_prefix": ("str", ("HA_MQTT_DISCOVERY_PREFIX",)),
    },
    "filament_service": {
        "allow_legacy_swap": ("bool", ("FILAMENT_ALLOW_LEGACY_SWAP",)),
        "manual_swap_preheat_temp_c": ("int", ("FILAMENT_MANUAL_SWAP_PREHEAT_TEMP_C",)),
        "quick_move_length_mm": ("float", ("FILAMENT_QUICK_MOVE_LENGTH_MM",)),
        "swap_prime_length_mm": ("float", ("FILAMENT_SWAP_PRIME_LENGTH_MM",)),
        "swap_unload_length_mm": ("float", ("FILAMENT_SWAP_UNLOAD_LENGTH_MM",)),
        "swap_load_length_mm": ("float", ("FILAMENT_SWAP_LOAD_LENGTH_MM",)),
        "swap_home_pause_s": ("float", ("FILAMENT_SWAP_HOME_PAUSE_S", "FILAMENT_SWAP_HOME_SETTLE_S")),
    },
}

# Env var names whose shadowing by the config file was already reported.
_env_shadow_warned: set[str] = set()


def env_overrides_config() -> bool:
    return _config_flag(ENV_OVERRIDES_CONFIG_ENVVAR, False)


def _config_env_value(kind, names):
    """Return (name, parsed value) of the first usable env var, or (None, None).

    Empty and malformed values count as unset, so they can never replace a
    stored setting.
    """
    for name in names:
        raw = os.environ.get(name)
        if raw is None or not raw.strip():
            continue
        if kind == "bool":
            return name, _config_flag(name, False)
        if kind == "int":
            value = env_int(name, None)
        elif kind == "float":
            value = env_float(name, None)
        else:
            value = raw
        if value is not None:
            return name, value
    return None, None


def apply_config_env_precedence(section: str, stored: object, merged: dict[str, Any]) -> dict[str, Any]:
    """Resolve config-file vs environment precedence for one config section.

    ``stored`` is the section as read from the config file and ``merged`` the
    result of merging it with the env-derived defaults. By default the stored
    value is kept and the shadowed variable is reported once; with
    ANKERCTL_ENV_OVERRIDES_CONFIG=1 the environment value replaces it.
    """
    if not isinstance(stored, dict) or not isinstance(merged, dict):
        return merged

    override = None
    for key, (kind, names) in CONFIG_ENV_VARS.get(section, {}).items():
        if key not in stored:
            continue
        name, env_value = _config_env_value(kind, names)
        if name is None or stored[key] == env_value:
            continue
        if override is None:
            override = env_overrides_config()
        if override:
            merged[key] = env_value
        elif name not in _env_shadow_warned:
            _env_shadow_warned.add(name)
            log.warning(
                "Environment variable %s is ignored: %s.%s in the config file takes precedence. "
                "Set %s=1 to let the environment win (this becomes the default in v2.0.0).",
                name,
                section,
                key,
                ENV_OVERRIDES_CONFIG_ENVVAR,
            )
    return merged


class Serialize:
    if TYPE_CHECKING:  # set by @dataclass on the subclasses and by _field_types()
        __dataclass_fields__: ClassVar[dict[str, Field[Any]]]
        _resolved_field_types: ClassVar[dict[str, Any]]

    @classmethod
    def _field_types(cls) -> dict[str, Any]:
        """Each dataclass field's type as a class, also under postponed (string) annotations,
        where ``Field.type`` would be the string ``"bytes"`` (QUAL-12)."""
        types = cls.__dict__.get("_resolved_field_types")
        if types is None:
            types = typing.get_type_hints(cls)
            cls._resolved_field_types = types
        return types

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> Self:
        types = cls._field_types()
        res = {}
        for k, v in cls.__dataclass_fields__.items():
            if k in data:
                value = data[k]
            elif v.default is not MISSING:
                value = v.default
            elif v.default_factory is not MISSING:
                value = v.default_factory()
            else:
                raise KeyError(k)

            if types[k] is bytes and isinstance(value, str):
                value = unhex(value)
            elif types[k] is datetime and not isinstance(value, datetime):
                value = datetime.fromtimestamp(value)

            res[k] = value
        return cls(**res)

    def to_dict(self) -> dict[str, Any]:
        types = self._field_types()
        res = {}
        for k in self.__dataclass_fields__:
            res[k] = getattr(self, k)
            if types[k] is bytes:
                res[k] = enhex(res[k])
            elif types[k] is datetime:
                res[k] = res[k].timestamp()
        return res

    @classmethod
    def from_json(cls, data: str | bytes) -> Self:
        return cls.from_dict(json.loads(data))

    def to_json(self) -> str:
        return json.dumps(self.to_dict())


@dataclass
class Printer(Serialize):
    id: str
    sn: str
    name: str
    model: str
    create_time: datetime
    update_time: datetime
    wifi_mac: str
    ip_addr: str
    mqtt_key: bytes
    api_hosts: list[str]
    p2p_hosts: list[str]
    p2p_duid: str
    p2p_key: str
    p2p_did: str = ""

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> Self:
        data = dict(data)

        p2p_duid = data.get("p2p_duid") or data.get("p2p_did", "")
        data["p2p_duid"] = p2p_duid
        data["p2p_did"] = data.get("p2p_did") or p2p_duid

        for key in ("api_hosts", "p2p_hosts"):
            hosts = data.get(key)
            if hosts is None:
                data[key] = []
            elif isinstance(hosts, str):
                data[key] = [hosts] if hosts else []

        return super().from_dict(data)


@dataclass
class Account(Serialize):
    auth_token: str
    region: str
    user_id: str
    email: str
    country: str = ""

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> Self:
        if "country" not in data:
            data = {**data, "country": ""}
        return super().from_dict(data)

    @property
    def mqtt_username(self) -> str:
        return f"eufy_{self.user_id}"

    @property
    def mqtt_password(self) -> str:
        return self.email


@dataclass
class Config(Serialize):
    account: Account
    printers: list[Printer]
    upload_rate_mbps: int = DEFAULT_UPLOAD_RATE_MBPS
    notifications: dict = field(default_factory=default_notifications_config)
    timelapse: dict = field(default_factory=default_timelapse_config)
    home_assistant: dict = field(default_factory=default_home_assistant_config)
    filament_service: dict = field(default_factory=default_filament_service_config)
    camera: dict = field(default_factory=default_camera_config)
    active_printer_index: int = field(default=0)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> Self:
        if "upload_rate_mbps" not in data:
            data = {**data, "upload_rate_mbps": DEFAULT_UPLOAD_RATE_MBPS}

        if "active_printer_index" not in data:
            data = {**data, "active_printer_index": 0}
        else:
            try:
                data = {**data, "active_printer_index": int(data["active_printer_index"])}
            except (ValueError, TypeError):
                data = {**data, "active_printer_index": 0}

        stored = data
        data = {
            **data,
            "notifications": merge_dict_defaults(
                data.get("notifications"),
                default_notifications_config(),
            ),
            "timelapse": merge_dict_defaults(
                data.get("timelapse"),
                default_timelapse_config(),
            ),
            "home_assistant": merge_dict_defaults(
                data.get("home_assistant"),
                default_home_assistant_config(),
            ),
            "filament_service": merge_dict_defaults(
                data.get("filament_service"),
                default_filament_service_config(),
            ),
            "camera": merge_dict_defaults(
                data.get("camera"),
                default_camera_config(),
            ),
        }
        for section in CONFIG_ENV_VARS:
            data[section] = apply_config_env_precedence(section, stored.get(section), data[section])
        return super().from_dict(data)

    def __bool__(self):
        return bool(self.account)


# Shown wherever a feature needs Anker's servers (T-03.3-03).
CLOUD_REQUIRED = "requires the AnkerMake cloud"


def has_cloud_account(cfg: object) -> bool:
    """True when the config came from a cloud login (it has an auth token).

    A config from `config manual` has none; every LAN feature works without it.
    """
    account = getattr(cfg, "account", None) if cfg else None
    return bool(account and getattr(account, "auth_token", ""))
