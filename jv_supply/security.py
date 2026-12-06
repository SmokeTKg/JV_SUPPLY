"""Autorización independiente de la interfaz y redacción de logs."""

import json
import logging
import re
from datetime import UTC, datetime
from urllib.parse import quote, quote_plus


def require_admin(user_id: int, admin_ids: frozenset[int]) -> None:
    if user_id not in admin_ids:
        raise PermissionError("Acceso reservado a administradores autorizados.")


class JsonFormatter(logging.Formatter):
    def __init__(self, secrets: tuple[str, ...] = ()) -> None:
        super().__init__()
        self.secrets = tuple(secret for secret in secrets if secret)

    def format(self, record: logging.LogRecord) -> str:
        message = record.getMessage()
        for secret in self.secrets:
            message = message.replace(secret, "[REDACTADO]")
            message = message.replace(quote(secret, safe=""), "[REDACTADO]")
            message = message.replace(quote_plus(secret, safe=""), "[REDACTADO]")
        message = re.sub(r"([?&]key=)[^&\s\"'<>]+", r"\1[REDACTADO]", message, flags=re.IGNORECASE)
        message = re.sub(r"\b[0-9]{5,20}:[A-Za-z0-9_-]{20,}", "[REDACTADO]", message)
        payload = {
            "timestamp": datetime.now(UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": message,
        }
        if record.exc_info and record.exc_info[0]:
            payload["error_type"] = record.exc_info[0].__name__
        return json.dumps(payload, ensure_ascii=False)


def configure_logging(level: str, token: str = "", provider_key: str = "", bite_key: str = "") -> None:
    handler = logging.StreamHandler()
    handler.setFormatter(JsonFormatter((token, provider_key, bite_key)))
    logging.basicConfig(level=level, handlers=[handler], force=True)
    for name in ("httpx", "httpcore", "telegram"):
        logging.getLogger(name).setLevel(logging.WARNING)
