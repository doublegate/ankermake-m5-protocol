#!/usr/bin/env python3

import getpass
import json
import logging
import platform
import secrets
import uuid
import webbrowser
from os import environ, path
from typing import BinaryIO

import click
from rich import print  # you need python3
from tqdm import tqdm

import cli.backup
import cli.checkver  # check python version
import cli.config
import cli.countrycodes
import cli.env
import cli.logfmt
import cli.model
import cli.mqtt
import cli.pppp
import cli.util
import libflagship.httpapi
import libflagship.logincache
import libflagship.seccode
from cli.util import patch_gcode_time
from libflagship.mqtt import MqttMsgType
from libflagship.pppp import FileTransfer, P2PCmdType, P2PSubCmdType
from libflagship.ppppapi import FileUploadInfo, PPPPError
from libflagship.util import enhex

log = logging.getLogger("main")


def mqtt_topic_direction(topic: str) -> str:
    if "/device/maker/" in topic:
        return "app->printer"
    if "/phone/maker/" in topic:
        return "printer->app"
    return "unknown"


class Environment:
    """What the CLI group passes to its commands (set up in main())."""

    config: cli.config.AnkerConfigManager
    insecure: bool
    mqtt_ca_cert: str | None
    level: int
    pppp_dump: str | None
    printer_index: int

    def __init__(self) -> None:
        self.mqtt_ca_cert = cli.model.default_mqtt_ca_cert()

    def load_config(self, required: bool = True) -> None:
        with self.config.open() as config:
            if not getattr(config, "printers", False):
                msg = (
                    "No printers found in config. Please upload configuration "
                    "using the webserver or 'ankerctl.py config import'"
                )
                if required:
                    log.critical(msg)
                else:
                    log.warning(msg)

    def upgrade_config_if_needed(self) -> None:
        try:
            with self.config.open():
                pass
        except (KeyError, TypeError):
            log.warning("Outdated found. Attempting to refresh...")
            try:
                cli.config.attempt_config_upgrade(self.config, "default", self.insecure)
            except Exception as E:
                log.critical(f"Failed to refresh config. Please import configuration using 'config import' ({E})")


pass_env = click.make_pass_decorator(Environment)


@click.group(context_settings=dict(help_option_names=["-h", "--help"]))
@click.option(
    "--pppp-dump",
    required=False,
    metavar="<file.log>",
    type=click.Path(),
    help="Enable logging of PPPP data to <file.log>",
)
@click.option("--insecure", "-k", is_flag=True, help="Disable TLS certificate validation")
@click.option(
    "--mqtt-ca-cert",
    envvar=cli.model.MQTT_CA_CERT_ENVVAR,
    type=click.Path(exists=True),
    default=None,
    help="Path to CA certificate for local MQTT broker TLS verification",
)
@click.option("--verbose", "-v", count=True, help="Increase verbosity")
@click.option("--quiet", "-q", count=True, help="Decrease verbosity")
@click.option(
    "--printer",
    "-p",
    type=click.IntRange(min=0),
    default=environ.get("PRINTER_INDEX") or 0,
    help="Select printer number",
)
@click.pass_context
def main(
    ctx: click.Context,
    pppp_dump: str | None,
    insecure: bool,
    mqtt_ca_cert: str | None,
    verbose: int,
    quiet: int,
    printer: int,
) -> None:
    ctx.ensure_object(Environment)
    env = ctx.obj
    levels = {
        -3: logging.CRITICAL,
        -2: logging.ERROR,
        -1: logging.WARNING,
        0: logging.INFO,
        1: logging.DEBUG,
    }
    env.config = cli.config.configmgr()
    env.insecure = insecure
    env.mqtt_ca_cert = mqtt_ca_cert
    env.level = max(-3, min(verbose - quiet, 1))
    env.pppp_dump = pppp_dump

    if env.mqtt_ca_cert is not None:
        environ[cli.model.MQTT_CA_CERT_ENVVAR] = env.mqtt_ca_cert

    import os

    # Set but empty disables file logging (unlike the debug log viewer's lookup in web.runtime).
    log_dir = cli.env.env_str("ANKERCTL_LOG_DIR", "/logs" if os.path.isdir("/logs") else None)
    cli.logfmt.setup_logging(levels[env.level], log_dir=log_dir)

    if insecure:
        import urllib3

        urllib3.disable_warnings()
        log.warning("[Not Verifying Certificates]")
        log.warning("This is insecure and should not be used in production environments.")
        log.warning('It is recommended to run without "-k/--insecure".')

    if ctx.invoked_subcommand not in {"http", "config"}:
        env.upgrade_config_if_needed()

    env.printer_index = printer
    log.debug(f"Using printer [{env.printer_index}]")


