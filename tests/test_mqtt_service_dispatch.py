"""MqttQueue fed with encrypted printer packets through the real MQTT client.

The broker from test_mqtt_client_roundtrip delivers packets encrypted with the printer key;
AnkerMQTTBaseClient decrypts them and MqttQueue.worker_run() dispatches them, so the whole path
from the bytes on the wire to the service state and its subscribers is the production code
(T-06.4-01, ARCH-05).
"""

import threading
import time

import pytest
import test_mqttqueue_service as service_fixtures
from test_mqtt_client_roundtrip import KEY, SN, LoopbackBroker, _decode, _printer_packet

from libflagship.mqtt import MqttMsgType
from libflagship.mqttapi import AnkerMQTTBaseClient

NOTICE = f"/phone/maker/{SN}/notice"
QUERY_REPLY = f"/phone/maker/{SN}/query/reply"


def _service(broker):
    # the field set an MqttQueue has after worker_init(), without its threads or databases
    for name in ("ha_updates", "history_calls", "timelapse_calls", "events"):
        setattr(service_fixtures, name, [])
    queue = service_fixtures._queue()
    queue.handlers = []
    queue._handlers_lock = threading.Lock()
    queue._handlers_snapshot = ()
    queue._handlers_dirty = False
    queue._print_state_event = threading.Event()
    queue._connection_started_at = time.time()
    queue._last_query = time.time()
    queue._silent_reconnect_count = 0
    queue.client = AnkerMQTTBaseClient(SN, broker, KEY)
    return queue


def _subscribe(queue):
    seen = []
    queue.handlers.append(seen.append)
    queue._handlers_dirty = True
    return seen


@pytest.fixture
def running():
    """Run worker_run() in a thread, the way the service loop does, until the test ends."""
    stop = threading.Event()
    threads = []

    def start(queue):
        def loop():
            while not stop.is_set():
                queue.worker_run(timeout=0.01)
                time.sleep(0.005)

        thread = threading.Thread(target=loop, daemon=True)
        thread.start()
        threads.append(thread)

    yield start
    stop.set()
    for thread in threads:
        thread.join(2)


def test_encrypted_packets_reach_the_state_the_subscribers_and_home_assistant():
    broker = LoopbackBroker()
    queue = _service(broker)
    seen = _subscribe(queue)
    temps = {"commandType": MqttMsgType.ZZ_MQTT_CMD_NOZZLE_TEMP.value, "currentTemp": 21500, "targetTemp": 22000}
    z_offset = {"commandType": MqttMsgType.ZZ_MQTT_CMD_Z_AXIS_RECOUP.value, "value": 13}
    broker.inbox.extend([(NOTICE, _printer_packet(temps)), (NOTICE, _printer_packet([z_offset]))])

    queue.worker_run(timeout=0)

    assert seen == [temps, z_offset]
    assert (queue.nozzle_temp, queue.nozzle_temp_target) == (215, 220)
    assert (queue.z_offset_steps, queue.z_offset_mm) == (13, 0.13)
    assert queue.get_z_offset_state()["available"] is True
    assert {"mqtt_connected": True} in service_fixtures.ha_updates
    assert queue._print_state_event.is_set()
    assert queue.last_message_time > 0


def test_the_gcode_header_layer_count_replaces_the_printers():
    broker = LoopbackBroker()
    queue = _service(broker)
    seen = _subscribe(queue)
    queue.set_gcode_layer_count(120)
    layer = {"commandType": MqttMsgType.ZZ_MQTT_CMD_MODEL_LAYER.value, "total_layer": 99, "real_print_layer": 5}
    broker.inbox.append((NOTICE, _printer_packet(layer)))

    queue.worker_run(timeout=0)

    assert seen == [dict(layer, total_layer=120)]


def test_an_idle_service_asks_the_printer_for_its_status():
    broker = LoopbackBroker()
    queue = _service(broker)
    queue._last_query = 0

    queue.worker_run(timeout=0)

    ((topic, payload),) = broker.published
    assert topic == f"/device/maker/{SN}/query"
    assert _decode(payload)[1] == {"commandType": MqttMsgType.ZZ_MQTT_CMD_APP_QUERY_STATUS.value, "value": 0}


