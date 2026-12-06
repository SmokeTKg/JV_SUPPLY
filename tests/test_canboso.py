"""Buyer API 2.2.0: esquema aportado por el usuario y HTTP local simulado."""

import copy
import json
import logging
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

import httpx

from jv_supply.bot import build_application
from jv_supply.catalog_service import CatalogService
from jv_supply.catalog_ui import CatalogView
from jv_supply.config import Settings
from jv_supply.db.database import Database
from jv_supply.providers.base import ProviderError, ProviderRateLimited, ProviderRegistry
from jv_supply.providers.cache import CachedProvider
from jv_supply.providers.canboso import CanbosoProvider, PRODUCTS_URL
from jv_supply.security import JsonFormatter


FAKE_KEY = "clave-ficticia-solo-para-tests+/?="


def product_payload() -> dict:
    return {
        "productId": "original-123", "name": "Cuenta de prueba",
        "description": "Descripción de prueba", "productType": "account",
        "price": {"amount": 10000, "currency": "VND", "text": "10.000 ₫"},
        "availability": {"available": 3, "sold": 12}, "promotions": [],
        "image": "https://example.test/image.png", "emoji": "📦",
        "purchaseRequirements": {"example": "No se solicitan datos al cliente"},
    }


def envelope(products: list | None = None) -> dict:
    return {"success": True, "lang": "en", "walletCurrency": "VND",
            "products": [product_payload()] if products is None else products}


class CanbosoTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.database = Database(Path(self.temp.name) / "test.sqlite3")
        self.database.initialize()

    def client(self, payload: dict | list) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(
            lambda request: httpx.Response(200, json=payload)
        ))

    async def test_exact_endpoint_query_authentication_and_timeout(self) -> None:
        def respond(request: httpx.Request) -> httpx.Response:
            self.assertEqual(request.method, "GET")
            self.assertEqual(str(request.url.copy_with(query=None)), PRODUCTS_URL)
            self.assertEqual(dict(request.url.params), {"key": FAKE_KEY})
            self.assertNotIn("x-buyer-key", request.headers)
            self.assertNotIn("authorization", request.headers)
            self.assertEqual(request.extensions["timeout"]["read"], 9)
            return httpx.Response(200, json=envelope())
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            products = await CanbosoProvider(FAKE_KEY, timeout=9, client=client).products()
        self.assertEqual(len(products), 1)

    async def test_mapping_preserves_original_fields_and_vnd(self) -> None:
        async with self.client(envelope()) as client:
            product = (await CanbosoProvider(FAKE_KEY, client=client).products())[0]
        self.assertEqual(product.external_id, "original-123")
        self.assertEqual(product.name, "Cuenta de prueba")
        self.assertEqual(product.category, "account")
        self.assertEqual(product.product_type, "account")
        self.assertEqual(product.cost.amount, Decimal("10000"))
        self.assertEqual(product.cost.currency, "VND")
        self.assertEqual(product.stock, Decimal("3"))
        self.assertEqual(product.sold, Decimal("12"))
        self.assertTrue(product.available)
        self.assertEqual(product.price_text, "10.000 ₫")
        self.assertEqual(product.image_url, "https://example.test/image.png")
        self.assertEqual(product.promotions, ())
        self.assertIsInstance(product.purchase_requirements, dict)

    async def test_decimal_fraction_is_parsed_without_float(self) -> None:
        body = json.dumps(envelope()).replace('"amount": 10000', '"amount": 10000.123456').encode()
        async with httpx.AsyncClient(transport=httpx.MockTransport(
            lambda request: httpx.Response(200, content=body)
        )) as client:
            product = (await CanbosoProvider(FAKE_KEY, client=client).products())[0]
        self.assertEqual(product.cost.amount, Decimal("10000.123456"))

    async def test_price_currency_wins_over_wallet_currency(self) -> None:
        data = product_payload()
        data["price"]["currency"] = "USD"
        async with self.client(envelope([data])) as client:
            product = (await CanbosoProvider(FAKE_KEY, client=client).products())[0]
        self.assertEqual(product.cost.currency, "USD")

    async def test_unknown_stock_zero_stock_and_optional_fields(self) -> None:
        for stock, expected in ((None, None), (0, False), (2, True)):
            with self.subTest(stock=stock):
                data = product_payload()
                data["availability"]["available"] = stock
                for field in ("description", "image", "emoji", "purchaseRequirements"):
                    del data[field]
                async with self.client(envelope([data])) as client:
                    product = (await CanbosoProvider(FAKE_KEY, client=client).products())[0]
                self.assertIs(product.available, expected)
                self.assertEqual(product.description, "")

    async def test_product_types_are_categories(self) -> None:
        for product_type in ("account", "slot", "upgrade_account"):
            with self.subTest(product_type=product_type):
                data = product_payload()
                data["productType"] = product_type
                async with self.client(envelope([data])) as client:
                    product = (await CanbosoProvider(FAKE_KEY, client=client).products())[0]
                self.assertEqual(product.category, product_type)

    async def test_invalid_price_products_are_skipped(self) -> None:
        for value in (None, "100", True, -1):
            with self.subTest(value=value):
                invalid = product_payload()
                invalid["price"]["amount"] = value
                valid = product_payload()
                valid["productId"] = "valid"
                async with self.client(envelope([invalid, valid])) as client:
                    products = await CanbosoProvider(FAKE_KEY, client=client).products()
                self.assertEqual([product.external_id for product in products], ["valid"])

    async def test_malformed_products_fail_safely(self) -> None:
        for field, value in (("productId", None), ("price", None), ("availability", []),
                             ("promotions", None), ("productType", "unknown")):
            with self.subTest(field=field):
                data = product_payload()
                data[field] = value
                async with self.client(envelope([data])) as client:
                    with self.assertRaises(ProviderError):
                        await CanbosoProvider(FAKE_KEY, client=client).products()

    async def test_unsupported_currency_does_not_default_to_usd(self) -> None:
        data = product_payload()
        data["price"]["currency"] = "XYZ"
        async with self.client(envelope([data])) as client:
            with self.assertRaises(ProviderError):
                await CanbosoProvider(FAKE_KEY, client=client).products()

    async def test_duplicate_identifiers_do_not_create_ambiguous_buttons(self) -> None:
        data = product_payload()
        async with self.client(envelope([data, copy.deepcopy(data)])) as client:
            products = await CanbosoProvider(FAKE_KEY, client=client).products()
        self.assertEqual(len(products), 1)

    async def test_empty_response_is_valid_but_invalid_envelopes_are_rejected(self) -> None:
        async with self.client(envelope([])) as client:
            self.assertEqual(await CanbosoProvider(FAKE_KEY, client=client).products(), ())
        for payload in ([], {}, {"success": False, "products": []}, {"success": True, "products": {}}):
            with self.subTest(payload=payload):
                async with self.client(payload) as client:
                    with self.assertRaises(ProviderError):
                        await CanbosoProvider(FAKE_KEY, client=client).products()

    async def test_http_failures_do_not_expose_key_or_response(self) -> None:
        for status in (401, 403, 500, 302):
            async with httpx.AsyncClient(transport=httpx.MockTransport(
                lambda request: httpx.Response(status, text=FAKE_KEY)
            )) as client:
                with self.assertRaises(ProviderError) as caught:
                    await CanbosoProvider(FAKE_KEY, client=client).products()
                self.assertNotIn(FAKE_KEY, str(caught.exception))

    async def test_timeout_is_safe(self) -> None:
        def respond(request: httpx.Request) -> httpx.Response:
            raise httpx.ReadTimeout(str(request.url), request=request)
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            with self.assertRaises(ProviderError) as caught:
                await CanbosoProvider(FAKE_KEY, client=client).products()
            self.assertNotIn(FAKE_KEY, str(caught.exception))

    async def test_cached_429_respects_retry_after(self) -> None:
        requests = []
        now = [0.0]
        def respond(request: httpx.Request) -> httpx.Response:
            requests.append(request)
            if len(requests) == 1:
                return httpx.Response(429, headers={"Retry-After": "300"})
            return httpx.Response(200, json=envelope())
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            provider = CachedProvider(CanbosoProvider(FAKE_KEY, client=client), clock=lambda: now[0])
            with self.assertRaises(ProviderRateLimited):
                await provider.products()
            now[0] = 299
            with self.assertRaises(ProviderError):
                await provider.products()
            self.assertEqual(len(requests), 1)
            now[0] = 300
            self.assertEqual(len(await provider.products()), 1)

    async def test_customer_price_stock_and_manual_override(self) -> None:
        async with self.client(envelope()) as client:
            registry = ProviderRegistry((CanbosoProvider(FAKE_KEY, client=client),))
            service = CatalogService(registry, self.database)
            items, failed = await service.items()
            self.assertFalse(failed)
            self.assertEqual(str(items[0].sale_price), "13000 VND")
            view = CatalogView(service)
            screen = await view.render(f"catalog:item:{items[0].key}")
            self.assertIn("13000 VND", screen.text)
            self.assertIn("Stock: 3", screen.text)
            self.assertNotIn("10000", screen.text)
            self.assertNotIn(FAKE_KEY, str(screen.markup))
            with self.database.connect() as connection:
                connection.execute("INSERT INTO providers(id,name,markup_percent) VALUES('canboso','Canboso','80')")
                connection.execute("INSERT INTO products(provider_id,external_id,name,original_cost,currency,manual_price) VALUES('canboso','original-123','Prueba','10000','VND','14000')")
            items, failed = await service.items()
            self.assertEqual(str(items[0].sale_price), "14000 VND")

    async def test_category_markup_for_remote_products(self) -> None:
        with self.database.connect() as connection:
            connection.execute("INSERT INTO categories(id,name,markup_percent) VALUES('account','Cuentas','40')")
        async with self.client(envelope()) as client:
            service = CatalogService(ProviderRegistry((CanbosoProvider(FAKE_KEY, client=client),)), self.database)
            items, failed = await service.items()
        self.assertEqual(str(items[0].sale_price), "14000 VND")

    async def test_default_application_registers_provider_lazily_and_closes_client(self) -> None:
        client = self.client(envelope())
        app = build_application(Settings(token="123456:" + "A" * 35, canboso_api_key=FAKE_KEY, catalog_source="api"), self.database)
        with patch("jv_supply.providers.canboso.httpx.AsyncClient", return_value=client) as factory:
            factory.assert_not_called()
            handlers = app.handlers[0][0].callback.__self__
            screen = await handlers.catalog.render("menu:products")
            self.assertTrue(any("13000 VND" in button.text for row in screen.markup.inline_keyboard for button in row))
            await handlers.catalog.render("menu:products")
            factory.assert_called_once()
            await app.post_shutdown(app)
        self.assertTrue(client.is_closed)

    async def test_query_key_is_redacted_in_http_logs(self) -> None:
        request = httpx.Request("GET", PRODUCTS_URL, params={"key": FAKE_KEY})
        record = logging.LogRecord("httpx", logging.INFO, "", 0, 'HTTP Request: GET %s "200 OK"', (request.url,), None)
        rendered = JsonFormatter((FAKE_KEY,)).format(record)
        self.assertNotIn(FAKE_KEY, rendered)
        self.assertNotIn(str(request.url), rendered)
        self.assertIn("REDACTADO", rendered)

    async def test_no_purchase_capability_and_invalid_settings(self) -> None:
        self.assertFalse(hasattr(CanbosoProvider(FAKE_KEY), "purchase"))
        for timeout in (0, -1, 121, float("nan")):
            with self.subTest(timeout=timeout), self.assertRaises(ValueError):
                CanbosoProvider(FAKE_KEY, timeout=timeout)

    async def test_configuration_reads_key_and_timeout_without_exposing_them(self) -> None:
        with patch.dict("os.environ", {"CANBOSO_API_KEY": FAKE_KEY, "CANBOSO_TIMEOUT_SECONDS": "9"}, clear=True):
            settings = Settings.load(Path(self.temp.name) / "missing.env")
        self.assertEqual(settings.canboso_api_key, FAKE_KEY)
        self.assertEqual(settings.canboso_timeout, 9)
        self.assertNotIn(FAKE_KEY, repr(settings))

    async def test_invalid_timeout_configuration_is_rejected(self) -> None:
        for timeout in ("NaN", "inf", "0", "121", "invalid"):
            with self.subTest(timeout=timeout):
                with patch.dict("os.environ", {"CANBOSO_TIMEOUT_SECONDS": timeout}, clear=True):
                    with self.assertRaises(ValueError):
                        Settings.load(Path(self.temp.name) / "missing.env")