@main.group("mqtt", help="Low-level mqtt api access")
@pass_env
def mqtt(env: Environment) -> None:
    env.load_config()


@mqtt.command("monitor")
@click.option(
    "--command-topics",
    is_flag=True,
    help="Also subscribe to app-to-printer command/query topics when broker ACLs permit it.",
)
@click.option(
    "--sniff-topics",
    is_flag=True,
    help="Also subscribe to broad app-to-printer topic wildcards when broker ACLs permit it.",
)
@pass_env
def mqtt_monitor(env: Environment, command_topics: bool, sniff_topics: bool) -> None:
    """
    Connect to mqtt broker, and show low-level events in realtime.
    """

    client = cli.mqtt.mqtt_open(env.config, env.printer_index, env.insecure, env.mqtt_ca_cert)
    if command_topics or sniff_topics:
        extra_topics = client.subscribe_device_topics(wildcard=sniff_topics)
        for topic in extra_topics:
            log.info(f"Extra MQTT subscription requested: {topic}")

    for msg, body in client.fetchloop():
        direction = mqtt_topic_direction(msg.topic)
        log.info(f"TOPIC [{msg.topic}] ({direction})")
        log.debug(enhex(msg.payload[:]))

        for obj in body:
            if not isinstance(obj, dict) or "commandType" not in obj:
                print(f"  {obj}")
                continue

            payload = dict(obj)
            cmdtype = payload.pop("commandType")
            try:
                name = MqttMsgType(cmdtype).name
                if name.startswith("ZZ_MQTT_CMD_"):
                    name = name[len("ZZ_MQTT_CMD_") :].lower()
            except ValueError:  # not a known MqttMsgType
                name = "unknown"
            print(f"  [{cmdtype:4}] {name:20} {payload}")


@mqtt.command("send")
@click.argument("command-type", type=cli.util.EnumType(MqttMsgType), required=True, metavar="<cmd>")
@click.argument("args", type=cli.util.json_key_value, nargs=-1, metavar="[key=value] ...")
@click.option("--force", "-f", default=False, is_flag=True, help="Allow dangerous commands")
@pass_env
def mqtt_send(
    env: Environment, command_type: MqttMsgType, args: tuple[tuple[str, int | float | str], ...], force: bool
) -> None:
    """
    Send raw command to printer via mqtt.

    BEWARE: This is intended for developers and experts only. Sending a
    malformed command can crash your printer, or have other unintended side
    effects.

    To see a list of known command types, run this command without arguments.
    """

    cmd = {
        "commandType": command_type,
        **{key: value for (key, value) in args},
    }

    if not force:
        if command_type == MqttMsgType.ZZ_MQTT_CMD_RECOVER_FACTORY.value:
            log.fatal("Refusing to perform factory reset (override with --force)")
            raise SystemExit(1)

        if command_type == MqttMsgType.ZZ_MQTT_CMD_DEVICE_NAME_SET and not cmd.get("devName"):
            log.fatal("Sending DEVICE_NAME_SET without devName=<name> will crash printer (override with --force)")
            raise SystemExit(1)

    client = cli.mqtt.mqtt_open(env.config, env.printer_index, env.insecure, env.mqtt_ca_cert)
    cli.mqtt.mqtt_command(client, cmd)


@mqtt.command("file-list-probe")
@click.option(
    "--source",
    type=click.Choice(["onboard", "usb"]),
    default="onboard",
    show_default=True,
    help="Storage source to probe when --value is not provided.",
)
@click.option(
    "--value",
    "source_value",
    type=int,
    default=None,
    help=(
        "Raw value for ZZ_MQTT_CMD_FILE_LIST_REQUEST. value=1 probes printer storage; "
        "any non-1 value probes alternate storage such as USB/thumb drive."
    ),
)
@click.option(
    "--timeout",
    "-t",
    type=float,
    default=10.0,
    show_default=True,
    help="Seconds to wait for the first response.",
)
@click.option(
    "--window",
    "-w",
    type=float,
    default=3.0,
    show_default=True,
    help="Seconds to keep collecting after the first response.",
)
@pass_env
def mqtt_file_list_probe(
    env: Environment, source: str, source_value: int | None, timeout: float, window: float
) -> None:
    """
    Probe the printer's storage file-list command (0x03f1).

    This is a discovery tool for learning which reply payload the printer uses
    for on-board storage (value=1) versus alternate storage such as USB/thumb
    drives (value!=1).
    """

    source_value = cli.mqtt.mqtt_file_list_source_value(source=source, value=source_value)

    storage_label = "printer/onboard" if source_value == 1 else "usb/thumb drive candidate"

    click.echo(
        f"Probing file list with value={source_value} ({storage_label}); "
        f"collecting replies for up to {timeout:.1f}s + {window:.1f}s window."
    )

    client = cli.mqtt.mqtt_open(env.config, env.printer_index, env.insecure, env.mqtt_ca_cert)
    result = cli.mqtt.mqtt_file_list_probe(
        client,
        source=source,
        source_value=source_value,
        timeout=timeout,
        collect_window=window,
    )

    if not result["replies"]:
        log.error("No response from printer")
        raise SystemExit(1)

    click.echo(cli.util.pretty_json(result))


