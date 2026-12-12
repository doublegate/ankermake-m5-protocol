import copy
import logging
import ssl
import time
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

import click

import cli.broker
import cli.model
import cli.util
from libflagship.mqtt import MqttMsgType
from libflagship.mqttapi import AnkerMQTTBaseClient

if TYPE_CHECKING:
    from cli.config import AnkerConfigManager

log = logging.getLogger("cli.mqtt")

servertable = {
    "eu": "make-mqtt-eu.ankermake.com",
    "us": "make-mqtt.ankermake.com",
}


# Warn this many days before the local broker's certificate expires.
CERT_EXPIRY_WARNING_DAYS = 30

FILE_LIST_SOURCE_VALUES = {
    "onboard": 1,
    "usb": 0,
}


def mqtt_open(
    config: "AnkerConfigManager", printer_index: int, insecure: bool, mqtt_ca_cert: str | None = None
) -> AnkerMQTTBaseClient:
    if cli.broker.broker_mode() == cli.broker.LOCAL:
        return _mqtt_open_local(config, printer_index, insecure, mqtt_ca_cert)

    mqtt_ca_cert = mqtt_ca_cert or cli.model.default_mqtt_ca_cert()

    with config.open() as cfg:
        if printer_index < 0 or printer_index >= len(cfg.printers):
            raise ValueError(f"Printer number {printer_index} out of range, must be in 0..{len(cfg.printers) - 1}")
        printer = cfg.printers[printer_index]
        acct = cfg.account
        if acct is None:
            raise ValueError("The configuration has no account: run 'config login', 'config import' or 'config manual'")
        server = servertable[acct.region]
        if not (acct.user_id and acct.email):
            log.warning(
                "The configuration has no account user ID and email (manual setup): Anker's MQTT "
                "broker will refuse the connection, a local broker accepts it. Add them with "
                "'config manual' if you still use Anker's broker."
            )
        log.info(f"Connecting printer {printer.name} ({printer.p2p_duid}) through {server}")
        client = AnkerMQTTBaseClient.login(
            printer.sn,
            acct.mqtt_username,
            acct.mqtt_password,
            printer.mqtt_key,
            ca_cert=mqtt_ca_cert,
            verify=not insecure,
        )
        client.connect(server)
        return client


def _mqtt_open_local(
    config: "AnkerConfigManager", printer_index: int, insecure: bool, mqtt_ca_cert: str | None
) -> AnkerMQTTBaseClient:
    """Connect to the local broker (ANKERCTL_MQTT_BROKER=local; cli/broker.py).

    TLS is always verified against the configured CA, hostname included; ``-k`` only applies
    to Anker's cloud. No Anker account is needed: ankerctl signs in with its own broker
    account, and the printer's MQTT key decrypts the messages as before.
    """
    broker = cli.broker.local_broker(mqtt_ca_cert)
    if insecure:
        log.warning("-k/--insecure does not apply to the local MQTT broker: its certificate is still verified")

    with config.open() as cfg:
        if printer_index < 0 or printer_index >= len(cfg.printers):
            raise ValueError(f"Printer number {printer_index} out of range, must be in 0..{len(cfg.printers) - 1}")
        printer = cfg.printers[printer_index]

    log.info(
        f"Connecting printer {printer.name} ({printer.p2p_duid}) through the local broker "
        f"{broker.host}:{broker.port} (CA {broker.ca_cert})"
    )
    client = AnkerMQTTBaseClient.login(
        printer.sn,
        broker.username,
        broker.password,
        printer.mqtt_key,
        ca_cert=broker.ca_cert,
        verify=True,
    )
    client.connect(broker.host, broker.port)
    _log_broker_certificate(client, broker.host)
    return client


def _log_broker_certificate(client: AnkerMQTTBaseClient, host: str) -> None:
    """Log the certificate the local broker presented (it was verified already), with a warning
    a month before it expires: an expired broker certificate stops MQTT for ankerctl."""
    try:
        cert = client.peer_certificate()
    except (OSError, ValueError) as err:
        log.debug(f"Local broker certificate not available: {err}")
        return
    if not cert:
        return
    subject = ", ".join("=".join(part) for rdn in cert.get("subject", ()) for part in rdn)
    names = ", ".join(f"{kind}:{value}" for kind, value in cert.get("subjectAltName", ()))
    not_after = cert.get("notAfter")
    log.info(f"Local broker {host} presented a verified certificate: {subject}; names {names}; expires {not_after}")
    if not_after:
        try:
            days = (ssl.cert_time_to_seconds(not_after) - time.time()) / 86400
        except ValueError:
            return
        if days < CERT_EXPIRY_WARNING_DAYS:
            log.warning(
                f"The local broker's certificate expires in {max(days, 0):.0f} days: renew it "
                "(offline/setup-certs.sh --renew)"
            )


