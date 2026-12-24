import asyncio
import json
import paho.mqtt.client as mqtt
from config import logger, MQTT_BROKER, MQTT_PORT, MQTT_USERNAME, MQTT_PASSWORD

# Module-level state (mutated only on the asyncio event loop thread)
device_map = {}
_last_discovered_devices = []
_ws_send_callback = None
_event_loop = None
_automation_engine = None


def get_cached_devices():
    """Return the most recently discovered device list for re-syncing on WS connect."""
    return list(_last_discovered_devices)


def set_event_loop(loop):
    """Set the asyncio event loop for scheduling handlers from MQTT threads."""
    global _event_loop
    _event_loop = loop


def set_ws_send_callback(callback):
    """Set the async callback used to send messages over WebSocket."""
    global _ws_send_callback
    _ws_send_callback = callback


def _log_task_exception(task: asyncio.Task):
    try:
        exc = task.exception()
        if exc:
            logger.error(f"Error in scheduled WS send task: {exc}")
    except asyncio.CancelledError:
        pass


def _schedule_ws_send(msg_type, payload):
    """Schedule an async WS send on the asyncio event loop."""
    if _ws_send_callback and _event_loop:
        task = _event_loop.create_task(_ws_send_callback(msg_type, payload))
        task.add_done_callback(_log_task_exception)


def on_connect(client, userdata, flags, reason_code, properties=None):
    if reason_code != 0:
        logger.error(f"Failed to connect to MQTT Broker: reason_code={reason_code}")
        return
    logger.info("Connected to MQTT Broker")
    client.subscribe("zigbee2mqtt/bridge/devices")
    client.subscribe("zigbee2mqtt/bridge/response/devices")
    client.subscribe("zigbee2mqtt/+")
    # Explicitly request device list to populate device_map
    client.publish("zigbee2mqtt/bridge/request/devices", "{}", retain=False)


def on_message(client, userdata, msg):
    try:
        topic = msg.topic
        payload = msg.payload.decode("utf-8", errors="replace")
        logger.debug(f"MQTT Received: {topic} | {payload[:100]}")

        if _event_loop and _event_loop.is_running():
            _event_loop.call_soon_threadsafe(_process_mqtt_message, topic, payload)
        else:
            _process_mqtt_message(topic, payload)
    except Exception as e:
        logger.error(f"Error receiving MQTT message: {e}")


def _process_mqtt_message(topic: str, payload: str):
    """Process an MQTT message on the asyncio event loop thread."""
    try:
        if topic in ("zigbee2mqtt/bridge/devices", "zigbee2mqtt/bridge/response/devices"):
            _handle_device_discovery(payload)
        else:
            _handle_device_state(topic, payload)
    except Exception as e:
        logger.error(f"Error processing MQTT message on {topic}: {e}")


def _handle_device_discovery(payload: str):
    """Process device list from zigbee2mqtt bridge."""
    global device_map, _last_discovered_devices
    parsed = json.loads(payload)

    # Handle both direct list and response wrapper format
    if isinstance(parsed, dict) and "data" in parsed:
        devices = parsed["data"]
    else:
        devices = parsed

    if not isinstance(devices, list):
        return

    # Transform to backend format
    backend_devices = []
    new_device_map = {}
    for d in devices:
        if not isinstance(d, dict):
            continue
        fname = d.get("friendly_name")
        ieee = d.get("ieee_address")
        if fname and ieee:
            new_device_map[fname] = ieee

        if d.get("type") == "Coordinator":
            continue
        definition = d.get("definition") or {}
        backend_devices.append({
            "ieee_address": ieee,
            "friendly_name": fname,
            "model": definition.get("model"),
            "vendor": definition.get("vendor"),
            "description": definition.get("description"),
            "exposes": definition.get("exposes", [])
        })

    device_map = new_device_map
    _last_discovered_devices = backend_devices
    logger.info(f"Discovered {len(backend_devices)} Zigbee device(s)")
    _schedule_ws_send("device_discovery", backend_devices)


def _handle_device_state(topic: str, payload: str):
    """Process state updates from individual devices (ignores /set, /get, /availability, bridge)."""
    parts = topic.split("/")
    if len(parts) != 2 or parts[0] != "zigbee2mqtt" or parts[1] == "bridge":
        return

    friendly_name = parts[1]

    # Resolve IEEE address
    ieee = device_map.get(friendly_name)
    if not ieee:
        if friendly_name.startswith("0x"):
            ieee = friendly_name
        else:
            logger.debug(f"Ignoring state for unknown device: {friendly_name}")
            return

    try:
        state_payload = json.loads(payload)
    except json.JSONDecodeError:
        return

    if not isinstance(state_payload, dict):
        return

    # Forward state to backend
    msg = {"ieee_address": ieee, "state": state_payload}
    _schedule_ws_send("device_state_update", msg)

    # Evaluate automations (engine handles MQTT publishing internally)
    if _automation_engine:
        _automation_engine.update_device_state(ieee, state_payload)


def create_mqtt_client(automation_engine=None):
    """Create, configure, and return an MQTT client. Call loop_start() after."""
    global _automation_engine

    _automation_engine = automation_engine

    if hasattr(mqtt, "CallbackAPIVersion"):
        client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
    else:
        client = mqtt.Client()

    client.on_connect = on_connect
    client.on_message = on_message

    if MQTT_USERNAME and MQTT_PASSWORD:
        client.username_pw_set(MQTT_USERNAME, MQTT_PASSWORD)

    client.reconnect_delay_set(min_delay=1, max_delay=30)
    client.connect_async(MQTT_BROKER, MQTT_PORT, 60)

    return client