@mqtt.command("rename-printer")
@click.argument("newname", type=str, required=True, metavar="<newname>")
@pass_env
def mqtt_rename_printer(env: Environment, newname: str) -> None:
    """
    Set a new nickname for your printer
    """

    if not newname.strip():
        log.fatal("Printer name cannot be empty")
        raise SystemExit(1)

    client = cli.mqtt.mqtt_open(env.config, env.printer_index, env.insecure, env.mqtt_ca_cert)

    cmd = {"commandType": MqttMsgType.ZZ_MQTT_CMD_DEVICE_NAME_SET, "devName": newname}

    cli.mqtt.mqtt_command(client, cmd)


@mqtt.command("gcode-dump")
@click.argument("gcode", required=True)
@click.option("--window", "-w", default=3.0, show_default=True, help="Seconds to keep collecting after first response")
@click.option(
    "--drain",
    "-d",
    default=0,
    show_default=True,
    help="After main response, send this many M114 drain probes to read "
    "accumulated ring-buffer output. Useful for long commands like "
    "M503 when no print is running.",
)
@pass_env
def mqtt_gcode_dump(env: Environment, gcode: str, window: float, drain: int) -> None:
    """
    Send a GCode command and collect ALL ring-buffer output.

    The printer's 328-byte ring buffer accumulates GCode output. This command
    reads the initial response, then optionally sends drain probes (M114) to
    read any remaining buffered output from long commands like M503 or M420 V.

    Examples:

      ankerctl.py mqtt gcode-dump M503 --drain 5

      ankerctl.py mqtt gcode-dump "M420 V" --drain 3
    """
    client = cli.mqtt.mqtt_open(env.config, env.printer_index, env.insecure, env.mqtt_ca_cert)

    all_data = []

    # Main command
    msgs = cli.mqtt.mqtt_gcode_dump(client, gcode, collect_window=window)
    if not msgs:
        log.error("No response from printer")
        raise SystemExit(1)
    for m in msgs:
        all_data.append(m.get("resData", ""))

    # Drain probes — each M114 flushes the current ring-buffer snapshot
    import time

    for probe_num in range(drain):
        time.sleep(0.3)
        probe_msgs = cli.mqtt.mqtt_gcode_dump(client, "M114", collect_window=1.0)
        if not probe_msgs:
            break
        chunk = probe_msgs[0].get("resData", "")
        all_data.append(chunk)
        # Stop draining once ring buffer is stable (same position twice)
        ringbuf_pos = probe_msgs[0].get("resLen", 0)
        if probe_num > 0 and ringbuf_pos <= 64 and "echo:" not in chunk and "z1:" not in chunk:
            break

    full_output = "".join(all_data)
    total_bytes = len(full_output)
    click.echo(f"[{len(all_data)} chunk(s), {total_bytes} bytes total]\n")
    click.echo(full_output)


@mqtt.command("gcode")
@pass_env
def mqtt_gcode(env: Environment) -> None:
    """
    Interactive gcode command line. Send gcode command to the printer, and print the
    response.

    Press Ctrl-C to exit. (or Ctrl-D to close connection, except on Windows)
    """
    client = cli.mqtt.mqtt_open(env.config, env.printer_index, env.insecure, env.mqtt_ca_cert)

    while True:
        gcode = click.prompt("gcode", prompt_suffix="> ")

        if not gcode:
            break

        cmd = {
            "commandType": MqttMsgType.ZZ_MQTT_CMD_GCODE_COMMAND.value,
            "cmdData": gcode,
            "cmdLen": len(gcode),
        }

        client.command(cmd)
        msg = client.await_response(MqttMsgType.ZZ_MQTT_CMD_GCODE_COMMAND)
        if msg:
            click.echo(msg["resData"])
        else:
            log.error("No response from printer")


@main.group("pppp", help="Low-level pppp api access")
def pppp() -> None:
    pass


