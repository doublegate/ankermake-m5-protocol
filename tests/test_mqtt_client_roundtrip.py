"""AnkerMQTTBaseClient against an in-memory broker that answers like a printer.

Only paho's transport is replaced: the broker below delivers the bytes the client publishes to a
"printer" that decrypts them with the real MqttMsg code and answers with encrypted packets, which
reach the client through its real paho callbacks. Encryption, packet framing, topic layout, JSON
decoding and the response matching are all the production code (T-06.4-01, ARCH-05).
"""

import json
import logging
from collections import deque
from types import SimpleNamespace

import paho.mqtt.client as paho
import pytest
from paho.mqtt.packettypes import PacketTypes
from paho.mqtt.reasoncodes import ReasonCode

from libflagship.mqtt import MqttMsg, MqttPktType
from libflagship.mqttapi import AnkerMQTTBaseClient

KEY = b"0123456789abcdef"
SN = "TESTSN0001"


class LoopbackBroker:
    """The parts of paho.mqtt.client.Client that AnkerMQTTBaseClient uses."""

    def __init__(self, connack=0, printer=None):
        self.connack = connack
        self.printer = printer
        self.subscriptions = []
        self.published = []
        self.inbox = deque()
        self.batches = deque()
        self._connect_pending = False
        self.disconnects = 0
        self.reinitialised = 0
        self.forever = 0

    # paho API
    def connect(self, host, port, keepalive):
        self._connect_pending = self.connack is not None

    def loop(self, timeout=1.0):
        if self._connect_pending:
            self._connect_pending = False
            self.on_connect(self, None, {}, self.connack, None)
        if not self.inbox and self.batches:
            self.inbox.extend(self.batches.popleft())
        while self.inbox:
            topic, payload = self.inbox.popleft()
            self.on_message(self, None, SimpleNamespace(topic=topic, payload=payload))
        return paho.MQTT_ERR_SUCCESS

    def subscribe(self, topic):
        self.subscriptions.append(topic)

    def publish(self, topic, payload=None):
        self.published.append((topic, payload))
        if self.printer:
            self.batches.extend(self.printer(topic, payload))

    def disconnect(self):
        self.disconnects += 1

    def reinitialise(self):
        self.reinitialised += 1

    def loop_forever(self):
        self.forever += 1


def _printer_packet(body, guid="printer-guid"):
    msg = AnkerMQTTBaseClient.make_mqtt_pkt(guid, json.dumps(body).encode())
    return msg.pack(key=KEY)


def _decode(payload):
    msg, tail = MqttMsg.parse(payload, key=KEY)
    assert tail == b""
    return msg, json.loads(msg.data)


def _client(broker):
    return AnkerMQTTBaseClient(SN, broker, KEY, guid="app-guid")


def test_connect_subscribes_to_the_printers_reply_topics():
    broker = LoopbackBroker()
    client = _client(broker)

    client.connect("broker.invalid", timeout=1)

    assert broker.subscriptions == [
        f"/phone/maker/{SN}/notice",
        f"/phone/maker/{SN}/command/reply",
        f"/phone/maker/{SN}/query/reply",
    ]
    assert client._connected


def test_a_refused_connection_names_the_reason():
    refused = ReasonCode(PacketTypes.CONNACK, "Not authorized")
    client = _client(LoopbackBroker(connack=refused))

    with pytest.raises(IOError, match=r"Not authorized \(reason code 135\)"):
        client.connect("broker.invalid", timeout=1)


def test_a_broker_that_never_answers_times_out():
    client = _client(LoopbackBroker(connack=None))

    with pytest.raises(IOError, match="Timeout while connecting"):
        client.connect("broker.invalid", timeout=0.05)


def test_query_and_command_are_encrypted_onto_the_device_topics():
    broker = LoopbackBroker()
    client = _client(broker)

    client.query({"commandType": 1000, "value": 0})
    client.command({"commandType": 1008, "value": 1})

    (query_topic, query_payload), (command_topic, command_payload) = broker.published
    assert query_topic == f"/device/maker/{SN}/query"
    assert command_topic == f"/device/maker/{SN}/command"
    query_msg, query_body = _decode(query_payload)
    assert query_body == {"commandType": 1000, "value": 0}
    assert query_msg.packet_type == MqttPktType.Single
    assert query_msg.device_guid.rstrip("\x00") == "app-guid"
    assert _decode(command_payload)[1] == {"commandType": 1008, "value": 1}