def mqtt_gcode_dump(client: AnkerMQTTBaseClient, gcode: str, collect_window: float = 3.0) -> list[dict[str, Any]]:
    """Send a GCode command and collect all response packets.

    Unlike mqtt_command, this waits for multiple MQTT responses and
    concatenates their resData fields to reconstruct the full ring-buffer
    output. Useful for commands that generate long responses (M503, M420 V).
    """
    cmd = {
        "commandType": MqttMsgType.ZZ_MQTT_CMD_GCODE_COMMAND.value,
        "cmdData": gcode,
        "cmdLen": len(gcode),
    }
    client.command(cmd)
    msgs = client.await_responses(MqttMsgType.ZZ_MQTT_CMD_GCODE_COMMAND, collect_window=collect_window)
    return msgs


def mqtt_command(client: AnkerMQTTBaseClient, msg: Mapping[str, Any]) -> None:
    client.command(msg)

    reply = client.await_response(msg["commandType"])
    if reply:
        click.echo(cli.util.pretty_json(reply))
    else:
        log.error("No response from printer")


def mqtt_collect_command(
    client: AnkerMQTTBaseClient, msg: Mapping[str, Any], timeout: float = 10, collect_window: float = 3.0
) -> list[dict[str, Any]]:
    client.command(msg)
    return client.await_responses(
        msg["commandType"],
        timeout=timeout,
        collect_window=collect_window,
    )


def infer_storage_source_from_path(path: object) -> str | None:
    if not isinstance(path, str):
        return None
    if path.startswith("/tmp/udisk/"):  # noqa: S108 -- a path on the printer's file system, not a local temp file
        return "usb"
    if path.startswith("/usr/data/local/model/"):
        return "onboard"
    return None


def mqtt_file_list_source_value(source: str | None = "onboard", value: str | int | None = None) -> int:
    if value is not None:
        return int(value)

    normalized = str(source or "onboard").strip().lower()
    if normalized not in FILE_LIST_SOURCE_VALUES:
        raise ValueError(f"Unsupported file-list source: {source}")
    return FILE_LIST_SOURCE_VALUES[normalized]


def parse_file_list_replies(replies: Any, requested_source: str | None = None) -> dict[str, Any]:
    parsed_replies = cli.util.parse_json(copy.deepcopy(replies or []))
    files = []

    for reply in parsed_replies:
        if not isinstance(reply, dict):
            continue
        file_list = reply.get("fileLists")
        if not isinstance(file_list, list):
            continue
        for entry in file_list:
            if not isinstance(entry, dict):
                continue
            inferred_source = infer_storage_source_from_path(entry.get("path")) or requested_source
            if requested_source and inferred_source and inferred_source != requested_source:
                continue
            timestamp = entry.get("timestamp")
            try:
                timestamp = int(timestamp) if timestamp is not None else None
            except (TypeError, ValueError):
                timestamp = None
            files.append(
                {
                    "name": entry.get("name"),
                    "path": entry.get("path"),
                    "timestamp": timestamp,
                    "source": inferred_source,
                }
            )

    return {
        "reply_count": len(parsed_replies),
        "replies": parsed_replies,
        "files": files,
    }


def mqtt_file_list_probe(
    client: AnkerMQTTBaseClient,
    source: str | None = "onboard",
    source_value: str | int | None = None,
    timeout: float = 10,
    collect_window: float = 3.0,
) -> dict[str, Any]:
    source_value = mqtt_file_list_source_value(source=source, value=source_value)
    requested_source = "onboard" if source_value == 1 else "usb"
    cmd = {
        "commandType": MqttMsgType.ZZ_MQTT_CMD_FILE_LIST_REQUEST.value,
        "value": source_value,
    }
    result = parse_file_list_replies(
        mqtt_collect_command(client, cmd, timeout=timeout, collect_window=collect_window),
        requested_source=requested_source,
    )
    result["request"] = cmd
    result["source_value"] = source_value
    return result
