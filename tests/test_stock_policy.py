"""Stock y política comercial: HTTP/Telegram simulados y SQLite temporal solamente."""

import copy
import tempfile
import unittest
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import httpx

from jv_supply.catalog_service import CatalogService, product_key
from jv_supply.catalog_ui import CatalogView
from jv_supply.config import Settings
from jv_supply.db.database import Database
from jv_supply.notifications_delivery import NotificationDispatcher
from jv_supply.notifications_store import NotificationStore
from jv_supply.providers.base import ProviderRegistry
from jv_supply.providers.bite_store import BiteStoreProvider, parse_product as parse_bite
from jv_supply.providers.canboso import CanbosoProvider, parse_product as parse_canboso
from jv_supply.restock import RestockAnnouncer, RestockService, announcement
from jv_supply.restock_store import RestockStore
from jv_supply.users import UserRepository
from tests.test_bite_store import raw_product, page
from tests.test_canboso import FAKE_KEY, product_payload, envelope
from tests.test_catalog import FakeProvider
from tests.test_restock_store import verified


class StockMappingTests(unittest.TestCase):
    def test_canboso_zero_and_positive_are_exact_quantities_without_mutating_raw_data(self):
        for stock in (0, 3, Decimal("2.5")):
            data = product_payload()
            data["availability"]["available"] = stock
            original = copy.deepcopy(data)
            product = parse_canboso(data)
            self.assertEqual(product.stock, Decimal(stock))
            self.assertIs(product.available, stock > 0)
            self.assertEqual(data, original)

    def test_canboso_missing_and_null_quantities_are_unknown_even_when_sales_exist(self):
        for missing in (False, True):
            data = product_payload()
            if missing:
                del data["availability"]["available"]
            else:
                data["availability"]["available"] = None
            product = parse_canboso(data)
            self.assertIsNone(product.stock)
            self.assertIsNone(product.available)
            self.assertEqual(product.sold, Decimal(12))

    def test_canboso_invalid_quantities_and_structures_are_rejected_not_zero(self):
        for value in (True, False, "0", "3", -1, Decimal("NaN"), Decimal("Infinity"), [], {}):
            with self.subTest(value=value), self.assertRaises(ValueError):
                data = product_payload()
                data["availability"]["available"] = value
                parse_canboso(data)
        for availability in (None, [], "0"):
            with self.subTest(availability=availability), self.assertRaises(ValueError):
                parse_canboso({**product_payload(), "availability": availability})

    def test_bite_zero_and_positive_quantities_agree_with_availability_and_preserve_raw_data(self):
        for stock in (0, 3, Decimal("2.5")):
            data = {**raw_product(), "stock": stock, "inStock": stock > 0}
            original = copy.deepcopy(data)
            product = parse_bite(data)
            self.assertEqual(product.stock, Decimal(stock))
            self.assertIs(product.available, stock > 0)
            self.assertEqual(data, original)

    def test_bite_null_is_unknown_and_missing_or_invalid_is_rejected_not_zero(self):
        for available in (True, False):
            product = parse_bite({**raw_product(), "stock": None, "inStock": available})
            self.assertIsNone(product.stock)
        data = raw_product()
        del data["stock"]
        with self.assertRaises(ValueError):
            parse_bite(data)
        for value in (True, False, "0", "3", -1, Decimal("NaN"), Decimal("Infinity"), [], {}):
            with self.subTest(value=value), self.assertRaises(ValueError):
                parse_bite({**raw_product(), "stock": value})

    def test_bite_contradictory_or_missing_boolean_does_not_invent_availability(self):
        for stock, available in ((0, True), (3, False), (0, None), (3, 1)):
            with self.subTest(stock=stock, available=available), self.assertRaises(ValueError):
                parse_bite({**raw_product(), "stock": stock, "inStock": available})


class StockPolicyTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)

    def harness(self, provider_id):
        database = Database(Path(self.temp.name) / (provider_id + ".sqlite3"))
        database.initialize()
        state = SimpleNamespace(database=database, now=[1000.0], provider_id=provider_id)
        state.settings = Settings(canboso_api_key=FAKE_KEY, bite_store_api_key=FAKE_KEY,
                                  restock_enabled=True, restock_private_enabled=True,
                                  restock_channel_enabled=True, restock_channel_id="-1001234567890")
        state.provider = FakeProvider(())
        state.provider.provider_id = provider_id
        state.pricing = CatalogService(ProviderRegistry(()), database)
        state.bot = SimpleNamespace(send_message=AsyncMock(return_value=SimpleNamespace(message_id=1)), send_photo=AsyncMock())
        state.image = AsyncMock(return_value=None)
        async def sleep(seconds):
            state.now[0] += seconds
        state.sleep = sleep
        self.reopen(state)
        UserRepository(database).register(101, "Cliente simulado", None)
        state.notifications.register_start(101, 101)
        return state

    def reopen(self, state):
        state.store = RestockStore(state.database, state.provider_id, "stock-policy-test")
        state.notifications = NotificationStore(state.store, state.settings, clock=lambda: state.now[0])
        dispatcher = NotificationDispatcher(state.notifications, state.bot, state.image, clock=lambda: state.now[0], sleep=state.sleep)
        state.service = RestockService(state.settings, state.store, state.provider, state.pricing,
                                       announcer=dispatcher, clock=lambda: state.now[0])

    async def tick(self, state, products):
        state.provider.products.return_value = products
        result = await state.service.run_once()
        state.now[0] += 60
        return result

    def events(self, state):
        with state.database.connect() as connection:
            return [dict(row) for row in connection.execute("SELECT * FROM restock_events ORDER BY revision,rowid").fetchall()]

    def deliveries(self, state):
        with state.database.connect() as connection:
            return [dict(row) for row in connection.execute("SELECT * FROM notification_deliveries ORDER BY rowid").fetchall()]

    async def test_both_providers_keep_new_zero_in_catalog_and_only_announce_its_later_restock(self):
        for provider_id in ("canboso", "bite_store"):
            state = self.harness(provider_id)
            await self.tick(state, (verified(),))
            product = replace(verified(1), name="Elevenlab MiXeD™ 🧩 / 3M")
            await self.tick(state, (verified(), product))
            state.bot.send_message.assert_not_awaited()
            state.bot.send_photo.assert_not_awaited()
            self.assertEqual(self.deliveries(state), [])
            self.assertEqual([(row["kind"], row["status"]) for row in self.events(state)], [("new", "suppressed")])
            view = CatalogView(CatalogService(ProviderRegistry((state.provider,)), state.database))
            listing = await view.render("menu:products")
            self.assertEqual(listing.total, 2)
            card = await view.render(f"catalog:show:{product_key(provider_id, product.external_id)}")
            self.assertIn("Stock: 0\n", card.text)
            self.assertIn("Stock: 0", card.text)
            await self.tick(state, (verified(), replace(product, stock=Decimal(5), available=True)))
            self.assertEqual(state.bot.send_message.await_count, 2)
            self.assertEqual({call.kwargs["chat_id"] for call in state.bot.send_message.call_args_list}, {101, -1001234567890})
            for call in state.bot.send_message.call_args_list:
                self.assertEqual(call.kwargs["text"], f"JV SUPPLY | RESTOCK\n\n{product.name}\n\n➕ Añadidas: 5\nStock actual: 5\nPrecio: $13.00 USD")
            private = next((call.kwargs for call in state.bot.send_message.call_args_list if call.kwargs["chat_id"] == 101), None)
            self.assertIsNotNone(private, "Falta el aviso privado esperado para el destinatario simulado 101")
            self.assertEqual(private["reply_markup"].inline_keyboard[0][0].callback_data, "catalog:show:" + product_key(provider_id, product.external_id))

    async def test_unknown_new_waits_until_first_verified_positive_quantity_without_inventing_added_units(self):
        for provider_id in ("canboso", "bite_store"):
            state = self.harness(provider_id)
            await self.tick(state, (verified(),))
            await self.tick(state, (verified(), verified(1, None)))
            state.bot.send_message.assert_not_awaited()
            self.assertIsNone(self.events(state)[0]["stock"])
            self.reopen(state)
            await self.tick(state, (verified(), verified(1, "7")))
            self.assertEqual(state.bot.send_message.await_count, 2)
            self.assertTrue(all("NUEVO PRODUCTO" in call.kwargs["text"] and "Añadidas" not in call.kwargs["text"]
                                for call in state.bot.send_message.call_args_list))
            self.assertEqual(len(self.events(state)), 1)
            await self.tick(state, (verified(), verified(1, "7")))
            self.assertEqual(state.bot.send_message.await_count, 2)

    async def test_unknown_then_zero_then_positive_suppresses_old_deliveries_and_sends_one_restock_per_target(self):
        for provider_id in ("canboso", "bite_store"):
            state = self.harness(provider_id)
            await self.tick(state, (verified(),))
            await self.tick(state, (verified(), verified(1, None)))
            self.assertEqual(len(self.deliveries(state)), 2)
            await self.tick(state, (verified(), verified(1, "0")))
            state.bot.send_message.assert_not_awaited()
            self.assertTrue(all(row["status"] == "suppressed" for row in self.deliveries(state)))
            self.reopen(state)
            await self.tick(state, (verified(), verified(1, "3")))
            self.assertEqual(state.bot.send_message.await_count, 2)
            self.assertEqual([(row["kind"], row["status"]) for row in self.events(state)], [("new", "suppressed"), ("restocked", "sent")])

    async def test_successive_increases_exhaustion_and_restarts_keep_distinct_real_events_without_duplicates(self):
        for provider_id in ("canboso", "bite_store"):
            state = self.harness(provider_id)
            await self.tick(state, (verified(),))
            for stock in ("0", "5", "5", "8", "0", "2", "2"):
                self.reopen(state)
                await self.tick(state, (verified(), verified(1, stock)))
            self.assertEqual(state.bot.send_message.await_count, 6)
            events = self.events(state)
            self.assertEqual([row["kind"] for row in events], ["new", "restocked", "increase", "restocked"])
            self.assertEqual(len({row["id"] for row in events}), len(events))
            self.assertEqual([row["status"] for row in events], ["suppressed", "sent", "sent", "sent"])
            for call, added in zip(state.bot.send_message.call_args_list[::2], (5, 3, 2)):
                self.assertIn(f"Añadidas: {added}\n", call.kwargs["text"])

    async def test_old_zero_pending_event_and_delivery_are_suppressed_even_when_current_stock_is_positive(self):
        for provider_id in ("canboso", "bite_store"):
            state = self.harness(provider_id)
            await self.tick(state, (verified(),))
            await self.tick(state, (verified(), verified(1, None)))
            # Simula en SQLite temporal un pendiente creado por la versión anterior.
            with state.database.connect() as connection:
                connection.execute("UPDATE restock_events SET stock='0.00'")
            self.assertEqual(state.store.pending((verified(), verified(1, "4"))), [])
            state.notifications.prepare(state.now[0])
            self.assertEqual(self.events(state)[0]["status"], "suppressed")
            self.assertTrue(all(row["status"] == "suppressed" for row in self.deliveries(state)))
            state.bot.send_message.assert_not_awaited()

    async def test_formatter_rejects_zero_unknown_unverified_and_historical_zero_new_notices(self):
        state = self.harness("canboso")
        for original, product in (("0", verified(1)), (None, verified(1, None)),
                                  ("0", verified(1, "5")), ("2", replace(verified(1, "5"), market_current=False))):
            item = (await state.pricing.price_products("canboso", (product,)))[0]
            event = {"kind": "new", "product_id": product.external_id, "stock": original, "previous_stock": None}
            with self.subTest(stock=original), self.assertRaises(ValueError):
                announcement(item, event, private_chat=True)
        state.bot.send_message.assert_not_awaited()

    async def test_sender_rejects_old_zero_new_event_before_claiming_delivery_or_requesting_an_image(self):
        state = self.harness("canboso")
        store = SimpleNamespace(next_notification_at=lambda channel: 0,
                                claim_batch=Mock(side_effect=AssertionError("No reclamar un envío agotado")))
        sender = RestockAnnouncer(store, state.bot, "101", state.image, private_chat=True, clock=lambda: state.now[0])
        for product in (verified(1), verified(1, "5")):
            item = (await state.pricing.price_products("canboso", (product,)))[0]
            event = {"id": "old-zero", "kind": "new", "product_id": product.external_id, "stock": "0", "previous_stock": None}
            await sender.publish([event], (item,), state.now[0])
        store.claim_batch.assert_not_called()
        state.image.assert_not_awaited()
        state.bot.send_message.assert_not_awaited()
        state.bot.send_photo.assert_not_awaited()

    async def test_previously_sent_zero_notice_stays_in_history_and_is_not_republished(self):
        for provider_id in ("canboso", "bite_store"):
            state = self.harness(provider_id)
            await self.tick(state, (verified(),))
            await self.tick(state, (verified(), verified(1, "0")))
            # Solo en SQLite temporal: representa un anuncio cero enviado antes del cambio.
            with state.database.connect() as connection:
                connection.execute("UPDATE restock_events SET status='sent'")
            historical = self.events(state)[0]
            self.reopen(state)
            await self.tick(state, (verified(), verified(1, "2")))
            self.assertEqual(self.events(state)[0], historical)
            self.assertEqual(state.bot.send_message.await_count, 2)
            self.assertTrue(all("| RESTOCK" in call.kwargs["text"] for call in state.bot.send_message.call_args_list))

    async def test_invalid_api_stock_preserves_baseline_and_only_a_later_valid_response_can_restock(self):
        for provider_id in ("canboso", "bite_store"):
            state = self.harness(provider_id)
            requests = []
            def respond(request):
                requests.append(request)
                stock = (0, "invalid", 3)[len(requests)-1]
                if provider_id == "canboso":
                    raw = product_payload()
                    raw["availability"]["available"] = stock
                    payload = envelope([raw])
                else:
                    payload = page([{**raw_product(), "stock": stock, "inStock": stock != 0}])
                return httpx.Response(200, json=payload)
            async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
                state.service.provider = (CanbosoProvider(FAKE_KEY, client=client) if provider_id == "canboso" else
                                          BiteStoreProvider(FAKE_KEY, client=client, clock=lambda: state.now[0], sleep=state.sleep))
                self.assertTrue(await self.tick(state, ()))
                last_success = state.store.status()["sync"]["last_success"]
                self.assertFalse(await self.tick(state, ()))
                self.assertEqual(state.store.status()["sync"]["last_success"], last_success)
                self.assertEqual(self.events(state), [])
                state.bot.send_message.assert_not_awaited()
                self.assertTrue(await self.tick(state, ()))
            self.assertEqual(state.bot.send_message.await_count, 2)
            self.assertEqual(self.events(state)[0]["kind"], "restocked")
            self.assertEqual(self.events(state)[0]["previous_stock"], "0")
