#!/usr/bin/env python3
"""Helpers for the local MQTT broker (offline/, phase 8): broker accounts and a printer probe.

    python3 scripts/mqtt_broker_tool.py passwd PASSWD_FILE ankerctl --generate PASSWORD_OUT
    python3 scripts/mqtt_broker_tool.py passwd PASSWD_FILE NAME --password-file FILE
    python3 scripts/mqtt_broker_tool.py acl PASSWD_FILE ACL_FILE [--client ankerctl]
    python3 scripts/mqtt_broker_tool.py probe --cert server-cert.pem --key server-key.pem --bind ADDRESS \
        [--allow-ip PRINTER_IP] [--passwd PASSWD_FILE --printer-sn SERIAL [--replace]]

``passwd`` adds or replaces one account in a Mosquitto password file (the PBKDF2-SHA512 ``$7$``
format of ``mosquitto_passwd``), reading the password from a file or generating a random one
into a new 0600 file. No password is ever printed or passed on a command line.

``acl`` writes the broker's ACL (0600) from the printer accounts in the password file: each
``eufy_fdm_<serial>`` account may use its own printer's four topic trees only, the ankerctl
account (``--client``) those of every printer, the health check only the broker uptime. Mosquitto's
``%u`` cannot strip the ``eufy_fdm_`` prefix, so the rules are written out per printer; a serial
that is not plain ASCII letters and digits is refused, so nothing else can reach the ACL.

``probe`` answers the printer questions of sprint 8.1 (T-08.1-01) without a broker: it listens
with the local broker's certificate, waits for the printer to connect after DNS points Anker's
MQTT name at this host, and reports whether the TLS handshake completed (so whether the printer
accepts a certificate Anker did not issue), the server name the printer asked for (SNI), the
TLS version, and the MQTT CONNECT the printer sent: protocol level, client id, keepalive,
username and whether a password came with it. It refuses the connection afterwards (CONNACK
"not authorized"), so the printer retries. With ``--passwd`` it stores the printer's
username and a hash of its password in the Mosquitto password file, so the broker can admit the
printer as an authenticated client; the password itself is never shown. Only the printer's own
account is stored (``--printer-sn`` gives ``eufy_fdm_<serial>``, ``--expect-user`` any other
name), never ``ankerctl`` or ``healthcheck``, and an existing entry only with ``--replace``;
``--bind`` is required and ``--allow-ip`` limits clients to the printer's address.
"""

import argparse
import base64
import hashlib
import os
import re
import secrets
import socket
import ssl
import sys
import time
from dataclasses import dataclass, field

# mosquitto_passwd's format: $7$<iterations>$<base64 salt>$<base64 PBKDF2-SHA512 hash>.
# Mosquitto 2.0 writes 101 iterations and a 12-byte salt; 2.1 reads any count.
PBKDF2_ITERATIONS = 1000
SALT_BYTES = 12
MAX_PASSWORD_FILE_BYTES = 4096
# Accounts the offline stack makes itself (offline/setup-users.sh); the probe never writes them.
RESERVED_ACCOUNTS = frozenset({"ankerctl", "healthcheck"})
# The username an M5 sent to a local broker (documentation/offline-feasibility.md, task T1).
PRINTER_USER_PREFIX = "eufy_fdm_"
# A printer serial as it may appear in the ACL: ASCII letters and digits only, so it can never
# carry an MQTT wildcard (+ #), a topic level (/), a %-substitution or a line break.
PRINTER_SN_RE = re.compile(r"[A-Za-z0-9]{1,64}")
# The topic trees a printer uses, each followed by /<serial>/: it publishes /phone/maker/<sn>/notice
# (and its replies) and subscribes to the command and query topics of the other three.
PRINTER_TOPIC_TREES = ("/phone/maker", "/device/maker", "/smart/maker", "/server/maker")
HEALTHCHECK_ACCOUNT = "healthcheck"


def hash_password(password: str, salt: bytes | None = None, iterations: int = PBKDF2_ITERATIONS) -> str:
    """The Mosquitto password-file hash of ``password``."""
    salt = secrets.token_bytes(SALT_BYTES) if salt is None else salt
    digest = hashlib.pbkdf2_hmac("sha512", password.encode("utf-8"), salt, iterations)
    return f"$7${iterations}${base64.b64encode(salt).decode()}${base64.b64encode(digest).decode()}"