@pppp.command("lan-search")
@pass_env
def pppp_lan_search(env: Environment) -> None:
    """
    Attempt to find available printers on local LAN.

    Works by broadcasting a LAN_SEARCH packet, and waiting for a reply.
    """
    env.load_config(required=False)
    discovered = cli.pppp.lan_search(env.config, timeout=1.0, dumpfile=env.pppp_dump)
    for result in discovered:
        suffix = " [saved to default.json]" if result["persisted"] else ""
        log.info(f"Printer [{result['duid']}] is online at {result['ip_addr']}{suffix}")

    if not discovered:
        log.error("No printers responded within timeout. Are you connected to the same network as the printer?")


@pppp.command("print-file")
@click.argument("file", required=True, type=click.File("rb"), metavar="<file>")
@click.option("--no-act", "-n", is_flag=True, help="Test upload only (do not print)")
@click.option(
    "--upload-rate-mbps", type=int, default=None, help="Upload rate limit in Mbps (choices: 5, 10, 25, 50, 100)"
)
@pass_env
def pppp_print_file(env: Environment, file: BinaryIO, no_act: bool, upload_rate_mbps: int | None) -> None:
    """
    Transfer print job to printer, and start printing.

    The --no-act flag performs the upload, but will not make the printer start
    executing the print job. NOTE: the printer only ever stores ONE uploaded
    file, so anytime a file is uploaded, the old one is deleted.
    """
    env.load_config()

    user_id = "-"
    with env.config.open() as cfg:
        rate_limit_mbps = cli.util.resolve_upload_rate_mbps(cfg, override=upload_rate_mbps)
        if cfg and cfg.account and cfg.account.user_id:
            user_id = cfg.account.user_id

    data = patch_gcode_time(file.read())
    file_uuid = uuid.uuid4().hex.upper()
    fui = FileUploadInfo.from_data(data, file.name, user_name="ankerctl", user_id=user_id, machine_id=file_uuid)
    log.info(f"Going to upload {fui.size} bytes as {fui.name!r}")
    log.info(f"Using upload rate limit: {rate_limit_mbps} Mbps")
    api = cli.pppp.pppp_open(env.config, env.printer_index, dumpfile=env.pppp_dump)
    try:
        cli.pppp.pppp_send_file(api, fui, data, rate_limit_mbps=rate_limit_mbps)
        if no_act:
            log.info("File upload complete")
        else:
            log.info("File upload complete. Requesting print start of job.")
            api.aabb_request(b"", frametype=FileTransfer.END, timeout=15.0)
    except (PPPPError, TimeoutError) as E:
        log.error(f"Could not send print job: {E}")
    else:
        if not no_act:
            log.info("Successfully sent print job")
    finally:
        api.stop()


@pppp.command("capture-video")
@click.argument("file", required=True, type=click.File("wb"), metavar="<output.h264>")
@click.option(
    "--max-size", "-m", required=True, type=cli.util.FileSizeType(), help="Stop capture at this size (kb, mb, gb, etc)"
)
@pass_env
def pppp_capture_video(env: Environment, file: BinaryIO, max_size: int) -> None:
    """
    Capture video stream from printer camera.

    The output is in h264 ES (Elementary Stream) format. It can be played with
    "ffplay" from the ffmpeg program suite.
    """
    env.load_config()
    api = cli.pppp.pppp_open(env.config, env.printer_index, dumpfile=env.pppp_dump)

    size = 0
    try:
        cmd = {"commandType": P2PSubCmdType.START_LIVE, "data": {"encryptkey": "x", "accountId": "y"}}
        api.send_xzyh(json.dumps(cmd).encode(), cmd=P2PCmdType.P2P_JSON_CMD, timeout=5.0)
        with tqdm(unit="b", total=max_size, unit_scale=True, unit_divisor=1024) as bar:
            while True:
                d = api.recv_xzyh(chan=1)
                if d is None:  # only with a timeout; this call waits for data
                    continue
                size += len(d.data)
                file.write(d.data)
                bar.set_postfix(size=cli.util.pretty_size(size), refresh=False)
                bar.update(len(d.data))
                if size >= max_size:
                    break
    finally:
        try:
            cmd = {"commandType": P2PSubCmdType.CLOSE_LIVE}
            api.send_xzyh(json.dumps(cmd).encode(), cmd=P2PCmdType.P2P_JSON_CMD, timeout=5.0)
        finally:
            api.stop()

    log.info(f"Successfully captured {cli.util.pretty_size(size)} video stream into {file.name}")


@main.group("http", help="Low-level http api access")
def http() -> None:
    pass


