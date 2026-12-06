"""Catálogo paginado de Bite Store, verificado con respuesta y docs guardadas.

`price` es la cotización del servidor para una unidad; no se recalculan descuentos.
No expone pedidos ni carga archivos históricos para detectar reposiciones.
"""

import asyncio
import time
from decimal import Decimal

import httpx

from .base import ProviderError, ProviderRateLimited
from .transport import ReadOnlyTransport
from ..catalog import Product
from ..money import Money
from ..extraction.documents import parse_document


BASE_URL = "https://reseller.bite-store.com"
PRODUCTS_URL = BASE_URL + "/v1/products"
PAGE_REQUEST_INTERVAL = 2.01
MAX_SCAN_SECONDS = 60
MAX_PAGES = 10000
_DEFAULT_DECODER = object()


def number(value):
    if type(value) is int:
        value = Decimal(value)
    if not isinstance(value, Decimal) or not value.is_finite() or value < 0:
        raise ValueError("Número de Bite Store inválido.")
    return value


def parse_product(data):
    if not isinstance(data, dict):
        raise ValueError("Producto de Bite Store inválido.")
    external_id, name, currency = data.get("id"), data.get("name"), data.get("currency")
    if not all(isinstance(value, str) and value for value in (external_id, name, currency)):
        raise ValueError("Identificación o moneda de Bite Store inválida.")
    quoted = number(data.get("tierAppliedAtQuantity"))
    if quoted != 1:
        raise ValueError("Bite Store no devolvió una cotización individual.")
    price_type, promotion = data.get("priceType"), data.get("promotion")
    if not isinstance(price_type, str) or not price_type or not isinstance(promotion, dict):
        raise ValueError("Contexto de precio de Bite Store inválido.")
    if "stock" not in data:
        raise ValueError("Bite Store no informó el campo stock.")
    stock = number(data["stock"]) if data["stock"] is not None else None
    available = data.get("inStock")
    if type(available) is not bool or (stock is not None and available != (stock > 0)):
        raise ValueError("Stock y disponibilidad de Bite Store inconsistentes.")
    description = data.get("description")
    if description is None:
        description = ""
    category = data.get("categoryId")
    if category is not None and not (isinstance(category, str) or (type(category) is int and category >= 0)):
        raise ValueError("Categoría de Bite Store inválida.")
    delivery, emoji = data.get("deliveryType"), data.get("emoji")
    if delivery is not None and not isinstance(delivery, str):
        raise ValueError("Entrega de Bite Store inválida.")
    if emoji is not None and not isinstance(emoji, str):
        raise ValueError("Emoji de Bite Store inválido.")
    return Product(external_id=external_id, name=name, category=f"bite_store:{category}" if category is not None else "bite_store",
                   cost=Money(number(data.get("price")), currency), description=description,
                   stock=stock, available=available, sold=number(data["sold"]) if data.get("sold") is not None else None,
                   product_type=delivery, emoji=emoji, promotions=(promotion,), market_current=True,
                   normal_price=Money(number(data["normalPrice"]), currency) if data.get("normalPrice") is not None else None,
                   price_type=price_type, quoted_quantity=quoted)


def page_metadata(payload, expected_page):
    if not isinstance(payload, dict) or not isinstance(payload.get("products"), list):
        raise ValueError("Respuesta de Bite Store inválida.")
    values = tuple(payload.get(key) for key in ("count", "page", "perPage", "total"))
    if any(type(value) is not int for value in values):
        raise ValueError("Paginación de Bite Store inválida.")
    count, page, per_page, total = values
    if page != expected_page or per_page <= 0 or total < 0 or count < 0 or count != len(payload["products"]):
        raise ValueError("Paginación de Bite Store inconsistente.")
    pages = max(1, (total + per_page - 1) // per_page)
    expected_count = min(per_page, max(0, total - (page - 1) * per_page))
    if page > pages or pages > MAX_PAGES or count != expected_count:
        raise ValueError("Catálogo de Bite Store incompleto.")
    return per_page, total, pages


def parse_page_products(payload):
    return tuple(parse_product(raw) for raw in payload["products"])


class BiteStoreProvider:
    provider_id = "bite_store"

    def __init__(self, api_key: str, *, timeout: float = 15, client=None, decoder=_DEFAULT_DECODER,
                 clock=time.monotonic, sleep=asyncio.sleep):
        if not api_key or any(ord(character) < 33 or ord(character) > 126 for character in api_key):
            raise ValueError("Configure una BITE_STORE_API_KEY válida.")
        if not 0 < timeout <= 120:
            raise ValueError("El timeout debe estar entre 0 y 120 segundos.")
        self._api_key, self._timeout = api_key, timeout
        self._client, self._owns_client = client, client is None
        self.decoder = parse_page_products if decoder is _DEFAULT_DECODER else decoder
        self.clock, self.sleep = clock, sleep
        self._request_lock, self._scan_lock = asyncio.Lock(), asyncio.Lock()
        self._next_request = self._retry_at = 0.0

    @property
    def contract_verified(self):
        return callable(self.decoder)

    async def catalog_document(self, *, page=None):
        if page is not None and (type(page) is not int or page < 1):
            raise ValueError("Página de Bite Store inválida.")
        async with self._request_lock:
            if self.clock() < self._retry_at:
                raise ProviderRateLimited(self._retry_at - self.clock())
            wait = max(0, self._next_request - self.clock())
            if wait:
                await self.sleep(wait)
            if self._client is None:
                self._client = httpx.AsyncClient(trust_env=False)
            self._next_request = self.clock() + PAGE_REQUEST_INTERVAL
            try:
                return await ReadOnlyTransport(self._client, self._timeout).get_document(
                    PRODUCTS_URL, headers={"X-API-Key": self._api_key},
                    params={"page": page} if page is not None else None)
            except ProviderRateLimited as error:
                self._retry_at = self.clock() + max(1, error.retry_after)
                raise

    async def products(self):
        if not self.contract_verified:
            raise ProviderError("Bite Store está pendiente de verificar su contrato de productos y precios.")
        async with self._scan_lock:
            started = self.clock()
            try:
                first = parse_document(await self.catalog_document())
                per_page, total, pages = page_metadata(first, 1)
                products, seen = [], set()
                for page in range(1, pages + 1):
                    payload = first if page == 1 else parse_document(await self.catalog_document(page=page))
                    if page_metadata(payload, page) != (per_page, total, pages):
                        raise ValueError("El catálogo cambió durante la paginación.")
                    if self.clock() - started >= MAX_SCAN_SECONDS:
                        raise ValueError("La consulta completa de Bite Store excedió la ventana de verificación.")
                    decoded = tuple(self.decoder(payload))
                    if len(decoded) != len(payload["products"]):
                        raise ValueError("No se pudo decodificar el catálogo completo.")
                    for product in decoded:
                        if not isinstance(product, Product) or product.market_current is not True:
                            raise ValueError("Producto no verificado.")
                        if product.external_id in seen:
                            raise ValueError("Identificador duplicado.")
                        seen.add(product.external_id)
                        products.append(product)
                if len(products) != total:
                    raise ValueError("Faltan productos de Bite Store.")
                return tuple(products)
            except (ValueError, TypeError, KeyError, ArithmeticError):
                raise ProviderError("Bite Store no devolvió un catálogo completo, consistente y verificable.") from None

    async def aclose(self):
        if self._owns_client and self._client is not None:
            await self._client.aclose()
            self._client = None
