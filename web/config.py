"""Module: config_manager

This module provides utility functions for importing, showing, and handling printer
configuration settings.

Classes:
- ConfigImportError: Raised when there is an error with the config api.

Functions:
- config_show(config): Takes a configuration object as input and returns a string
                    representation of the configuration.
- config_import(login_file, config): Loads the configuration from the API. login_file is a
                                    file object containing the user's login information,
                                    while config is a configuration object.
- config_login(email, password, country, captcha_id, captcha_answer, config):
                                    Loads the login information as well as the
                                    configration from the API.
Returns:
- config_output: A formatted string containing the configuration information.
"""

import json
from typing import Any

import requests

import cli.config
import cli.countrycodes
import cli.model
import cli.util
import libflagship.httpapi
import libflagship.logincache


class ConfigImportError(Exception):
    """
    Raised when there is an error with the config api.
    """

    def __init__(self, *args: object, **kwargs: Any) -> None:
        if "captcha" in kwargs:
            self.captcha = kwargs["captcha"]
            del kwargs["captcha"]
            args = list(args)  # type: ignore[assignment]  # rebinds *args to a list on purpose
            args.append(self.captcha)  # type: ignore[attr-defined]  # a list since the line above
        else:
            self.captcha = None

        super().__init__(*args)


def _redacted(value, empty):
    return f"{value[:10]}...[REDACTED]" if value else empty


def config_show(config: cli.model.Config) -> str:
    """
    Takes a configuration object as input and returns a string representation of the configuration.

    Args:
    - config: A configuration object.

    Returns:
    - config_output: A formatted string containing the configuration information.
    """

    if config.account is None:
        config_output = f"""Account:
  (none)
  upload_rate_mbps: {getattr(config, "upload_rate_mbps", "unset")}

"""
    else:
        config_output = f"""Account:
      user_id:    {_redacted(config.account.user_id, "(not set)")}
      auth_token: {_redacted(config.account.auth_token, "(none: no cloud account)")}
      email:      {config.account.email}
      region:     {config.account.region.upper()}
      country:    {"[REDACTED]" if config.account.country else ""}
      upload_rate_mbps: {getattr(config, "upload_rate_mbps", "unset")}

    """
    config_output += "Printers:\n"
    for i, printer in enumerate(config.printers):
        config_output += f"""\
  printer:   {i}
  id:        {printer.id}
  name:      {printer.name}
  duid:      {printer.p2p_duid}
  sn:        {printer.sn}
  model:     {printer.model}
  created:   {printer.create_time}
  updated:   {printer.update_time}
  ip:        {printer.ip_addr}
  wifi_mac:  {cli.util.pretty_mac(printer.wifi_mac)}
"""
        config_output += "  api_hosts:\n"
        for host in printer.api_hosts:
            config_output += f"     - {host}\n"
        config_output += "  p2p_hosts:\n"
        for host in printer.p2p_hosts:
            config_output += f"     - {host}\n"
    return config_output


# The cloud login and config fetch are the only cloud calls ankerctl makes (T-03.3-03).
_CLOUD_UNREACHABLE = (requests.exceptions.ConnectionError, requests.exceptions.Timeout)
_CLOUD_UNREACHABLE_MESSAGE = (
    f"This {cli.model.CLOUD_REQUIRED}, which cannot be reached. Without it, use Offline / manual "
    "setup or restore a backup; the printer works on the LAN without the cloud."
)


MAX_LOGIN_FILE_BYTES = 8 * 1024 * 1024  # real login.json/leveldb caches are tiny; the generic
# upload size cap (UPLOAD_MAX_MB, default 512MB) exists
# for GCode uploads and is far too permissive here.


def config_import(login_file: Any, config: cli.config.AnkerConfigManager) -> None:
    """
    Loads the configuration from the API. login_file is a file object containing the user's login information,
    while config is a configuration object.

    Args:
    - login_file: A file object containing the user's login information.
    - config: A configuration object.

    Returns:
    - config_output: A formatted string containing the configuration information.
    """
    # get the login data
    raw = login_file.stream.read(MAX_LOGIN_FILE_BYTES + 1)
    if len(raw) > MAX_LOGIN_FILE_BYTES:
        raise ConfigImportError(f"Login file is too large (must be under {MAX_LOGIN_FILE_BYTES // (1024 * 1024)}MB)")

    try:
        cache = libflagship.logincache.load(raw)
    except (json.JSONDecodeError, UnicodeDecodeError, ValueError) as err:
        raise ConfigImportError(f"Failed to parse login file or slicer cache: {err}") from err

    if not isinstance(cache, dict) or "data" not in cache:
        raise ConfigImportError("Invalid login file: missing 'data' field")

    # load remaining configuration items from the server
    try:
        cli.config.import_config_from_server(config, cache["data"], False)
    except _CLOUD_UNREACHABLE:
        raise ConfigImportError(_CLOUD_UNREACHABLE_MESSAGE) from None
    except libflagship.httpapi.APIError as err:
        raise ConfigImportError(
            f"API request failed: {err} (auth token might be expired: try 'ankerctl config login' to refresh)"
        ) from err


def config_login(
    email: str | None,
    password: str,
    country: str | None,
    captcha_id: str | None,
    captcha_answer: str | None,
    config: cli.config.AnkerConfigManager,
) -> None:
    """
    Loads the login information and then the configuration from the API.
    """
    email = (email or "").strip()
    country = (country or "").strip().upper()
    captcha_id = (captcha_id or "").strip()
    captcha_answer = (captcha_answer or "").strip()

    region = libflagship.logincache.guess_region(country)

    try:
        login = cli.config.fetch_config_by_login(email, password, region, False, captcha_id, captcha_answer)
    except _CLOUD_UNREACHABLE:
        raise ConfigImportError(_CLOUD_UNREACHABLE_MESSAGE) from None
    except libflagship.httpapi.APIError as err:
        if err.json and "data" in err.json:
            data = err.json["data"]
            if "captcha_id" in data:
                raise ConfigImportError(str(err), captcha={"id": data["captcha_id"], "img": data["item"]}) from err
        raise ConfigImportError(str(err)) from err
    except Exception as err:
        raise ConfigImportError(f"Login failed: {err}") from err

    try:
        cli.config.import_config_from_server(config, login, False)
    except _CLOUD_UNREACHABLE:
        raise ConfigImportError(_CLOUD_UNREACHABLE_MESSAGE) from None