@http.command("calc-check-code")
@click.argument("duid", required=True)
@click.argument("mac", required=True)
def http_calc_check_code(duid: str, mac: str) -> None:
    """
    Calculate printer 'check code' for http api version 1

    duid: Printer serial number (looks like EUPRAKM-012345-ABCDEF)

    mac: Printer mac address (looks like 11:22:33:44:55:66)
    """

    check_code = libflagship.seccode.calc_check_code(duid, mac.replace(":", ""))
    print(f"check_code: {check_code}")


@http.command("calc-sec-code")
@click.argument("duid", required=True)
@click.argument("mac", required=True)
def http_calc_sec_code(duid: str, mac: str) -> None:
    """
    Calculate printer 'security code' for http api version 2

    duid: Printer serial number (looks like EUPRAKM-012345-ABCDEF)

    mac: Printer mac address (looks like 11:22:33:44:55:66)
    """

    sec_ts, sec_code = libflagship.seccode.create_check_code_v1(duid.encode(), mac.replace(":", "").encode())
    print(f"sec_ts:   {sec_ts}")
    print(f"sec_code: {sec_code}")


def _find_login_file() -> BinaryIO | None:
    """Auto-detect login cache from default install locations."""
    import os

    useros = platform.system()

    darfileloc = path.expanduser("~/Library/Application Support/AnkerMake/AnkerMake_64bit_fp/login.json")
    winfilelocs = []

    leveldb_dir = path.expandvars(r"%LOCALAPPDATA%\eufyMake Studio Profile\EBWebView\Default\Local Storage\leveldb")
    if path.isdir(leveldb_dir):
        for name in sorted(os.listdir(leveldb_dir), reverse=True):
            if name.lower().endswith((".ldb", ".log")):
                winfilelocs.append(path.join(leveldb_dir, name))

    winfilelocs.extend(
        [
            path.expandvars(r"%APPDATA%\eufyMake Studio Profile\cache\offline\user_info"),
            path.expandvars(r"%LOCALAPPDATA%\Ankermake\AnkerMake_64bit_fp\login.json"),
            path.expandvars(r"%LOCALAPPDATA%\Ankermake\login.json"),
        ]
    )

    try:
        if useros == "Darwin":
            return open(darfileloc, "rb")
        elif useros == "Windows":
            for winfileloc in winfilelocs:
                if path.isfile(winfileloc):
                    try:
                        with open(winfileloc, "rb") as probe:
                            if winfileloc.lower().endswith(
                                (".ldb", ".log")
                            ) and not libflagship.logincache.has_webview_session_marker(probe.read()):
                                continue
                    except OSError:
                        continue
                    return open(winfileloc, "rb")
            raise FileNotFoundError
        else:
            log.critical("This platform does not support autodetection. Please specify file location")
    except FileNotFoundError:
        log.critical(
            "Failed to auto-detect slicer login cache. "
            "Make sure eufyMake Studio is open and signed in, or specify the file manually."
        )

    return None


@main.group("config", help="View and update configuration")
@click.pass_context
def config(ctx: click.Context) -> None:
    if ctx.invoked_subcommand in {"import", "decode", "set-password", "remove-password", "login", "export", "manual"}:
        return

    env = ctx.obj
    env.upgrade_config_if_needed()


@config.command("decode")
@click.argument("fd", required=False, type=click.File("rb"), metavar="path/to/login.json")
@click.option("--show-secrets", is_flag=True, help="Print full auth_token/user_id instead of redacting them")
@pass_env
def config_decode(env: Environment, fd: BinaryIO | None, show_secrets: bool) -> None:
    """
    Decode a `login.json` file and print its contents.
    """

    if fd is None:
        fd = _find_login_file()
        if fd is None:
            raise SystemExit(1)  # _find_login_file() already logged why

    log.info("Loading file..")

    cache = libflagship.logincache.load(fd.read())["data"]
    if not show_secrets:
        cache = dict(cache)
        for key in ("auth_token", "user_id"):
            value = cache.get(key)
            if value:
                cache[key] = f"{value[:10]}...<REDACTED>"
    print(json.dumps(cache, indent=4))


@config.command("import")
@click.argument("fd", required=False, type=click.File("rb"), metavar="path/to/login.json")
@click.option(
    "--input",
    "-i",
    "backup_file",
    type=click.File("rb"),
    default=None,
    help="Restore a 'config export' archive instead (no cloud call)",
)
@click.option("--yes", "-y", is_flag=True, help="With --input: replace an existing configuration without asking")
@pass_env
def config_import(env: Environment, fd: BinaryIO | None, backup_file: BinaryIO | None, yes: bool) -> None:
    """
    Import printer and account information from login.json or slicer cache

    When run without filename, attempt to auto-detect the slicer login cache in
    the default install location.

    With --input, restore a backup made by 'config export' instead: no cloud call is made.
    An existing configuration is replaced only after confirmation, and is kept first as an
    archive in the config directory's backups/ folder.
    """

    if backup_file is not None:
        if fd is not None:
            raise click.UsageError("Give either a login file or --input, not both")
        _config_restore(env, backup_file, yes)
        return

    if fd is None:
        fd = _find_login_file()
        if fd is None:
            raise SystemExit(1)  # _find_login_file() already logged why

    log.info("Loading cache..")

    # load the login configuration from the provided file
    cache = libflagship.logincache.load(fd.read())["data"]

    # import the remaining configuration from the server
    cli.config.import_config_from_server(env.config, cache, env.insecure)

    log.info("Finished import")