class ZOffsetPrinter:
    """Answers each status query with its current Z offset; a command sets a new one."""

    def __init__(self, steps):
        self.steps = steps

    def __call__(self, topic, payload):
        _msg, body = _decode(payload)
        if topic.endswith("/command"):
            self.steps = body["value"]
            return []
        reply = {"commandType": MqttMsgType.ZZ_MQTT_CMD_Z_AXIS_RECOUP.value, "value": self.steps}
        return [[(QUERY_REPLY, _printer_packet(reply))]]


def test_refreshing_the_z_offset_waits_for_the_printers_answer(running):
    queue = _service(LoopbackBroker(printer=ZOffsetPrinter(steps=-25)))
    running(queue)

    state = queue.refresh_z_offset(timeout=5)

    assert (state["steps"], state["mm"], state["source"]) == (-25, -0.25, "live")
    assert state["seq"] >= 1


def test_a_new_z_offset_is_confirmed_by_the_printer(running):
    printer = ZOffsetPrinter(steps=10)
    queue = _service(LoopbackBroker(printer=printer))
    running(queue)

    queue.client.command({"commandType": MqttMsgType.ZZ_MQTT_CMD_Z_AXIS_RECOUP.value, "value": 30})
    state = queue.wait_for_z_offset_target(30, timeout=5)

    assert (state["steps"], state["source"]) == (30, "confirmed")


def test_waiting_for_a_z_offset_asks_the_printer_at_once(running):
    # T-07.6-03: the first status query went out only after a 0.5 s wait slice, so a printer
    # that had already applied the offset was confirmed half a second late.
    broker = LoopbackBroker(printer=ZOffsetPrinter(steps=30))
    queue = _service(broker)
    running(queue)

    started = time.monotonic()
    state = queue.wait_for_z_offset_target(30, timeout=5)
    elapsed = time.monotonic() - started

    assert (state["steps"], state["source"]) == (30, "confirmed")
    assert elapsed < 0.4, f"confirmed after {elapsed:.2f} s"


def test_a_z_offset_already_confirmed_sends_no_query():
    broker = LoopbackBroker()
    queue = _service(broker)
    broker.inbox.append(
        (NOTICE, _printer_packet({"commandType": MqttMsgType.ZZ_MQTT_CMD_Z_AXIS_RECOUP.value, "value": 30}))
    )
    queue.worker_run(timeout=0)
    broker.published.clear()

    state = queue.wait_for_z_offset_target(30, timeout=5)

    assert state["source"] == "confirmed"
    assert broker.published == []


def test_a_z_offset_the_printer_never_reports_times_out_with_the_last_value(running):
    queue = _service(LoopbackBroker(printer=ZOffsetPrinter(steps=10)))
    running(queue)
    queue.refresh_z_offset(timeout=5)

    with pytest.raises(TimeoutError, match=r"confirm 0\.30 mm \(last seen: 0\.10 mm / 10 steps\)"):
        queue.wait_for_z_offset_target(30, timeout=0.3)


def test_waiting_for_a_z_offset_that_never_arrives_times_out():
    queue = _service(LoopbackBroker())

    with pytest.raises(TimeoutError, match="Z-offset update"):
        queue.wait_for_z_offset_update(timeout=0.05)

    with pytest.raises(TimeoutError, match=r"last seen: unknown mm / None steps"):
        queue.wait_for_z_offset_target(5, timeout=0.05)


@pytest.mark.parametrize(
    "payload, steps",
    [
        ({"commandType": MqttMsgType.ZZ_MQTT_CMD_Z_AXIS_RECOUP.value, "zAxisRecoup": "7.9"}, 7),
        ({"commandType": MqttMsgType.ZZ_MQTT_CMD_Z_AXIS_RECOUP.value, "value": None, "z_offset": -3}, -3),
        ({"commandType": MqttMsgType.ZZ_MQTT_CMD_Z_AXIS_RECOUP.value, "value": "n/a"}, None),
        ({"commandType": MqttMsgType.ZZ_MQTT_CMD_NOZZLE_TEMP.value, "value": 5}, None),
        (["not", "a", "dict"], None),
    ],
)
def test_only_z_offset_packets_with_a_number_change_the_z_offset(payload, steps):
    queue = _service(LoopbackBroker())

    queue._handle_z_offset_update(payload)

    assert queue.z_offset_steps == steps
