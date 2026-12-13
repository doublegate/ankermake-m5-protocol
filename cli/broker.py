"""Which MQTT broker ankerctl talks to: Anker's cloud (the default) or a local Mosquitto.

``ANKERCTL_MQTT_BROKER=cloud`` (the default) keeps the cloud path exactly as before: the broker
named by the account's region (``cli.mqtt.servertable``), the bundled Anker certificate or
``--mqtt-ca-cert``/``ANKERCTL_MQTT_CA_CERT``, and ``-k`` as an explicit opt-out.

``ANKERCTL_MQTT_BROKER=local`` connects to a broker the operator runs (phase 8, T-08.3-01):

- The host is pinned (FORK-03, T-08.2-02): a loopback address unless
  ``ANKERCTL_MQTT_LOCAL_ALLOW_REMOTE=true`` opts in to another host, so a changed setting
  cannot send ankerctl's broker credentials to an arbitrary machine.
- TLS is always verified against a CA the operator names (OPS-22, T-08.2-03):
  ``ANKERCTL_MQTT_LOCAL_CA_CERT``, else ``--mqtt-ca-cert``/``ANKERCTL_MQTT_CA_CERT``. The bundled
  Anker certificate is never used for it, hostname verification stays on, and ``-k`` does not
  apply to the local broker.
- ankerctl signs in with its own broker account (``ANKERCTL_MQTT_LOCAL_USERNAME`` and the
  password in ``ANKERCTL_MQTT_LOCAL_PASSWORD_FILE``), never with the Anker cloud credentials.

Switching back to the cloud is one setting: ``ANKERCTL_MQTT_BROKER=cloud`` (or unset).
"""

import ipaddress
import logging
import os
import stat
from dataclasses import dataclass, field
from typing import Any

from cli import model
from cli.env import env_bool, env_choice, env_int, env_path, env_str

log = logging.getLogger("cli.broker")

BROKER_ENVVAR = "ANKERCTL_MQTT_BROKER"
LOCAL_HOST_ENVVAR = "ANKERCTL_MQTT_LOCAL_HOST"
LOCAL_PORT_ENVVAR = "ANKERCTL_MQTT_LOCAL_PORT"
LOCAL_CA_CERT_ENVVAR = "ANKERCTL_MQTT_LOCAL_CA_CERT"
LOCAL_USERNAME_ENVVAR = "ANKERCTL_MQTT_LOCAL_USERNAME"
LOCAL_PASSWORD_FILE_ENVVAR = "ANKERCTL_MQTT_LOCAL_PASSWORD_FILE"  # noqa: S105 -- a variable name
LOCAL_ALLOW_REMOTE_ENVVAR = "ANKERCTL_MQTT_LOCAL_ALLOW_REMOTE"

CLOUD = "cloud"
LOCAL = "local"
MODES = (CLOUD, LOCAL)

DEFAULT_PORT = 8789
DEFAULT_LOCAL_HOST = "127.0.0.1"
DEFAULT_LOCAL_USERNAME = "ankerctl"
# A password file larger than this is not a password file.
_MAX_PASSWORD_BYTES = 4096


class BrokerConfigError(ValueError):
    """The local-broker settings are incomplete or not allowed; the message says which."""


@dataclass(frozen=True)
class LocalBroker:
    host: str
    port: int
    ca_cert: str
    username: str
    password: str = field(repr=False)


def broker_mode(env: Any = None) -> str:
    """``cloud`` (the default) or ``local``; an unknown value falls back to ``cloud`` with a warning."""
    return env_choice(BROKER_ENVVAR, CLOUD, MODES, env=env)


def is_loopback_host(host: str) -> bool:
    """True for ``localhost`` and loopback addresses (127.0.0.0/8, ::1)."""
    name = host.strip().lower().rstrip(".")
    if name == "localhost":
        return True
    try:
        return ipaddress.ip_address(name.strip("[]")).is_loopback
    except ValueError:
        return False


def _bare_host(host: str) -> str:
    """``[::1]`` -> ``::1`` and ``localhost.`` -> ``localhost``.

    The socket layer takes IPv6 literals without URL brackets, and TLS hostname verification
    compares against certificate names, which never carry the DNS root's trailing dot.
    """
    host = host.rstrip(".") or host
    if host.startswith("[") and host.endswith("]"):
        inner = host[1:-1]
        try:
            ipaddress.IPv6Address(inner)
        except ValueError:
            return host
        return inner
    return host


