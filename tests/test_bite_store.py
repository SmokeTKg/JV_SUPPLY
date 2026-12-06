"""Contrato observado de Bite Store; HTTP simulado, sin datos privados ni pedidos."""

import copy
import json
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx

from jv_supply.catalog_service import CatalogService, product_key
from jv_supply.bot import build_application
from jv_supply.config import Settings
from jv_supply.db.database import Database
from jv_supply.providers.base import ProviderError, ProviderRateLimited, ProviderRegistry
from jv_supply.providers.bite_store import BiteStoreProvider, PRODUCTS_URL, parse_product, page_metadata
from jv_supply.restock_store import RestockStore, encode_product, decode_product
from tests.test_canboso import FAKE_KEY


def raw_product(index=0):
    # Campos observados; valores sintéticos exclusivamente para pruebas.
    return {"id": f"test-{index}", "name": f"MiXeD 🔥 / 30 DÍAS {index}",
            "name_html": "<b>Nombre decorado que no reemplaza name</b>",
            "description": "Descripción original\n• Lista\nGarantía del proveedor.",
            "price": 10, "normalPrice": 10, "priceType": "normal", "tierAppliedAtQuantity": 1,
            "stock": 3, "inStock": True, "sold": 0, "categoryId": 7,
            "deliveryType": "automatic", "emoji": "🧩", "emoji_id": "", "premiumEmoji": "",
            "currency": "USD", "promotion": {"flashSale": {"active": False},
                "percentageDiscount": {"active": False}, "quantityTiers": [],
                "priority": "flash_then_quantity_tier_then_percentage_discount"}}


def page(items, *, page=1, per_page=100, total=None):
    return {"products": items, "count": len(items), "page": page,
            "perPage": per_page, "total": len(items) if total is None else total}


class BiteMappingTests(unittest.TestCase):
    def test_mapping_preserves_original_name_description_currency_and_stock(self):
        data = raw_product()
        original = copy.deepcopy(data)
        product = parse_product(data)
        self.assertEqual(product.external_id, data["id"])
        self.assertEqual(product.name, data["name"])
        self.assertEqual(product.description, data["description"])
        self.assertEqual(product.emoji, data["emoji"])
        self.assertEqual(product.cost.currency, "USD")
        self.assertEqual(product.cost.amount, Decimal("10"))
        self.assertEqual(product.normal_price.amount, Decimal("10"))
        self.assertEqual(product.stock, Decimal("3"))
        self.assertTrue(product.market_current)
        self.assertEqual(product.category, "bite_store:7")
        self.assertEqual(data, original)

    def test_api_effective_price_is_not_discounted_again(self):
        data = raw_product()
        data.update(price=Decimal("7.25"), normalPrice=Decimal("10"), priceType="tipo_de_promocion_del_servidor")
        data["promotion"]["flashSale"]["active"] = True
        data["promotion"]["percentageDiscount"]["active"] = True
        data["promotion"]["quantityTiers"] = [{"minQty": 5, "unitPrice": Decimal("6.50")}]
        product = parse_product(data)
        self.assertEqual(product.cost.amount, Decimal("7.25"))
        self.assertEqual(product.normal_price.amount, Decimal("10"))
        self.assertEqual(product.promotions, (data["promotion"],))
        self.assertEqual(product.quoted_quantity, Decimal(1))

    def test_volume_quote_is_not_used_as_individual_sale_price(self):
        data = raw_product()
        data["tierAppliedAtQuantity"] = 5
        with self.assertRaises(ValueError):
            parse_product(data)

    def test_missing_or_unsupported_currency_does_not_default_to_usd(self):
        for currency in (None, "", "UNKNOWN"):
            with self.subTest(currency=currency), self.assertRaises(ValueError):
                parse_product({**raw_product(), "currency": currency})

    def test_zero_stock_and_unknown_stock_remain_distinct(self):
        zero = parse_product({**raw_product(), "stock": 0, "inStock": False})
        unknown = parse_product({**raw_product(), "stock": None, "inStock": False})
        self.assertEqual(zero.stock, Decimal(0))
        self.assertIsNone(unknown.stock)
        with self.assertRaises(ValueError):
            parse_product({**raw_product(), "stock": 3, "inStock": False})

    def test_null_category_and_description_do_not_invent_provider_text(self):
        product = parse_product({**raw_product(), "categoryId": None, "description": None})
        self.assertEqual(product.category, "bite_store")
        self.assertEqual(product.description, "")

    def test_prices_and_promotion_context_survive_sqlite_serialization(self):
        data = raw_product()
        data.update(price=Decimal("7.123456"), normalPrice=Decimal("10.654321"))
        product = parse_product(data)
        restored = decode_product(encode_product(product))
        self.assertEqual(restored.cost, product.cost)
        self.assertEqual(restored.normal_price, product.normal_price)
        self.assertEqual(restored.price_type, product.price_type)
        self.assertEqual(restored.quoted_quantity, product.quoted_quantity)
        self.assertEqual(restored.promotions, product.promotions)
        self.assertFalse(restored.market_current)
        # Los registros ya guardados carecen de estos metadatos nuevos.
        legacy = json.loads(encode_product(product), parse_float=Decimal)
        for key in ("normal_amount", "price_type", "quoted_quantity"):
            legacy.pop(key)
        from jv_supply.extraction.documents import encode_document
        previous = decode_product(encode_document(legacy))
        self.assertEqual((previous.name, previous.cost, previous.stock), (product.name, product.cost, product.stock))
        self.assertIsNone(previous.normal_price)
        self.assertIsNone(previous.price_type)
        self.assertIsNone(previous.quoted_quantity)

    def test_invalid_price_and_quantity_values_are_not_coerced(self):
        for field, value in (("price", "10"), ("price", True), ("price", Decimal("NaN")),
                             ("stock", -1), ("normalPrice", -1), ("tierAppliedAtQuantity", True)):
            with self.subTest(field=field, value=value), self.assertRaises(ValueError):
                parse_product({**raw_product(), field: value})


class BitePaginationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.now = [1000.0]
        self.sleeps = []
        self.requests = []

    async def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now[0] += seconds

    def provider(self, client):
        return BiteStoreProvider(FAKE_KEY, client=client, clock=lambda: self.now[0], sleep=self.sleep)

    async def test_fetches_both_pages_for_168_products_with_original_order(self):
        def respond(request):
            self.requests.append(request)
            self.assertEqual(request.method, "GET")
            self.assertEqual(request.headers["X-API-Key"], FAKE_KEY)
            number = int(request.url.params.get("page", "1"))
            start, stop = (0, 100) if number == 1 else (100, 168)
            return httpx.Response(200, json=page([raw_product(i) for i in range(start, stop)], page=number, total=168))
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            provider = self.provider(client)
            self.assertTrue(provider.contract_verified)
            products = await provider.products()
        self.assertEqual(len(products), 168)
        self.assertEqual([product.external_id for product in products], [f"test-{i}" for i in range(168)])
        self.assertEqual([dict(request.url.params) for request in self.requests], [{}, {"page": "2"}])
        self.assertTrue(all(str(request.url.copy_with(query=None)) == PRODUCTS_URL for request in self.requests))
        self.assertEqual(len(self.sleeps), 1)
        self.assertGreaterEqual(self.sleeps[0], 2)

    async def test_api_empty_catalog_is_valid_and_does_not_request_more_pages(self):
        def respond(request):
            self.requests.append(request)
            return httpx.Response(200, json=page([]))
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            self.assertEqual(await self.provider(client).products(), ())
        self.assertEqual(len(self.requests), 1)

    async def test_duplicate_id_across_pages_rejects_entire_result(self):
        def respond(request):
            number = int(request.url.params.get("page", "1"))
            return httpx.Response(200, json=page([raw_product(0)], page=number, per_page=1, total=2))
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            with self.assertRaises(ProviderError):
                await self.provider(client).products()

    async def test_changed_total_or_page_size_during_scan_is_not_accepted(self):
        for changed in ({"total": 3}, {"perPage": 2}):
            def respond(request):
                number = int(request.url.params.get("page", "1"))
                body = page([raw_product(number)], page=number, per_page=1, total=2)
                if number == 2:
                    body.update(changed)
                return httpx.Response(200, json=body)
            self.now[0] += 60
            async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
                with self.subTest(changed=changed), self.assertRaises(ProviderError):
                    await self.provider(client).products()

    async def test_ignored_page_parameter_does_not_publish_first_page_twice(self):
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda request:
                httpx.Response(200, json=page([raw_product()], per_page=1, total=2)))) as client:
            with self.assertRaises(ProviderError):
                await self.provider(client).products()

    async def test_second_page_http_failure_never_returns_a_partial_catalog(self):
        def respond(request):
            if "page" in request.url.params:
                return httpx.Response(500, text="PRIVATE-RESPONSE " + FAKE_KEY)
            return httpx.Response(200, json=page([raw_product()], per_page=1, total=2))
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            with self.assertRaises(ProviderError) as caught:
                await self.provider(client).products()
        self.assertNotIn(FAKE_KEY, str(caught.exception))

    async def test_second_page_429_keeps_retry_after_for_next_attempt(self):
        def respond(request):
            self.requests.append(request)
            if "page" in request.url.params:
                return httpx.Response(429, headers={"Retry-After": "180"})
            return httpx.Response(200, json=page([raw_product()], per_page=1, total=2))
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            provider = self.provider(client)
            with self.assertRaises(ProviderRateLimited) as caught:
                await provider.products()
            self.assertEqual(caught.exception.retry_after, 180)
            with self.assertRaises(ProviderRateLimited):
                await provider.products()
        self.assertEqual(len(self.requests), 2)

    async def test_boolean_or_incomplete_pagination_metadata_is_rejected(self):
        for change in ({"count": True}, {"count": 0}, {"page": 2}, {"total": 3}, {"perPage": 0}):
            data = {**page([raw_product()]), **change}
            with self.subTest(change=change), self.assertRaises(ValueError):
                page_metadata(data, 1)

    async def test_overlong_scan_never_claims_fresh_inventory(self):
        async def delayed(seconds):
            self.now[0] += 61
        def respond(request):
            number = int(request.url.params.get("page", "1"))
            return httpx.Response(200, json=page([raw_product(number)], page=number, per_page=1, total=2))
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            provider = BiteStoreProvider(FAKE_KEY, client=client, clock=lambda: self.now[0], sleep=delayed)
            with self.assertRaises(ProviderError):
                await provider.products()

    async def test_30_percent_markup_uses_api_price_not_normal_price(self):
        data = raw_product()
        data.update(price=Decimal("7.25"), normalPrice=Decimal("10"))
        with tempfile.TemporaryDirectory() as directory:
            database = Database(Path(directory) / "pricing.sqlite3")
            database.initialize()
            item = (await CatalogService(ProviderRegistry(()), database).price_products("bite_store", (parse_product(data),)))[0]
            self.assertEqual(str(item.sale_price), "9.43 USD")
            self.assertEqual(item.product.cost.amount, Decimal("7.25"))

    async def test_failed_page_does_not_change_verified_restock_reference(self):
        with tempfile.TemporaryDirectory() as directory:
            database = Database(Path(directory) / "restock.sqlite3")
            database.initialize()
            store = RestockStore(database, "bite_store", "test-account")
            token = store.claim_poll(1000, 60)
            store.record(token, (parse_product(raw_product()),), 1000)
            before = store.status()
            def respond(request):
                if "page" in request.url.params:
                    return httpx.Response(500)
                return httpx.Response(200, json=page([{**raw_product(), "stock": 30}], per_page=1, total=2))
            async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
                with self.assertRaises(ProviderError):
                    await self.provider(client).products()
            self.assertEqual(store.status(), before)
            self.assertEqual(store.stored_product(product_key("bite_store", "test-0")).stock, Decimal(3))

    async def test_verified_bite_pages_create_successive_events_without_duplicates_after_restart(self):
        stock = [3]
        def respond(request):
            return httpx.Response(200, json=page([{**raw_product(), "stock": stock[0]}]))
        with tempfile.TemporaryDirectory() as directory:
            database = Database(Path(directory) / "events.sqlite3")
            database.initialize()
            async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
                provider = self.provider(client)
                expected_counts = (0, 1, 1, 0)
                for new_stock, expected in zip((3, 6, 9, 9), expected_counts):
                    stock[0] = new_stock
                    self.now[0] += 60
                    # Instancia nueva sobre SQLite existente: reinicio sin perder referencia.
                    store = RestockStore(database, "bite_store", "test-account")
                    products = await provider.products()
                    token = store.claim_poll(self.now[0], 60)
                    self.assertEqual(store.record(token, products, self.now[0]), expected)
                with database.connect() as connection:
                    rows = connection.execute("SELECT previous_stock,stock FROM restock_events ORDER BY revision").fetchall()
                self.assertEqual([tuple(row) for row in rows], [("3", "6"), ("6", "9")])

    async def test_factory_connects_both_verified_monitors_to_one_telegram_application(self):
        with tempfile.TemporaryDirectory() as directory:
            database = Database(Path(directory) / "startup.sqlite3")
            database.initialize()
            settings = Settings(token="123456:" + "A" * 35, canboso_api_key=FAKE_KEY,
                                bite_store_api_key=FAKE_KEY, restock_enabled=True, restock_private_enabled=True)
            app = build_application(settings, database)
            workers = app.bot_data["restock_services"]
            self.assertEqual(set(workers), {"canboso", "bite_store"})
            self.assertTrue(all(worker.provider is not None for worker in workers.values()))
            self.assertEqual({provider.provider_id for provider in workers["bite_store"].pricing.registry.all()}, {"canboso", "bite_store"})
            try:
                with patch("telegram.ext.Updater.start_polling", new=AsyncMock()) as polling:
                    with patch.object(workers["canboso"], "start", new=AsyncMock()) as first, \
                         patch.object(workers["bite_store"], "start", new=AsyncMock()) as second:
                        await app.post_init(app)
                        first.assert_awaited_once()
                        second.assert_awaited_once()
                    polling.assert_not_awaited()
                self.assertEqual(workers["bite_store"].settings.restock_interval, 60)
            finally:
                await app.post_shutdown(app)
