"""Restock con HTTP y Telegram simulados; nunca se publican anuncios reales."""

import asyncio
import tempfile
import unittest
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
from telegram.error import BadRequest, RetryAfter, TimedOut

from jv_supply.catalog_media import CatalogImage
from jv_supply.catalog_service import CatalogService, product_key
from jv_supply.catalog_ui import text_size
from jv_supply.config import Settings
from jv_supply.db.database import Database
from jv_supply.money import Money
from jv_supply.providers.base import ProviderError, ProviderRateLimited, ProviderRegistry
from jv_supply.providers.canboso import CanbosoProvider, PRODUCTS_URL
from jv_supply.providers.rate_limit import FreshProducts
from jv_supply.restock import RestockAnnouncer, RestockService
from jv_supply.restock_store import RestockStore
from tests.test_canboso import FAKE_KEY, envelope, product_payload
from tests.test_catalog import FakeProvider
from tests.test_restock_store import verified


class RestockTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.database = Database(Path(self.temp.name) / "restock.sqlite3")
        self.database.initialize()
        self.settings = Settings(canboso_api_key=FAKE_KEY, restock_enabled=True, restock_channel_id="-1001234567890")
        self.store = RestockStore(self.database, "canboso", "test-account")
        self.provider = FakeProvider((verified(),))
        self.pricing = CatalogService(ProviderRegistry(()), self.database)
        self.bot = SimpleNamespace(username="jv_supply_test_bot", send_message=AsyncMock(return_value=SimpleNamespace(message_id=1)),
                                   send_photo=AsyncMock(return_value=SimpleNamespace(message_id=2)))
        self.image = AsyncMock(return_value=None)
        self.now = [1000.0]
        self.sleeps = []
        async def sleep(seconds):
            self.sleeps.append(seconds)
            self.now[0] += seconds
        self.announcer = RestockAnnouncer(self.store, self.bot, self.settings.restock_channel_id, self.image,
                                          clock=lambda: self.now[0], sleep=sleep)
        self.service = self.new_service()

    def new_service(self):
        return RestockService(self.settings, self.store, self.provider, self.pricing, announcer=self.announcer, clock=lambda: self.now[0])

    async def tick(self, products: tuple):
        self.provider.products.return_value = products
        result = await self.service.run_once()
        self.now[0] += 60
        return result

    async def test_disabled_system_never_queries_or_publishes(self) -> None:
        self.service.settings = replace(self.settings, restock_enabled=False)
        await self.service.start()
        self.assertFalse(await self.service.run_once())
        self.assertIsNone(self.service.task)
        self.provider.products.assert_not_awaited()
        self.bot.send_message.assert_not_awaited()
        self.bot.send_photo.assert_not_awaited()

    async def test_first_sync_does_not_announce_the_123_products(self) -> None:
        self.assertTrue(await self.tick(tuple(verified(index, "9") for index in range(123))))
        self.bot.send_message.assert_not_awaited()
        self.bot.send_photo.assert_not_awaited()
        self.assertEqual(self.store.status()["events"], {})

    async def test_simultaneous_restock_sends_individual_messages_with_names_prices_and_links(self) -> None:
        await self.tick(tuple(verified(index) for index in range(3)))
        products = tuple(replace(verified(index, str(index + 1)), name=f"🔥 API CodeX™ {index} / 30 DÍAS") for index in range(3))
        await self.tick(products)
        self.assertEqual(self.bot.send_message.await_count, 3)
        for product, message in zip(products, self.bot.send_message.call_args_list):
            call = message.kwargs
            self.assertEqual(call["chat_id"], -1001234567890)
            self.assertIsNone(call["parse_mode"])
            self.assertEqual(call["text"], f"JV SUPPLY | RESTOCK\n\n{product.name}\n\n"
                             f"➕ Añadidas: {product.stock}\nStock actual: {product.stock}\nPrecio: $13.00 USD")
            self.assertEqual([len(row) for row in call["reply_markup"].inline_keyboard], [1])
            button = call["reply_markup"].inline_keyboard[0][0]
            self.assertEqual(button.text, "Buy Now")
            self.assertEqual(button.url, f"https://t.me/JVSupplyBot?start=restock_{product_key('canboso', product.external_id)}")
            self.assertNotIn(FAKE_KEY, button.url)
        self.assertEqual(self.sleeps, [3, 3])
        self.assertEqual(self.store.status()["events"], {"sent": 3})

    async def test_equal_decreasing_and_exhausted_stock_publish_nothing(self) -> None:
        for stock in ("9", "9", "3", "0"):
            await self.tick((verified(stock=stock),))
        self.bot.send_message.assert_not_awaited()

    async def test_repeated_responses_and_restart_do_not_duplicate_sent_events(self) -> None:
        await self.tick((verified(),))
        await self.tick((verified(stock="5"),))
        await self.tick((verified(stock="5"),))
        self.service = self.new_service()
        await self.tick((verified(stock="5"),))
        self.bot.send_message.assert_awaited_once()

    async def test_pending_event_survives_restart_and_requires_fresh_confirmation(self) -> None:
        await self.tick((verified(),))
        self.service.announcer = None
        await self.tick((verified(stock="5"),))
        self.bot.send_message.assert_not_awaited()
        self.service = self.new_service()
        await self.tick((verified(stock="5"),))
        self.bot.send_message.assert_awaited_once()

    async def test_pending_event_is_not_announced_if_stock_disappeared(self) -> None:
        await self.tick((verified(),))
        self.service.announcer = None
        await self.tick((verified(stock="5"),))
        self.service = self.new_service()
        await self.tick((verified(stock="0"),))
        self.bot.send_message.assert_not_awaited()
        self.assertEqual(self.store.status()["events"], {"suppressed": 1})

    async def test_api_429_retry_after_is_persisted_across_restart(self) -> None:
        self.provider.products.side_effect = [ProviderRateLimited(300), (verified(),)]
        self.assertFalse(await self.service.run_once())
        self.now[0] = 1299
        self.service = self.new_service()
        self.assertFalse(await self.service.run_once())
        self.assertEqual(self.provider.products.await_count, 1)
        self.assertEqual(self.store.status()["sync"]["next_poll"], 1300)
        self.now[0] = 1300
        self.assertTrue(await self.service.run_once())
        self.assertEqual(self.provider.products.await_count, 2)
        self.bot.send_message.assert_not_awaited()

    async def test_api_error_keeps_last_success_and_does_not_invent_inventory(self) -> None:
        await self.tick((verified(),))
        self.provider.products.side_effect = ProviderError("DO-NOT-EXPOSE-ERROR")
        self.assertFalse(await self.service.run_once())
        state = self.store.status()
        self.assertEqual(state["sync"]["last_success"], 1000)
        self.assertEqual(state["sync"]["last_error"], "api_error")
        self.assertNotIn("DO-NOT-EXPOSE-ERROR", await self.service.status_text())
        self.bot.send_message.assert_not_awaited()
        self.provider.products.side_effect = None
        self.now[0] += 60
        await self.tick((verified(stock="4"),))
        self.bot.send_message.assert_awaited_once()

    async def test_historical_response_cannot_generate_events(self) -> None:
        await self.tick((verified(),))
        self.assertFalse(await self.tick((replace(verified(stock="99"), market_current=False),)))
        self.assertEqual(self.store.status()["events"], {})
        self.bot.send_message.assert_not_awaited()

    async def test_documented_http_endpoint_is_queried_without_cache(self) -> None:
        requests = []
        def respond(request):
            requests.append(request)
            self.assertEqual(str(request.url.copy_with(query=None)), PRODUCTS_URL)
            self.assertEqual(dict(request.url.params), {"key": FAKE_KEY})
            self.assertEqual(request.method, "GET")
            payload = product_payload()
            payload["availability"]["available"] = 0 if len(requests) == 1 else 4
            return httpx.Response(200, json=envelope([payload]))
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            self.service.provider = CanbosoProvider(FAKE_KEY, client=client)
            await self.service.run_once()
            self.now[0] += 60
            await self.service.run_once()
        self.assertEqual(len(requests), 2)
        self.bot.send_message.assert_awaited_once()
        self.assertIn("Precio: 13000 VND", self.bot.send_message.call_args.kwargs["text"])

    async def test_telegram_timeout_is_not_retried_after_restart(self) -> None:
        await self.tick((verified(),))
        self.bot.send_message.side_effect = TimedOut()
        await self.tick((verified(stock="3"),))
        self.service = self.new_service()
        await self.tick((verified(stock="3"),))
        self.bot.send_message.assert_awaited_once()
        self.assertEqual(self.store.status()["events"], {"uncertain": 1})

    async def test_definite_telegram_rejection_is_reported_without_retry_loop(self) -> None:
        await self.tick((verified(),))
        self.bot.send_message.side_effect = BadRequest("DO-NOT-EXPOSE-ERROR")
        await self.tick((verified(stock="3"),))
        await self.tick((verified(stock="3"),))
        self.bot.send_message.assert_awaited_once()
        self.assertEqual(self.store.status()["events"], {"failed": 1})
        self.assertNotIn("DO-NOT-EXPOSE-ERROR", await self.service.status_text())

    async def test_telegram_429_waits_before_safely_retrying_rejected_send(self) -> None:
        await self.tick((verified(),))
        self.bot.send_message.side_effect = [RetryAfter(180), SimpleNamespace(message_id=7)]
        await self.tick((verified(stock="3"),))
        await self.tick((verified(stock="3"),))
        self.assertEqual(self.bot.send_message.await_count, 1)
        self.now[0] = 1240
        await self.tick((verified(stock="3"),))
        self.assertEqual(self.bot.send_message.await_count, 2)
        self.assertEqual(self.store.status()["events"], {"sent": 1})

    async def test_verified_original_photo_is_used_without_generic_images(self) -> None:
        self.image.return_value = CatalogImage(b"verified-original-image", "verified-digest")
        await self.tick((verified(),))
        await self.tick((verified(stock="3"),))
        self.bot.send_photo.assert_awaited_once()
        self.bot.send_message.assert_not_awaited()
        call = self.bot.send_photo.call_args.kwargs
        self.assertIn("Producto 0", call["caption"])
        self.assertEqual(call["caption"], "JV SUPPLY | RESTOCK\n\nProducto 0\n\n"
                         "➕ Añadidas: 3\nStock actual: 3\nPrecio: $13.00 USD")
        self.assertLessEqual(text_size(call["caption"]), 1024)
        self.assertIsNone(call["parse_mode"])

    async def test_telegram_retry_after_starts_when_rejection_is_received(self) -> None:
        await self.tick((verified(),))
        async def reject(**kwargs):
            self.now[0] += 20
            raise RetryAfter(180)
        self.bot.send_message.side_effect = reject
        await self.tick((verified(stock="3"),))
        self.assertFalse(self.store.notification_due(self.settings.restock_channel_id, 1259))
        self.assertTrue(self.store.notification_due(self.settings.restock_channel_id, 1260))

    async def test_large_names_are_preserved_in_individual_messages_with_bounded_queue(self) -> None:
        originals = tuple(replace(verified(index), name="🧩" * 256) for index in range(12))
        await self.tick(originals)
        current = tuple(replace(product, stock=product.stock + 1) for product in originals)
        await self.tick(current)
        self.assertEqual(self.bot.send_message.await_count, 10)
        self.assertEqual(self.store.status()["events"].get("pending"), 2)
        for call in self.bot.send_message.call_args_list:
            self.assertLessEqual(text_size(call.kwargs["text"]), 4096)
            self.assertIn("🧩" * 256, call.kwargs["text"])
        await self.tick(current)
        self.assertEqual(self.bot.send_message.await_count, 12)
        self.assertEqual(self.store.status()["events"], {"sent": 12})

    async def test_start_twice_creates_only_one_background_task(self) -> None:
        self.service._run = AsyncMock(side_effect=asyncio.Event().wait)
        await self.service.start()
        task = self.service.task
        await self.service.start()
        self.assertIs(self.service.task, task)
        await self.service.stop()
        self.assertIsNone(self.service.task)
        self.provider.products.assert_not_awaited()

    async def test_shared_request_gate_spaces_requests_and_honors_retry_after(self) -> None:
        clock = [1000.0]
        async def sleep(seconds):
            clock[0] += seconds
        raw = FakeProvider((verified(),))
        source = FreshProducts(raw, clock=lambda: clock[0], sleep=sleep)
        await source.products()
        await source.products()
        self.assertGreaterEqual(clock[0], 1002)
        raw.products.side_effect = ProviderRateLimited(300)
        with self.assertRaises(ProviderRateLimited):
            await source.products()
        calls = raw.products.await_count
        with self.assertRaises(ProviderRateLimited):
            await source.products()
        self.assertEqual(raw.products.await_count, calls)

    async def test_price_override_matches_catalog_without_changes_to_cost(self) -> None:
        with self.database.connect() as connection:
            connection.execute("INSERT INTO providers(id,name) VALUES('canboso','Canboso')")
            connection.execute("INSERT INTO products(provider_id,external_id,name,original_cost,currency,manual_price) "
                               "VALUES('canboso','0','Producto 0','10','USD','19.99')")
        await self.tick((verified(),))
        await self.tick((verified(stock="2"),))
        self.assertIn("Precio: $19.99 USD", self.bot.send_message.call_args.kwargs["text"])
        self.assertEqual(str(self.provider.products.return_value[0].cost), "10.00 USD")

    async def test_exact_template_reports_thirty_added_units_and_final_price(self) -> None:
        original = replace(verified(stock="5"), name="🔥 iPhone™ / eSIM — 30 DÍAS", cost=Money(Decimal("6.15"), "USD"))
        await self.tick((original,))
        await self.tick((replace(original, stock=Decimal("35")),))
        self.bot.send_message.assert_awaited_once()
        text = self.bot.send_message.call_args.kwargs["text"]
        self.assertEqual(text, "JV SUPPLY | RESTOCK\n\n🔥 iPhone™ / eSIM — 30 DÍAS\n\n"
                         "➕ Añadidas: 30\nStock actual: 35\nPrecio: $8.00 USD")
        self.assertEqual(original.stock, Decimal("5"))
        self.assertEqual(original.cost.amount, Decimal("6.15"))

    async def test_consecutive_increases_generate_independent_notices(self) -> None:
        for stock in ("5", "35", "40", "47"):
            await self.tick((verified(stock=stock),))
        self.assertEqual(self.bot.send_message.await_count, 3)
        for call, added, current in zip(self.bot.send_message.call_args_list, (30, 5, 7), (35, 40, 47)):
            self.assertIn(f"➕ Añadidas: {added}\nStock actual: {current}\n", call.kwargs["text"])
        self.assertEqual(self.store.status()["events"], {"sent": 3})

    async def test_restart_preserves_each_pending_increment_of_same_product(self) -> None:
        await self.tick((verified(stock="5"),))
        self.service.announcer = None
        await self.tick((verified(stock="35"),))
        await self.tick((verified(stock="40"),))
        self.service = self.new_service()
        await self.tick((verified(stock="40"),))
        self.assertEqual(self.bot.send_message.await_count, 2)
        for call, added in zip(self.bot.send_message.call_args_list, (30, 5)):
            self.assertIn(f"➕ Añadidas: {added}\nStock actual: 40\n", call.kwargs["text"])
        self.service = self.new_service()
        await self.tick((verified(stock="40"),))
        self.assertEqual(self.bot.send_message.await_count, 2)
        self.assertEqual(self.store.status()["events"], {"sent": 2})

    async def test_new_product_notice_precedes_later_verified_restock(self) -> None:
        await self.tick((verified(),))
        await self.tick((verified(), verified(999, "5")))
        self.bot.send_message.assert_awaited_once()
        self.assertEqual(self.bot.send_message.call_args.kwargs["text"],
                         "JV SUPPLY | NUEVO PRODUCTO\n\nProducto 999\n\nStock actual: 5\nPrecio: $13.00 USD")
        await self.tick((verified(), verified(999, "8")))
        self.assertEqual(self.bot.send_message.await_count, 2)
        self.assertIn("Producto 999\n\n➕ Añadidas: 3\nStock actual: 8\n", self.bot.send_message.call_args.kwargs["text"])

    async def test_unknown_initial_quantity_is_not_assumed_to_be_zero(self) -> None:
        await self.tick((verified(stock=None),))
        await self.tick((verified(stock="9"),))
        self.bot.send_message.assert_not_awaited()
        await self.tick((verified(stock="10"),))
        self.assertIn("➕ Añadidas: 1\nStock actual: 10\n", self.bot.send_message.call_args.kwargs["text"])

    async def test_expired_verified_response_cannot_flush_persistent_queue(self) -> None:
        await self.tick((verified(),))
        self.service.announcer = None
        await self.tick((verified(stock="5"),))
        products = (verified(stock="5"),)
        events = self.store.pending(products)
        items = await self.pricing.price_products("canboso", products)
        await self.announcer.publish(events, items, self.now[0] - 60)
        self.bot.send_message.assert_not_awaited()
        self.assertEqual(self.store.status()["events"], {"pending": 1})

    async def test_queue_waits_for_confirmation_when_current_stock_is_unknown_or_missing(self) -> None:
        await self.tick((verified(),))
        self.service.announcer = None
        await self.tick((verified(stock="4"),))
        self.service = self.new_service()
        await self.tick((verified(stock=None),))
        await self.tick(())
        self.bot.send_message.assert_not_awaited()
        self.assertEqual(self.store.status()["events"], {"pending": 1})
        await self.tick((verified(stock="4"),))
        self.bot.send_message.assert_awaited_once()

    async def test_retry_after_pauses_queue_and_restart_does_not_repeat_first_notice(self) -> None:
        await self.tick(tuple(verified(index) for index in range(3)))
        self.bot.send_message.side_effect = [SimpleNamespace(message_id=1), RetryAfter(180),
                                             SimpleNamespace(message_id=2), SimpleNamespace(message_id=3)]
        current = tuple(verified(index, "2") for index in range(3))
        await self.tick(current)
        self.assertEqual(self.bot.send_message.await_count, 2)
        await self.tick(current)
        self.assertEqual(self.bot.send_message.await_count, 2)
        self.service = self.new_service()
        self.now[0] = 1243
        await self.tick(current)
        self.assertEqual(self.bot.send_message.await_count, 4)
        self.assertEqual(self.store.status()["events"], {"sent": 3})

    async def test_uncertain_delivery_does_not_prevent_later_distinct_restock(self) -> None:
        await self.tick((verified(),))
        self.bot.send_message.side_effect = TimedOut()
        await self.tick((verified(stock="3"),))
        self.bot.send_message.side_effect = None
        await self.tick((verified(stock="5"),))
        self.assertEqual(self.bot.send_message.await_count, 2)
        self.assertIn("➕ Añadidas: 2\nStock actual: 5\n", self.bot.send_message.call_args.kwargs["text"])
        self.assertEqual(self.store.status()["events"], {"uncertain": 1, "sent": 1})

    async def test_individual_notices_preserve_currency_precision_and_markup(self) -> None:
        for currency, expected in (("USD", "$13.00 USD"), ("VND", "13 VND"), ("KWD", "13.000 KWD")):
            with self.subTest(currency=currency):
                original = replace(verified(), cost=Money(Decimal("10"), currency))
                await self.tick((original,))
                self.bot.send_message.reset_mock()
                await self.tick((replace(original, stock=Decimal("1")),))
                self.bot.send_message.assert_awaited_once()
                self.assertTrue(self.bot.send_message.call_args.kwargs["text"].endswith(f"Precio: {expected}"))
                self.assertEqual(original.cost.currency, currency)
                self.assertEqual(original.cost.amount, Decimal("10"))

    async def test_slow_sending_stops_before_verified_response_expires(self) -> None:
        await self.tick(tuple(verified(index) for index in range(3)))
        async def slow_send(**kwargs):
            self.now[0] += 31
            return SimpleNamespace(message_id=1)
        self.bot.send_message.side_effect = slow_send
        current = tuple(verified(index, "2") for index in range(3))
        await self.tick(current)
        self.assertEqual(self.bot.send_message.await_count, 2)
        self.assertEqual(self.store.status()["events"], {"sent": 2, "pending": 1})
        self.bot.send_message.side_effect = None
        await self.tick(current)
        self.assertEqual(self.bot.send_message.await_count, 3)