def verify_password(password: str, hashed: str) -> bool:
    """True when ``hashed`` (a ``$7$`` entry) is the hash of ``password``."""
    try:
        _, kind, iterations, salt, digest = hashed.split("$")
        if kind != "7":
            return False
        expected = base64.b64decode(digest)
        actual = hashlib.pbkdf2_hmac("sha512", password.encode("utf-8"), base64.b64decode(salt), int(iterations))
    except ValueError:
        return False
    return secrets.compare_digest(expected, actual)


def _check_username(name: str) -> str:
    if not name or ":" in name or any(ch.isspace() for ch in name):
        raise ValueError(f"unusable broker username {name!r}: it must be non-empty, without ':' or spaces")
    return name


def set_password_entry(passwd_file: str, username: str, password: str, replace: bool = True) -> None:
    """Add or replace ``username`` in ``passwd_file`` (created 0600; other lines are kept).

    With ``replace=False`` an existing entry for ``username`` is an error, not overwritten.
    """
    _check_username(username)
    if not password:
        raise ValueError("refusing an empty password")
    lines: list[str] = []
    if os.path.exists(passwd_file):
        with open(passwd_file, encoding="utf-8") as fd:
            lines = [line.rstrip("\n") for line in fd if line.strip()]
    if not replace and any(line.split(":", 1)[0] == username for line in lines):
        raise ValueError(f"{passwd_file} already has an entry for {username}")
    lines = [line for line in lines if line.split(":", 1)[0] != username]
    lines.append(f"{username}:{hash_password(password)}")
    tmp = f"{passwd_file}.tmp-{os.getpid()}"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as out:
            out.write("\n".join(lines) + "\n")
            out.flush()
            os.fsync(out.fileno())
        if os.path.exists(passwd_file):
            # Keep the owner, group and mode: Mosquitto reads the file through its group.
            st = os.stat(passwd_file)
            try:
                os.chown(tmp, st.st_uid, st.st_gid)
            except PermissionError:
                os.chown(tmp, -1, st.st_gid)  # a group the caller belongs to; else this raises
            os.chmod(tmp, st.st_mode & 0o777)
        os.replace(tmp, passwd_file)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def read_password_file(path: str) -> str:
    if os.path.getsize(path) > MAX_PASSWORD_FILE_BYTES:
        raise ValueError(f"{path} is too large for a password file")
    with open(path, encoding="utf-8") as fd:
        password = fd.read().rstrip("\r\n")
    if not password:
        raise ValueError(f"{path} is empty")
    return password


def generate_password_file(path: str) -> str:
    """Write a new random password to ``path`` (0600, must not exist) and return it."""
    password = secrets.token_urlsafe(32)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as out:
        out.write(password + "\n")
    return password


# --- ACL (T-08.2-09) ---


def check_printer_sn(serial: str) -> str:
    """``serial`` when it is 1 to 64 ASCII letters and digits, else ValueError."""
    if not isinstance(serial, str) or not PRINTER_SN_RE.fullmatch(serial):
        raise ValueError(f"unusable printer serial {serial!r}: only ASCII letters and digits (1 to 64)")
    return serial


def printer_serials(passwd_file: str) -> list[str]:
    """The serials of the printer accounts (``eufy_fdm_<serial>``) in a password file, sorted."""
    serials = set()
    with open(passwd_file, encoding="utf-8") as fd:
        for line in fd:
            name = line.split(":", 1)[0].strip()
            if name.startswith(PRINTER_USER_PREFIX):
                serials.add(check_printer_sn(name[len(PRINTER_USER_PREFIX) :]))
    return sorted(serials)


