import json
import os
from typing import Any, Dict, Optional

MESSAGE_FILE = "inactive_messages.json"

def save_message_info(message_id: int, channel_id: int, webhook_url: str) -> None:
    """Сохраняет ID сообщения для конкретного вебхука"""
    data: Dict[str, Any] = {}
    if os.path.exists(MESSAGE_FILE):
        try:
            with open(MESSAGE_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
        except Exception:
            pass

    data[webhook_url] = {
        "message_id": message_id,
        "channel_id": channel_id
    }

    try:
        with open(MESSAGE_FILE, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=4)
        print(f"💾 Saved message ID for webhook")
    except Exception as e:
        print(f"⚠️ Failed to save message info: {e}")

def load_message_info(webhook_url: str) -> Optional[Dict[str, Any]]:
    """Загружает ID сообщения для конкретного вебхука"""
    if not os.path.exists(MESSAGE_FILE):
        return None
    try:
        with open(MESSAGE_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
            return data.get(webhook_url)
    except Exception:
        return None