def _read_password(path: str, warn: bool) -> str:
    try:
        info = os.stat(path)
    except OSError as err:
        raise BrokerConfigError(f"{LOCAL_PASSWORD_FILE_ENVVAR}: cannot read {path}: {err.strerror}") from None
    if not stat.S_ISREG(info.st_mode):
        raise BrokerConfigError(f"{LOCAL_PASSWORD_FILE_ENVVAR}: {path} is not a regular file")
    if info.st_size > _MAX_PASSWORD_BYTES:
        raise BrokerConfigError(f"{LOCAL_PASSWORD_FILE_ENVVAR}: {path} is too large for a password file")
    if warn and info.st_mode & stat.S_IROTH:
        log.warning(f"{LOCAL_PASSWORD_FILE_ENVVAR}: {path} is readable by every user; chmod 600 it")
    try:
        with open(path, encoding="utf-8") as fd:
            password = fd.read().rstrip("\r\n")
    except (OSError, UnicodeDecodeError) as err:
        raise BrokerConfigError(f"{LOCAL_PASSWORD_FILE_ENVVAR}: cannot read {path}: {err}") from None
    if not password:
        raise BrokerConfigError(f"{LOCAL_PASSWORD_FILE_ENVVAR}: {path} is empty")
    return password


def local_broker(mqtt_ca_cert: str | None = None, env: Any = None, *, warn: bool = True) -> LocalBroker:
    """The local broker to connect to; raises BrokerConfigError when a setting is missing or not allowed.

    ``mqtt_ca_cert`` is the ``--mqtt-ca-cert`` value, used when ``ANKERCTL_MQTT_LOCAL_CA_CERT``
    is unset (``ANKERCTL_MQTT_CA_CERT`` is read here too, for callers that pass nothing).
    """
    host = _bare_host((env_str(LOCAL_HOST_ENVVAR, DEFAULT_LOCAL_HOST, env=env) or "").strip())
    if not host:
        raise BrokerConfigError(f"{LOCAL_HOST_ENVVAR} is empty")
    if not is_loopback_host(host) and not env_bool(LOCAL_ALLOW_REMOTE_ENVVAR, False, env=env):
        raise BrokerConfigError(
            f"{LOCAL_HOST_ENVVAR}={host!r} is not a loopback address; set {LOCAL_ALLOW_REMOTE_ENVVAR}=true "
            "to allow a broker on another host"
        )
    port = env_int(LOCAL_PORT_ENVVAR, DEFAULT_PORT, min_value=1, env=env) or DEFAULT_PORT
    if port > 65535:
        raise BrokerConfigError(f"{LOCAL_PORT_ENVVAR}={port} is not a TCP port")

    environ = os.environ if env is None else env
    ca_cert = (
        env_path(LOCAL_CA_CERT_ENVVAR, env=env) or mqtt_ca_cert or (environ.get(model.MQTT_CA_CERT_ENVVAR) or None)
    )
    if not ca_cert:
        raise BrokerConfigError(
            f"the local broker needs the CA certificate that signed its TLS certificate: set {LOCAL_CA_CERT_ENVVAR}"
        )
    if not os.path.isfile(ca_cert):
        raise BrokerConfigError(f"{LOCAL_CA_CERT_ENVVAR}: {ca_cert} is not a file")

    username = (env_str(LOCAL_USERNAME_ENVVAR, DEFAULT_LOCAL_USERNAME, env=env) or "").strip()
    if not username:
        raise BrokerConfigError(f"{LOCAL_USERNAME_ENVVAR} is empty")
    password_file = env_path(LOCAL_PASSWORD_FILE_ENVVAR, env=env)
    if not password_file:
        raise BrokerConfigError(f"the local broker needs ankerctl's broker password: set {LOCAL_PASSWORD_FILE_ENVVAR}")
    return LocalBroker(host, port, ca_cert, username, _read_password(password_file, warn))


def summary(mqtt_ca_cert: str | None = None, env: Any = None) -> dict[str, Any]:
    """The broker in use, for the Setup tab and /api/health/details (never a credential).

    For the cloud, ``host`` is ``None``: it follows the account's region. For a local broker,
    ``error`` names a missing or refused setting (the connection then fails with the same text).
    """
    if broker_mode(env) == CLOUD:
        environ = os.environ if env is None else env
        ca_cert = mqtt_ca_cert or environ.get(model.MQTT_CA_CERT_ENVVAR) or None  # None: the bundled one
        return {"mode": CLOUD, "host": None, "port": DEFAULT_PORT, "ca_cert": ca_cert, "error": None}
    try:
        broker = local_broker(mqtt_ca_cert, env, warn=False)
    except BrokerConfigError as err:
        host = (env_str(LOCAL_HOST_ENVVAR, DEFAULT_LOCAL_HOST, env=env) or "").strip() or None
        port = env_int(LOCAL_PORT_ENVVAR, DEFAULT_PORT, min_value=1, env=env) or DEFAULT_PORT
        return {"mode": LOCAL, "host": host, "port": port, "ca_cert": None, "error": str(err)}
    return {"mode": LOCAL, "host": broker.host, "port": broker.port, "ca_cert": broker.ca_cert, "error": None}
