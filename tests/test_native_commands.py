"""Comandos nativos con vistas reales, Telegram simulado y SQLite temporal."""

import sqlite3
import tempfile
import unittest
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from telegram import Chat, Message, MessageEntity, Update, User
from telegram.error import Forbidden
from telegram.ext import CallbackQueryHandler, CommandHandler

from jv_supply.bot import BotHandlers, build_application, on_error
from jv_supply.config import Settings
from jv_supply.db.database import Database
from jv_supply.i18n import tr
from jv_supply.preferences import UserPreferences
from jv_supply.providers.base import ProviderRegistry
from jv_supply.telegram_ui import WELCOME, main_menu
from tests.test_catalog import FakeProvider
from tests.test_restock_store import verified
from tests.ui_assertions import require_callback
from tests.ui_assertions import legacy_details_callback


ROUTES = {"tienda": "menu:shop", "cuenta": "menu:account", "saldo": "menu:balance",
          "pedidos": "menu:orders", "idioma": "menu:language"}
COMMANDS = ("start", *ROUTES)


class NativeCommandTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.database = Database(Path(self.temp.name) / "commands.sqlite3")
        self.database.initialize()
        description = "Descripción:\nOriginal.\nInstrucciones:\n1. Activar.\nEnlaces:\nhttps://example.test/setup\nGarantía: 7 días."
        first = FakeProvider(tuple(replace(verified(index, "3"), name=f"ChatGPT MiXeD™ 🧩 {index}", description=description)
                                   for index in range(12)))
        first.provider_id = "canboso"
        second = FakeProvider(tuple(replace(verified(index), name=f"Netflix MiXeD™ {index}", description=description)
                                    for index in range(12)))
        second.provider_id = "bite_store"
        self.registry = ProviderRegistry((first, second))
        self.settings = Settings(token="123456:" + "A" * 35, extraction_path=Path(self.temp.name) / "extraction")
        self.set_commands = self.enterContext(patch("telegram.ext.ExtBot.set_my_commands", new=AsyncMock()))
        self.delete_commands = self.enterContext(patch("telegram.ext.ExtBot.delete_my_commands", new=AsyncMock()))
        self.app = build_application(self.settings, self.database, self.registry)
        self.addAsyncCleanup(self.app.post_shutdown, self.app)
        self.registered = {command: handler for group in self.app.handlers.values() for handler in group
                           if isinstance(handler, CommandHandler) for command in handler.commands}
        self.handlers = self.registered["start"].callback.__self__
        for user_id in (101, 202):
            self.handlers.users.register(user_id, f"Cliente{user_id}", f"user{user_id}")

    def update(self, *, user_id=101, chat_id=None, chat_type="private", data=None):
        message = SimpleNamespace(photo=(), reply_text=AsyncMock(), reply_photo=AsyncMock())
        query = (SimpleNamespace(data=data, message=message, answer=AsyncMock(), edit_message_text=AsyncMock())
                 if data is not None else None)
        return SimpleNamespace(effective_message=message, effective_user=SimpleNamespace(id=user_id, first_name=f"Cliente{user_id}", username=f"user{user_id}"),
                               effective_chat=SimpleNamespace(id=user_id if chat_id is None else chat_id, type=chat_type), callback_query=query)

    def telegram_update(self, command, *, suffix="", chat_type="private"):
        text = "/" + command + suffix
        message = Message(message_id=1, date=datetime.now(UTC), chat=Chat(101 if chat_type == "private" else -100, chat_type),
                          from_user=User(101, "Cliente", False), text=text,
                          entities=(MessageEntity(MessageEntity.BOT_COMMAND, 0, len(text)),))
        message.set_bot(SimpleNamespace(username="JVSupplyBot"))
        return Update(1, message=message)

    async def invoke(self, command, *, user_id=101, context=None):
        update = self.update(user_id=user_id)
        await self.registered[command].callback(update, context)
        return update.effective_message.reply_text.call_args

    def route_for(self, markup, text=None, prefix=None):
        return require_callback(markup, text=text, callback_prefix=prefix)

    async def click(self, data, *, user_id=101):
        update = self.update(data=data, user_id=user_id)
        await self.handlers.callback(update, None)
        if self.handlers._purchase_entry(data) is not None:
            update.effective_message.reply_text.assert_awaited_once()
            update.callback_query.edit_message_text.assert_not_awaited()
            call = update.effective_message.reply_text.call_args
            return {**call.kwargs, "text": call.args[0]}
        update.effective_message.reply_text.assert_not_awaited()
        update.effective_message.reply_photo.assert_not_awaited()
        update.callback_query.edit_message_text.assert_awaited_once()
        return update.callback_query.edit_message_text.call_args.kwargs

    def seed_private_records(self):
        # Exclusivamente SQLite temporal: nunca llama a sistemas de compras o recargas.
        with self.database.connect() as connection:
            connection.execute("INSERT INTO providers(id,name) VALUES('canboso','Canboso')")
            for order_id, user_id, credit in ((1, 101, "50.00"), (2, 202, "999.00")):
                connection.execute("INSERT INTO products(id,provider_id,external_id,name,original_cost,currency) VALUES(?,'canboso',?,?,'10','USD')",
                                   (order_id, f"synthetic-{user_id}", f"Pedido SOLO {user_id}"))
                connection.execute("INSERT INTO orders(id,user_id,product_id,idempotency_key,status,original_cost,sale_price,commission,net_profit,currency,price_source) "
                                   "VALUES(?,?,?,?,'completed','10','13.00','0','3','USD','global')",
                                   (order_id, user_id, order_id, f"synthetic-order-{order_id}"))
                connection.execute("INSERT INTO order_details(order_id,quantity,delivery_content) VALUES(?,1,?)", (order_id, f"PRIVATE-SIMULATED-{user_id}"))
                connection.execute("INSERT INTO wallet_movements(user_id,currency,amount,kind,idempotency_key) VALUES(?,'USD',?,'credit',?)",
                                   (user_id, credit, f"synthetic-credit-{user_id}"))

    def commercial_snapshot(self):
        with self.database.connect() as connection:
            return {table: [tuple(row) for row in connection.execute(f"SELECT * FROM {table} ORDER BY rowid").fetchall()]
                    for table in ("products", "orders", "order_details", "wallet_movements", "restock_inventory", "restock_events", "notification_deliveries", "restock_sync", "restock_batches")}

    def test_all_six_native_commands_are_registered_once_with_existing_handlers_and_error_hook(self):
        for command in COMMANDS:
            handlers = [handler for group in self.app.handlers.values() for handler in group
                        if isinstance(handler, CommandHandler) and command in handler.commands]
            self.assertEqual(len(handlers), 1)
            self.assertIs(handlers[0].callback.__self__, self.handlers)
        self.assertTrue({"help", "ayuda", "admin", "silenciar", "reanudar", "restock_status", "notifications_status"} <= self.registered.keys())
        self.assertTrue(any(isinstance(handler, CallbackQueryHandler) for group in self.app.handlers.values() for handler in group))
        self.assertIn(on_error, self.app.error_handlers)

    def test_sdk_dispatch_matches_plain_commands_and_own_bot_mentions_without_network(self):
        for command in COMMANDS:
            for suffix in ("", "@JVSupplyBot"):
                update = self.telegram_update(command, suffix=suffix)
                matched = [handler for handler in set(self.registered.values()) if handler.check_update(update)]
                self.assertEqual(matched, [self.registered[command]])
            self.assertFalse(self.registered[command].check_update(self.telegram_update(command, suffix="@DifferentBot")))

    def test_registered_command_filters_reject_groups_supergroups_and_channels(self):
        for command in COMMANDS:
            for chat_type in ("group", "supergroup", "channel"):
                self.assertFalse(self.registered[command].check_update(self.telegram_update(command, chat_type=chat_type)))

    async def test_all_six_commands_open_exactly_the_same_screens_as_buttons_in_both_languages(self):
        expected = {"es": {"start": "Bienvenido", "tienda": "JV Supply | Productos", "cuenta": "Mi Cuenta", "saldo": "Mi saldo", "pedidos": "Aún no tienes pedidos", "idioma": "Elige tu idioma"},
                    "en": {"start": "Welcome", "tienda": "JV Supply | Products", "cuenta": "My account", "saldo": "My balance", "pedidos": "You have no orders yet", "idioma": "Choose your language"}}
        for language in ("es", "en"):
            self.handlers.preferences.set_language(101, language)
            for command in COMMANDS:
                with self.subTest(language=language, command=command):
                    result = await self.invoke(command)
                    self.assertIn(expected[language][command], result.args[0])
                    callback = await self.click("menu:home" if command == "start" else ROUTES[command])
                    self.assertEqual(result.args[0], callback["text"])
                    self.assertEqual(result.kwargs["reply_markup"], callback["reply_markup"])
                    if command != "start":
                        self.assertIsNone(result.kwargs["parse_mode"])

    async def test_new_private_user_can_use_all_five_commands_without_an_extra_start(self):
        for command in ROUTES:
            result = await self.invoke(command, user_id=303, context=SimpleNamespace(args=[]))
            self.assertIsNotNone(result)
        self.assertEqual(self.handlers.users.profile(303)["first_name"], "Cliente303")
        self.assertEqual(self.handlers.preferences.language(303), "es")
        self.assertIsNone(self.handlers.notifications.chat(303))

    async def test_account_balance_and_orders_only_read_authenticated_owner_even_with_other_id_in_args(self):
        self.seed_private_records()
        for user_id, balance, other in ((101, "50.00 USD", 202), (202, "999.00 USD", 101)):
            for command in ("cuenta", "saldo", "pedidos"):
                call = await self.invoke(command, user_id=user_id, context=SimpleNamespace(args=[str(other)]))
                text = call.args[0]
                self.assertNotIn(f"Cliente{other}", text)
                self.assertNotIn(f"Pedido SOLO {other}", text)
                self.assertNotIn("PRIVATE-SIMULATED", text)
                if command != "pedidos":
                    self.assertIn(balance, text)
                else:
                    self.assertIn(f"Pedido SOLO {user_id}", text)

    async def test_direct_handlers_reject_groups_and_mismatched_private_chat_before_queries(self):
        with patch.object(self.handlers.users, "register", side_effect=AssertionError("No consultar para otro chat")), \
             patch.object(self.handlers, "_navigation_screen", new=AsyncMock(side_effect=AssertionError("No consultar datos privados"))):
            for command in COMMANDS:
                for chat_type, chat_id in (("group", -100), ("supergroup", -100), ("channel", -100), ("private", 202)):
                    update = self.update(chat_type=chat_type, chat_id=chat_id)
                    await self.registered[command].callback(update, None)
                    update.effective_message.reply_text.assert_not_awaited()

    async def test_missing_message_user_or_chat_returns_without_sending(self):
        for field in ("effective_message", "effective_user", "effective_chat"):
            for command in COMMANDS:
                update = self.update()
                message = update.effective_message
                setattr(update, field, None)
                await self.registered[command].callback(update, None)
                message.reply_text.assert_not_awaited()

    async def test_language_command_and_callbacks_persist_language_after_reopen_per_user(self):
        call = await self.invoke("idioma")
        choice = self.route_for(call.kwargs["reply_markup"], text="English")
        saved = await self.click(choice)
        self.assertIn("Language saved", saved["text"])
        reopened = UserPreferences(Database(self.database.path))
        self.assertEqual(reopened.language(101), "en")
        self.assertEqual(reopened.language(202), "es")
        self.assertIn("Choose your language", (await self.invoke("idioma")).args[0])
        second = BotHandlers(self.settings, Database(self.database.path), self.registry)
        try:
            update = self.update()
            await second.account_command(update, None)
            self.assertIn("My account", update.effective_message.reply_text.call_args.args[0])
        finally:
            await second.catalog_images.aclose()

    async def test_store_command_buttons_keep_categories_filters_pagination_and_organized_details(self):
        call = await self.invoke("tienda")
        categories = await self.click(self.route_for(call.kwargs["reply_markup"], prefix="shop:categories"))
        self.assertTrue(any(value.callback_data == "shop:c:chatgpt" for row in categories["reply_markup"].inline_keyboard for value in row))
        classic = await self.click(self.route_for(categories["reply_markup"], text="⬅️ Volver a productos"))
        available = await self.click(self.route_for(classic["reply_markup"], text="▸ ✅ Disponibles"))
        self.assertIn("▸ ✅ Disponibles", [value.text for row in available["reply_markup"].inline_keyboard for value in row])
        second_page = await self.click(self.route_for(available["reply_markup"], text="➡️"))
        self.assertEqual(self.handlers.preferences.state(101)["all"]["page"], 1)
        self.assertNotIn("2/2", [value.text for row in second_page["reply_markup"].inline_keyboard for value in row])
        card = await self.click(self.route_for(second_page["reply_markup"], prefix="shop:p:"))
        self.assertIn("Garantía: 7 días.", card["text"])
        self.assertTrue(card["text"].endswith("Introduce la cantidad que deseas comprar (1–3):"))
        self.assertEqual(card["reply_markup"].to_dict(), {"remove_keyboard": True})
        restored = await self.invoke("tienda")
        self.assertEqual(restored.args[0], second_page["text"])
        self.assertEqual(restored.kwargs["reply_markup"], second_page["reply_markup"])
        category = await self.click("shop:c:chatgpt")
        self.assertTrue(all("Netflix" not in value.text for row in category["reply_markup"].inline_keyboard for value in row if value.callback_data.startswith("shop:p:")))

    async def test_order_command_links_keep_delivery_authorization_in_callbacks(self):
        self.seed_private_records()
        call = await self.invoke("pedidos")
        detail = await self.click(self.route_for(call.kwargs["reply_markup"], prefix="orders:show:"))
        route = self.route_for(detail["reply_markup"], text="Ver entrega")
        delivered = await self.click(route)
        self.assertIn("PRIVATE-SIMULATED-101", delivered["text"])
        blocked = await self.click(route, user_id=202)
        self.assertNotIn("PRIVATE-SIMULATED-101", blocked["text"])
        self.assertIn("no está disponible", blocked["text"])

    async def test_commands_leave_commercial_data_unchanged_and_recharge_and_purchase_disabled(self):
        self.seed_private_records()
        before = self.commercial_snapshot()
        for command in COMMANDS:
            await self.invoke(command)
        call = await self.invoke("saldo")
        history = await self.click(self.route_for(call.kwargs["reply_markup"], text="Historial de movimientos"))
        topup = await self.click(self.route_for(history["reply_markup"], text="Recargar saldo"))
        self.assertIn("No envíes dinero", topup["text"])
        blocked = self.update(data="catalog:buy_disabled")
        await self.handlers.callback(blocked, None)
        self.assertIn("desactivados", blocked.callback_query.answer.call_args.args[0])
        self.assertEqual(before, self.commercial_snapshot())

    async def test_botfather_commands_are_not_overwritten_and_main_menu_colors_are_unchanged(self):
        for language in ("es", "en"):
            self.handlers.preferences.set_language(101, language)
            for command in COMMANDS:
                await self.invoke(command)
            result = await self.invoke("start")
            self.assertEqual(result.kwargs["reply_markup"], main_menu(language))
            self.assertEqual([value.style for row in result.kwargs["reply_markup"].inline_keyboard for value in row],
                             ["success", "primary", "primary", "primary", "primary"])
        self.set_commands.assert_not_awaited()
        self.delete_commands.assert_not_awaited()

    async def test_commands_work_from_each_existing_inline_screen_without_resetting_saved_preferences(self):
        for language in ("es", "en"):
            self.handlers.preferences.set_language(101, language)
            for mode in ("s", "z"):
                await self.handlers.storefront.render("shop:l:chatgpt:s:1", 101, language)
                await self.handlers.storefront.render("shop:l:netflix:z:1", 101, language)
                await self.handlers.storefront.render(f"shop:l:all:{mode}:1", 101, language)
                state = self.handlers.preferences.state(101)
                self.assertEqual(state, {"all": {"filter": mode, "page": 1},
                                         "chatgpt": {"filter": "s", "page": 1},
                                         "netflix": {"filter": "z", "page": 1}})
                for current in ("menu:account", "menu:orders", "menu:balance", "menu:language"):
                    await self.click(current)
                    self.assertEqual(self.handlers.preferences.state(101), state)
                    for command in ("cuenta", "saldo", "pedidos", "idioma"):
                        with self.subTest(language=language, mode=mode, current=current, command=command):
                            self.assertIsNotNone(await self.invoke(command))
                            self.assertEqual(self.handlers.preferences.state(101), state)
                            self.assertEqual(self.handlers.preferences.language(101), language)

                # /tienda inicia una visita nueva; no es el regreso contextual de una ficha.
                result = await self.invoke("tienda")
                self.assertIn(tr(language, "Página {page}/{pages}", page=1, pages=2), result.args[0])
                self.assertIn(tr(language, "✅ Disponibles"), result.args[0])
                self.assertEqual(self.handlers.preferences.state(101),
                                 {**state, "all": {"filter": "s", "page": 0}})
                self.assertEqual(self.handlers.preferences.language(101), language)

    async def test_command_failures_log_command_and_error_type_without_secrets_and_reply_in_user_language(self):
        for language in ("es", "en"):
            self.handlers.preferences.set_language(101, language)
            for command in ROUTES:
                update = self.update()
                with patch.object(self.handlers, "_navigation_screen", new=AsyncMock(side_effect=RuntimeError("PRIVATE-ERROR-DO-NOT-LOG"))), \
                     self.assertLogs("jv_supply.bot", level="ERROR") as logs:
                    await self.registered[command].callback(update, None)
                self.assertIn("/" + command, logs.output[0])
                self.assertIn("RuntimeError", logs.output[0])
                self.assertNotIn("PRIVATE-ERROR", "".join(logs.output))
                update.effective_message.reply_text.assert_awaited_once()
                self.assertEqual(update.effective_message.reply_text.call_args.args[0],
                                 tr(language, "No pudimos atender tu solicitud. Inténtalo de nuevo con /start."))

    async def test_registration_failure_is_not_silent_and_uses_safe_default_language(self):
        update = self.update()
        with patch.object(self.handlers.users, "register", side_effect=sqlite3.OperationalError("PRIVATE-SQL-ERROR")), \
             self.assertLogs("jv_supply.bot", level="ERROR") as logs:
            await self.registered["cuenta"].callback(update, None)
        self.assertIn("/cuenta", logs.output[0])
        self.assertIn("OperationalError", logs.output[0])
        self.assertNotIn("PRIVATE-SQL-ERROR", "".join(logs.output))
        self.assertIn("No pudimos atender", update.effective_message.reply_text.call_args.args[0])

    async def test_failed_error_delivery_is_logged_without_unhandled_exception_or_sensitive_text(self):
        update = self.update()
        update.effective_message.reply_text.side_effect = Forbidden("PRIVATE-TELEGRAM-ERROR")
        with self.assertLogs("jv_supply.bot", level="WARNING") as logs:
            await self.registered["saldo"].callback(update, None)
        output = "\n".join(logs.output)
        self.assertEqual(len(logs.records), 2)
        self.assertEqual([record.levelname for record in logs.records], ["ERROR", "WARNING"])
        self.assertIn("Forbidden", output)
        self.assertNotIn("PRIVATE-TELEGRAM-ERROR", output)

    async def test_commands_preserve_muted_restock_recipient_queue_and_stopped_monitors(self):
        await self.invoke("start")
        self.handlers.notifications.set_enabled(101, False)
        before = self.handlers.notifications.chat(101)
        queue = self.commercial_snapshot()
        for command in COMMANDS:
            await self.invoke(command)
        self.assertEqual(self.handlers.notifications.chat(101), before)
        self.assertEqual(self.commercial_snapshot(), queue)
        self.assertTrue(all(service.task is None for service in self.handlers.restocks.values()))