def _backup_passphrase(confirm: bool) -> str:
    """Passphrase from ANKERCTL_BACKUP_PASSPHRASE, else a hidden prompt (never a CLI argument)."""
    passphrase = environ.get(cli.backup.PASSPHRASE_ENVVAR)
    if passphrase:
        return passphrase
    return click.prompt("Backup passphrase", hide_input=True, confirmation_prompt=confirm)


@config.command("export")
@click.option(
    "--output",
    "-o",
    required=True,
    type=click.Path(dir_okay=False, writable=True),
    help="Archive to create (refuses to overwrite an existing file)",
)
@click.option(
    "--encrypt", is_flag=True, help=f"Encrypt with a passphrase (prompted, or from ${cli.backup.PASSPHRASE_ENVVAR})"
)
@pass_env
def config_export(env: Environment, output: str, encrypt: bool) -> None:
    """
    Back up the configuration, print history and filament profiles to one archive.

    The archive holds the printer keys the AnkerMake cloud issued; with it, 'config import
    --input' restores a working setup without any cloud call. The databases are copied with
    SQLite's online backup API, so exporting while the web server runs is safe. The file is
    created with mode 0600. Without --encrypt the keys are stored in clear: keep the file safe.
    """
    passphrase = _backup_passphrase(confirm=True) if encrypt else None
    try:
        summary = cli.backup.export_backup(env.config.config_root, output, passphrase=passphrase)
    except cli.backup.BackupError as err:
        raise click.ClickException(str(err)) from err
    log.info(
        f"Exported {', '.join(summary['files'])} to {output} "
        f"({'encrypted' if summary['encrypted'] else 'NOT encrypted: it contains the printer keys'})"
    )


def _config_restore(env: Environment, backup_file: BinaryIO, yes: bool) -> None:
    blob = backup_file.read(cli.backup.MAX_ARCHIVE_BYTES + 1)
    passphrase = _backup_passphrase(confirm=False) if cli.backup.is_encrypted(blob) else None
    exists = env.config.config_path("default").exists()
    if exists and not yes:
        click.confirm("Replace the current configuration? It is kept as an archive in backups/ first", abort=True)
    try:
        summary = cli.backup.restore(env.config, blob, passphrase=passphrase, overwrite=exists)
    except cli.backup.BackupError as err:
        raise click.ClickException(str(err)) from err
    if summary["previous_backup"]:
        log.info(f"Previous configuration saved to {summary['previous_backup']}")
    log.info(
        f"Restored {', '.join(summary['files'])} with {summary['printers']} printer(s). "
        "Restart the web server (or use Setup -> Reload Services) to use it."
    )
    if summary.get("app_keys_notice"):
        # Logged at WARNING by the restore as well; repeated here with what to do next.
        log.info("OctoPrint application keys restored: restart ankerctl for them to take effect.")


