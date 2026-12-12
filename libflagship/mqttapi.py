import json
import logging
import ssl
import time
import uuid
from collections.abc import Iterator, Mapping
from os import PathLike
from typing import Any, Self, SupportsInt, cast

import paho.mqtt.client as mqtt

from libflagship import ROOT_DIR
from libflagship.mqtt import MqttMsg, MqttPktType

log = logging.getLogger(__name__)

# A received message and the JSON objects it carried.
_Queued = tuple[mqtt.MQTTMessage, list[Any]]


def _is_type(obj, msgtype):
    """True for a JSON object (dict) whose commandType is msgtype."""
    return isinstance(obj, dict) and obj.get("commandType") == msgtype


class AnkerMQTTBaseClient:
    def __init__(self, printersn: str, mqtt: mqtt.Client, key: bytes, guid: str | None = None) -> None:
        self._mqtt = mqtt
        self._printersn = printersn
        self._key = key
        self._mqtt.on_connect = self._on_connect
        self._mqtt.on_disconnect = self._on_disconnect
        self._mqtt.on_message = self._on_message
        self._mqtt.on_publish = self.on_publish
        self._queue: list[_Queued] = []
        self._guid = guid or str(uuid.uuid4())
        self._connected = False

    # internal function (paho callback API v2)
    def _on_connect(self, client, userdata, flags, reason_code, properties=None):
        # reason_code is a paho ReasonCode: 0 is success, str() names the failure.
        if reason_code != 0:
            raise OSError(
                f"could not connect: {reason_code} (reason code {getattr(reason_code, 'value', reason_code)})"
            )
        mqtt = self._mqtt
        mqtt.subscribe(f"/phone/maker/{self.sn}/notice")
        mqtt.subscribe(f"/phone/maker/{self.sn}/command/reply")
        mqtt.subscribe(f"/phone/maker/{self.sn}/query/reply")
        self._connected = True
        self.on_connect(client, userdata, flags)

    # internal function (paho callback API v2)
    def _on_disconnect(self, client, userdata, flags, reason_code, properties=None):
        self._connected = False

    # public api: override in subclass (if needed)
    def on_connect(self, client: mqtt.Client, userdata: Any, flags: Any) -> None:
        log.info("Connected to mqtt")

    # public api: override in subclass (if needed); paho callback API v2 arguments
    def on_publish(
        self, client: mqtt.Client, userdata: Any, mid: int, reason_code: Any = None, properties: Any = None
    ) -> None:
        pass

    # internal function
    def _on_message(self, client, userdata, msg):
        try:
            pkt, tail = MqttMsg.parse(msg.payload, key=self._key)
        except Exception as E:
            hexStr = " ".join([f"0x{byte:02x}" for byte in msg.payload])
            log.error(f"Failed to decode mqtt message\n Exception: {E}\n Message : {hexStr}")
            return

        try:
            data = json.loads(pkt.data)
        except (ValueError, TypeError) as E:
            log.error(f"Ignoring mqtt message that is not JSON: {E}")
            return
        if isinstance(data, list):
            self._queue.append((msg, data))
        else:
            self._queue.append((msg, [data]))

        if tail:
            log.warning(f"UNPARSED TAIL DATA: {tail}")

        self.on_message(client, userdata, msg, pkt, tail)

    # public api: override in subclass (if needed)
    def on_message(self, client: mqtt.Client, userdata: Any, msg: mqtt.MQTTMessage, pkt: MqttMsg, tail: bytes) -> None:
        pass

    @classmethod
    def login(
        cls,
        printersn: str,
        username: str,
        password: str,
        key: bytes,
        ca_certs: str | PathLike[str] | None = None,
        verify: bool = True,
        ca_cert: str | PathLike[str] | None = None,
    ) -> Self:
        client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
        if ca_cert is None:
            ca_cert = ca_certs

        if verify:
            if ca_cert is None:
                ca_cert = ROOT_DIR / "ssl/ankermake-mqtt.crt"
            context = ssl.create_default_context(cafile=str(ca_cert))
            client.tls_set_context(context)
        else:
            client.tls_set(cert_reqs=ssl.CERT_NONE)

        client.tls_insecure_set(not verify)
        client.username_pw_set(username, password)

        return cls(printersn, client, key)

    def _loop(self, timeout):
        """Run one paho network iteration; raise if the connection is gone.

        paho's loop() reports a dropped connection through its return code
        and returns immediately, so ignoring it turns every caller's wait
        loop into a busy spin that never notices the disconnect.
        """
        rc = self._mqtt.loop(timeout=timeout)
        if rc not in (None, mqtt.MQTT_ERR_SUCCESS):
            self._connected = False
            raise ConnectionResetError(f"MQTT connection lost (rc={rc}: {mqtt.error_string(rc)})")

    def connect(self, server: str, port: int = 8789, timeout: float = 60) -> None:
        self._mqtt.connect(server, port, timeout)  # type: ignore[arg-type]  # paho's keepalive; callers pass whole seconds

        end = time.monotonic() + timeout

        while time.monotonic() < end:
            timeout = end - time.monotonic()
            self._loop(timeout=timeout)
            if self._connected:
                return

        raise OSError("Timeout while connecting to mqtt server")

    def peer_certificate(self) -> dict[str, Any] | None:
        """The broker's verified TLS certificate (ssl.SSLSocket.getpeercert()), or None."""
        getpeercert = getattr(self._mqtt.socket(), "getpeercert", None)
        return getpeercert() if getpeercert is not None else None

    @property
    def sn(self) -> str:
        return self._printersn

    def send_raw(self, topic: str, msg: MqttMsg) -> None:
        payload = msg.pack(key=self._key)
        self._mqtt.publish(topic, payload=payload)

    @staticmethod
    def make_mqtt_pkt(
        guid: str, data: bytes, packet_type: MqttPktType = MqttPktType.Single, packet_num: int = 0
    ) -> MqttMsg:
        # The generated MqttMsg annotates its fields with the wire types (u8be, ...); it takes ints.
        return cast(Any, MqttMsg)(
            size=0,  # fixed by .pack()
            m3=5,
            m4=1,
            m5=2,
            m6=5,
            m7=ord("F"),
            packet_type=packet_type,
            packet_num=packet_num,
            time=0,
            device_guid=guid,
            padding=b"\x00" * 11,
            data=data,
        )

    def send(self, topic: str, msg: Mapping[str, Any]) -> None:
        payload = self.make_mqtt_pkt(self._guid, json.dumps(msg).encode())
        log.debug(f"Sending mqtt command on [{topic}]: {payload}")
        return self.send_raw(topic, payload)

    def query(self, msg: Mapping[str, Any]) -> None:
        return self.send(f"/device/maker/{self.sn}/query", msg)

    def command(self, msg: Mapping[str, Any]) -> None:
        return self.send(f"/device/maker/{self.sn}/command", msg)

    def subscribe_device_topics(self, wildcard: bool = False) -> list[str]:
        """Also listen to app-to-printer topics when broker ACLs permit it."""
        topics = [
            f"/device/maker/{self.sn}/command",
            f"/device/maker/{self.sn}/query",
        ]
        if wildcard:
            topics.append(f"/device/maker/{self.sn}/#")

        for topic in topics:
            self._mqtt.subscribe(topic)
        return topics

    def disconnect(self) -> None:
        """Send MQTT DISCONNECT and close the connection to the broker."""
        self._connected = False
        self._mqtt.disconnect()

    def close(self) -> None:
        """Disconnect and release the paho client's sockets now.

        paho closes its TLS socket and its loopback wake-up socket pair only in __del__, and the
        callbacks tie the paho client and this wrapper into a reference cycle, so a dropped
        client waits for the cyclic garbage collector, which an idle process rarely runs. Every
        reconnect then left two sockets open. reinitialise() is paho's public way to close them
        (it also resets the client, which is discarded after this). Safe to call twice.
        """
        try:
            self.disconnect()
        except Exception as exc:  # the broker may already be gone; the sockets are closed below anyway
            log.debug(f"MQTT disconnect before close failed: {exc}")
        self._mqtt.reinitialise()

    def loop(self) -> None:
        self._mqtt.loop_forever()

    def fetch(self, timeout: float = 1.0) -> list[_Queued]:
        self._loop(timeout=timeout)
        return self.clear_queue()

    def fetchloop(self) -> Iterator[_Queued]:
        while True:
            self._loop(timeout=1.0)
            yield from self.clear_queue()

    def clear_queue(self) -> list[_Queued]:
        res = self._queue[:]
        self._queue.clear()
        return res

    def await_response(self, msgtype: SupportsInt, timeout: float = 10) -> dict[str, Any] | None:
        msgtype = int(msgtype)
        end = time.monotonic() + timeout

        while time.monotonic() < end:
            timeout = end - time.monotonic()
            self._loop(timeout=timeout)
            for _, body in self.clear_queue():
                for obj in body:
                    if _is_type(obj, msgtype):
                        return obj

        return None

    def await_responses(
        self, msgtype: SupportsInt, timeout: float = 10, collect_window: float = 3.0
    ) -> list[dict[str, Any]]:
        """Collect ALL matching MQTT responses within a time window.

        Waits up to `timeout` seconds for the first matching message, then
        keeps listening for `collect_window` more seconds to catch any
        follow-up packets the firmware may send for long GCode responses.

        Returns a list of matching response objects (may be empty).
        """
        msgtype = int(msgtype)
        results = []

        # Phase 1: wait for first response
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            self._loop(timeout=min(0.1, end - time.monotonic()))
            for _, body in self.clear_queue():
                for obj in body:
                    if _is_type(obj, msgtype):
                        results.append(obj)
            if results:
                break

        if not results:
            return results

        # Phase 2: keep collecting for collect_window seconds
        window_end = time.monotonic() + collect_window
        while time.monotonic() < window_end:
            self._loop(timeout=min(0.1, window_end - time.monotonic()))
            for _, body in self.clear_queue():
                for obj in body:
                    if _is_type(obj, msgtype):
                        results.append(obj)

        return results
