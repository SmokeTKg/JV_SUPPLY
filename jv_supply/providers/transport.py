"""Transporte REST de lectura para futuros adaptadores documentados."""

import json
import math
from datetime import UTC, datetime
from decimal import Decimal
from email.utils import parsedate_to_datetime
from urllib.parse import urlparse

import httpx

from .base import ProviderError, ProviderRateLimited


def retry_after_seconds(value: str | None) -> float:
    if value:
        try:
            seconds = float(value)
            if math.isfinite(seconds) and seconds >= 0:
                return max(1, seconds)
        except ValueError:
            pass
        try:
            deadline = parsedate_to_datetime(value)
            if deadline.tzinfo is not None:
                return max(1, (deadline - datetime.now(UTC)).total_seconds())
        except (ValueError, TypeError, OverflowError):
            pass
    return 60


class ReadOnlyTransport:
    def __init__(self, client: httpx.AsyncClient, timeout: float = 15) -> None:
        if not math.isfinite(timeout) or not 0 < timeout <= 120:
            raise ValueError("El timeout debe estar entre 0 y 120 segundos.")
        self.client = client
        self.timeout = httpx.Timeout(timeout, connect=min(5, timeout))

    async def get_document(self, url: str, *, headers: dict[str, str] | None = None,
                           params: dict[str, str] | None = None) -> str:
        parsed = urlparse(url)
        if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
            raise ProviderError("Se requiere una URL HTTPS sin credenciales incrustadas.")
        try:
            response = await self.client.get(
                url, headers=headers, params=params, timeout=self.timeout, follow_redirects=False
            )
            if response.status_code == 429:
                raise ProviderRateLimited(retry_after_seconds(response.headers.get("Retry-After")))
            if response.status_code in (401, 403):
                raise ProviderError("El catálogo no está disponible. Contacta con soporte.")
            response.raise_for_status()
            payload = json.loads(response.content, parse_float=Decimal)
            if not isinstance(payload, (dict, list)):
                raise ValueError("Respuesta no estructurada.")
            return response.text
        except (httpx.HTTPError, ValueError, UnicodeError):
            raise ProviderError("El proveedor no respondió con datos válidos. Intente más tarde.") from None

    async def get_json(self, url: str, *, headers: dict[str, str] | None = None,
                       params: dict[str, str] | None = None) -> dict | list:
        document = await self.get_document(url, headers=headers, params=params)
        return json.loads(document, parse_float=Decimal)
