"""Infraestructura multiproveedor: datos sintéticos, SQLite temporal y ningún pedido."""

import json
import asyncio
import tempfile
import unittest
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx

from jv_supply.catalog_service import CatalogService, product_key
from jv_supply.catalog_ui import CatalogView
from jv_supply.config import Settings
from jv_supply.db.database import Database, SCHEMA_VERSION
from jv_supply.notifications_store import NotificationStore
from jv_supply.notifications_delivery import NotificationDispatcher
from jv_supply.providers.base import ProviderError, ProviderRateLimited, ProviderRegistry
from jv_supply.providers.bite_store import BiteStoreProvider, PRODUCTS_URL
from jv_supply.providers.live_catalog import LiveSnapshotCatalogProvider
from jv_supply.providers.persistent_cache import PersistentCatalogProvider, PublicCatalogCache
from jv_supply.providers.rate_limit import FreshProducts
from jv_supply.restock_store import RestockStore
from jv_supply.restock import RestockService
from jv_supply.users import UserRepository
from tests.test_canboso import FAKE_KEY
from tests.test_catalog import FakeProvider
from tests.test_restock_store import verified


class MultiCatalogTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.database = Database(Path(self.temp.name) / "multi.sqlite3")
        self.database.initialize()
        self.now = [1000.0]

    def provider(self, name, products):
        provider = FakeProvider(products)
        provider.provider_id = name
        return provider

    async def test_same_original_ids_and_names_are_independent_offers(self):
        product = replace(verified(stock="3"), name="MiXeD 🔥 / 30 DÍAS")
        providers = (self.provider("canboso", (product,)), self.provider("bite_store", (product,)))
        service = CatalogService(ProviderRegistry(providers), self.database)
        items, failed = await service.items()
        self.assertFalse(failed)
        self.assertEqual(len(items), 2)
        self.assertEqual(len({item.key for item in items}), 2)
        self.assertTrue(all(item.product.name == product.name for item in items))
        self.assertTrue(all(str(item.sale_price) == "13.00 USD" for item in items))
        view = CatalogView(service)
        listing = await view.render("menu:products")
        self.assertNotIn("Canboso", listing.markup.inline_keyboard[0][0].text)
        self.assertNotIn("Bite Store", listing.markup.inline_keyboard[1][0].text)
        self.assertNotEqual(listing.markup.inline_keyboard[0][0].callback_data, listing.markup.inline_keyboard[1][0].callback_data)
        card = await view.render(listing.markup.inline_keyboard[1][0].callback_data)
        self.assertNotIn("Proveedor:", card.text)
        self.assertIn(product.name, card.text)
        self.assertIn(product.description, card.text)
        self.assertIn("<blockquote>", card.html_text)

    async def test_combined_pagination_keeps_ten_offers_and_original_order(self):
        first = tuple(verified(index) for index in range(123))
        second = tuple(verified(index, "2") for index in range(7))
        # Catálogo original combinado, última página parcial y una sola página.
        for canboso, bite in ((first, second), (first, second[:5]), (first[:3], second[:4]), (first[:6], second[:4])):
            expected_products = canboso + bite
            expected_refs = [("canboso", product.external_id) for product in canboso]
            expected_refs += [("bite_store", product.external_id) for product in bite]
            expected_keys = [product_key(provider, original_id) for provider, original_id in expected_refs]
            total = len(expected_products)
            pages = (total + 9) // 10
            with self.subTest(total=total):
                providers = (self.provider("canboso", canboso), self.provider("bite_store", bite))
                service = CatalogService(ProviderRegistry(providers), self.database)
                items, failed = await service.items()
                self.assertFalse(failed)
                self.assertEqual(tuple(item.product for item in items), expected_products)
                self.assertEqual([(item.provider_id, item.product.external_id) for item in items], expected_refs)
                self.assertEqual([item.key for item in items], expected_keys)
                self.assertEqual(len(set(expected_keys)), total)
                view = CatalogView(service)
                screens = [await view.render(f"catalog:list:{page}") for page in range(pages)]
                seen = []
                for page, screen in enumerate(screens):
                    with self.subTest(total=total, page=page):
                        self.assertEqual((screen.page, screen.pages, screen.total), (page, pages, total))
                        buttons = [button for row in screen.markup.inline_keyboard for button in row]
                        selections = [button for button in buttons if button.callback_data.startswith("catalog:show:")]
                        selected_keys = expected_keys[page*10:(page+1)*10]
                        self.assertEqual(len(selections), min(10, total-page*10))
                        self.assertEqual([button.callback_data for button in selections],
                                         [f"catalog:show:{key}:{page}" for key in selected_keys])
                        self.assertEqual([button.text for button in selections],
                                         [f"{product.name} · 13.00 USD · Stock: {product.stock}"
                                          for product in expected_products[page*10:(page+1)*10]])
                        seen.extend(button.callback_data.split(":")[2] for button in selections)
                        self.assertFalse(any(button.text == f"{page+1}/{pages}" for button in buttons))
                        navigation = [row for row in screen.markup.inline_keyboard
                                      if any(button.text in ("⬅️", "➡️") for button in row)]
                        expected_arrows = []
                        if page > 0:
                            expected_arrows.append(("⬅️", page-1))
                        if page+1 < pages:
                            expected_arrows.append(("➡️", page+1))
                        self.assertEqual([[(button.text, button.callback_data) for button in row] for row in navigation],
                                         [[(label, f"catalog:list:{target}") for label, target in expected_arrows]] if expected_arrows else [])
                        for row in navigation:
                            for button, (_, target) in zip(row, expected_arrows):
                                destination = await view.render(button.callback_data)
                                self.assertEqual(destination, screens[target])
                self.assertEqual(seen, expected_keys)
                self.assertEqual(len(set(seen)), total)
                remaining, failed = await service.items()
                self.assertFalse(failed)
                self.assertEqual(tuple(item.product for item in remaining), expected_products)
                for provider, original in zip(providers, (canboso, bite)):
                    self.assertEqual(provider.products.return_value, original)
                    provider.products.assert_awaited_once()

    async def test_identical_duplicate_ids_are_not_shown_twice(self):
        product = verified()
        service = CatalogService(ProviderRegistry((self.provider("canboso", (product, product)),)), self.database)
        items, failed = await service.items()
        self.assertEqual(len(items), 1)
        self.assertFalse(failed)

    async def test_conflicting_duplicate_ids_do_not_hide_other_provider(self):
        products = (verified(), verified(stock="10"))
        service = CatalogService(ProviderRegistry((self.provider("canboso", products), self.provider("bite_store", (verified(),)))), self.database)
        items, failed = await service.items()
        self.assertTrue(failed)
        self.assertEqual([item.provider_id for item in items], ["bite_store"])

    async def test_active_canboso_ids_preserve_surviving_order_and_append_new_ids(self):
        old = tuple(verified(index) for index in range(123))
        current = (*reversed(old[5:]), *(verified(200+index) for index in range(6)))
        provider = LiveSnapshotCatalogProvider(self.provider("canboso", old), self.provider("canboso", current), current_only=True)
        products = await provider.products()
        self.assertEqual(len(products), 124)
        self.assertEqual([p.external_id for p in products], [p.external_id for p in old[5:]] + [str(200+i) for i in range(6)])
        self.assertEqual(len(old), 123)

    async def test_missing_snapshot_does_not_prevent_fresh_catalog(self):
        snapshot = self.provider("canboso", ())
        snapshot.products.side_effect = ProviderError("No hay extracción de esta clave")
        provider = LiveSnapshotCatalogProvider(snapshot, self.provider("canboso", (verified(),)), current_only=True)
        self.assertEqual(len(await provider.products()), 1)

    async def test_successful_empty_response_does_not_resurrect_archived_products(self):
        provider = LiveSnapshotCatalogProvider(self.provider("canboso", (verified(),)), self.provider("canboso", ()), current_only=True)
        self.assertEqual(await provider.products(), ())

    async def test_persistent_cache_survives_restart_and_marks_failed_refresh_unverified(self):
        raw = self.provider("bite_store", (verified(stock="3"),))
        cache = PublicCatalogCache(self.database, "bite_store", "account")
        provider = PersistentCatalogProvider(raw, cache, clock=lambda: self.now[0])
        self.assertTrue((await provider.products())[0].market_current)
        self.now[0] = 1061
        raw.products.side_effect = ProviderError("No disponible")
        restarted = PersistentCatalogProvider(raw, cache, clock=lambda: self.now[0])
        saved = (await restarted.products())[0]
        self.assertFalse(saved.market_current)
        self.assertEqual(saved.stock, Decimal("3"))
        self.assertEqual(saved.name, verified().name)
        self.assertEqual((await restarted.products())[0], saved)
        self.assertEqual(raw.products.await_count, 2)

    async def test_persistent_cache_is_separated_by_provider_and_account(self):
        cache = PublicCatalogCache(self.database, "bite_store", "account")
        cache.save((verified(),), 1000)
        self.assertIsNone(PublicCatalogCache(self.database, "canboso", "account").load())
        self.assertIsNone(PublicCatalogCache(self.database, "bite_store", "other").load())

    async def test_unverified_data_cannot_replace_verified_cache(self):
        cache = PublicCatalogCache(self.database, "bite_store", "account")
        cache.save((verified(stock="3"),), 1000)
        with self.assertRaises(ProviderError):
            cache.save((replace(verified(stock="99"), market_current=False),), 1060)
        self.assertEqual(cache.load()[1][0].stock, Decimal("3"))

    async def test_public_promotions_and_exact_decimal_price_survive_cache(self):
        product = replace(verified(), promotions=({"public_discount": Decimal("0.123456")},), price_text="Precio original")
        cache = PublicCatalogCache(self.database, "bite_store", "account")
        cache.save((product,), 1000)
        restored = cache.load()[1][0]
        self.assertEqual(restored.promotions, product.promotions)
        self.assertEqual(restored.price_text, product.price_text)
        self.assertEqual(restored.cost, product.cost)

    async def test_verified_monitor_updates_navigation_cache_without_extra_request(self):
        store = RestockStore(self.database, "bite_store", "account")
        token = store.claim_poll(1000, 60)
        store.record(token, (verified(stock="5"),), 1000)
        raw = self.provider("bite_store", ())
        provider = PersistentCatalogProvider(raw, PublicCatalogCache(self.database, "bite_store", "account"), clock=lambda: self.now[0])
        self.assertTrue((await provider.products())[0].market_current)
        raw.products.assert_not_awaited()
        self.assertEqual(store.status()["events"], {})

    async def test_cached_navigation_never_establishes_restock_baseline(self):
        cache = PublicCatalogCache(self.database, "bite_store", "account")
        cache.save((verified(stock="3"),), 1000)
        store = RestockStore(self.database, "bite_store", "account")
        self.assertEqual(store.status()["sync"], {})
        token = store.claim_poll(1060, 60)
        self.assertEqual(store.record(token, (verified(stock="9"),), 1060), 0)
        self.assertEqual(store.status()["events"], {})

    async def test_pre_migration_inventory_is_only_a_stale_fallback_never_fresh_stock(self):
        store = RestockStore(self.database, "canboso", "account")
        token = store.claim_poll(1000, 60)
        store.record(token, (verified(stock="3"),), 1000)
        with self.database.connect() as connection:
            connection.execute("DELETE FROM provider_catalog_cache")  # Solo SQLite temporal del test.
        raw = self.provider("canboso", ())
        raw.products.side_effect = ProviderError("No disponible")
        provider = PersistentCatalogProvider(raw, PublicCatalogCache(self.database, "canboso", "account"), clock=lambda: 1001)
        saved = (await provider.products())[0]
        self.assertFalse(saved.market_current)
        self.assertEqual(saved.stock, Decimal("3"))
        raw.products.assert_awaited_once()

    async def test_stale_provider_failure_keeps_other_provider_available(self):
        raw = self.provider("bite_store", (verified(),))
        cached = PersistentCatalogProvider(raw, PublicCatalogCache(self.database, "bite_store", "account"), clock=lambda: self.now[0])
        await cached.products()
        raw.products.side_effect = ProviderRateLimited(180)
        self.now[0] = 1061
        service = CatalogService(ProviderRegistry((self.provider("canboso", (verified(),)), cached)), self.database)
        items, _ = await service.items()
        self.assertEqual(len(items), 2)
        self.assertTrue(items[0].product.market_current)
        self.assertFalse(items[1].product.market_current)

    async def test_per_provider_limits_do_not_block_another_provider(self):
        raw = self.provider("bite_store", (verified(),))
        limited = FreshProducts(raw, clock=lambda: self.now[0], min_interval=60, wait_for_slot=False)
        await limited.products()
        self.now[0] = 1059
        with self.assertRaises(ProviderRateLimited) as limited_error:
            await limited.products()
        self.assertTrue(limited_error.exception.local)
        independent = FreshProducts(self.provider("canboso", (verified(),)), clock=lambda: self.now[0])
        self.assertEqual(len(await independent.products()), 1)
        raw.products.assert_awaited_once()

    async def test_both_engines_deliver_independently_and_restart_without_duplicates(self):
        settings = Settings(canboso_api_key=FAKE_KEY, restock_enabled=True, restock_private_enabled=True)
        UserRepository(self.database).register(101, "Cliente de prueba", None)
        bot = SimpleNamespace(send_message=AsyncMock(return_value=SimpleNamespace(message_id=77)), send_photo=AsyncMock())
        image = AsyncMock(return_value=None)
        pricing = CatalogService(ProviderRegistry(()), self.database)
        providers = [self.provider(name, (verified(),)) for name in ("canboso", "bite_store")]
        stores = [RestockStore(self.database, provider.provider_id, "account") for provider in providers]
        notifications = [NotificationStore(store, settings, clock=lambda: self.now[0]) for store in stores]
        notifications[0].register_start(101, 101)
        dispatchers = [NotificationDispatcher(store, bot, image, clock=lambda: self.now[0]) for store in notifications]
        def services():
            return [RestockService(settings, store, provider, pricing, announcer=dispatcher, clock=lambda: self.now[0])
                    for store, provider, dispatcher in zip(stores, providers, dispatchers)]
        engines = services()
        await asyncio.gather(*(engine.run_once() for engine in engines))
        bot.send_message.assert_not_awaited()
        self.now[0] = 1060
        providers[0].products.return_value = (verified(stock="3"),)
        providers[1].products.side_effect = ProviderError("API no disponible")
        with self.assertLogs("jv_supply", level="WARNING"):
            await asyncio.gather(*(engine.run_once() for engine in engines))
        self.assertEqual(bot.send_message.await_count, 1)
        self.assertEqual(stores[1].status()["events"], {})
        self.now[0] = 1120
        providers[1].products.side_effect = None
        providers[1].products.return_value = (verified(stock="9"),)
        await asyncio.gather(*(engine.run_once() for engine in engines))
        self.assertEqual(bot.send_message.await_count, 2)
        self.now[0] = 1180
        await asyncio.gather(*(engine.run_once() for engine in services()))
        self.assertEqual(bot.send_message.await_count, 2)
        bot.send_photo.assert_not_awaited()
        for call, provider_id in zip(bot.send_message.call_args_list, ("canboso", "bite_store")):
            button = call.kwargs["reply_markup"].inline_keyboard[0][0]
            self.assertIsNone(button.url)
            self.assertEqual(button.callback_data, "catalog:show:" + product_key(provider_id, "0"))


