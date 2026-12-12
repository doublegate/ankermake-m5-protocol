"""Host-name check for installs without an API key (DNS rebinding)."""

import ipaddress
import os

# Names a public DNS owner cannot point at an arbitrary address.
_LOCAL_SUFFIXES = (
    ".local",
    ".localhost",
    ".lan",
    ".home",
    ".home.arpa",
    ".internal",
    ".fritz.box",
    ".ts.net",
)


def _hostname(host_header: str) -> str:
    host = host_header.strip().lower()
    if host.startswith("["):
        host = host[1:].split("]", 1)[0]
    elif host.count(":") == 1:
        host = host.split(":", 1)[0]
    return host.rstrip(".")


def is_trusted_host(host_header: str) -> bool:
    """True for IP addresses, local names and names listed in ANKERCTL_ALLOWED_HOSTS.

    A web page on a public name that resolves to this server would otherwise count as
    same-origin and could read and control an install that has no API key.
    """
    host = _hostname(host_header or "")
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        pass
    if "." not in host or host.endswith(_LOCAL_SUFFIXES):
        return True
    allowed = os.getenv("ANKERCTL_ALLOWED_HOSTS", "")
    return host in {name.strip().lower() for name in allowed.split(",") if name.strip()}


def _is_loopback(bind_host: str) -> bool:
    host = (bind_host or "").strip().strip("[]").lower()
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def exposure_warning(bind_host: str, port: int | str, api_key: str | None) -> str | None:
    """The startup warning for a server reachable beyond loopback without an API key (OPS-12).

    None when the bind address is loopback or a key is set. Any other address (0.0.0.0, ::, a
    LAN or tailnet address, a host name) lets other machines reach the API, and without a key
    nothing stops them from controlling the printer. v1.x keeps that working for compatibility;
    v2.0.0 changes the defaults.
    """
    if api_key or _is_loopback(bind_host):
        return None
    shown = bind_host or "all interfaces"
    return (
        f"Listening on {shown}:{port} without an API key: anything that can reach this address can "
        "control the printer. Set one (ANKERCTL_API_KEY, or `ankerctl.py config set-password`), or "
        "bind to 127.0.0.1 (FLASK_HOST) behind a reverse proxy. ankerctl 2.0 will change these defaults."
    )
