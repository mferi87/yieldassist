import asyncio
import random
import time
from config import logger
from registration import register_hub
from mqtt_handler import create_mqtt_client, set_event_loop
from ws_handler import ws_loop
from automation_engine import AutomationEngine


async def main():
    logger.info("Hub Agent starting...")
    loop = asyncio.get_running_loop()
    set_event_loop(loop)

    # 1. Initialize automation engine and load cached local rules immediately
    #    so local automations work even if the backend is offline at boot.
    engine = AutomationEngine()
    engine.load_from_disk()
    engine.set_event_loop(loop)

    # 2. Start MQTT client immediately (connect_async retries automatically)
    mqtt_client = None
    try:
        mqtt_client = create_mqtt_client(automation_engine=engine)
        engine.set_mqtt_client(mqtt_client)
        mqtt_client.loop_start()
        logger.info("MQTT client started")
    except Exception as e:
        logger.error(f"Failed to initialize MQTT client: {e}")

    try:
        # 3. Register with backend (or load cached credentials)
        hub_id, access_token = await register_hub()

        # 4. WebSocket reconnect loop with exponential backoff + jitter
        backoff = 5.0
        max_backoff = 60.0
        while True:
            started = time.monotonic()
            try:
                await ws_loop(hub_id, access_token, mqtt_client, engine)
            except asyncio.CancelledError:
                raise
            except Exception as e:
                logger.error(f"WS connection failed: {e}")

            # Reset backoff if the connection stayed up for at least 30s
            if time.monotonic() - started >= 30.0:
                backoff = 5.0

            delay = backoff + random.uniform(0, 2.0)
            logger.info(f"Reconnecting WebSocket in {delay:.1f}s...")
            await asyncio.sleep(delay)
            backoff = min(max_backoff, backoff * 2)
    finally:
        logger.info("Hub Agent shutting down...")
        engine.stop()
        if mqtt_client:
            mqtt_client.loop_stop()
            try:
                mqtt_client.disconnect()
            except Exception:
                pass


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
