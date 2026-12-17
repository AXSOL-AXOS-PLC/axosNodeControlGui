from __future__ import annotations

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
INVERTER_MODE_NAMES = {
    0: "unknown",
    1: "energySafe",
    2: "standby",
    3: "DCconnect",
    4: "ACconnect",
    5: "CCCV",
}
CONTAINER_MODE_NAMES = {0: "unknown", 1: "powerOn", 2: "powerOff"}
NODE_MODE_FIELD = "node_opMode"
INVERTER_MODE_FIELD = "inverter_opMode"
CONTAINER_MODE_FIELDS = {number: f"container_{number}_opMode" for number in range(1, 4)}
MODE_FIELDS = {
    NODE_MODE_FIELD: MODE_NAMES,
    INVERTER_MODE_FIELD: INVERTER_MODE_NAMES,
    **dict.fromkeys(CONTAINER_MODE_FIELDS.values(), CONTAINER_MODE_NAMES),
}


@dataclass(frozen=True)
class Broker:
    host: str
    port: int
    username: str
    password: str = field(repr=False)
    tls: bool
    project: str = DEFAULT_PROJECT
    node_number: int = 1

    @property
    def response_topic(self):
        return f"{self.project}/Node/{self.node_number}/cmdResponse"


@dataclass(frozen=True)
class NodeState:
    mode: int
    component_modes: dict[str, int | None]

    @property
    def containers(self):
        return frozenset(
            number for number, name in CONTAINER_MODE_FIELDS.items() if name in self.component_modes
        )


@dataclass(frozen=True)
class ModeTarget:
    field: str
    value: int

    def reported_value(self, state):
        if self.field == NODE_MODE_FIELD:
            return state.mode
        if state.mode == 3:
            return state.component_modes.get(self.field)
        return None

    def matches(self, state):
        return state is not None and self.reported_value(state) == self.value

    def describe(self, value):
        return f"{self.field} = {MODE_FIELDS[self.field][value]} ({value})"


COMMAND_MODES = {
    "OpModeInverterStop!": ModeTarget(NODE_MODE_FIELD, 1),
    "OpModeAutomatic!": ModeTarget(NODE_MODE_FIELD, 2),
    "OpModeManual!": ModeTarget(NODE_MODE_FIELD, 3),
    "OpModeTuStop!": ModeTarget(NODE_MODE_FIELD, 4),
    "ManualInverterEnergySafe!": ModeTarget(INVERTER_MODE_FIELD, 1),
    "ManualInverterStandby!": ModeTarget(INVERTER_MODE_FIELD, 2),
    "ManualInverterDCconnect!": ModeTarget(INVERTER_MODE_FIELD, 3),
    "ManualInverterACconnect!": ModeTarget(INVERTER_MODE_FIELD, 4),
    "ManualInverterCCCV!": ModeTarget(INVERTER_MODE_FIELD, 5),
    **{
        f"ManualContainer{number}{action}!": ModeTarget(name, value)
        for number, name in CONTAINER_MODE_FIELDS.items()
        for action, value in (("On", 1), ("Off", 2))
    },
}


def parse_node_state(payload):
    try:
        data = json.loads(payload)
    except (ValueError, RecursionError):
        return None
    if not isinstance(data, dict):
        return None
    fields = {"".join(key.split()).casefold(): value for key, value in data.items()}
    modes = {}
    for name, states in MODE_FIELDS.items():
        key = name.casefold()
        if key in fields:
            value = fields[key]
            modes[name] = int(value) if type(value) in (int, float) and value in states else None
    mode = modes.pop(NODE_MODE_FIELD, None)
    if mode is None:
        return None
    return NodeState(mode, modes)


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
        self.report(f"MQTT-Verbindung wurde getrennt ({reason}).")

    def on_message(self, _client, _userdata, message):
        if message.topic == self.broker.response_topic:
            state = parse_node_state(message.payload)
            if state is not None:
                self.report(state)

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
        state = parse_node_state(message.payload)
        if state is None:
            return
        if self.mode_reported is not None:
            self.mode_reported(state)
        value = self.expected_mode.reported_value(state)
        if value is not None:
            self.last_mode = value
        if value == self.expected_mode.value:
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
        expected = self.expected_mode.describe(self.expected_mode.value)
        if self.confirmed:
            return True, f"MQTT meldet {expected}."
        reason = self.error or f"MQTT-Zeitlimit auf {self.broker.response_topic} erreicht."
        detail = f"{reason} Erwartet wurde {expected}."
        last_mode = self.last_mode
        if last_mode is not None:
            detail += f" Zuletzt gemeldet wurde {self.expected_mode.describe(last_mode)}."
        return False, detail

    def close(self):
        close_client(self.client)