def render_acl(serials: list[str], client: str = "ankerctl", healthcheck: str = HEALTHCHECK_ACCOUNT) -> str:
    """The broker ACL: each printer its own topic trees, ``client`` every printer's, nothing global."""
    serials = sorted({check_printer_sn(sn) for sn in serials})
    _check_username(client)
    if client.startswith(PRINTER_USER_PREFIX) or client == healthcheck:
        raise ValueError(f"{client} cannot be the client account")

    def grants(sn: str) -> list[str]:
        return [f"topic readwrite {tree}/{sn}/#" for tree in PRINTER_TOPIC_TREES]

    lines = [
        "# Generated by scripts/mqtt_broker_tool.py acl (offline/setup-users.sh) from the printer",
        "# accounts in the password file. Do not edit: run offline/setup-users.sh again instead.",
        "# Anything not granted here is denied.",
    ]
    for sn in serials:
        lines += ["", f"user {PRINTER_USER_PREFIX}{sn}", *grants(sn)]
    lines += ["", f"user {client}"]
    for sn in serials:
        lines += grants(sn)
    lines += ["", f"user {healthcheck}", "topic read $SYS/broker/uptime"]
    return "\n".join(lines) + "\n"


def write_private_file(path: str, text: str) -> None:
    """Replace ``path`` with ``text`` atomically, mode 0600 (Mosquitto warns about anything wider)."""
    tmp = f"{path}.tmp-{os.getpid()}"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as out:
            out.write(text)
            out.flush()
            os.fsync(out.fileno())
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


# --- MQTT CONNECT parsing (MQTT 3.1, 3.1.1 and 5) ---


class ProtocolError(ValueError):
    pass


@dataclass
class ConnectInfo:
    protocol_name: str
    protocol_level: int
    client_id: str
    keepalive: int
    clean_start: bool
    username: str | None = None
    password: bytes | None = field(default=None, repr=False)
    will_topic: str | None = None


class _Reader:
    def __init__(self, data: bytes) -> None:
        self.data = data
        self.pos = 0

    def take(self, count: int) -> bytes:
        if self.pos + count > len(self.data):
            raise ProtocolError("CONNECT packet is truncated")
        chunk = self.data[self.pos : self.pos + count]
        self.pos += count
        return chunk

    def u8(self) -> int:
        return self.take(1)[0]

    def u16(self) -> int:
        return int.from_bytes(self.take(2), "big")

    def binary(self) -> bytes:
        return self.take(self.u16())

    def string(self) -> str:
        try:
            return self.binary().decode("utf-8")
        except UnicodeDecodeError:
            raise ProtocolError("CONNECT string is not UTF-8") from None

    def varint(self) -> int:
        value = 0
        for shift in range(0, 28, 7):
            byte = self.u8()
            value |= (byte & 0x7F) << shift
            if not byte & 0x80:
                return value
        raise ProtocolError("malformed variable-length integer")


def parse_connect(body: bytes) -> ConnectInfo:
    """Parse the variable header and payload of an MQTT CONNECT packet (after the fixed header)."""
    reader = _Reader(body)
    name = reader.string()
    level = reader.u8()
    if name not in ("MQTT", "MQIsdp"):
        raise ProtocolError(f"not an MQTT CONNECT (protocol name {name!r})")
    flags = reader.u8()
    keepalive = reader.u16()
    if level == 5:
        reader.take(reader.varint())  # CONNECT properties
    info = ConnectInfo(name, level, reader.string(), keepalive, bool(flags & 0x02))
    if flags & 0x04:  # will flag
        if level == 5:
            reader.take(reader.varint())  # will properties
        info.will_topic = reader.string()
        reader.binary()  # will payload
    if flags & 0x80:
        info.username = reader.string()
    if flags & 0x40:
        info.password = reader.binary()
    return info


def read_packet(sock: socket.socket | ssl.SSLSocket, limit: int = 65536) -> tuple[int, bytes]:
    """Read one MQTT packet: (packet type byte, body)."""

    def recv_exact(count: int) -> bytes:
        data = b""
        while len(data) < count:
            chunk = sock.recv(count - len(data))
            if not chunk:
                raise ProtocolError("connection closed before a full packet arrived")
            data += chunk
        return data

    kind = recv_exact(1)[0]
    length = 0
    for shift in range(0, 28, 7):
        byte = recv_exact(1)[0]
        length |= (byte & 0x7F) << shift
        if not byte & 0x80:
            break
    else:
        raise ProtocolError("malformed packet length")
    if length > limit:
        raise ProtocolError(f"packet of {length} bytes is larger than a CONNECT should be")
    return kind, recv_exact(length)


def _connack_refused(level: int) -> bytes:
    # 3.1/3.1.1: return code 5 "not authorized"; 5: reason 0x87 "Not authorized", no properties.
    return b"\x20\x03\x00\x87\x00" if level == 5 else b"\x20\x02\x00\x05"


