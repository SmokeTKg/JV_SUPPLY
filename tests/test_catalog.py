"""Infraestructura de catálogo con proveedores locales y HTTP simulado.

Los ejemplos son genéricos; el contrato Canboso se prueba en test_canboso.py.
"""

import asyncio
import json
import logging
import tempfile
import unittest
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from email.utils import format_datetime
from pathlib import Path
from unittest.mock import AsyncMock

import httpx

from jv_supply.catalog import Product
from jv_supply.catalog_service import CatalogService
from jv_supply.catalog_ui import CatalogView
from jv_supply.config import Settings
from jv_supply.db.database import Database
from jv_supply.money import Money
from jv_supply.providers.base import ProviderError, ProviderRateLimited, ProviderRegistry
from jv_supply.providers.cache import CachedProvider
from jv_supply.providers.transport import ReadOnlyTransport, retry_after_seconds
from jv_supply.security import JsonFormatter
from tests.ui_assertions import require_callback
from tests.ui_assertions import legacy_details_callback


def example_product(index: int = 0, category: str = "Categoría", *, market_current=True) -> Product:
    # La oferta sintética de vista es verificada; los casos desconocidos lo declaran explícitamente.
    return Product(str(index), f"Producto {index}", category, Money(Decimal("10"), "USD"),
                   "Descripción de prueba", True, market_current=market_current)


async def first_card(view: CatalogView):
    listing = await view.render("menu:products")
    return await view.render(listing.markup.inline_keyboard[0][0].callback_data)


def button_callback(screen, label: str) -> str:
    return require_callback(screen.markup, text=label)


class FakeProvider:
    provider_id = "local-test"

    def __init__(self, products: tuple[Product, ...]) -> None:
        self.products = AsyncMock(return_value=products)


class CacheTests(unittest.IsolatedAsyncioTestCase):
    async def test_concurrent_requests_share_one_refresh_and_expire(self) -> None:
        provider = FakeProvider((example_product(),))
        now = [0.0]
        cache = CachedProvider(provider, clock=lambda: now[0])
        results = await asyncio.gather(*(cache.products() for _ in range(20)))
        self.assertEqual(len(results), 20)
        provider.products.assert_awaited_once()
        now[0] = 61
        await cache.products()
        self.assertEqual(provider.products.await_count, 2)

    async def test_empty_catalog_is_cached(self) -> None:
        provider = FakeProvider(())
        cache = CachedProvider(provider)
        self.assertEqual(await cache.products(), ())
        await cache.products()
        provider.products.assert_awaited_once()

    async def test_429_blocks_further_requests_until_retry_after(self) -> None:
        provider = FakeProvider(())
        provider.products.side_effect = [ProviderRateLimited(300), (example_product(),)]
        now = [0.0]
        cache = CachedProvider(provider, clock=lambda: now[0])
        with self.assertRaises(ProviderRateLimited):
            await cache.products()
        now[0] = 299
        with self.assertRaises(ProviderError):
            await cache.products()
        provider.products.assert_awaited_once()
        now[0] = 300
        self.assertEqual(len(await cache.products()), 1)

    async def test_authentication_failure_does_not_create_retry_loop(self) -> None:
        provider = FakeProvider(())
        provider.products.side_effect = ProviderError("No disponible")
        cache = CachedProvider(provider)
        for attempt in range(5):
            with self.assertRaises(ProviderError):
                await cache.products()
        provider.products.assert_awaited_once()

    async def test_invalid_ttl(self) -> None:
        for ttl in (0, 59, float("nan"), float("inf")):
            with self.subTest(ttl=ttl), self.assertRaises(ValueError):
                CachedProvider(FakeProvider(()), ttl=ttl)


class TransportTests(unittest.IsolatedAsyncioTestCase):
    async def test_429_is_not_retried_and_keeps_wait_duration(self) -> None:
        requests = []
        def respond(request: httpx.Request) -> httpx.Response:
            requests.append(request)
            return httpx.Response(429, headers={"Retry-After": "300"}, text="private-key")
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            with self.assertRaises(ProviderRateLimited) as caught:
                await ReadOnlyTransport(client).get_json("https://example.test/products")
        self.assertEqual(caught.exception.retry_after, 300)
        self.assertNotIn("private-key", str(caught.exception))
        self.assertEqual(len(requests), 1)

    async def test_json_prices_are_parsed_as_decimal(self) -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(
            lambda request: httpx.Response(200, content=b'{"sample": 0.123456}')
        )) as client:
            payload = await ReadOnlyTransport(client).get_json("https://example.test/products")
        self.assertEqual(payload["sample"], Decimal("0.123456"))

    async def test_credentials_are_not_exposed_on_401_or_403(self) -> None:
        for status in (401, 403):
            async with httpx.AsyncClient(transport=httpx.MockTransport(
                lambda request: httpx.Response(status, text="private-key")
            )) as client:
                with self.assertRaises(ProviderError) as caught:
                    await ReadOnlyTransport(client).get_json("https://example.test/products")
                self.assertNotIn("private-key", str(caught.exception))

    async def test_retry_after_accepts_seconds_and_http_date(self) -> None:
        self.assertEqual(retry_after_seconds("300"), 300)
        deadline = format_datetime(datetime.now(UTC) + timedelta(seconds=300), usegmt=True)
        self.assertGreater(retry_after_seconds(deadline), 298)
        for value in (None, "invalid", "NaN", "Infinity", "-10"):
            with self.subTest(value=value):
                self.assertEqual(retry_after_seconds(value), 60)


class CatalogTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.database = Database(Path(self.temp.name) / "test.sqlite3")
        self.database.initialize()

    def view(self, products: tuple[Product, ...]) -> CatalogView:
        return CatalogView(CatalogService(ProviderRegistry((FakeProvider(products),)), self.database))

    async def test_price_details_never_render_cost_or_profit(self) -> None:
        view = self.view((example_product(),))
        screen = await first_card(view)
        self.assertIn("13.00 USD", screen.text)
        detail = await view.render(legacy_details_callback(screen))
        self.assertNotIn("Precio:", detail.text)
        self.assertIn("Descripción de prueba", detail.text)
        self.assertNotIn("10.00", detail.text)
        self.assertNotIn("ganancia", detail.text.lower())
        self.assertFalse(any(button.callback_data.startswith("catalog:buy")
                             for row in screen.markup.inline_keyboard for button in row))

    async def test_products_appear_directly_in_original_order(self) -> None:
        products = tuple(example_product(index, "Grupo A" if index < 8 else "Grupo B") for index in range(9))
        view = self.view(products)
        screen = await view.render("menu:products")
        selections = [button for row in screen.markup.inline_keyboard for button in row if button.callback_data.startswith("catalog:show:")]
        self.assertEqual(len(selections), 9)
        for index, button in enumerate(selections):
            self.assertIn(f"Producto {index} ·", button.text)
            selected = await view.render(button.callback_data)
            self.assertEqual((selected.position, selected.total), (index+1, 9))
            self.assertTrue(selected.text.startswith(products[index].name + "\n\n"))
        self.assertNotIn("Categorías", screen.text)

    async def test_legacy_product_callback_preserves_original_position(self) -> None:
        view = self.view(tuple(example_product(index, f"Grupo {index}") for index in range(9)))
        items, failed = await view.service.items()
        screen = await view.render(f"catalog:show:{items[-1].key}")
        self.assertEqual((screen.position, screen.total), (9, 9))

    async def test_stale_and_malformed_callbacks_are_safe(self) -> None:
        view = self.view((example_product(),))
        for callback in ("catalog:page:all:-1", "catalog:page:all:999999999999999", "catalog:item:gone", "catalog:categories:bad"):
            with self.subTest(callback=callback):
                screen = await view.render(callback)
                self.assertTrue(screen.text)
                self.assertEqual(screen.markup.inline_keyboard[-1][0].callback_data, "menu:home")

    async def test_other_providers_keep_working_when_one_fails(self) -> None:
        broken = FakeProvider(())
        broken.provider_id = "broken"
        broken.products.side_effect = ProviderError("No disponible")
        service = CatalogService(ProviderRegistry((broken, FakeProvider((example_product(),)))), self.database)
        items, failed = await service.items()
        self.assertTrue(failed)
        self.assertEqual(len(items), 1)

    async def test_existing_manual_price_has_priority(self) -> None:
        with self.database.connect() as connection:
            connection.execute("INSERT INTO providers (id, name, markup_percent) VALUES ('local-test','Local','80')")
            connection.execute("INSERT INTO categories (id, name, markup_percent) VALUES ('group','Grupo','70')")
            connection.execute("INSERT INTO products (provider_id, external_id, category_id, name, original_cost, currency, manual_price, markup_percent) VALUES ('local-test','0','group','Ejemplo','10','USD','19','60')")
        items, failed = await self.view((example_product(),)).service.items()
        self.assertFalse(failed)
        self.assertEqual(items[0].sale_price.amount, Decimal("19.00"))

    async def test_missing_provider_is_friendly(self) -> None:
        view = CatalogView(CatalogService(ProviderRegistry(()), self.database))
        screen = await view.render("menu:products")
        self.assertIn("preparando", screen.text)
        self.assertEqual(screen.markup.inline_keyboard[0][0].callback_data, "menu:home")

    async def test_provider_key_is_redacted_and_not_in_settings_repr(self) -> None:
        key = "example-private-provider-key"
        self.assertNotIn(key, repr(Settings(canboso_api_key=key)))
        record = logging.LogRecord("test", logging.WARNING, "", 0, "Error %s", (key,), None)
        self.assertNotIn(key, json.dumps(json.loads(JsonFormatter((key,)).format(record))))
