import json
import aiohttp
from config import logger, WS_URL


def _is_valid_mqtt_segment(value) -> bool:
    if not value or not isinstance(value, str):
        return False
    if any(ch in value for ch in ("/", "+", "#", "\x00")):
        return False
    if value.strip().lower() == "bridge":
        return False
    return True


async def send_ws_message(ws, msg_type, payload):
    """Send a JSON message over the WebSocket connection."""
    if ws and not ws.closed:
        msg = {"type": msg_type, "payload": payload}
        await ws.send_json(msg)


async def ws_loop(hub_id, access_token, mqtt_client, automation_engine=None):
    """
    Connect to the backend WebSocket and handle incoming messages.
    Runs until the connection drops, then returns so the caller can reconnect.
    """
    from mqtt_handler import set_ws_send_callback, set_event_loop, get_cached_devices
    import asyncio

    loop = asyncio.get_running_loop()
    set_event_loop(loop)

    # Wire up automation engine with event loop and MQTT client
    if automation_engine:
        automation_engine.set_event_loop(loop)
        if mqtt_client:
            automation_engine.set_mqtt_client(mqtt_client)

    url = f"{WS_URL}/hubs/{hub_id}/ws"
    headers = {"Authorization": f"Bearer {access_token}"}
    timeout = aiohttp.ClientTimeout(total=30)

    async with aiohttp.ClientSession(timeout=timeout) as session:
        async with session.ws_connect(url, headers=headers, heartbeat=30) as ws:
            logger.info("WebSocket Connected!")

            # Wire up the WS send callback for the MQTT handler
            async def _ws_send(msg_type, payload):
                await send_ws_message(ws, msg_type, payload)

            set_ws_send_callback(_ws_send)
            try:
                # Send initial heartbeat
                await send_ws_message(ws, "heartbeat", {})

                # Push any already-discovered devices immediately and request a fresh list
                cached_devices = get_cached_devices()
                if cached_devices:
                    await send_ws_message(ws, "device_discovery", cached_devices)
                    logger.info(f"Synced {len(cached_devices)} cached Zigbee device(s) over WebSocket")
                if mqtt_client:
                    mqtt_client.publish("zigbee2mqtt/bridge/request/devices", "{}", retain=False)

                # Fetch automations on connect
                if automation_engine:
                    await _fetch_automations(hub_id, access_token, automation_engine)

                async for msg in ws:
                    if msg.type == aiohttp.WSMsgType.TEXT:
                        try:
                            data = json.loads(msg.data)
                        except json.JSONDecodeError:
                            logger.warning("Ignoring malformed JSON WS message")
                            continue
                        if not isinstance(data, dict):
                            logger.warning("Ignoring non-object WS message")
                            continue
                        logger.debug(f"Received WS message: {data}")
                        await _handle_ws_message(data, mqtt_client, automation_engine)

                    elif msg.type == aiohttp.WSMsgType.CLOSED:
                        logger.warning("WebSocket Closed")
                        break
                    elif msg.type == aiohttp.WSMsgType.ERROR:
                        logger.error("WebSocket Error")
                        break
            finally:
                set_ws_send_callback(None)


async def _handle_ws_message(data, mqtt_client, automation_engine):
    """Route incoming WebSocket messages to the appropriate handler."""
    msg_type = data.get("type")
    payload = data.get("payload", {})

    if msg_type == "device_command":
        _handle_device_command(payload, mqtt_client)

    elif msg_type == "sync_automations":
        # Backend pushes updated automation rules
        if automation_engine and isinstance(payload, list):
            automation_engine.load(payload)
            logger.info(f"Automations synced: {len(payload)} rules loaded")

    else:
        logger.debug(f"Unhandled WS message type: {msg_type}")


def _handle_device_command(payload, mqtt_client):
    """Publish a device command to MQTT."""
    if not mqtt_client:
        logger.error("No MQTT client connected — cannot publish device command")
        return

    friendly_name = payload.get("friendly_name")
    cmd = payload.get("command")
    mode = payload.get("mode", "set")

    if mode not in ("set", "get"):
        logger.warning(f"Rejected invalid MQTT mode in device_command: {mode!r}")
        return

    if not _is_valid_mqtt_segment(friendly_name):
        logger.warning(f"Rejected invalid MQTT friendly_name in device_command: {friendly_name!r}")
        return

    if cmd or mode == "get":
        topic = f"zigbee2mqtt/{friendly_name}/{mode}"

        if mode == "get" and not cmd:
            cmd = {"state": ""}

        logger.info(f"Publishing command to {topic}: {cmd}")
        mqtt_client.publish(topic, json.dumps(cmd))
    else:
        logger.warning(f"Invalid device_command payload: {payload}")


async def _fetch_automations(hub_id, access_token, automation_engine):
    """Fetch enabled automations from the backend REST API on startup.
    Falls back to local file if backend is unreachable."""
    from config import SERVER_URL

    try:
        url = f"{SERVER_URL}/hubs/{hub_id}/automations"
        headers = {"Authorization": f"Bearer {access_token}"}
        timeout = aiohttp.ClientTimeout(total=30)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.get(url, headers=headers) as resp:
                if resp.status == 200:
                    automations = await resp.json()
                    automation_engine.load(automations)  # also saves to disk
                    logger.info(f"Fetched {len(automations)} automations from backend")
                    return
                else:
                    logger.warning(f"Failed to fetch automations: HTTP {resp.status}")
    except Exception as e:
        logger.error(f"Error fetching automations from backend: {e}")

    # Fallback: load from local disk
    logger.info("Falling back to locally cached automations")
    automation_engine.load_from_disk()
