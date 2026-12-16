import json
from dataclasses import dataclass, field
from threading import Event

import paho.mqtt.client as mqtt


DEFAULT_PROJECT = "TRLY2608"
MQTT_TIMEOUT = 10
MODE_NAMES = {
    0: "unknown",
    1: "inverterStop",
    2: "automaticMode",
    3: "manualMode",
    4: "tuStop",
}
COMMAND_MODES = {
    "OpModeInverterStop!": 1,
    "OpModeAutomatic!": 2,
    "OpModeManual!": 3,
    "OpModeTuStop!": 4,
}


@dataclass(frozen=True)
class Broker:
    host: str
    port: int
    username: str
    password: str = field(repr=False)
    tls: bool
    project: str = DEFAULT_PROJECT

    @property
    def response_topic(self):
        return f"{self.project}/Node/1/cmdResponse"


def parse_mode(payload):
    try:
        data = json.loads(payload)
    except (ValueError, RecursionError):
        return None
    if not isinstance(data, dict):
        return None
    mode = data.get("node_opMode")
    if type(mode) in (int, float) and mode in MODE_NAMES:
        return int(mode)
    return None


def mqtt_client(reconnect):
    client = mqtt.Client(
        mqtt.CallbackAPIVersion.VERSION2,
        clean_session=True,
        reconnect_on_failure=reconnect,
    )
    client.connect_timeout = MQTT_TIMEOUT
    return client


def start_client(client, broker):
    client.username_pw_set(broker.username, broker.password)
    if broker.tls:
        client.tls_set()
    client.connect_async(broker.host, broker.port)
    client.loop_start()


def close_client(client):
    client.disconnect()
    client.loop_stop()


class ModeMonitor:
    def __init__(self, broker, report):
        self.broker = broker
        self.report = report
        self.client = mqtt_client(reconnect=True)
        self.client.on_connect = self.on_connect
        self.client.on_subscribe = self.on_subscribe
        self.client.on_connect_fail = self.on_connect_fail
        self.client.on_disconnect = self.on_disconnect
        self.client.on_message = self.on_message

    def on_connect(self, client, _userdata, _flags, reason, _properties):
        if reason.is_failure:
            self.report(f"MQTT-Anmeldung fehlgeschlagen ({reason}).")
            return
        result, _mid = client.subscribe(self.broker.response_topic, qos=1)
        if result != mqtt.MQTT_ERR_SUCCESS:
            self.report(f"MQTT-Abonnement fehlgeschlagen ({mqtt.error_string(result)}).")

    def on_subscribe(self, _client, _userdata, _mid, reasons, _properties):
        if not reasons or reasons[0].is_failure:
            self.report("Broker hat das MQTT-Abonnement abgelehnt.")
        else:
            self.report(None)

    def on_connect_fail(self, _client, _userdata):
        self.report("Verbindung zum MQTT-Broker fehlgeschlagen.")

    def on_disconnect(self, _client, _userdata, _flags, reason, _properties):
        if reason.is_failure:
            self.report(f"MQTT-Verbindung wurde getrennt ({reason}).")

    def on_message(self, _client, _userdata, message):
        if message.topic == self.broker.response_topic:
            mode = parse_mode(message.payload)
            if mode is not None:
                self.report(mode)

    def start(self):
        start_client(self.client, self.broker)

    def close(self):
        close_client(self.client)


class CommandResponse:
    def __init__(self, broker, expected_mode, mode_reported=None):
        self.broker = broker
        self.expected_mode = expected_mode
        self.mode_reported = mode_reported
        self.last_mode = None
        self.confirmed = False
        self.error = None
        self.subscribed = Event()
        self.armed = Event()
        self.finished = Event()
        self.client = mqtt_client(reconnect=False)
        self.client.on_connect = self.on_connect
        self.client.on_connect_fail = self.on_connect_fail
        self.client.on_subscribe = self.on_subscribe
        self.client.on_disconnect = self.on_disconnect
        self.client.on_message = self.on_message

    def fail(self, message):
        self.error = message
        self.subscribed.set()
        self.finished.set()

    def on_connect(self, client, _userdata, _flags, reason, _properties):
        if reason.is_failure:
            self.fail(f"Broker hat die Anmeldung abgelehnt ({reason}).")
            return
        result, _mid = client.subscribe(self.broker.response_topic, qos=1)
        if result != mqtt.MQTT_ERR_SUCCESS:
            self.fail(f"MQTT-Abonnement fehlgeschlagen ({mqtt.error_string(result)}).")

    def on_connect_fail(self, _client, _userdata):
        self.fail("Verbindung zum MQTT-Broker fehlgeschlagen.")

    def on_subscribe(self, _client, _userdata, _mid, reasons, _properties):
        if not reasons or reasons[0].is_failure:
            self.fail("Broker hat das MQTT-Abonnement abgelehnt.")
        else:
            self.subscribed.set()

    def on_disconnect(self, _client, _userdata, _flags, _reason, _properties):
        if self.error is None:
            self.fail("MQTT-Verbindung wurde getrennt.")

    def on_message(self, _client, _userdata, message):
        if self.finished.is_set():
            return
        if not self.armed.is_set() or message.retain or message.topic != self.broker.response_topic:
            return
        mode = parse_mode(message.payload)
        if mode is None:
            return
        self.last_mode = mode
        if self.mode_reported is not None:
            self.mode_reported(self.last_mode)
        if self.last_mode == self.expected_mode:
            self.confirmed = True
            self.finished.set()

    def connect(self):
        start_client(self.client, self.broker)
        if not self.subscribed.wait(MQTT_TIMEOUT):
            raise TimeoutError(f"Zeitlimit für das Abonnement von {self.broker.response_topic} erreicht.")
        if self.error:
            raise RuntimeError(self.error)

    def arm(self):
        self.armed.set()

    def wait(self):
        self.finished.wait(MQTT_TIMEOUT)
        expected = MODE_NAMES[self.expected_mode]
        if self.confirmed:
            return True, f"MQTT meldet {expected} ({self.expected_mode})."
        reason = self.error or f"MQTT-Zeitlimit auf {self.broker.response_topic} erreicht."
        detail = f"{reason} Erwartet wurde {expected} ({self.expected_mode})."
        last_mode = self.last_mode
        if last_mode is not None:
            detail += f" Zuletzt gemeldet wurde {MODE_NAMES[last_mode]} ({last_mode})."
        return False, detail

    def close(self):
        close_client(self.client)
