"""A configuration whose account is None (T-07.6-04 types Config.account as Account | None).

An empty install has no account, and a restored backup may hold printers without one
(cli.backup accepts it). Code that reads the account must say so instead of raising
AttributeError.
"""

import contextlib

import pytest
from test_config_backup import _config

import cli.mqtt
import web.config


class Manager:
    def __init__(self, cfg):
        self.cfg = cfg

    @contextlib.contextmanager
    def open(self):
        yield self.cfg


def _without_account():
    cfg = _config()
    cfg.account = None
    return cfg


def test_config_show_reports_a_missing_account():
    text = web.config.config_show(_without_account())
    assert text.startswith("Account:\n  (none)\n")
    assert "Printers:" in text


def test_mqtt_open_without_an_account_is_a_clear_error():
    with pytest.raises(ValueError, match="no account"):
        cli.mqtt.mqtt_open(Manager(_without_account()), 0, insecure=False)
