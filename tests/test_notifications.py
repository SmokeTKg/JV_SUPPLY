"""Avisos automáticos a chats iniciados, con SQLite y Telegram simulados."""

import tempfile
import sqlite3
import unittest
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
from urllib.parse import parse_qs, urlsplit

import httpx
from telegram.error import Forbidden, NetworkError, RetryAfter, TimedOut

from jv_supply.bot import BotHandlers
from jv_supply.catalog_service import CatalogService, product_key
from jv_supply.catalog_media import CatalogImage
from jv_supply.config import Settings
from jv_supply.db.database import Database
from jv_supply.notifications_delivery import NotificationDispatcher
from jv_supply.notifications_store import NotificationStore
from jv_supply.money import Money
from jv_supply.providers.base import ProviderError, ProviderRegistry
from jv_supply.restock import RestockService
from jv_supply.restock_store import RestockStore
from jv_supply.users import UserRepository
from jv_supply.telegram_ui import WELCOME
from jv_supply.preferences import UserPreferences
from tests.test_canboso import FAKE_KEY
from tests.test_catalog import FakeProvider
from tests.test_restock_store import verified


class NotificationTests(unittest.IsolatedAsyncioTestCase):
    async def test_private_deliveries_use_each_recipient_language_without_changing_event_or_price(self):
        self.configure(restock_channel_enabled=False)
        self.start_chat(101)
        self.start_chat(202)
        UserPreferences(self.database).set_language(202,"en")
        await self.tick((verified(),))
        await self.tick((verified(stock="3"),))
        self.assertEqual(self.bot.send_message.await_count,2)
        by_chat = {call.kwargs["chat_id"]:call.kwargs for call in self.bot.send_message.call_args_list}
        self.assertIn("Añadidas: 3",by_chat[101]["text"])
        self.assertIn("Added: 3",by_chat[202]["text"])
        self.assertIn("$13.00 USD",by_chat[202]["text"])
        self.assertIn("Producto 0",by_chat[202]["text"])
        self.assertEqual(by_chat[202]["reply_markup"].inline_keyboard[0][0].text,"Buy Now")

    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.database = Database(Path(self.temp.name) / "notifications.sqlite3")
        self.database.initialize()
        self.now = [1000.0]
        self.settings = Settings(canboso_api_key=FAKE_KEY, restock_enabled=True,
                                 restock_channel_enabled=True, restock_channel_id="-1001234567890",
                                 restock_private_enabled=True)
        self.restock = RestockStore(self.database, "canboso", "notification-test")
        self.store = NotificationStore(self.restock, self.settings, clock=lambda: self.now[0])
        self.bot = SimpleNamespace(send_message=AsyncMock(return_value=SimpleNamespace(message_id=1)),
                                   send_photo=AsyncMock(return_value=SimpleNamespace(message_id=2)))
        self.image = AsyncMock(return_value=None)
        async def sleep(seconds):
            self.now[0] += seconds
        self.dispatcher = NotificationDispatcher(self.store, self.bot, self.image, clock=lambda: self.now[0], sleep=sleep)
        self.provider = FakeProvider(())
        self.pricing = CatalogService(ProviderRegistry(()), self.database)
        self.service = RestockService(self.settings, self.restock, self.provider, self.pricing,
                                      announcer=self.dispatcher, clock=lambda: self.now[0])
        self.users = UserRepository(self.database)
        for user_id in (101, 202, 303):
            self.users.register(user_id, "Cliente privado", None)

    async def tick(self, products):
        self.provider.products.return_value = products
        result = await self.service.run_once()
        self.now[0] += 60
        return result

    def start_chat(self, user_id=101):
        self.store.register_start(user_id, user_id)

    def rows(self):
        with self.database.connect() as connection:
            return [dict(row) for row in connection.execute("SELECT * FROM notification_deliveries ORDER BY rowid").fetchall()]

    def configure(self, **kwargs):
        self.settings = replace(self.settings, **kwargs)
        self.store.settings = self.settings
        self.service.settings = self.settings

    async def test_users_added_after_migration_need_private_start(self):
        self.assertIsNone(self.store.chat(101))
        await self.tick((verified(),))
        await self.tick((verified(stock="5"),))
        self.assertEqual([row["recipient_kind"] for row in self.rows()], ["channel"])
        self.assertEqual(self.bot.send_message.call_args.kwargs["chat_id"], -1001234567890)

    async def test_subscription_is_idempotent_and_opt_out_cancels_pending_private_delivery(self):
        self.start_chat()
        first = self.store.chat(101)
        self.now[0] += 1
        self.start_chat()
        self.assertEqual(self.store.statistics()["active_chats"], 1)
        self.assertTrue(first["enabled"])
        self.assertEqual(first["started_at"], self.store.chat(101)["started_at"])
        await self.tick((verified(),))
        self.service.announcer = None
        await self.tick((verified(stock="4"),))
        self.store.prepare(self.now[0])
        self.store.set_enabled(101, False)
        private = [row for row in self.rows() if row["recipient_kind"] == "private"]
        self.assertEqual(private[0]["status"], "cancelled")
        self.assertFalse(self.store.chat(101)["enabled"])

    async def test_channel_and_private_receive_same_event_once_each(self):
        self.start_chat(101)
        self.start_chat(202)
        await self.tick((verified(stock="5"),))
        await self.tick((verified(stock="35"),))
        self.assertEqual(self.bot.send_message.await_count, 3)
        self.assertEqual({call.kwargs["chat_id"] for call in self.bot.send_message.call_args_list}, {-1001234567890, 101, 202})
        self.assertTrue(all(row["status"] == "sent" for row in self.rows()))
        self.assertEqual(self.restock.status()["events"], {"sent": 1})
        for call in self.bot.send_message.call_args_list:
            self.assertIn("➕ Añadidas: 30\nStock actual: 35\nPrecio: $13.00 USD", call.kwargs["text"])
            button = call.kwargs["reply_markup"].inline_keyboard[0][0]
            self.assertEqual(button.text, "Buy Now")
            if call.kwargs["chat_id"] > 0:
                self.assertIsNone(button.url)
                self.assertEqual(button.callback_data, "catalog:show:" + product_key("canboso", "0"))
            else:
                url = urlsplit(button.url)
                self.assertEqual((url.scheme, url.netloc, url.path), ("https", "t.me", "/JVSupplyBot"))
                self.assertEqual(parse_qs(url.query), {"start": ["restock_" + product_key("canboso", "0")]})
                self.assertIsNone(button.callback_data)

    async def test_start_receives_all_products_without_manual_preferences(self):
        self.configure(restock_channel_enabled=False)
        self.start_chat()
        originals = (replace(verified(), external_id="original-123"), verified(2))
        await self.tick(originals)
        current = tuple(replace(product, stock=product.stock + 3) for product in originals)
        await self.tick(current)
        await self.tick(current)
        self.assertEqual(self.bot.send_message.await_count, 2)
        with self.database.connect() as connection:
            self.assertEqual({row[0] for row in connection.execute("SELECT product_id FROM restock_events")}, {"original-123", "2"})
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM notification_products").fetchone()[0], 0)

    async def test_legacy_preferences_cannot_filter_operational_notices_after_start(self):
        self.configure(restock_channel_enabled=False)
        self.start_chat()
        with self.database.connect() as connection:
            connection.execute("UPDATE notification_preferences SET mode='selected' WHERE user_id=101")
        await self.tick((verified(),))
        await self.tick((verified(stock="3"),))
        self.bot.send_message.assert_awaited_once()

    async def test_preference_inserted_after_migration_does_not_create_recipient(self):
        self.configure(restock_channel_enabled=False)
        with self.database.connect() as connection:
            connection.execute("INSERT INTO notification_preferences(user_id,enabled,enabled_at,updated_at) VALUES(101,1,900,900)")
        await self.tick((verified(),))
        await self.tick((verified(stock="3"),))
        self.bot.send_message.assert_not_awaited()

    async def test_first_sync_has_no_channel_or_private_announcements(self):
        self.start_chat()
        await self.tick(tuple(verified(index, "5") for index in range(123)))
        self.assertEqual(self.rows(), [])
        self.bot.send_message.assert_not_awaited()

    async def test_late_subscription_does_not_receive_old_event(self):
        self.configure(restock_channel_enabled=False)
        await self.tick((verified(),))
        self.service.announcer = None
        await self.tick((verified(stock="3"),))
        self.start_chat()
        self.service.announcer = self.dispatcher
        await self.tick((verified(stock="3"),))
        self.bot.send_message.assert_not_awaited()
        await self.tick((verified(stock="4"),))
        self.bot.send_message.assert_awaited_once()

    async def test_private_destination_and_channel_have_independent_switches(self):
        self.start_chat()
        self.configure(restock_channel_enabled=False)
        await self.tick((verified(),))
        await self.tick((verified(stock="2"),))
        self.assertEqual(self.bot.send_message.call_args.kwargs["chat_id"], 101)
        self.configure(restock_private_enabled=False, restock_channel_enabled=True)
        await self.tick((verified(stock="3"),))
        self.assertEqual(self.bot.send_message.call_args.kwargs["chat_id"], -1001234567890)
        self.assertEqual(self.bot.send_message.await_count, 2)

    async def test_detection_only_does_not_publish_or_backfill_when_outputs_enabled_later(self):
        self.start_chat()
        self.configure(restock_channel_enabled=False, restock_private_enabled=False)
        await self.tick((verified(),))
        await self.tick((verified(stock="2"),))
        self.configure(restock_channel_enabled=True, restock_private_enabled=True)
        await self.tick((verified(stock="2"),))
        self.bot.send_message.assert_not_awaited()
        self.assertTrue(self.restock.status()["sync"]["initialized"])

    async def test_detection_disabled_prevents_all_deliveries(self):
        self.start_chat()
        self.configure(restock_enabled=False)
        self.assertFalse(await self.tick((verified(),)))
        self.provider.products.assert_not_awaited()
        self.bot.send_message.assert_not_awaited()

    async def test_simultaneous_events_do_not_flood_same_private_user(self):
        self.configure(restock_channel_enabled=False)
        self.start_chat()
        await self.tick((verified(), verified(1)))
        current = (verified(stock="3"), verified(1, "4"))
        await self.tick(current)
        self.assertEqual(self.bot.send_message.await_count, 2)
        self.assertEqual(self.store.statistics()["deliveries"], {"sent": 2})
        with self.database.connect() as connection:
            times = [row[0] for row in connection.execute('SELECT created_at FROM restock_batches ORDER BY created_at')]
        self.assertGreaterEqual(times[1]-times[0],3)
        self.assertLess(times[1]-times[0],60)
        await self.tick(current)
        self.assertEqual(self.bot.send_message.await_count, 2)

    async def test_delivery_is_not_marked_sent_before_telegram_acknowledges(self):
        self.start_chat()
        async def acknowledge(**kwargs):
            self.assertNotIn("sent", self.restock.status()["events"])
            self.assertGreater(self.store.statistics()["deliveries"].get("sending", 0), 0)
            return SimpleNamespace(message_id=77)
        self.bot.send_message.side_effect = acknowledge
        await self.tick((verified(),))
        await self.tick((verified(stock="3"),))
        self.assertEqual(self.store.statistics()["deliveries"], {"sent": 2})
        self.assertTrue(all(row["message_id"] == 77 for row in self.rows()))

    async def test_forbidden_private_user_is_disabled_and_other_destinations_continue(self):
        self.start_chat(101)
        self.start_chat(202)
        async def send(**kwargs):
            if kwargs["chat_id"] == 101:
                raise Forbidden("Blocked user; DO-NOT-LOG")
            return SimpleNamespace(message_id=1)
        self.bot.send_message.side_effect = send
        await self.tick((verified(), verified(1)))
        current = (verified(stock="3"), verified(1, "4"))
        await self.tick(current)
        self.assertFalse(self.store.chat(101)["enabled"])
        self.assertTrue(self.store.chat(101)["blocked"])
        self.assertEqual(self.store.statistics()["active_chats"], 1)
        self.assertEqual(sum(call.kwargs["chat_id"] == 101 for call in self.bot.send_message.call_args_list), 1)
        await self.tick(current)
        self.assertEqual(sum(call.kwargs["chat_id"] == 101 for call in self.bot.send_message.call_args_list), 1)
        self.assertNotIn("DO-NOT-LOG", self.store.status_text())

    async def test_telegram_429_pauses_both_destinations_and_retries_safely(self):
        self.start_chat()
        self.bot.send_message.side_effect = [RetryAfter(180), SimpleNamespace(message_id=1), SimpleNamespace(message_id=2)]
        await self.tick((verified(),))
        await self.tick((verified(stock="3"),))
        await self.tick((verified(stock="3"),))
        self.assertEqual(self.bot.send_message.await_count, 1)
        self.now[0] = 1240
        await self.tick((verified(stock="3"),))
        self.assertEqual(self.bot.send_message.await_count, 3)
        self.assertEqual(self.store.statistics()["deliveries"], {"sent": 2})

    async def test_definite_connection_failure_can_retry_without_assuming_delivery(self):
        self.configure(restock_private_enabled=False)
        async def disconnected(**kwargs):
            raise NetworkError("Connection failed") from httpx.ConnectError("DO-NOT-LOG")
        self.bot.send_message.side_effect = disconnected
        await self.tick((verified(),))
        await self.tick((verified(stock="3"),))
        self.assertEqual(self.store.statistics()["deliveries"], {"retry": 1})
        self.bot.send_message.side_effect = None
        await self.tick((verified(stock="3"),))
        self.assertEqual(self.store.statistics()["deliveries"], {"sent": 1})

    async def test_ambiguous_timeout_is_not_resent_but_other_recipient_can_receive(self):
        self.start_chat()
        self.bot.send_message.side_effect = [TimedOut(), SimpleNamespace(message_id=2)]
        await self.tick((verified(),))
        await self.tick((verified(stock="3"),))
        self.assertEqual(self.bot.send_message.await_count, 2)
        self.assertEqual(self.store.statistics()["deliveries"], {"uncertain": 1, "sent": 1})
        await self.tick((verified(stock="3"),))
        self.assertEqual(self.bot.send_message.await_count, 2)

    async def test_restart_and_repeated_response_do_not_duplicate_recipient_deliveries(self):
        self.start_chat()
        await self.tick((verified(),))
        await self.tick((verified(stock="3"),))
        sleep = self.dispatcher.sleep
        self.restock = RestockStore(Database(self.database.path), "canboso", "notification-test")
        self.store = NotificationStore(self.restock, self.settings, clock=lambda: self.now[0])
        self.dispatcher = NotificationDispatcher(self.store, self.bot, self.image, clock=lambda: self.now[0], sleep=sleep)
        self.service = RestockService(self.settings, self.restock, self.provider, self.pricing,
                                      announcer=self.dispatcher, clock=lambda: self.now[0])
        await self.tick((verified(stock="3"),))
        self.assertEqual(self.bot.send_message.await_count, 2)
        self.assertEqual(len(self.rows()), 2)
        self.assertEqual(self.store.chat(101)["chat_id"], 101)
        self.assertTrue(self.store.chat(101)["enabled"])

    async def test_unsubscribe_while_send_queue_waits_prevents_private_send(self):
        self.start_chat()
        await self.tick((verified(),))
        async def sleep(seconds):
            self.store.set_enabled(101, False)
            self.now[0] += seconds
        self.dispatcher.sleep = sleep
        await self.tick((verified(stock="3"),))
        self.bot.send_message.assert_awaited_once()
        self.assertEqual(self.bot.send_message.call_args.kwargs["chat_id"], -1001234567890)
        self.assertEqual([row["status"] for row in self.rows() if row["recipient_kind"] == "private"], ["cancelled"])

    async def test_subscription_cancelled_then_reenabled_does_not_resurrect_old_deliveries(self):
        self.start_chat()
        await self.tick((verified(),))
        self.service.announcer = None
        await self.tick((verified(stock="3"),))
        self.store.prepare(self.now[0])
        self.store.set_enabled(101, False)
        self.store.set_enabled(101, True)
        self.service.announcer = self.dispatcher
        await self.tick((verified(stock="3"),))
        self.assertFalse(any(call.kwargs["chat_id"] == 101 for call in self.bot.send_message.call_args_list))

    async def test_api_error_cannot_flush_pending_private_deliveries_from_historical_data(self):
        self.start_chat()
        await self.tick((verified(),))
        self.service.announcer = None
        await self.tick((verified(stock="3"),))
        self.service.announcer = self.dispatcher
        self.provider.products.side_effect = ProviderError("Not available")
        await self.service.run_once()
        self.bot.send_message.assert_not_awaited()

    async def test_exhausted_stock_suppresses_unsent_recipient_deliveries(self):
        self.start_chat()
        await self.tick((verified(),))
        self.service.announcer = None
        await self.tick((verified(stock="3"),))
        self.store.prepare(self.now[0])
        self.service.announcer = self.dispatcher
        await self.tick((verified(stock="0"),))
        self.bot.send_message.assert_not_awaited()
        self.assertEqual(self.store.statistics()["deliveries"], {"suppressed": 2})

    async def test_sqlite_rejects_duplicate_event_recipient_and_double_claim(self):
        self.start_chat()
        await self.tick((verified(),))
        self.service.announcer = None
        await self.tick((verified(stock="3"),))
        self.store.prepare(self.now[0])
        self.store.prepare(self.now[0])
        self.assertEqual(len(self.rows()), 2)
        with self.assertRaises(sqlite3.IntegrityError), self.database.connect() as connection:
            connection.execute("INSERT INTO notification_deliveries(id,event_id,recipient_kind,recipient_id,user_id,created_at) "
                               "SELECT 'duplicate',event_id,recipient_kind,recipient_id,user_id,created_at FROM notification_deliveries LIMIT 1")
        row = self.store.ready()[0]
        batch = self.store.claim(row["delivery_id"], self.now[0])
        self.assertIsNotNone(batch)
        self.assertIsNone(self.store.claim(row["delivery_id"], self.now[0] + 3))
        with self.assertRaises(ValueError):
            self.store.finish(batch, "sent")
        self.assertNotIn("sent", self.store.statistics()["deliveries"])

    async def test_crash_after_claim_is_not_retried_on_restart(self):
        self.configure(restock_channel_enabled=False)
        self.start_chat()
        await self.tick((verified(),))
        self.service.announcer = None
        await self.tick((verified(stock="3"),))
        self.store.prepare(self.now[0])
        row = self.store.ready()[0]
        self.assertIsNotNone(self.store.claim(row["delivery_id"], self.now[0]))
        self.service.announcer = self.dispatcher
        await self.tick((verified(stock="3"),))
        self.bot.send_message.assert_not_awaited()
        self.assertEqual(self.store.statistics()["deliveries"], {"sending": 1})

    async def test_silencing_cancels_only_that_chats_pending_delivery(self):
        self.configure(restock_channel_enabled=False)
        self.start_chat(101)
        self.start_chat(202)
        await self.tick((verified(),))
        self.service.announcer = None
        await self.tick((verified(stock="3"),))
        self.store.prepare(self.now[0])
        self.store.set_enabled(101, False)
        self.service.announcer = self.dispatcher
        await self.tick((verified(stock="3"),))
        self.bot.send_message.assert_awaited_once()
        self.assertEqual(self.bot.send_message.call_args.kwargs["chat_id"], 202)
        self.assertEqual(self.store.statistics()["deliveries"], {"sent": 1, "cancelled": 1})

    async def test_pausing_outputs_keeps_previously_enqueued_deliveries_without_sending(self):
        self.start_chat()
        await self.tick((verified(),))
        self.service.announcer = None
        await self.tick((verified(stock="3"),))
        self.store.prepare(self.now[0])
        self.service.announcer = self.dispatcher
        self.configure(restock_channel_enabled=False, restock_private_enabled=False)
        await self.tick((verified(stock="3"),))
        self.bot.send_message.assert_not_awaited()
        self.assertEqual(self.store.statistics()["deliveries"], {"pending": 2})
        self.configure(restock_channel_enabled=True, restock_private_enabled=True)
        await self.tick((verified(stock="3"),))
        self.assertEqual(self.store.statistics()["deliveries"], {"sent": 2})

    async def test_channel_forbidden_does_not_disable_private_subscriber(self):
        self.start_chat()
        async def send(**kwargs):
            if kwargs["chat_id"] < 0:
                raise Forbidden("No channel permission")
            return SimpleNamespace(message_id=1)
        self.bot.send_message.side_effect = send
        await self.tick((verified(),))
        await self.tick((verified(stock="3"),))
        self.assertTrue(self.store.chat(101)["enabled"])
        self.assertFalse(self.store.chat(101)["blocked"])
        self.assertEqual(self.store.statistics()["deliveries"], {"failed": 1, "sent": 1})

    async def test_private_notice_callback_identifies_product_not_recipient(self):
        self.configure(restock_channel_enabled=False)
        self.start_chat()
        await self.tick((verified(),))
        await self.tick((verified(stock="3"),))
        button = self.bot.send_message.call_args.kwargs["reply_markup"].inline_keyboard[0][0]
        self.assertIsNone(button.url)
        self.assertEqual(button.callback_data, "catalog:show:" + product_key("canboso", "0"))
        self.assertLessEqual(len(button.callback_data.encode()), 64)
        self.assertEqual(button.text, "Buy Now")
        self.assertNotIn(FAKE_KEY, button.callback_data)

    async def test_private_delivery_reuses_verified_original_photo_and_exact_caption(self):
        self.configure(restock_channel_enabled=False)
        self.start_chat()
        self.image.return_value = CatalogImage(b"verified-original", "digest")
        await self.tick((verified(),))
        await self.tick((verified(stock="3"),))
        self.bot.send_photo.assert_awaited_once()
        self.bot.send_message.assert_not_awaited()
        message = self.bot.send_photo.call_args.kwargs
        self.assertEqual(message["chat_id"], 101)
        self.assertEqual(message["caption"], "JV SUPPLY | RESTOCK\n\nProducto 0\n\n➕ Añadidas: 3\nStock actual: 3\nPrecio: $13.00 USD")
        self.assertIsNone(message["reply_markup"].inline_keyboard[0][0].url)
        self.assertEqual(message["reply_markup"].inline_keyboard[0][0].callback_data,
                         "catalog:show:" + product_key("canboso", "0"))

    async def test_new_product_is_announced_automatically_in_started_chat_without_channel(self):
        self.configure(restock_channel_enabled=False)
        self.start_chat()
        await self.tick((verified(),))
        new = replace(verified(123, "35"), name="🔥 API CodeX™ / MiXeD + 30 DÍAS", cost=Money(Decimal("8"), "USD"))
        await self.tick((verified(), new))
        self.bot.send_message.assert_awaited_once()
        call = self.bot.send_message.call_args.kwargs
        self.assertEqual(call["chat_id"], 101)
        self.assertEqual(call["text"], f"JV SUPPLY | NUEVO PRODUCTO\n\n{new.name}\n\nStock actual: 35\nPrecio: $10.40 USD")
        self.assertIsNone(call["reply_markup"].inline_keyboard[0][0].url)
        self.assertEqual(call["reply_markup"].inline_keyboard[0][0].callback_data,
                         "catalog:show:" + product_key("canboso", "123"))
        self.assertEqual(self.rows()[0]["status"], "sent")

    async def test_real_start_handler_registers_chat_for_automatic_notices_and_commands_stop_it(self):
        self.configure(restock_channel_enabled=False)
        handlers = BotHandlers(self.settings, self.database, ProviderRegistry(()))
        handlers.notifications = self.store
        update = SimpleNamespace(effective_user=SimpleNamespace(id=101, first_name="Cliente", username=None),
                                 effective_chat=SimpleNamespace(id=101, type="private"),
                                 effective_message=SimpleNamespace(reply_text=AsyncMock()))
        await handlers.start(update, None)
        self.assertEqual(update.effective_message.reply_text.call_args.args[0], WELCOME)
        await self.tick((verified(),))
        await self.tick((verified(stock="5"),))
        self.bot.send_message.assert_awaited_once()
        self.assertEqual(self.bot.send_message.call_args.kwargs["chat_id"], 101)
        await handlers.silence(update, None)
        await self.tick((verified(stock="8"),))
        self.assertEqual(self.bot.send_message.await_count, 1)
        await handlers.resume(update, None)
        await self.tick((verified(stock="9"),))
        self.assertEqual(self.bot.send_message.await_count, 2)

    async def test_new_product_then_successive_increases_have_distinct_events_and_deltas(self):
        self.configure(restock_channel_enabled=False)
        self.start_chat()
        await self.tick((verified(),))
        for stock in ("5", "8", "12", "12"):
            await self.tick((verified(), verified(123, stock)))
        self.assertEqual(self.bot.send_message.await_count, 3)
        texts = [call.kwargs["text"] for call in self.bot.send_message.call_args_list]
        self.assertIn("NUEVO PRODUCTO", texts[0])
        self.assertIn("Añadidas: 3\nStock actual: 8", texts[1])
        self.assertIn("Añadidas: 4\nStock actual: 12", texts[2])
        self.assertEqual(len({row["event_id"] for row in self.rows()}), 3)

    async def test_new_zero_stock_is_not_published_and_unknown_stock_waits_for_fresh_confirmation(self):
        self.configure(restock_channel_enabled=False)
        self.start_chat()
        await self.tick((verified(),))
        await self.tick((verified(), verified(1, None), verified(2, "0")))
        self.bot.send_message.assert_not_awaited()
        self.assertEqual(self.restock.status()["events"], {"pending": 1, "suppressed": 1})
        await self.tick((verified(), verified(1, "7"), verified(2, "0")))
        self.bot.send_message.assert_awaited_once()
        self.assertIn("NUEVO PRODUCTO\n\nProducto 1\n\nStock actual: 7", self.bot.send_message.call_args.kwargs["text"])

    async def test_silenced_chat_is_not_automatically_resumed_by_start_after_restart(self):
        self.configure(restock_channel_enabled=False)
        self.start_chat()
        self.store.set_enabled(101, False)
        restarted = NotificationStore(RestockStore(Database(self.database.path), "canboso", "notification-test"), self.settings)
        self.assertFalse(restarted.register_start(101, 101))
        self.assertFalse(restarted.chat(101)["enabled"])
        await self.tick((verified(),))
        await self.tick((verified(stock="5"), verified(1, "3")))
        self.bot.send_message.assert_not_awaited()

    async def test_resume_cannot_create_a_recipient_without_start(self):
        self.configure(restock_channel_enabled=False)
        self.assertFalse(self.store.set_enabled(101, True))
        self.assertFalse(self.store.set_enabled(202, False))
        self.assertIsNone(self.store.chat(101))
        await self.tick((verified(),))
        await self.tick((verified(stock="5"),))
        self.bot.send_message.assert_not_awaited()

    async def test_start_cannot_register_group_or_someone_elses_chat(self):
        for user_id, chat_id in ((101, -100123), (101, 202), (0, 0), (True, True), (2**64, 2**64)):
            with self.subTest(chat_id=chat_id), self.assertRaises(ValueError):
                self.store.register_start(user_id, chat_id)
        self.assertEqual(self.store.statistics()["active_chats"], 0)

    async def test_resume_excludes_muted_history_but_delivers_future_restock(self):
        self.configure(restock_channel_enabled=False)
        self.start_chat()
        await self.tick((verified(),))
        self.store.set_enabled(101, False)
        await self.tick((verified(stock="2"), verified(1, "3")))
        self.store.set_enabled(101, True)
        await self.tick((verified(stock="2"), verified(1, "3")))
        self.bot.send_message.assert_not_awaited()
        await self.tick((verified(stock="4"), verified(1, "3")))
        self.bot.send_message.assert_awaited_once()
        self.assertIn("Añadidas: 2", self.bot.send_message.call_args.kwargs["text"])

    async def test_blocked_chat_requires_explicit_resume_and_never_resends_cancelled_queue(self):
        self.configure(restock_channel_enabled=False)
        self.start_chat()
        await self.tick((verified(),))
        self.bot.send_message.side_effect = Forbidden("blocked")
        await self.tick((verified(stock="3"), verified(1, "2")))
        self.assertTrue(self.store.chat(101)["blocked"])
        self.start_chat()
        self.assertFalse(self.store.chat(101)["enabled"])
        self.store.set_enabled(101, True)
        self.assertFalse(self.store.chat(101)["blocked"])
        self.bot.send_message.side_effect = None
        await self.tick((verified(stock="3"), verified(1, "2")))
        self.assertEqual(self.bot.send_message.await_count, 1)
        await self.tick((verified(stock="4"), verified(1, "2")))
        self.assertEqual(self.bot.send_message.await_count, 2)

    async def test_legacy_muted_and_blocked_clients_keep_their_choice_on_first_new_start(self):
        with self.database.connect() as connection:
            connection.execute("INSERT INTO notification_preferences(user_id,enabled,blocked,enabled_at,updated_at) "
                               "VALUES(101,0,0,900,950),(202,0,1,900,950)")
        self.start_chat(101)
        self.start_chat(202)
        self.assertFalse(self.store.chat(101)["enabled"])
        self.assertTrue(self.store.chat(202)["blocked"])
        self.assertEqual(self.store.statistics()["active_chats"], 0)

    async def test_automatic_notices_preserve_original_currency_and_global_markup(self):
        self.configure(restock_channel_enabled=False)
        self.start_chat()
        await self.tick((verified(),))
        new = replace(verified(1, "2"), name="Json Kiro 🧩 / Élite + 90d", cost=Money(Decimal("10000"), "VND"))
        await self.tick((verified(), new))
        self.assertEqual(self.bot.send_message.call_args.kwargs["text"],
                         f"JV SUPPLY | NUEVO PRODUCTO\n\n{new.name}\n\nStock actual: 2\nPrecio: 13000 VND")