@config.command("manual")
@click.option("--sn", required=True, help="Printer serial number")
@click.option("--p2p-duid", "p2p_duid", required=True, metavar="PREFIX-123456-CHECK", help="PPPP device ID")
@click.option(
    "--ip",
    "ip_addr",
    default="",
    metavar="ADDR",
    help="Printer LAN IPv4 address (optional: 'pppp lan-search' finds it)",
)
@click.option(
    "--region",
    default="us",
    type=click.Choice(["us", "eu"], case_sensitive=False),
    show_default=True,
    help="Selects Anker's MQTT broker host",
)
@click.option("--model", default="M5", type=click.Choice(["M5", "M5C"], case_sensitive=False), show_default=True)
@click.option("--name", default="", help="Display name (default: the model name)")
@click.option(
    "--mqtt-key",
    "mqtt_key",
    prompt="MQTT key (hex)",
    hide_input=True,
    help="MQTT key as hex; prompted for (hidden) when omitted",
)
@click.option(
    "--p2p-key",
    "p2p_key",
    prompt="PPPP key",
    hide_input=True,
    help="PPPP (DSK) key, needed for the camera; prompted for (hidden) when omitted",
)
@click.option(
    "--user-id",
    "user_id",
    prompt="Account user ID (optional)",
    default="",
    show_default=False,
    hide_input=True,
    help="Needed for the camera and Anker's MQTT broker",
)
@click.option(
    "--email", prompt="Account email (optional)", default="", show_default=False, help="MQTT password on Anker's broker"
)
@click.option("--yes", "-y", is_flag=True, help="Replace an existing configuration without asking")
@pass_env
def config_manual(
    env: Environment,
    sn: str,
    p2p_duid: str,
    ip_addr: str,
    region: str,
    model: str,
    name: str,
    mqtt_key: str,
    p2p_key: str,
    user_id: str,
    email: str,
    yes: bool,
) -> None:
    """
    Create the configuration from values you hold, with no AnkerMake cloud call.

    For a printer whose keys you have (from a backup or an earlier 'config show'/export) when
    the cloud login is unavailable. The secrets are prompted for with hidden input; avoid
    passing them as options, which leaves them in shell history. An existing configuration is
    replaced only after confirmation and is first saved to backups/ in the config directory.
    """
    try:
        cfg = cli.config.build_manual_config(
            sn=sn,
            mqtt_key=mqtt_key,
            p2p_duid=p2p_duid,
            p2p_key=p2p_key,
            ip_addr=ip_addr,
            user_id=user_id,
            email=email,
            region=region,
            name=name,
            model=model,
        )
    except cli.config.ManualConfigError as err:
        raise click.ClickException(f"Invalid {err}") from err
    exists = env.config.config_path("default").exists()
    if exists and not yes:
        click.confirm("Replace the current configuration? It is kept as an archive in backups/ first", abort=True)
    try:
        previous = cli.config.save_manual_config(env.config, cfg, overwrite=exists)
    except cli.backup.BackupError as err:
        raise click.ClickException(str(err)) from err
    if previous:
        log.info(f"Previous configuration saved to {previous}")
    if not user_id:
        log.warning(
            "No account user ID: live video will not start, and Anker's MQTT broker will "
            "refuse the connection (a local broker accepts it)."
        )
    log.info(f"Saved manual configuration for printer [{cfg.printers[0].sn}] (no cloud account)")


@config.command("login")
@click.argument("country", required=False, metavar="[COUNTRY (2 letter code)]")
@click.argument("email", required=False)
@click.argument("password", required=False)
@pass_env
def config_login(env: Environment, country: str | None, email: str | None, password: str | None) -> None:
    """
    Fetch configuration by logging in with provided credentials.
    """
    try:
        with env.config.open() as cfg:
            if cfg.account:
                if country is None and cfg.account.country:
                    country = cfg.account.country
                    log.info(f"Country: {country.upper()}")
                if email is None:
                    email = cfg.account.email
                    log.info(f"Email address: {email}")
    except KeyError:
        pass

    if email is None:
        email = input("Please enter your email address: ").strip()

    if password is None:
        password = getpass.getpass("Please enter your password: ")
    else:
        log.warning(
            "Passing the password as a command-line argument exposes it in your "
            "shell history and to other local users via 'ps'. Omit it to be "
            "prompted securely instead."
        )

    if country:
        country = country.upper()
    while not cli.countrycodes.code_to_country(country):
        country = input("Please enter your country (2 digit code): ").strip().upper()

    region = libflagship.logincache.guess_region(country)
    login = None
    tries = 3
    captcha = {"id": None, "answer": None}
    last_error = None
    while not login and tries > 0:
        tries -= 1
        try:
            login = cli.config.fetch_config_by_login(
                email,
                password,
                region,
                env.insecure,
                captcha_id=captcha["id"],
                captcha_answer=captcha["answer"],
            )
            break
        except libflagship.httpapi.APIError as E:
            # Python unbinds E when the except block ends; keep the message.
            last_error = E
            if E.json and "data" in E.json:
                data = E.json["data"]
                if "captcha_id" in data:
                    captcha = {"id": data["captcha_id"], "img": data["item"]}

        if captcha["id"]:
            log.warning("Login requires solving a captcha")
            if webbrowser.open(captcha["img"], new=2):
                captcha["answer"] = input("Please enter the captcha answer: ").strip()
            else:
                log.critical("Cannot open webbrowser for displaying captcha, aborting.")
                tries = 0
        else:
            log.critical(f"Unknown login error: {last_error}")
            tries = 0

    if login:
        log.info("Login successful, importing configuration from server..")
        cli.config.import_config_from_server(env.config, login, env.insecure)
        log.info("Finished import")


