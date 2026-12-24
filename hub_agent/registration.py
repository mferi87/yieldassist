import asyncio
import json
import os
import aiohttp
from config import logger, SERVER_URL, USER_EMAIL, CHIP_ID

CREDENTIALS_FILE = os.path.join(os.path.dirname(__file__), "data", "credentials.json")


def _load_cached_credentials():
    """Load persisted hub credentials if they match the current CHIP_ID."""
    if not os.path.exists(CREDENTIALS_FILE):
        return None
    try:
        with open(CREDENTIALS_FILE, "r") as f:
            data = json.load(f)
        if data.get("chip_id") == CHIP_ID and data.get("hub_id") and data.get("access_token"):
            return data["hub_id"], data["access_token"]
    except Exception as e:
        logger.warning(f"Failed to read cached credentials: {e}")
    return None


def _save_credentials(hub_id: str, access_token: str):
    """Persist hub credentials with 0600 permissions."""
    try:
        os.makedirs(os.path.dirname(CREDENTIALS_FILE), exist_ok=True)
        tmp_path = f"{CREDENTIALS_FILE}.tmp"
        fd = os.open(tmp_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump({"chip_id": CHIP_ID, "hub_id": hub_id, "access_token": access_token}, f)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_path, CREDENTIALS_FILE)
    except Exception as e:
        logger.error(f"Failed to save hub credentials: {e}")


async def register_hub():
    """
    Register the hub with the backend, or reuse cached credentials.
    Retries until the hub is approved and a token is received.

    Returns:
        tuple: (hub_id, access_token)
    """
    cached = _load_cached_credentials()
    if cached:
        logger.info(f"Loaded cached credentials for hub {cached[0]}")
        return cached

    async with aiohttp.ClientSession() as session:
        while True:
            try:
                payload = {
                    "server_address": "http://localhost",
                    "user_email": USER_EMAIL,
                    "chip_id": CHIP_ID
                }
                async with session.post(f"{SERVER_URL}/hubs/register", json=payload) as resp:
                    if resp.status == 200:
                        data = await resp.json()
                        status = data.get("status")
                        hub_id = data.get("hub_id")
                        token = data.get("access_token")

                        logger.info(f"Registration status: {status}")

                        if status == "approved" and token:
                            logger.info("Hub Approved! Token received.")
                            _save_credentials(hub_id, token)
                            return hub_id, token
                        elif status == "pending":
                            logger.info("Hub is Pending approval. Retrying in 10s...")
                        else:
                            logger.warning(f"Hub status is {status}. Retrying in 30s...")
                            await asyncio.sleep(20)
                    else:
                        logger.warning(f"Registration returned HTTP {resp.status}. Retrying in 10s...")

            except Exception as e:
                logger.error(f"Registration failed: {e}. Retrying in 10s...")

            await asyncio.sleep(10)