@dataclass
class ProbeResult:
    peer: str
    handshake: str  # "ok" or the TLS error text
    sni: str | None = None
    tls_version: str | None = None
    cipher: str | None = None
    connect: ConnectInfo | None = None
    error: str | None = None
    stored_password_for: str | None = None


def check_store_options(passwd_file: str | None, expected_user: str | None) -> None:
    """Storing an account is limited to the one printer account the operator names."""
    if passwd_file is None:
        return
    if not expected_user:
        raise ValueError("storing the printer's account needs expected_user (--printer-sn or --expect-user)")
    _check_username(expected_user)
    if expected_user in RESERVED_ACCOUNTS:
        raise ValueError(f"{expected_user} is a reserved broker account; the probe never writes it")


def probe_once(
    listener: socket.socket,
    context: ssl.SSLContext,
    timeout: float,
    passwd_file: str | None = None,
    *,
    expected_user: str | None = None,
    replace: bool = False,
    allow_ip: str | None = None,
) -> ProbeResult:
    """Accept one client on ``listener`` and report its TLS handshake and MQTT CONNECT.

    With ``passwd_file`` the client's account is stored only when its username is
    ``expected_user`` (never a reserved account), and an existing entry only with ``replace``.
    With ``allow_ip`` a client from another address is closed before the TLS handshake.
    """
    check_store_options(passwd_file, expected_user)
    sni: list[str | None] = [None]

    def remember_sni(_sock, server_name, _ctx):
        sni[0] = server_name

    context.sni_callback = remember_sni
    listener.settimeout(timeout)
    raw, addr = listener.accept()
    raw.settimeout(30)
    result = ProbeResult(peer=f"{addr[0]}:{addr[1]}", handshake="ok")
    if allow_ip is not None and addr[0] != allow_ip:
        raw.close()
        result.handshake = "not attempted"
        result.error = f"{addr[0]} is not the allowed address {allow_ip}; connection closed"
        return result
    try:
        try:
            conn = context.wrap_socket(raw, server_side=True)
        except (ssl.SSLError, OSError) as err:
            result.handshake = str(err)
            result.sni = sni[0]
            return result
        result.sni = sni[0]
        result.tls_version = conn.version()
        cipher = conn.cipher()
        result.cipher = cipher[0] if cipher else None
        try:
            kind, body = read_packet(conn)
            if kind >> 4 != 1:
                raise ProtocolError(f"first packet is type {kind >> 4}, not CONNECT")
            result.connect = parse_connect(body)
            conn.sendall(_connack_refused(result.connect.protocol_level))
        except (ProtocolError, OSError) as err:
            result.error = str(err)
        finally:
            conn.close()
    finally:
        raw.close()
    info = result.connect
    if passwd_file and info and info.username and info.password:
        if info.username != expected_user:
            result.error = f"{info.username} is not the expected printer account {expected_user}; nothing stored"
        else:
            try:
                set_password_entry(passwd_file, info.username, info.password.decode("utf-8"), replace=replace)
                result.stored_password_for = info.username
            except (UnicodeDecodeError, ValueError) as err:
                result.error = f"could not store the printer's password: {err}"
    return result


def describe(result: ProbeResult) -> str:
    lines = [f"Client {result.peer}"]
    if result.handshake == "ok":
        lines.append("  TLS handshake: completed (the client accepted this certificate)")
    else:
        lines.append(f"  TLS handshake: FAILED: {result.handshake}")
    lines.append(f"  Server name asked for (SNI): {result.sni or '(none sent)'}")
    if result.tls_version:
        lines.append(f"  TLS: {result.tls_version}, {result.cipher}")
    info = result.connect
    if info:
        lines.append(f"  MQTT: {info.protocol_name} level {info.protocol_level}, keepalive {info.keepalive} s")
        lines.append(f"  Client id: {info.client_id}")
        lines.append(f"  Username: {info.username if info.username is not None else '(none)'}")
        if info.password is None:
            lines.append("  Password: (none sent)")
        else:
            lines.append(f"  Password: sent, {len(info.password)} bytes (not shown)")
        if info.will_topic:
            lines.append(f"  Will topic: {info.will_topic}")
    if result.stored_password_for:
        lines.append(f"  Stored a hash of the password for {result.stored_password_for} in the password file")
    if result.error:
        lines.append(f"  Error: {result.error}")
    return "\n".join(lines)