class BiteReadOnlyTests(unittest.IsolatedAsyncioTestCase):
    async def test_documented_get_endpoint_and_header_never_place_key_in_url(self):
        def respond(request):
            self.assertEqual(request.method, "GET")
            self.assertEqual(str(request.url), PRODUCTS_URL)
            self.assertEqual(request.headers["X-API-Key"], FAKE_KEY)
            self.assertEqual(dict(request.url.params), {})
            return httpx.Response(200, json={"example": "raw document, not a claimed product schema"})
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            result = await BiteStoreProvider(FAKE_KEY, client=client).catalog_document()
            self.assertIn("example", json.loads(result))

    async def test_unverified_price_and_promotion_contract_cannot_create_products(self):
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda request: self.fail("No debe consultar ni inventar productos"))) as client:
            with self.assertRaises(ProviderError):
                await BiteStoreProvider(FAKE_KEY, client=client, decoder=None).products()

    async def test_rejections_do_not_expose_response_or_api_key(self):
        for status in (401, 403, 500):
            async with httpx.AsyncClient(transport=httpx.MockTransport(lambda request: httpx.Response(status, text=FAKE_KEY))) as client:
                with self.assertRaises(ProviderError) as caught:
                    await BiteStoreProvider(FAKE_KEY, client=client).catalog_document()
                self.assertNotIn(FAKE_KEY, str(caught.exception))

    async def test_bite_retry_after_is_propagated_without_retrying_or_ordering(self):
        requests = []
        def respond(request):
            requests.append(request)
            return httpx.Response(429, headers={"Retry-After": "180"})
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            with self.assertRaises(ProviderRateLimited) as caught:
                await BiteStoreProvider(FAKE_KEY, client=client).catalog_document()
        self.assertEqual(caught.exception.retry_after, 180)
        self.assertEqual([request.method for request in requests], ["GET"])

    async def test_redirects_are_not_followed_with_private_authentication(self):
        requests = []
        def respond(request):
            requests.append(request)
            return httpx.Response(302, headers={"Location": "https://other.test/"})
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            with self.assertRaises(ProviderError):
                await BiteStoreProvider(FAKE_KEY, client=client).catalog_document()
        self.assertEqual(len(requests), 1)
        self.assertEqual(requests[0].url.host, "reseller.bite-store.com")

    async def test_key_is_not_in_settings_representation(self):
        self.assertNotIn(FAKE_KEY, repr(Settings(bite_store_api_key=FAKE_KEY)))

    async def test_unknown_price_fields_are_preserved_in_raw_document_without_interpretation(self):
        body = '{"example":{"price":0.123456,"normalPrice":0.9,"promotion":{"unknown_rule":true}}}'
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda request: httpx.Response(200, text=body))) as client:
            document = await BiteStoreProvider(FAKE_KEY, client=client).catalog_document()
        self.assertEqual(document, body)
        self.assertEqual(json.loads(document, parse_float=Decimal)["example"]["price"], Decimal("0.123456"))


class MultiRestockTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.database = Database(Path(self.temp.name) / "queue.sqlite3")
        self.database.initialize()
        self.settings = Settings(canboso_api_key=FAKE_KEY, restock_enabled=True, restock_private_enabled=True)
        UserRepository(self.database).register(101, "Cliente de prueba", None)
        self.stores = [RestockStore(self.database, name, "account") for name in ("canboso", "bite_store")]
        self.notifications = [NotificationStore(store, self.settings, clock=lambda: 900) for store in self.stores]
        self.notifications[0].register_start(101, 101)

    def create_events(self):
        for store, destinations in zip(self.stores, self.notifications):
            token = store.claim_poll(1000, 60)
            self.assertEqual(store.record(token, (verified(),), 1000), 0)
            token = store.claim_poll(1060, 60)
            self.assertEqual(store.record(token, (verified(stock="3"),), 1060), 1)
            destinations.prepare(1060)

    def test_identical_product_ids_create_separate_events_and_links(self):
        self.create_events()
        events = [store.pending((verified(stock="3"),))[0] for store in self.stores]
        self.assertEqual(len({event["id"] for event in events}), 2)
        self.assertNotEqual(product_key("canboso", "0"), product_key("bite_store", "0"))

    def test_private_frequency_limit_is_shared_across_both_providers(self):
        self.create_events()
        left, right = self.notifications
        first = left.ready()[0]
        second = right.ready()[0]
        batch = left.claim(first["delivery_id"], 1060)
        self.assertIsNotNone(batch)
        self.assertIsNone(right.claim(second["delivery_id"], 1060))
        left.finish(batch, "sent", message_id=77)
        self.assertIsNone(right.claim(second["delivery_id"], 1060))
        self.assertEqual(right.due(second["delivery_id"]), 1063)
        self.assertIsNone(right.claim(second["delivery_id"], 1062.999))
        second_batch = right.claim(second["delivery_id"], 1063)
        self.assertIsNotNone(second_batch)
        self.assertIsNone(right.claim(second["delivery_id"], 1063))
        self.assertIsNone(left.claim(first["delivery_id"], 1063))
        right.finish(second_batch, "sent", message_id=78)
        self.assertEqual(left.global_due(), 1066)
        self.assertEqual(right.global_due(), 1066)
        with self.database.connect() as connection:
            times = [row[0] for row in connection.execute('SELECT created_at FROM restock_batches ORDER BY created_at')]
            deliveries = connection.execute('SELECT status,attempts FROM notification_deliveries').fetchall()
        self.assertEqual(times, [1060, 1063])
        self.assertEqual(len(deliveries), 2)
        self.assertTrue(all(row['status'] == 'sent' and row['attempts'] == 1 for row in deliveries))

    def test_baseline_is_independent_for_each_provider(self):
        token = self.stores[0].claim_poll(1000, 60)
        self.stores[0].record(token, (verified(stock="9"),), 1000)
        token = self.stores[1].claim_poll(1060, 60)
        self.assertEqual(self.stores[1].record(token, (verified(stock="100"),), 1060), 0)
        self.assertEqual(self.stores[1].status()["events"], {})

    def test_migration_from_five_preserves_users_inventory_and_silence(self):
        self.create_events()
        self.notifications[0].set_enabled(101, False)
        before = [self.notifications[0].chat(101), self.stores[0].status()]
        with self.database.connect() as connection:
            connection.execute("DROP TABLE provider_catalog_cache")
            connection.execute("PRAGMA user_version=5")
        self.database.initialize()
        self.assertEqual([self.notifications[0].chat(101), self.stores[0].status()], before)
        with self.database.connect() as connection:
            self.assertEqual(connection.execute("PRAGMA user_version").fetchone()[0], SCHEMA_VERSION)
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM provider_catalog_cache").fetchone()[0], 0)
