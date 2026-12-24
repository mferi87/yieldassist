import logging
import os
import uuid
from dotenv import load_dotenv

# Load environment variables
load_dotenv()

DATA_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")
CHIP_ID_FILE = os.path.join(DATA_DIR, "chip_id")


def _resolve_chip_id() -> str:
    env_id = (os.getenv("CHIP_ID") or "").strip()
    if env_id:
        return env_id
    if os.path.exists(CHIP_ID_FILE):
        try:
            with open(CHIP_ID_FILE, "r") as f:
                saved = f.read().strip()
                if saved:
                    return saved
        except OSError:
            pass
    generated = f"hub-{uuid.uuid4().hex[:12]}"
    try:
        os.makedirs(DATA_DIR, exist_ok=True)
        fd = os.open(CHIP_ID_FILE, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(generated)
    except OSError:
        pass
    return generated


# Configuration
SERVER_URL = os.getenv("SERVER_URL", "http://localhost:8000/api")
WS_URL = os.getenv("WS_URL", "ws://localhost:8000/api")
USER_EMAIL = os.getenv("USER_EMAIL", "user@example.com")
MQTT_BROKER = os.getenv("MQTT_BROKER", "localhost")
MQTT_PORT = int(os.getenv("MQTT_PORT", 1883))
MQTT_USERNAME = os.getenv("MQTT_USERNAME")
MQTT_PASSWORD = os.getenv("MQTT_PASSWORD")
CHIP_ID = _resolve_chip_id()
LOG_LEVEL = os.getenv("LOG_LEVEL", "INFO").upper()

# Logging
logging.basicConfig(
    level=getattr(logging, LOG_LEVEL, logging.INFO),
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s'
)
logger = logging.getLogger("HubAgent")
