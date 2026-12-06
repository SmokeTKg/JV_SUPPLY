"""Pruebas de navegación y autorización sin contactar Telegram."""

import tempfile
import unittest
from collections import Counter
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from telegram import InlineKeyboardMarkup
from telegram.ext import CallbackQueryHandler, CommandHandler, MessageHandler, PreCheckoutQueryHandler

from jv_supply.bot import BotHandlers, build_application
from jv_supply.config import Settings
from jv_supply.db.database import Database
from jv_supply.telegram_ui import MENU_ROWS


class BotTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.database = Database(Path(self.temp.name) / "test.sqlite3")
        self.database.initialize()
        self.settings = Settings(admin_ids=frozenset({123}))
        self.handlers = BotHandlers(self.settings, self.database)
        self.message = SimpleNamespace(reply_text=AsyncMock(), photo=())
        self.query = SimpleNamespace(data="menu:home", answer=AsyncMock(), edit_message_text=AsyncMock(), message=self.message)
        self.update = SimpleNamespace(
            effective_user=SimpleNamespace(id=123, first_name="Cliente", username=None),
            effective_chat=SimpleNamespace(type="private"), effective_message=self.message,
            callback_query=self.query,
        )

    async def test_start_and_help(self) -> None:
        await self.handlers.start(self.update, None)
        markup = self.message.reply_text.call_args.kwargs["reply_markup"]
        self.assertIsInstance(markup, InlineKeyboardMarkup)
        self.assertEqual([len(row) for row in markup.inline_keyboard], [2, 2, 1])
        await self.handlers.help(self.update, None)
        self.assertIn("/start", self.message.reply_text.call_args.args[0])

    async def test_every_button_answers_and_has_return_path(self) -> None:
        for row in MENU_ROWS:
            for label, key in row:
                with self.subTest(button=label):
                    self.query.data = f"menu:{key}"
                    await self.handlers.callback(self.update, None)
                    call = self.query.edit_message_text.call_args
                    self.assertTrue(call.kwargs["text"])
                    self.assertTrue(any(button.callback_data == "menu:home" for buttons in call.kwargs["reply_markup"].inline_keyboard for button in buttons))
        self.assertEqual(self.query.answer.await_count, 5)
        self.query.data = "menu:home"
        await self.handlers.callback(self.update, None)
        self.assertIn("Bienvenido", self.query.edit_message_text.call_args.kwargs["text"])

    async def test_unknown_callback_and_forged_admin_callback(self) -> None:
        self.query.data = "unexpected"
        await self.handlers.callback(self.update, None)
        self.assertIn("no está disponible", self.query.edit_message_text.call_args.kwargs["text"])
        self.update.effective_user.id = 999
        self.query.data = "admin:pricing"
        await self.handlers.callback(self.update, None)
        self.assertIn("Acceso reservado", self.query.edit_message_text.call_args.kwargs["text"])

    async def test_admin_command_checks_actor(self) -> None:
        await self.handlers.administration(self.update, None)
        self.assertIn("Administración", self.message.reply_text.call_args.args[0])
        self.update.effective_user.id = 999
        await self.handlers.administration(self.update, None)
        self.assertIn("Acceso reservado", self.message.reply_text.call_args.args[0])

    async def test_private_account_data_is_not_shown_in_groups(self) -> None:
        self.update.effective_chat.type = "group"
        await self.handlers.start(self.update, None)
        await self.handlers.callback(self.update, None)
        self.message.reply_text.assert_not_awaited()
        self.query.edit_message_text.assert_not_awaited()

    async def test_application_builds_without_network(self) -> None:
        with patch("httpx.AsyncClient.send", new=AsyncMock(side_effect=AssertionError("No debe consultar la red"))) as network:
            application = build_application(Settings(token="123456:" + "A" * 35), self.database)
            self.addAsyncCleanup(application.post_shutdown, application)
            expected = {
                frozenset(("start",)): "start",
                frozenset(("tienda",)): "shop_command",
                frozenset(("cuenta",)): "account_command",
                frozenset(("saldo",)): "balance_command",
                frozenset(("pedidos",)): "orders_command",
                frozenset(("idioma",)): "language_command",
                frozenset(("help", "ayuda")): "help",
                frozenset(("admin",)): "administration",
                frozenset(("silenciar",)): "silence",
                frozenset(("reanudar",)): "resume",
                frozenset(("restock_status",)): "restock_status",
                frozenset(("notifications_status",)): "notifications_status",
                frozenset(("paysupport",)): "support",
                frozenset(("refundstars",)): "refund_command",
                frozenset(("recoverpurchase",)): "recover_command",
                frozenset(("resumeorder",)): "resume_command",
                frozenset(("supplierorders",)): "supplier_orders_command",
            }
            self.assertEqual(set(application.handlers), {0})
            registered = application.handlers[0]
            commands = [handler for handler in registered if isinstance(handler, CommandHandler)]
            callbacks = [handler for handler in registered if isinstance(handler, CallbackQueryHandler)]
            messages = [handler for handler in registered if isinstance(handler, MessageHandler)]
            self.assertEqual(len(commands), len(expected))
            self.assertEqual(len(callbacks), 1)
            self.assertEqual(len(messages), 3)
            precheckout=[h for h in registered if isinstance(h,PreCheckoutQueryHandler)]
            self.assertEqual(len(precheckout),1)
            self.assertEqual(len(registered), len(expected) + len(callbacks) + len(messages) + len(precheckout))
            counts = Counter(command for handler in commands for command in handler.commands)
            self.assertEqual(counts, Counter({command: 1 for group in expected for command in group}))
            owner = callbacks[0].callback.__self__
            self.assertIsInstance(owner, BotHandlers)
            self.assertEqual(callbacks[0].callback, owner.callback)
            self.assertEqual(messages[0].callback, owner.purchase_message)
            self.assertEqual(messages[1].callback, application.bot_data['stars'].successful)
            self.assertEqual(messages[2].callback, application.bot_data['stars'].refunded)
            self.assertEqual(precheckout[0].callback, application.bot_data['stars'].precheckout)
            for group, method in expected.items():
                with self.subTest(commands=sorted(group)):
                    matches = [handler for handler in commands if handler.commands == group]
                    self.assertEqual(len(matches), 1)
                    command_owner=application.bot_data['stars'] if method in ('support','refund_command','recover_command','resume_command','supplier_orders_command') else owner
                    self.assertEqual(matches[0].callback, getattr(command_owner, method))
            network.assert_not_awaited()