def _server_context(cert: str, key: str) -> ssl.SSLContext:
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    # Accept what the printer offers, down to TLS 1.0, so the probe reports its version rather
    # than refusing it; the broker's own listener sets its minimum separately.
    context.minimum_version = ssl.TLSVersion.MINIMUM_SUPPORTED
    context.load_cert_chain(cert, key)
    return context


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)

    pw = sub.add_parser("passwd", help="add or replace an account in a Mosquitto password file")
    pw.add_argument("passwd_file")
    pw.add_argument("username")
    source = pw.add_mutually_exclusive_group(required=True)
    source.add_argument("--password-file", help="read the password from this file")
    source.add_argument("--generate", metavar="PASSWORD_OUT", help="generate a password into this new 0600 file")

    acl = sub.add_parser("acl", help="write the broker ACL (0600) from the printer accounts in a password file")
    acl.add_argument("passwd_file")
    acl.add_argument("acl_file")
    acl.add_argument("--client", default="ankerctl", help="the account that may use every printer's topics")

    probe = sub.add_parser("probe", help="report what a connecting printer presents (TLS and MQTT CONNECT)")
    probe.add_argument("--cert", required=True, help="the broker certificate to present (server-cert.pem)")
    probe.add_argument("--key", required=True, help="its private key")
    probe.add_argument("--bind", required=True, help="address to listen on: the interface the printer reaches")
    probe.add_argument("--port", type=int, default=8789)
    probe.add_argument("--timeout", type=float, default=600, help="seconds to wait for each client")
    probe.add_argument("--count", type=int, default=1, help="clients to accept before exiting")
    probe.add_argument("--passwd", help="store the printer's username and password hash in this file")
    probe.add_argument("--printer-sn", help="the printer's serial: only eufy_fdm_<serial> is stored")
    probe.add_argument("--expect-user", help="store only this username (instead of --printer-sn)")
    probe.add_argument("--replace", action="store_true", help="replace an existing entry for that username")
    probe.add_argument("--allow-ip", help="accept clients from this address only (the printer's)")

    args = parser.parse_args(argv)
    expected_user = None
    if args.command == "acl":
        try:
            serials = printer_serials(args.passwd_file)
            write_private_file(args.acl_file, render_acl(serials, client=args.client))
        except (OSError, ValueError) as err:
            print(f"error: {err}", file=sys.stderr)
            return 1
        print(f"Wrote the ACL for {len(serials)} printer account(s) to {args.acl_file}")
        if not serials:
            print("No printer account yet: add it with the probe, then run this again.")
        return 0
    if args.command == "probe":
        if args.printer_sn is not None:
            try:
                check_printer_sn(args.printer_sn)
            except ValueError as err:
                parser.error(str(err))
        expected_user = args.expect_user or (f"{PRINTER_USER_PREFIX}{args.printer_sn}" if args.printer_sn else None)
        try:
            check_store_options(args.passwd, expected_user)
        except ValueError as err:
            parser.error(str(err))
    if args.command == "passwd":
        try:
            if args.generate:
                password = generate_password_file(args.generate)
            else:
                password = read_password_file(args.password_file)
            set_password_entry(args.passwd_file, args.username, password)
        except (OSError, ValueError) as err:
            print(f"error: {err}", file=sys.stderr)
            return 1
        print(f"Set the password for {args.username} in {args.passwd_file}")
        return 0

    context = _server_context(args.cert, args.key)
    with socket.create_server((args.bind, args.port), reuse_port=False) as listener:
        print(f"Listening on {args.bind}:{args.port}; waiting for {args.count} client(s)", flush=True)
        for _ in range(args.count):
            started = time.monotonic()
            try:
                result = probe_once(
                    listener,
                    context,
                    args.timeout,
                    args.passwd,
                    expected_user=expected_user,
                    replace=args.replace,
                    allow_ip=args.allow_ip,
                )
            except TimeoutError:
                print(f"No client within {args.timeout:.0f} s", file=sys.stderr)
                return 2
            print(describe(result), f"\n  ({time.monotonic() - started:.1f} s)", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
