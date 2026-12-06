"""Menús privados, permisos y migración sin mensajes ni servicios reales."""

import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from jv_supply.bot import BotHandlers, build_application
from jv_supply.config import Settings
from jv_supply.db.database import Database, SCHEMA_VERSION
from jv_supply.notifications_store import NotificationStore
from jv_supply.providers.base import ProviderRegistry
from jv_supply.restock_store import RestockStore
from jv_supply.telegram_ui import OPERATIONAL_NOTICE, WELCOME, main_menu
from tests.test_catalog import FakeProvider
from tests.test_restock_store import verified
from tests.test_canboso import FAKE_KEY
from tests.ui_assertions import visible_html


class NotificationUiTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.database = Database(Path(self.temp.name) / "ui.sqlite3")
        self.database.initialize()
        self.settings = Settings(admin_ids=frozenset({101}), canboso_api_key=FAKE_KEY)
        self.products = tuple(verified(index, "2") for index in range(123))
        provider = FakeProvider(self.products)
        provider.provider_id = "canboso"
        self.handlers = BotHandlers(self.settings, self.database, ProviderRegistry((provider,)))
        self.message = SimpleNamespace(photo=(), reply_text=AsyncMock(), reply_photo=AsyncMock())
        self.query = SimpleNamespace(data="menu:notifications", answer=AsyncMock(), message=self.message,
                                     edit_message_text=AsyncMock(), edit_message_media=AsyncMock())
        self.update = SimpleNamespace(callback_query=self.query, effective_message=self.message,
                                      effective_user=SimpleNamespace(id=101, first_name="Cliente", username=None),
                                      effective_chat=SimpleNamespace(type="private", id=101))

    async def callback(self, data):
        self.query.data = data
        await self.handlers.callback(self.update, None)
        return self.query.edit_message_text.call_args.kwargs

    async def test_start_registers_private_chat_with_original_clean_welcome(self):
        await self.handlers.start(self.update, None)
        state = self.handlers.notifications.chat(101)
        self.assertEqual(state["chat_id"], 101)
        self.assertTrue(state["enabled"])
        self.message.reply_text.assert_awaited_once_with(WELCOME, reply_markup=main_menu())
        self.assertNotIn(OPERATIONAL_NOTICE, WELCOME)
        await self.handlers.help(self.update, None)
        self.assertIn(OPERATIONAL_NOTICE, self.message.reply_text.call_args.args[0])
        info = await self.callback("menu:info")
        self.assertIn(OPERATIONAL_NOTICE, info["text"])
        home = await self.callback("menu:home")
        self.assertEqual(home["text"], WELCOME)
        self.assertEqual(home["reply_markup"], main_menu())

    async def test_main_menu_has_no_notification_or_subscription_buttons(self):
        await self.handlers.start(self.update, None)
        markup = self.message.reply_text.call_args.kwargs["reply_markup"]
        self.assertEqual(sum(len(row) for row in markup.inline_keyboard), 5)
        self.assertFalse(any(button.callback_data == "menu:notifications" or button.callback_data.startswith("notify:")
                             for row in markup.inline_keyboard for button in row))

    async def test_silence_and_resume_apply_only_to_current_private_chat(self):
        await self.handlers.start(self.update, None)
        await self.handlers.silence(self.update, None)
        self.assertFalse(self.handlers.notifications.chat(101)["enabled"])
        self.assertIn("silenciados", self.message.reply_text.call_args.args[0])
        await self.handlers.resume(self.update, None)
        self.assertTrue(self.handlers.notifications.chat(101)["enabled"])
        self.assertIn("reanudados", self.message.reply_text.call_args.args[0])
        self.assertIsNone(self.handlers.notifications.chat(202))

    async def test_repeated_start_never_undoes_silence(self):
        await self.handlers.start(self.update, None)
        original = self.handlers.notifications.chat(101)["started_at"]
        await self.handlers.silence(self.update, None)
        await self.handlers.start(self.update, None)
        state = self.handlers.notifications.chat(101)
        self.assertFalse(state["enabled"])
        self.assertEqual(state["started_at"], original)
        self.assertEqual(self.message.reply_text.call_args.args[0], WELCOME)

    async def test_retired_callbacks_cannot_register_enable_or_silence_alerts(self):
        for data in ("menu:notifications", "notify:enable", "notify:selected", "notify:toggle:missing:0"):
            result = await self.callback(data)
            self.assertIn("/silenciar", result["text"])
            self.assertEqual(len(result["reply_markup"].inline_keyboard), 1)
            self.assertIsNone(self.handlers.notifications.chat(101))
        await self.handlers.start(self.update, None)
        await self.callback("notify:disable")
        self.assertTrue(self.handlers.notifications.chat(101)["enabled"])

    async def test_group_start_silence_resume_and_callbacks_do_not_register_chats(self):
        self.update.effective_chat.type = "group"
        for command in (self.handlers.start, self.handlers.silence, self.handlers.resume):
            await command(self.update, None)
        await self.handlers.callback(self.update, None)
        self.message.reply_text.assert_not_awaited()
        self.query.edit_message_text.assert_not_awaited()
        self.assertEqual(self.handlers.notifications.statistics()["active_chats"], 0)

    async def test_other_commands_do_not_create_an_operational_recipient(self):
        for command in (self.handlers.help, self.handlers.administration, self.handlers.notifications_status,
                        self.handlers.silence, self.handlers.resume):
            await command(self.update, None)
            self.assertIsNone(self.handlers.notifications.chat(101))
        self.assertIn("/start", self.message.reply_text.call_args.args[0])

    async def test_start_with_product_link_opens_only_original_catalog_card(self):
        from jv_supply.catalog_service import product_key
        key = product_key("canboso", "64")
        await self.handlers.start(self.update, SimpleNamespace(args=["restock_" + key]))
        self.assertEqual(self.message.reply_text.await_count, 1)
        self.assertNotIn(OPERATIONAL_NOTICE, self.message.reply_text.call_args.args[0])
        self.assertTrue(visible_html(self.message.reply_text.call_args.args[0]).startswith(self.products[64].name+"\n\n"))
        markup = self.message.reply_text.call_args.kwargs["reply_markup"]
        self.assertEqual(markup.to_dict(), {"remove_keyboard": True})
        self.assertTrue(self.handlers.notifications.chat(101)["enabled"])

    async def test_private_commands_ignore_forged_target_arguments(self):
        await self.handlers.start(self.update, None)
        self.update.effective_user.id = 202
        self.update.effective_chat.id = 202
        await self.handlers.start(self.update, None)
        await self.handlers.silence(self.update, SimpleNamespace(args=["101"]))
        self.assertTrue(self.handlers.notifications.chat(101)["enabled"])
        self.assertFalse(self.handlers.notifications.chat(202)["enabled"])

    async def test_both_administrative_commands_require_admin_ids(self):
        for command in (self.handlers.restock_status, self.handlers.notifications_status):
            self.message.reply_text.reset_mock()
            await command(self.update, None)
            self.message.reply_text.assert_awaited_once()
            text = self.message.reply_text.call_args.args[0]
            for label in ("Última consulta exitosa", "Eventos detectados", "Notificaciones enviadas", "Notificaciones pendientes", "Chats activos"):
                self.assertIn(label, text)
            self.assertNotIn(FAKE_KEY, text)
            self.assertNotIn("101", text)
            self.update.effective_user.id = 202
            self.message.reply_text.reset_mock()
            # Un actor distinto del dueño del chat se descarta sin responder.
            await command(self.update, None)
            self.message.reply_text.assert_not_awaited()
            self.update.effective_chat.id = 202
            await command(self.update, None)
            self.message.reply_text.assert_awaited_once_with("Acceso reservado a administradores autorizados.")
            self.update.effective_user.id = 101
            self.update.effective_chat.id = 101

    async def test_administrative_notifications_status_is_not_sent_to_groups(self):
        self.update.effective_chat.type = "group"
        await self.handlers.notifications_status(self.update, None)
        self.message.reply_text.assert_not_awaited()

    async def test_disabled_application_has_one_polling_entry_and_no_started_worker(self):
        app = build_application(Settings(token="123456:" + "A" * 35), self.database)
        with patch("telegram.ext.Updater.start_polling", new=AsyncMock()) as polling:
            await app.post_init(app)
            self.assertIsNone(app.bot_data["restock"].task)
            polling.assert_not_awaited()
            await app.post_shutdown(app)
        commands = {command for handler in app.handlers[0] if hasattr(handler, "commands") for command in handler.commands}
        self.assertTrue({"restock_status", "notifications_status", "silenciar", "reanudar", "help", "ayuda"} <= commands)


