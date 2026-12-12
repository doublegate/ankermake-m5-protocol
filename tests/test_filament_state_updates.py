"""Two MqttQueue._update_filament_state paths the trace tests miss (pinned for T-07.6-02)."""

import test_mqttqueue_service as service_fixtures

from libflagship.mqtt import MqttMsgType
from web.service.mqtt import FILAMENT_RUNOUT_ERROR_CODE


def _recording_queue():
    queue = service_fixtures._queue()
    queue.calls = []
    queue._clear_filament_runout_pending = lambda: queue.calls.append("clear")
    queue._sync_timelapse_capture_pause = lambda: queue.calls.append("sync")
    queue._mark_filament_runout_pending = lambda: queue.calls.append("pending")
    queue._mark_filament_runout = lambda: queue.calls.append("runout")
    return queue


def test_a_payload_that_is_not_an_object_is_ignored():
    queue = _recording_queue()
    before = dict(vars(queue))
    assert queue._update_filament_state(["not", "a", "dict"]) is None
    assert queue.calls == []
    assert {k: v for k, v in vars(queue).items() if k != "calls"} == {k: v for k, v in before.items() if k != "calls"}


def test_a_runout_clear_keeps_an_active_runout():
    queue = _recording_queue()
    clear = {
        "commandType": MqttMsgType.ZZ_MQTT_CMD_FILAMENT_RUNOUT_CLEAR.value,
        "errorCode": FILAMENT_RUNOUT_ERROR_CODE,
    }
    queue._filament_issue = "runout"
    queue._update_filament_state(clear)
    assert queue.calls == []
    queue._filament_issue = None
    queue._update_filament_state(clear)
    assert queue.calls == ["clear", "sync"]


def test_runout_signals_reach_their_handlers():
    queue = _recording_queue()
    queue._update_filament_state(
        {"commandType": MqttMsgType.ZZ_MQTT_CMD_FILAMENT_RUNOUT.value, "errorCode": FILAMENT_RUNOUT_ERROR_CODE}
    )
    queue._update_filament_state({"commandType": MqttMsgType.ZZ_MQTT_CMD_FILAMENT_RUNOUT.value, "errorCode": "other"})
    queue._update_filament_state({"commandType": MqttMsgType.ZZ_MQTT_CMD_EVENT_NOTIFY.value, "subType": 2, "value": 6})
    queue._update_filament_state({"commandType": MqttMsgType.ZZ_MQTT_CMD_EVENT_NOTIFY.value, "subType": 2, "value": 5})
    assert queue.calls == ["pending", "runout", "sync"]