@config.command("show")
@pass_env
def config_show(env: Environment) -> None:
    """Show current config"""

    log.info(f"Loading config from {env.config.config_path('default')}")
    print()

    # read config from json file named `ankerctl/default.json`
    with env.config.open() as cfg:
        if not cfg or cfg.account is None:  # a Config is false without an account
            log.error("No printers configured. Run 'config import' to populate.")
            return

        log.info("Account:")
        print(f"    user_id:    {(cfg.account.user_id[:10] + '...<REDACTED>') if cfg.account.user_id else '(not set)'}")
        print(f"    auth_token: {'<REDACTED>' if cfg.account.auth_token else '(none: no cloud account)'}")
        print(f"    email:      {cfg.account.email}")
        print(f"    region:     {cfg.account.region.upper()}")
        print(f"    country:    {'<REDACTED>' if cfg.account.country else ''}")
        print(f"    upload_rate_mbps: {getattr(cfg, 'upload_rate_mbps', 'unset')}")
        print()

        log.info("Printers:")
        # Sort the list of printers by printer.id
        for i, p in enumerate(cfg.printers):
            print(f"    printer:   {i}")
            print(f"    id:        {p.id}")
            print(f"    name:      {p.name}")
            print(f"    duid:      {p.p2p_duid}")  # Printer Serial Number
            print(f"    sn:        {p.sn}")
            print(f"    model:     {p.model}")
            print(f"    created:   {p.create_time}")
            print(f"    updated:   {p.update_time}")
            print(f"    ip:        {p.ip_addr}")
            print(f"    wifi_mac:  {cli.util.pretty_mac(p.wifi_mac)}")
            print(f"    api_hosts: {', '.join(p.api_hosts)}")
            print(f"    p2p_hosts: {', '.join(p.p2p_hosts)}")
            print()


@config.command("set-password")
@click.argument("key", required=False)
@pass_env
def config_set_password(env: Environment, key: str | None) -> None:
    """
    Set an API key for web server authentication.

    If no KEY is given, a random one is generated.
    The key acts as an OctoPrint-compatible X-Api-Key.
    Allowed characters: [a-zA-Z0-9_-], minimum 16 characters.
    """
    if key is None:
        key = secrets.token_hex(16)
    else:
        ok, err = cli.config.validate_api_key(key)
        if not ok:
            log.critical(err)
            raise SystemExit(1)

    env.config.set_api_key(key)
    click.echo(f"API key: {key}")
    log.info("Use this key as X-Api-Key header in your slicer,")
    log.info("or pass it as ?apikey= URL parameter in your browser.")


@config.command("remove-password")
@pass_env
def config_remove_password(env: Environment) -> None:
    """
    Remove the API key and disable authentication.
    """
    env.config.remove_api_key()
    log.info("API key removed. Authentication disabled.")


# The --server choices; web/server.py's SERVER_CHOICES (kept here so `--help` does not import web).
WEB_SERVER_CHOICES = ("auto", "gunicorn", "werkzeug")


@main.group("webserver", help="Built-in webserver support")
@pass_env
def webserver(env: Environment) -> None:
    env.load_config(False)


@webserver.command("run", help="Run ankerctl webserver")
@click.option("--host", default="127.0.0.1", envvar="FLASK_HOST", help="Network interface to bind to")
@click.option("--port", default=4470, envvar="FLASK_PORT", help="Port to bind to")
@click.option(
    "--server",
    type=click.Choice(WEB_SERVER_CHOICES, case_sensitive=False),
    default="auto",
    show_default=True,
    envvar="ANKERCTL_WEB_SERVER",
    help="HTTP server: gunicorn (production), werkzeug (Flask's development server), "
    "or auto (gunicorn where installed, except on Windows)",
)
@click.option(
    "--threads",
    type=click.IntRange(min=8, max=512),
    default=None,
    envvar="ANKERCTL_WEB_THREADS",
    help="gunicorn request threads; each websocket or camera stream holds one [default: 32]",
)
@pass_env
def webserver_run(env: Environment, host: str, port: int, server: str, threads: int | None) -> None:
    import web
    from web import server as web_server

    try:
        chosen = web_server.resolve_server(server)
    except ValueError as exc:
        raise click.BadParameter(str(exc), param_hint="--server") from exc
    if chosen == "werkzeug" and server.lower() == "auto":
        log.info("gunicorn is not available here: running Flask's development server")

    kwargs = {
        "pppp_dump": env.pppp_dump,
    }
    if env.mqtt_ca_cert is not None:
        kwargs["mqtt_ca_cert"] = env.mqtt_ca_cert

    web.webserver(
        env.config,
        env.printer_index,
        host,
        port,
        env.insecure,
        server=chosen,
        threads=threads,
        **kwargs,
    )


if __name__ == "__main__":
    main()
