"""cli.model.Serialize reads field types from the resolved annotations (QUAL-12).

With postponed annotations (``from __future__ import annotations``, as in this module, and
the default under PEP 649/749 introspection helpers) ``dataclasses.Field.type`` is the string
``"bytes"``, not the class, so comparing it with ``bytes`` silently skipped the hex and
timestamp conversions.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

from cli.model import Printer, Serialize


@dataclass
class _Record(Serialize):
    blob: bytes
    when: datetime
    tags: list[str] = field(default_factory=list)


def test_round_trip_with_string_annotations():
    record = _Record(blob=b"\x01\xff", when=datetime.fromtimestamp(5), tags=["a"])
    data = record.to_dict()
    assert data == {"blob": "01ff", "when": 5.0, "tags": ["a"]}
    assert _Record.from_dict(data) == record
    assert _Record.from_json(record.to_json()) == record


def test_config_models_still_convert():
    printer = Printer.from_dict(
        {
            "id": "x",
            "sn": "SN",
            "name": "n",
            "model": "V8111",
            "create_time": 1,
            "update_time": 2,
            "wifi_mac": "m",
            "ip_addr": "",
            "mqtt_key": "00ff",
            "api_hosts": [],
            "p2p_hosts": [],
            "p2p_duid": "d",
            "p2p_key": "k",
        }
    )
    assert printer.mqtt_key == b"\x00\xff"
    assert printer.create_time == datetime.fromtimestamp(1)
    assert printer.to_dict()["mqtt_key"] == "00ff"