class NotificationConfigurationTests(unittest.TestCase):
    def load(self, environment):
        with tempfile.TemporaryDirectory() as directory, patch.dict("os.environ", environment, clear=True):
            return Settings.load(Path(directory) / "missing.env")

    def test_all_three_switches_default_to_false(self):
        settings = self.load({})
        self.assertFalse(settings.restock_enabled)
        self.assertFalse(settings.restock_channel_enabled)
        self.assertFalse(settings.restock_private_enabled)

    def test_detection_and_private_delivery_can_be_enabled_without_channel(self):
        settings = self.load({"RESTOCK_ENABLED": "true", "CANBOSO_API_KEY": FAKE_KEY, "RESTOCK_PRIVATE_ENABLED": "true"})
        self.assertTrue(settings.restock_enabled)
        self.assertTrue(settings.restock_private_enabled)
        self.assertFalse(settings.restock_channel_enabled)
        self.assertEqual(settings.restock_channel_id, "")

    def test_channel_requires_its_own_switch_and_destination(self):
        self.assertFalse(self.load({"RESTOCK_CHANNEL_ID": "@test_channel"}).restock_channel_enabled)
        with self.assertRaises(ValueError):
            self.load({"RESTOCK_CHANNEL_ENABLED": "true"})

    def test_invalid_delivery_switch_values_are_rejected(self):
        for name in ("RESTOCK_CHANNEL_ENABLED", "RESTOCK_PRIVATE_ENABLED"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                self.load({name: "yes"})

    def test_version_two_migration_preserves_commerce_and_sent_channel_history(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "legacy-notifications.sqlite3"
            with closing(sqlite3.connect(path)) as connection:
                with connection, closing(connection.cursor()) as cursor:
                    root = Path(__file__).parents[1] / "jv_supply/db"
                    cursor.executescript((root / "schema.sql").read_text(encoding="utf-8") +
                                         (root / "restock.sql").read_text(encoding="utf-8") + "\nPRAGMA user_version=2;")
                    cursor.execute("INSERT INTO users(telegram_id,first_name) VALUES(101,'Cliente')")
                    cursor.execute("INSERT INTO restock_batches VALUES('old-batch','canboso','scope','-100123','sent',1000,0,77,NULL)")
                    cursor.execute("INSERT INTO restock_events VALUES('old-event','canboso','scope','original-123',2,'restocked','0','3',1000,'sent','old-batch')")
            database = Database(path)
            database.initialize()
            database.initialize()
            with database.connect() as connection:
                with closing(connection.cursor()) as cursor:
                    self.assertEqual(cursor.execute("PRAGMA user_version").fetchone()[0], SCHEMA_VERSION)
                    self.assertEqual(cursor.execute("SELECT first_name FROM users").fetchone()[0], "Cliente")
                    row = cursor.execute("SELECT status,message_id,recipient_kind FROM notification_deliveries").fetchone()
                    self.assertEqual(tuple(row), ("sent", 77, "channel"))
                    self.assertEqual(cursor.execute("SELECT COUNT(*) FROM notification_preferences").fetchone()[0], 1)
                    self.assertEqual(cursor.execute("SELECT COUNT(*) FROM orders").fetchone()[0], 0)
                    self.assertEqual(cursor.execute("SELECT COUNT(*) FROM operational_chats").fetchone()[0], 1)
            store = NotificationStore(RestockStore(database, "canboso", "scope"), Settings())
            store.prepare(1200)
            self.assertEqual(store.ready(), [])

    def test_version_three_migration_registers_private_users_without_replaying_old_queue(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "legacy-operational.sqlite3"
            root = Path(__file__).parents[1] / "jv_supply/db"
            with closing(sqlite3.connect(path)) as connection:
                with connection, closing(connection.cursor()) as cursor:
                    cursor.executescript("\n".join((root / name).read_text(encoding="utf-8")
                                                  for name in ("schema.sql", "restock.sql", "notifications.sql")))
                    cursor.execute("INSERT INTO users(telegram_id,first_name) VALUES(101,'Cliente')")
                    cursor.execute("INSERT INTO notification_preferences(user_id,enabled,enabled_at,updated_at) VALUES(101,1,900,900)")
                    cursor.execute("INSERT INTO notification_products VALUES(101,'canboso','original')")
                    cursor.execute("INSERT INTO restock_events VALUES('old-event','canboso','scope','original',2,'increase','2','3',1000,'pending',NULL)")
                    cursor.execute("INSERT INTO notification_events VALUES('old-event',1000)")
                    cursor.execute("INSERT INTO notification_deliveries(id,event_id,recipient_kind,recipient_id,user_id,created_at) "
                                   "VALUES('old-delivery','old-event','private','101',101,1000)")
                    cursor.execute("PRAGMA user_version=3")
            database = Database(path)
            database.initialize()
            database.initialize()
            with database.connect() as connection:
                with closing(connection.cursor()) as cursor:
                    self.assertEqual(cursor.execute("PRAGMA user_version").fetchone()[0], SCHEMA_VERSION)
                    self.assertEqual(cursor.execute("SELECT COUNT(*) FROM operational_chats").fetchone()[0], 1)
                    self.assertEqual(cursor.execute("SELECT status FROM notification_deliveries").fetchone()[0], "cancelled")
                    self.assertEqual(cursor.execute("SELECT status FROM restock_events").fetchone()[0], "suppressed")
                    self.assertEqual(tuple(cursor.execute("SELECT * FROM notification_products").fetchone()), (101, "canboso", "original"))
            store = NotificationStore(RestockStore(database, "canboso", "scope"), Settings(), clock=lambda: 1200)
            self.assertIsNotNone(store.chat(101))
            self.assertFalse(store.register_start(101, 101))
            self.assertTrue(store.chat(101)["enabled"])
            self.assertEqual(store.ready(), [])
            path.unlink()  # En Windows también exige que ninguna conexión siga abierta.

    def test_version_four_initialization_preserves_started_chats_and_muted_state(self):
        with tempfile.TemporaryDirectory() as directory:
            database = Database(Path(directory) / "restart.sqlite3")
            database.initialize()
            from jv_supply.users import UserRepository
            UserRepository(database).register(101, "Cliente", None)
            store = NotificationStore(RestockStore(database, "canboso", "scope"), Settings(), clock=lambda: 1000)
            store.register_start(101, 101)
            store.set_enabled(101, False)
            before = store.chat(101)
            database.initialize()
            self.assertEqual(store.chat(101), before)

    def test_version_three_migration_never_announces_historical_new_products(self):
        with tempfile.TemporaryDirectory() as directory:
            database = Database(Path(directory) / "old-new-product.sqlite3")
            database.initialize()
            with database.connect() as connection:
                connection.execute("INSERT INTO restock_events VALUES('old-new','canboso','scope','original',2,'new',NULL,'3',1000,'pending',NULL)")
                connection.execute("PRAGMA user_version=3")
            database.initialize()
            with database.connect() as connection:
                self.assertEqual(connection.execute("SELECT status FROM restock_events").fetchone()[0], "suppressed")