def test_a_status_query_is_answered_by_the_matching_reply():
    def printer(topic, payload):
        _msg, body = _decode(payload)
        assert body["commandType"] == 1000
        reply = f"/phone/maker/{SN}/query/reply"
        # one packet carrying two objects, the second one is what the caller waits for
        return [
            [
                (
                    reply,
                    _printer_packet(
                        [{"commandType": 1003, "currentTemp": 21500}, {"commandType": 1001, "progress": 4200}]
                    ),
                )
            ]
        ]

    client = _client(LoopbackBroker(printer=printer))
    client.query({"commandType": 1000, "value": 0})

    assert client.await_response(1001, timeout=1) == {"commandType": 1001, "progress": 4200}
    # nothing else arrives: the wait ends at its deadline
    assert client.await_response(1001, timeout=0.05) is None


def test_responses_split_over_several_packets_are_all_collected():
    reply = f"/phone/maker/{SN}/command/reply"

    def printer(topic, payload):
        # the firmware sends a long G-code answer in several packets, a loop iteration apart
        return [
            [(reply, _printer_packet({"commandType": 1043, "resData": "part 1"}))],
            [(reply, _printer_packet({"commandType": 1003, "currentTemp": 100}))],
            [(reply, _printer_packet({"commandType": 1043, "resData": "part 2"}))],
        ]

    client = _client(LoopbackBroker(printer=printer))
    client.command({"commandType": 1043, "cmdData": "M503"})

    results = client.await_responses(1043, timeout=1, collect_window=0.2)

    assert [r["resData"] for r in results] == ["part 1", "part 2"]


def test_await_responses_returns_nothing_when_no_reply_comes():
    client = _client(LoopbackBroker())

    assert client.await_responses(1043, timeout=0.05, collect_window=5) == []


def test_fetch_returns_single_objects_as_one_item_lists():
    broker = LoopbackBroker()
    client = _client(broker)
    notice = f"/phone/maker/{SN}/notice"
    broker.inbox.extend(
        [
            (notice, _printer_packet({"commandType": 1001})),
            (notice, _printer_packet([{"commandType": 1003}, {"commandType": 1004}])),
        ]
    )

    messages = client.fetch(timeout=0)

    assert [(msg.topic, body) for msg, body in messages] == [
        (notice, [{"commandType": 1001}]),
        (notice, [{"commandType": 1003}, {"commandType": 1004}]),
    ]
    assert client.clear_queue() == []


def test_fetchloop_yields_messages_as_they_arrive():
    broker = LoopbackBroker()
    client = _client(broker)
    notice = f"/phone/maker/{SN}/notice"
    broker.batches.extend([[(notice, _printer_packet({"n": 1}))], [(notice, _printer_packet({"n": 2}))]])

    stream = client.fetchloop()

    assert [next(stream)[1], next(stream)[1]] == [[{"n": 1}], [{"n": 2}]]


def test_a_packet_encrypted_with_another_key_is_dropped(caplog):
    broker = LoopbackBroker()
    client = _client(broker)
    foreign = AnkerMQTTBaseClient.make_mqtt_pkt("x", b'{"commandType": 1001}').pack(key=b"fedcba9876543210")
    broker.inbox.append((f"/phone/maker/{SN}/notice", foreign))

    with caplog.at_level(logging.ERROR):
        assert client.fetch(timeout=0) == []

    assert "Failed to decode mqtt message" in caplog.text


def test_subclass_hooks_see_each_decoded_packet():
    seen = []

    class Recording(AnkerMQTTBaseClient):
        def on_message(self, client, userdata, msg, pkt, tail):
            seen.append((msg.topic, json.loads(pkt.data), tail))

    broker = LoopbackBroker()
    client = Recording(SN, broker, KEY)
    broker.inbox.append(("t", _printer_packet({"commandType": 1001})))

    client.fetch(timeout=0)

    assert seen == [("t", {"commandType": 1001}, b"")]


def test_device_topics_can_be_subscribed_with_a_wildcard():
    broker = LoopbackBroker()
    client = _client(broker)

    topics = client.subscribe_device_topics(wildcard=True)

    assert topics == [f"/device/maker/{SN}/command", f"/device/maker/{SN}/query", f"/device/maker/{SN}/#"]
    assert broker.subscriptions == topics
    assert client.subscribe_device_topics() == topics[:2]


def test_close_disconnects_and_releases_the_paho_sockets_even_twice():
    broker = LoopbackBroker()
    client = _client(broker)
    client.connect("broker.invalid", timeout=1)

    client.close()
    client.close()

    assert not client._connected
    assert (broker.disconnects, broker.reinitialised) == (2, 2)


def test_loop_runs_paho_until_it_stops():
    broker = LoopbackBroker()

    _client(broker).loop()

    assert broker.forever == 1
