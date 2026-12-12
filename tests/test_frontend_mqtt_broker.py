"""The Setup tab's Printer MQTT Broker card (T-08.3-01): what it says for each health report."""

import json

from _frontend_js import module_url, run_module


def _describe(report, index=0):
    script = f"""
import {{ describeMqttBroker }} from {json.dumps(module_url("tabs/setup.js"))};
console.log(JSON.stringify(describeMqttBroker({json.dumps(report)}, {index})));
"""
    return json.loads(run_module(script))


def test_cloud_broker_with_a_talking_printer():
    text = _describe(
        {
            "mqtt_broker": {"mode": "cloud", "host": None, "port": 8789, "ca_cert": None, "error": None},
            "printers": {"0": {"mqtt": "Running", "online": True, "last_message_age_sec": 2.4}},
        }
    )
    assert text == {
        "name": "Anker cloud (by the account's region)",
        "client": "Connected",
        "printer": "Connected (last message 2 s ago)",
        "ok": True,
    }


def test_local_broker_with_a_silent_printer_and_a_setting_problem():
    report = {
        "mqtt_broker": {"mode": "local", "host": "127.0.0.1", "port": 8789, "ca_cert": "/etc/ca.pem", "error": None},
        "printers": {"1": {"mqtt": "Starting", "online": False, "last_message_age_sec": 300}},
    }
    text = _describe(report, 1)
    assert text["name"] == "Local broker (127.0.0.1:8789), CA /etc/ca.pem"
    assert text["client"] == "Not connected (Starting)"
    assert text["printer"] == "Not connected (last message 300 s ago)"
    assert text["ok"] is False
    report["mqtt_broker"]["error"] = "the local broker needs ..."
    assert _describe(report, 1)["client"] == "Not connected: the local broker needs ..."
    assert _describe(report, 0)["printer"] == "Unknown"
    report["printers"]["1"]["last_message_age_sec"] = None
    assert _describe(report, 1)["printer"] == "No message from the printer yet"
