"""Consulta de compra con Telegram y proveedores simulados; solo SQLite temporal."""

import asyncio
import tempfile
import unittest
from dataclasses import replace
from decimal import Decimal, localcontext
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from telegram import Chat, Message, MessageEntity, Update, User, ReplyKeyboardRemove
from telegram.error import BadRequest, TimedOut
from telegram.ext import MessageHandler
from datetime import UTC, datetime

from jv_supply.bot import BotHandlers, build_application
from jv_supply.config import Settings
from jv_supply.db.database import Database
from jv_supply.money import Money
from jv_supply.providers.base import ProviderError, ProviderRegistry
from jv_supply.providers.cache import CachedProvider
from jv_supply.purchase_conversation import (MAX_SESSIONS, PurchaseConversations, confirmed_maximum,
                                              parse_quantity, quantity_card)
from jv_supply.purchase_preview import quote
from jv_supply.restock import announcement
from tests.test_catalog import FakeProvider
from tests.test_restock_store import verified
from tests.test_quoted_products_preview import QuoteReader
from tests.ui_assertions import require_callback, visible_html


ORIGINAL = ('MiXeD™ 🧩\r\n\r\nInstrucciones: <literal> & NO traducir.\n'
            'https://example.test/A?Case=UPPER&x=1%202#Original\n'
            'Garantía: 7 días. Repeat. Repeat.\nEnglish / Tiếng Việt.  ')


class PurchaseConversationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.database = Database(Path(temp.name) / "purchase-demo.sqlite3")
        self.database.initialize()
        self.now = [1000.0]
        self.first = FakeProvider(tuple(replace(verified(i, "5"), name=f"ChatGPT MiXeD™ {i}",
                                               description=ORIGINAL, sold=Decimal(0),
                                               cost=Money(Decimal("6.15"), "USD")) for i in range(12)))
        self.second = FakeProvider((replace(verified(0, "9"), name="Netflix MiXeD™ / 30 DÍAS",
                                           description=ORIGINAL, sold=Decimal(7), cost=Money(Decimal(8), "USD")),))
        self.first.provider_id, self.second.provider_id = "canboso", "bite_store"
        self.registry = ProviderRegistry(tuple(CachedProvider(p, clock=lambda: self.now[0], stale_on_error=True)
                                               for p in (self.first, self.second)))
        # Compatibilidad del checkout retirado, solo en el arnés SQLite temporal.
        self.handlers = BotHandlers(Settings(), self.database, self.registry, historical_payments=True)
        self.handlers.purchases = PurchaseConversations(clock=lambda: self.now[0])
        for user_id in (101, 202):
            self.handlers.users.register(user_id, "Cliente", None)
        self.bot = SimpleNamespace(edit_message_text=AsyncMock(), edit_message_media=AsyncMock(),
                                   edit_message_reply_markup=AsyncMock())
        self.context = SimpleNamespace(bot=self.bot)
        self.next_message = 200

    def message(self, message_id=100, **values):
        result = SimpleNamespace(message_id=message_id, photo=(), document=None,
                                 reply_text=AsyncMock(), reply_photo=AsyncMock(), reply_document=AsyncMock())
        result.__dict__.update(values)
        result.reply_text.return_value = SimpleNamespace(message_id=message_id+1, photo=(), document=None)
        result.reply_document.return_value = SimpleNamespace(message_id=message_id+1, photo=(), document=object())
        return result

    def update(self, route=None, *, user_id=101, chat_id=None, chat_type="private", message=None):
        message = message or self.message()
        query = None if route is None else SimpleNamespace(data=route, message=message, answer=AsyncMock(),
            edit_message_text=AsyncMock(), edit_message_media=AsyncMock(), edit_message_reply_markup=AsyncMock())
        return SimpleNamespace(callback_query=query, effective_message=message,
                               effective_user=SimpleNamespace(id=user_id, first_name="Cliente", username=None),
                               effective_chat=SimpleNamespace(id=user_id if chat_id is None else chat_id, type=chat_type))

    async def items(self):
        return (await self.handlers.catalog.service.items())[0]

    async def open(self, item=None, **options):
        item = item or (await self.items())[0]
        current = self.session(options.get('user_id', 101))
        if current and current.stage in ('checkout','awaiting_id','closed') and 'message' not in options:
            self.next_message += 10
            options['message'] = self.message(self.next_message)
            self.next_message += 1
        update = self.update("catalog:show:" + item.key, **options)
        await self.handlers.callback(update, self.context)
        return update

    async def click(self, update, route):
        session = self.session(update.effective_user.id)
        if route.startswith("demo:") and session is not None and route.endswith(":"+session.token):
            update.callback_query.message = session.anchor
        update.callback_query.data = route
        await self.handlers.callback(update, self.context)
        call = update.callback_query.edit_message_text.call_args
        if call is None:
            return {}
        sent = call.kwargs
        return {**sent, 'text': visible_html(sent['text']) if sent.get('parse_mode') == 'HTML' else sent['text']}

    def sent(self, message):
        call = message.reply_text.call_args
        self.assertIsNotNone(call, "Falta el mensaje nuevo esperado del checkout")
        return {**call.kwargs, "text": call.args[0] if call.args else call.kwargs["text"]}

    async def type_text(self, text, *, user_id=101, **fields):
        self.next_message += 1
        message = self.message(self.next_message, text=text, **fields)
        update = self.update(user_id=user_id, message=message)
        self.bot.edit_message_text.reset_mock()
        await self.handlers.purchase_message(update, self.context)
        if message.reply_text.await_count:
            sent_id = getattr(message.reply_text.return_value, "message_id", None)
            if type(sent_id) is int:
                self.next_message = max(self.next_message, sent_id)
        self.last_input = message
        return message

    def last(self):
        self.last_input.reply_text.assert_awaited_once()
        self.bot.edit_message_text.assert_not_awaited()
        sent = self.sent(self.last_input)
        return {**sent, "text": visible_html(sent["text"]) if sent["parse_mode"] == "HTML" else sent["text"]}

    def session(self, user_id=101):
        return self.handlers.purchases.get((user_id, user_id))

    def change(self, **values):
        self.first.products.return_value = (replace(self.first.products.return_value[0], **values),)
        self.now[0] += 61

    async def payment(self, update):
        await self.type_text("2")
        return self.last()

    @staticmethod
    def expected_payment(total, quantity, *, language="es", name='ChatGPT MiXeD™ 0'):
        if language == "en":
            return f"JV SUPPLY | CONFIRM PURCHASE\n\nProduct: {name}\nQuantity: {quantity}\nTotal: ${total} USD\n\nSelect a payment method:"
        return f"JV SUPPLY | CONFIRMAR COMPRA\n\nProducto: {name}\nCantidad: {quantity}\nTotal: ${total} USD\n\nSelecciona el método de pago:"

    def assert_checkout(self, screen, method, language='es'):
        self.assertIn('💳 Binance Pay — Checkout' if method == 'Binance Pay' else 'USDT (BEP20) | CHECKOUT', screen['text'])
        if method == 'Binance Pay':
            self.assertIn('⚠️ DEMO — Do not send money' if language == 'en' else '⚠️ DEMO — No envíes dinero', screen['text'])
        else:
            self.assertIn('Demo mode. Do not send money.' if language == 'en' else 'Modo demostración. No envíes dinero.', screen['text'])
            self.assertIn('Awaiting payment' if language == 'en' else 'Esperando pago', screen['text'])
        expected = ['Pay ID', 'Cancel Payment'] if method == 'Binance Pay' else (['Cancel payment'] if language == 'en' else ['Cancelar pago'])
        self.assertEqual([button.text for row in screen['reply_markup'].inline_keyboard for button in row], expected)

    def snapshot(self, *, ignore_user_activity=False):
        with self.database.connect() as connection:
            tables = [row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
            # Los callbacks conservan el registro existente de interacción del perfil.
            # Se comprueban íntegros todos los datos comerciales y del resto de tablas.
            return {table: [tuple(row[key] for key in row.keys()
                                  if not (ignore_user_activity and table == "users" and key == "updated_at"))
                            for row in connection.execute(f'SELECT * FROM "{table}" ORDER BY rowid')]
                    for table in tables}

    async def test_buy_now_of_both_event_kinds_and_providers_opens_one_exact_quote_card(self):
        items = await self.items()
        for item in (items[0], items[-1]):
            for index, kind in enumerate(("new", "restocked")):
                event = {"kind": kind, "provider_id": item.provider_id, "product_id": item.product.external_id,
                         "previous_stock": "0" if kind == "restocked" else None, "stock": str(item.product.stock)}
                _, markup = announcement(item, event, private_chat=True)
                self.assertEqual(markup.inline_keyboard[0][0].text, "Buy Now")
                update = self.update(markup.inline_keyboard[0][0].callback_data, message=self.message(100+index*10))
                with patch.object(self.handlers, "start", new=AsyncMock()) as start:
                    await self.handlers.callback(update, self.context)
                    start.assert_not_awaited()
                sent = self.sent(update.effective_message)
                reader = QuoteReader()
                reader.feed(sent["text"])
                self.assertEqual("".join(reader.quoted), ORIGINAL)
                self.assertTrue(visible_html(sent["text"]).startswith(item.product.name + "\n\n"))
                self.assertIn(str(item.sale_price), sent["text"])
                self.assertIn(f"Stock: {item.product.stock}", sent["text"])
                self.assertIn(f"Vendidos: {item.product.sold}", sent["text"])
                self.assertTrue(sent["text"].endswith(f"Introduce la cantidad que deseas comprar (1–{int(item.product.stock)}):"))
                self.assertEqual(sent["parse_mode"], "HTML")
                self.assertIsInstance(sent["reply_markup"], ReplyKeyboardRemove)
                self.assertEqual((self.session().provider_id, self.session().original_id), (item.provider_id, item.product.external_id))
                update.callback_query.edit_message_text.assert_not_awaited()
                update.effective_message.reply_text.assert_awaited_once()

    async def test_valid_integer_edits_same_message_with_decimal_summary(self):
        update = await self.open()
        card = self.sent(update.effective_message)
        message = await self.type_text(" 3 ")
        sent = self.last()
        self.assertEqual(sent["text"], self.expected_payment("24.00", 3))
        self.assertEqual(len([b for row in sent["reply_markup"].inline_keyboard for b in row]), 2)
        self.assertEqual((self.session().stage, self.session().quantity), ("payment", 3))
        self.assertNotEqual(self.session().anchor.message_id, 101)
        self.assertEqual(self.sent(update.effective_message), card)
        message.reply_text.assert_awaited_once()

    async def test_invalid_quantities_explain_error_and_allow_retry(self):
        for text in ("hola", "1.5", "1,5", "-1", "0", "6", "١", "+2", "1e2", "9"*100, ""):
            with self.subTest(text=text):
                self.handlers.purchases.clear((101, 101))
                await self.open()
                await self.type_text(text)
                self.assertEqual(self.session().stage, "quantity")
                self.assertIsNone(self.session().quantity)
                self.assertIn("stock confirmado" if text in ("6", "9"*100) else "entero mayor que cero", self.last()["text"])
                await self.type_text("1")
                self.assertEqual(self.session().quantity, 1)
                self.assertIn("Total: $8.00 USD", self.last()["text"])

    async def test_zero_unknown_and_unverified_stock_never_start_quantity_input(self):
        for stock, current, shown in ((Decimal(0), True, "0"), (None, True, "Por confirmar"),
                                      (Decimal(5), False, "Por confirmar")):
            self.change(stock=stock, market_current=current)
            update = await self.open()
            sent = self.sent(update.effective_message)
            self.assertIn("Stock: " + shown, sent["text"])
            self.assertNotIn("Introduce la cantidad", sent["text"])
            self.assertIsNone(self.session())
            await self.type_text("1")
            self.bot.edit_message_text.assert_not_awaited()
            self.last_input.reply_text.assert_not_awaited()

    async def test_numeric_verified_stock_is_used_even_when_availability_flag_disagrees(self):
        self.change(available=False)
        await self.open()
        await self.type_text("2")
        self.assertEqual(self.session().quantity, 2)
        self.assertIn("Total: $16.00 USD", self.last()["text"])

    async def test_quantity_above_legacy_callback_limit_is_allowed_up_to_real_stock(self):
        self.change(stock=Decimal(5000))
        update = await self.open()
        self.assertIn("(1–5000):", self.sent(update.effective_message)["text"])
        await self.type_text("1000")
        self.assertIn("Total: $8000.00 USD", self.last()["text"])

    async def test_stock_becoming_zero_after_card_closes_input_without_inventing_availability(self):
        await self.open()
        self.change(stock=Decimal(0))
        await self.type_text("1")
        self.assertIn("No hay stock confirmado suficiente", self.last()["text"])
        self.assertEqual(self.session().stage, "closed")
        self.assertEqual(self.first.products.return_value[0].stock, Decimal(0))

    async def test_shrinking_stock_allows_retry_with_current_lower_quantity(self):
        await self.open()
        self.change(stock=Decimal(1))
        await self.type_text("2")
        self.assertIn("entre 1 y 1", self.last()["text"])
        await self.type_text("1")
        self.assertEqual(self.session().quantity, 1)
        self.assertIn("Total: $8.00 USD", self.last()["text"])

    async def test_disappeared_product_cannot_be_replaced_with_same_id_from_another_provider(self):
        await self.open()
        self.first.products.return_value = ()
        self.now[0] += 61
        await self.type_text("1")
        self.assertIn("No hay stock confirmado suficiente", self.last()["text"])
        self.assertNotIn("Netflix", self.last()["text"])

    async def test_failed_api_stale_cache_cannot_generate_quantity_summary(self):
        await self.open()
        self.first.products.side_effect = ProviderError("Simulado")
        self.now[0] += 61
        await self.type_text("1")
        self.assertIn("No hay stock confirmado suficiente", self.last()["text"])
        self.assertEqual(self.session().stage, "closed")

    async def test_price_and_currency_are_requoted_before_summary_and_payment_screen(self):
        update = await self.open()
        self.change(cost=Money(Decimal("10"), "USD"))
        await self.type_text("2")
        self.assertIn("Total: $26.00 USD", self.last()["text"])
        self.change(cost=Money(Decimal("20"), "USD"))
        self.handlers.purchases.clear((101, 101))
        await self.open()
        await self.type_text("2")
        self.assertIn("Total: $52.00 USD", self.last()["text"])

    async def test_both_demo_payment_methods_always_stop_without_transactions(self):
        for label in ("Binance Pay", "USDT (BEP20)"):
            update = await self.open()
            payment = await self.payment(update)
            self.assertEqual(payment["text"], self.expected_payment("16.00", 2))
            route = require_callback(payment["reply_markup"], text=label)
            result = await self.click(update, route)
            self.assert_checkout(result, label)
            self.assertEqual(self.session().stage, "checkout")
            self.assertTrue(all(value.url is None for row in payment["reply_markup"].inline_keyboard for value in row))

    async def test_payment_rechecks_stock_after_summary(self):
        update = await self.open()
        await self.type_text("2")
        route = require_callback(self.last()["reply_markup"], text="Binance Pay")
        self.change(stock=None)
        result = await self.click(update, route)
        self.assert_checkout(result, 'Binance Pay')
        self.assertEqual(self.first.products.return_value[0].stock, None)
        self.assertEqual(self.session().stage, "checkout")

    async def test_cancel_clears_state_and_old_callbacks_cannot_resume_it(self):
        update = await self.open()
        self.assertIsInstance(self.sent(update.effective_message)["reply_markup"], ReplyKeyboardRemove)
        route = "demo:cancel:"+self.session().token  # Compatibilidad segura; no hay botón Cancelar.
        result = await self.click(update, route)
        self.assertEqual(result["text"], "Consulta cancelada.")
        self.assertIsNone(self.session())
        await self.type_text("2")
        self.bot.edit_message_text.assert_not_awaited()
        edits = update.callback_query.edit_message_text.await_count
        await self.click(update, route)
        self.assertEqual(update.callback_query.edit_message_text.await_count, edits)
        self.assertIn("caducado", update.callback_query.answer.call_args.args[0])

    async def test_commands_are_not_quantities_and_six_native_commands_clear_only_ephemeral_flow(self):
        methods = ("start", "shop_command", "account_command", "balance_command", "orders_command", "language_command")
        for method in methods:
            await self.open()
            await self.type_text("/saldo")
            self.bot.edit_message_text.assert_not_awaited()
            self.assertEqual(self.session().stage, "quantity")
            update = self.update(message=self.message(300, text="/saldo"))
            await getattr(self.handlers, method)(update, SimpleNamespace(args=[]))
            self.assertIsNone(self.session())
            update.effective_message.reply_text.assert_awaited_once()

    async def test_messages_outside_flow_or_forwarded_or_replying_elsewhere_are_ignored(self):
        await self.type_text("hola")
        self.bot.edit_message_text.assert_not_awaited()
        await self.open()
        for fields in ({"forward_origin": object()}, {"via_bot": object()},
                       {"reply_to_message": self.message(999)}):
            await self.type_text("2", **fields)
            self.bot.edit_message_text.assert_not_awaited()
            self.assertEqual(self.session().stage, "quantity")
        old = self.update(message=self.message(99, text="2"))
        await self.handlers.purchase_message(old, self.context)
        self.bot.edit_message_text.assert_not_awaited()

    async def test_edited_message_cannot_become_a_new_quantity(self):
        await self.open()
        message = self.message(250, text="2")
        update = self.update(message=message)
        update.edited_message = message
        await self.handlers.purchase_message(update, self.context)
        self.bot.edit_message_text.assert_not_awaited()
        self.assertEqual(self.session().stage, "quantity")

    async def test_users_are_isolated_and_foreign_tokens_cannot_advance_another_session(self):
        items = await self.items()
        first, second = await self.open(items[0]), await self.open(items[-1], user_id=202)
        foreign = "demo:cancel:"+self.session(101).token
        await self.click(second, foreign)
        self.assertIsNotNone(self.session(101))
        self.assertIsNotNone(self.session(202))
        await asyncio.gather(self.type_text("2", user_id=101), self.type_text("3", user_id=202))
        self.assertEqual((self.session(101).quantity, self.session(202).quantity), (2, 3))
        self.assertEqual((self.session(101).provider_id, self.session(202).provider_id), ("canboso", "bite_store"))

    async def test_groups_channels_and_mismatched_private_chat_are_rejected(self):
        item = (await self.items())[0]
        for chat_type, chat_id in (("group", -1), ("supergroup", -1), ("channel", -1), ("private", 202)):
            update = self.update("catalog:show:" + item.key, chat_type=chat_type, chat_id=chat_id)
            await self.handlers.callback(update, self.context)
            update.callback_query.edit_message_text.assert_not_awaited()
            update.effective_message.reply_text.assert_not_awaited()
            await self.handlers.purchase_message(self.update(chat_type=chat_type, chat_id=chat_id,
                                                             message=self.message(200, text="2")), self.context)
            self.assertIsNone(self.session())

    async def test_changing_product_rotates_token_and_uses_correct_provider_and_price(self):
        items = await self.items()
        first = await self.open(items[0])
        old = "demo:cancel:"+self.session().token
        token = self.session().token
        second = await self.open(items[-1])
        self.assertNotEqual(self.session().token, token)
        await self.click(first, old)
        self.assertEqual(self.session().product_key, items[-1].key)
        await self.type_text("2")
        self.assertEqual(self.session().product_key, items[-1].key)
        self.assertIn(items[-1].product.name, visible_html(self.sent(second.effective_message)["text"]))
        self.assertIn("Total: $20.80 USD", self.last()["text"])
        self.assertIsNotNone(second)

    async def test_expiry_discards_state_and_rejects_old_callbacks(self):
        update = await self.open()
        route = "demo:cancel:"+self.session().token
        self.now[0] += 601
        await self.type_text("2")
        self.bot.edit_message_text.assert_not_awaited()
        self.assertIsNone(self.session())
        before = update.callback_query.edit_message_text.await_count
        await self.click(update, route)
        self.assertEqual(update.callback_query.edit_message_text.await_count, before)

    async def test_duplicate_button_and_input_do_not_create_duplicate_summary_or_messages(self):
        update = await self.open()
        token = self.session().token
        update.callback_query.edit_message_text.side_effect = BadRequest("Message is not modified")
        await self.click(update, update.callback_query.data)
        self.assertEqual(self.session().token, token)
        update.effective_message.reply_text.assert_awaited_once()
        message = await self.type_text("2")
        self.last()
        self.bot.edit_message_text.reset_mock()
        await self.handlers.purchase_message(self.update(message=message), self.context)
        self.bot.edit_message_text.assert_not_awaited()
        message.reply_text.assert_awaited_once()

    async def test_valid_token_on_different_message_cannot_cancel_current_consultation(self):
        update = await self.open()
        route = "demo:cancel:"+self.session().token
        other = self.update(route, message=self.message(999))
        await self.handlers.callback(other, self.context)
        other.callback_query.edit_message_text.assert_not_awaited()
        self.assertIsNotNone(self.session())

    async def test_forged_or_premature_demo_callbacks_never_create_checkout(self):
        update = await self.open()
        token = self.session().token
        for route in ("demo:wallet:"+token, "demo:external:"+token, "demo:confirm:"+token,
                      "demo:methods:bad", "demo:wallet:"+"f"*16):
            before = update.callback_query.edit_message_text.await_count
            await self.click(update, route)
            self.assertEqual(update.callback_query.edit_message_text.await_count, before)
            self.assertEqual((self.session().stage, self.session().quantity), ("quantity", None))

    async def test_restart_discards_ephemeral_consultation_without_changing_sqlite(self):
        await self.open()
        before = self.snapshot()
        self.handlers = BotHandlers(Settings(), self.database, self.registry)
        await self.type_text("2")
        self.bot.edit_message_text.assert_not_awaited()
        self.assertIsNone(self.session())
        self.assertEqual(self.snapshot(), before)

    async def test_category_entry_and_return_preserve_filter_page_and_original_product(self):
        listing = await self.handlers.storefront.render("shop:l:chatgpt:s:1", 101)
        route = require_callback(listing.markup, callback_prefix="shop:p:")
        card = await self.handlers.storefront.render(route, 101)
        update = self.update(require_callback(card.markup, text="Comprar ahora"))
        await self.handlers.callback(update, self.context)
        checkout = self.sent(update.effective_message)
        self.assertIsInstance(checkout["reply_markup"], ReplyKeyboardRemove)
        await self.type_text("2")
        self.assertEqual(len(self.last()["reply_markup"].inline_keyboard), 2)
        self.assertFalse(any(b.text.startswith("⬅️") for row in self.last()["reply_markup"].inline_keyboard for b in row))
        await self.handlers.account_command(self.update(message=self.message(300, text="/cuenta")), self.context)
        restored = await self.handlers.storefront.render(route, 101)
        self.assertEqual(restored, card)
        self.assertEqual(require_callback(restored.markup, text="Volver a productos"), "shop:l:chatgpt:s:1")
        self.assertEqual(self.handlers.preferences.state(101)["chatgpt"], {"filter": "s", "page": 1})
        self.assertIsNone(self.session())

    async def test_english_flow_translates_only_bot_text_and_preserves_original_description(self):
        self.handlers.preferences.set_language(101, "en")
        update = await self.open()
        card = self.sent(update.effective_message)
        self.assertIn(ORIGINAL, visible_html(card["text"]))
        self.assertIn("Enter quantity to buy (1–5):", card["text"])
        await self.type_text("bad")
        self.assertIn("whole number greater than zero", self.last()["text"])
        await self.type_text("2")
        payment = self.last()
        self.assertEqual(payment["text"], self.expected_payment("16.00", 2, language="en"))
        terminal = await self.click(update, require_callback(payment["reply_markup"], text="Binance Pay"))
        self.assert_checkout(terminal, 'Binance Pay', 'en')
        self.assertEqual(self.handlers.preferences.language(101), "en")

    async def test_rejected_html_falls_back_to_complete_plain_card_without_new_message(self):
        item = (await self.items())[0]
        update = self.update("catalog:show:" + item.key)
        update.effective_message.reply_text.side_effect = [BadRequest("Can't parse entities"), None]
        await self.handlers.callback(update, self.context)
        text = self.sent(update.effective_message)["text"]
        self.assertIn(ORIGINAL, text)
        self.assertIn("(1–5)", text)
        self.assertEqual(update.effective_message.reply_text.await_count, 2)
        update.callback_query.edit_message_text.assert_not_awaited()

    async def test_photo_fallback_binds_quantity_to_actual_new_text_message(self):
        item = (await self.items())[0]
        message = self.message(photo=(SimpleNamespace(file_id="verified-old-photo"),))
        target = self.message(900)
        message.reply_text.return_value = target
        update = await self.open(item, message=message)
        update.callback_query.edit_message_text.assert_not_awaited()
        message.reply_text.assert_awaited_once()
        update.callback_query.edit_message_reply_markup.assert_not_awaited()
        self.next_message = 901
        await self.type_text("2")
        self.assertEqual(self.last()["text"], self.expected_payment("16.00", 2))
        self.assertEqual(self.session().anchor.message_id, 903)

    async def test_external_channel_deep_link_opens_one_card_and_binds_the_reply_message(self):
        item = (await self.items())[-1]
        message = self.message(100, text="/start restock_"+item.key)
        message.reply_text.return_value = self.message(150)
        update = self.update(message=message)
        await self.handlers.start(update, SimpleNamespace(args=["restock_"+item.key]))
        message.reply_text.assert_awaited_once()
        sent = message.reply_text.call_args.args[0]
        self.assertTrue(visible_html(sent).startswith(item.product.name+"\n\n"))
        self.assertIn("(1–9)", sent)
        self.assertIn(ORIGINAL, visible_html(sent))
        await self.type_text("2")
        self.assertEqual(self.session().anchor.message_id, 202)
        self.assertIn("Total: $20.80 USD", self.last()["text"])

    async def test_prompt_limit_fallback_keeps_full_original_description_in_single_document(self):
        self.change(description="X"*3800)
        item = (await self.items())[0]
        base = await self.handlers._catalog_screen("catalog:show:" + item.key)
        session = self.handlers.purchases.open((101, 101), item, "catalog:show:" + item.key, self.message())
        first = quantity_card(base, item, session, "es")
        room = 4096 - len(first.text.encode("utf-16-le"))//2 + len(item.product.description)
        self.change(description="X"*(room + 1))
        item = (await self.items())[0]
        base = await self.handlers._catalog_screen("catalog:show:" + item.key)
        session = self.handlers.purchases.open((101, 101), item, "catalog:show:" + item.key, self.message())
        screen = quantity_card(base, item, session, "es")
        self.assertEqual(screen.document_text, item.product.description)
        self.assertIn("Introduce la cantidad", screen.text)
        self.assertLessEqual(len(screen.text.encode("utf-16-le"))//2, 1024)

    async def test_oversized_description_and_safe_callbacks_preserve_every_original_byte(self):
        self.change(description=ORIGINAL*40)
        item = (await self.items())[0]
        update = self.update("catalog:show:" + item.key)
        update.callback_query.edit_message_media.return_value = self.message(document=object())
        await self.handlers.callback(update, self.context)
        sent = update.effective_message.reply_document.call_args.kwargs
        self.assertEqual(sent["document"].input_file_content.decode("utf-8"), ORIGINAL*40)
        self.assertIn("(1–5):", sent["caption"])
        self.assertNotIn("/tienda", sent["caption"])
        self.assertIsInstance(sent["reply_markup"], ReplyKeyboardRemove)
        self.assertLessEqual(len(sent["caption"].encode("utf-16-le"))//2, 1024)
        update.effective_message.reply_document.assert_awaited_once()
        update.callback_query.edit_message_media.assert_not_awaited()

    async def test_flow_does_not_touch_finances_inventory_restock_or_network(self):
        with self.database.connect() as connection:
            connection.execute("INSERT INTO wallet_movements(user_id,currency,amount,kind,idempotency_key) VALUES(101,'USD','123.45','credit','demo-seed')")
        self.handlers.notifications.register_start(101, 101)
        self.handlers.notifications.set_enabled(101, False)
        before = self.snapshot(ignore_user_activity=True)
        original = self.first.products.return_value, self.second.products.return_value
        with patch("httpx.AsyncClient.send", new=AsyncMock(side_effect=AssertionError("No red"))) as network, \
             patch.object(self.handlers.wallet, "balances", side_effect=AssertionError("Sin cobros ni consultas de saldo en demo")):
            for method in ("Binance Pay", "USDT (BEP20)"):
                update = await self.open()
                payment = await self.payment(update)
                route = require_callback(payment["reply_markup"], text=method)
                await self.click(update, route)
                await self.click(update, route)
            network.assert_not_awaited()
        after = self.snapshot(ignore_user_activity=True)
        self.assertEqual(before.pop("payment_attempts"), [])
        attempts = after.pop("payment_attempts")
        self.assertEqual(len(attempts), 2)
        self.assertEqual(before.pop('payment_events'), [])
        events = after.pop('payment_events')
        self.assertEqual(len(events), 2)
        self.assertTrue(all(event[3] == 'pending' for event in events))
        self.assertEqual(before.pop('checkout_items'), [])
        self.assertEqual(len(after.pop('checkout_items')), 2)
        with self.database.connect() as connection:
            self.assertEqual([tuple(row) for row in connection.execute(
                "SELECT user_id,method,amount_minor,scale,currency,status,external_reference FROM payment_attempts ORDER BY method")],
                [(101, "binance_pay", 1600, 2, "USD", "pending", None),
                 (101, "usdt_bep20", 1600, 2, "USD", "pending", None)])
        self.assertEqual(after, before)
        self.assertEqual((self.first.products.return_value, self.second.products.return_value), original)
        self.assertTrue(all(service.task is None for service in self.handlers.restocks.values()))

    async def test_overflow_does_not_create_summary_and_keeps_retry_available(self):
        self.change(cost=Money(Decimal("700000000000"), "USD"))
        await self.open()
        await self.type_text("2")
        self.assertIn("No se puede calcular esta consulta", self.last()["text"])
        self.assertEqual(self.session().stage, "quantity")
        await self.type_text("1")
        self.assertIn("Total: $910000000000.00 USD", self.last()["text"])

    async def test_message_handler_accepts_only_private_non_command_text(self):
        app = build_application(Settings(token="123456:" + "A"*35), self.database, self.registry)
        self.addAsyncCleanup(app.post_shutdown, app)
        handlers = [h for group in app.handlers.values() for h in group if isinstance(h, MessageHandler)]
        self.assertEqual(len(handlers), 3)
        text_handlers=[h for h in handlers if h.callback.__name__=='purchase_message']
        self.assertEqual(len(text_handlers),1)
        for text, kind, matches in (("2", "private", True), ("hola", "private", True),
                                    ("/saldo", "private", False), ("2", "group", False)):
            entities = (MessageEntity(MessageEntity.BOT_COMMAND, 0, len(text)),) if text.startswith("/") else ()
            message = Message(1, datetime.now(UTC), Chat(101 if kind == "private" else -1, kind),
                              from_user=User(101, "Cliente", False), text=text, entities=entities)
            self.assertEqual(bool(text_handlers[0].check_update(Update(1, message=message))), matches)
            self.assertFalse(any(h.check_update(Update(1,message=message)) for h in handlers if h not in text_handlers))

    async def test_local_currency_precision_and_markup_are_preserved(self):
        for currency, cost, total in (("USD", "6.15", "24.00"), ("KWD", "6.15", "23.985"), ("VND", "10000", "39000")):
            self.handlers.purchases.clear((101, 101))
            self.change(cost=Money(Decimal(cost), currency))
            await self.open()
            await self.type_text("3")
            self.assertIn(f"Total: {'$' if currency == 'USD' else ''}{total} {currency}", self.last()["text"])
        item = (await self.items())[0]
        with localcontext() as context:
            context.prec = 4
            self.assertEqual(str(quote(item, 3).estimated_total), "39000 VND")

    async def test_manager_prunes_expired_sessions_and_bounds_memory_without_sqlite(self):
        manager = PurchaseConversations(clock=lambda: self.now[0])
        item = (await self.items())[0]
        for index in range(MAX_SESSIONS+1):
            manager.open((index, index), item, "catalog:show:"+item.key, None)
        self.assertEqual(len(manager._sessions), MAX_SESSIONS)
        self.assertIsNone(manager.get((0, 0)))
        self.now[0] += 601
        self.assertIsNone(manager.get((MAX_SESSIONS, MAX_SESSIONS)))
        self.assertEqual(len(manager._sessions), 0)

    def test_stock_and_parser_never_coerce_unknown_or_invalid_values_to_zero(self):
        for stock, current in ((None, True), (Decimal(0), True), (Decimal(5), False), (Decimal("0.5"), True)):
            product = SimpleNamespace(stock=stock, market_current=current)
            self.assertEqual(confirmed_maximum(product), 0)
            self.assertIs(product.stock, stock)
        self.assertEqual(parse_quantity(" 2 ", 5), 2)
        for raw in (None, True, "2.0", "-1", "0", "6"):
            with self.assertRaises(ValueError):
                parse_quantity(raw, 5)

    async def test_clean_checkout_never_copies_store_buttons_or_introductory_notices(self):
        update = await self.open()
        sent = self.sent(update.effective_message)
        reader = QuoteReader()
        reader.feed(sent["text"])
        self.assertEqual("".join(reader.quoted), ORIGINAL)
        self.assertEqual(sent["reply_markup"].to_dict(), {"remove_keyboard": True})
        outside_description = visible_html(sent["text"]).replace(ORIGINAL, "")
        for label in ("Menú principal", "Explorar tienda", "Comprar ahora", "Ver detalles", "Ver resumen",
                      "Volver", "Cancelar", "Todavía", "desactivados", "Proveedor:", "Página"):
            self.assertNotIn(label, outside_description)
        update.callback_query.edit_message_text.assert_not_awaited()
        update.callback_query.edit_message_media.assert_not_awaited()
        update.callback_query.edit_message_reply_markup.assert_not_awaited()
        update.effective_message.reply_document.assert_not_awaited()
        self.assertLessEqual(len(visible_html(sent["text"]).encode("utf-16-le"))//2, 4096)

    async def test_quantity_one_sends_exact_payment_screen_with_only_requested_methods(self):
        update = await self.open()
        original_card = self.sent(update.effective_message)
        await self.type_text("1")
        sent = self.last()
        self.assertEqual(sent["text"], self.expected_payment("8.00", 1))
        self.assertEqual(self.last_input.reply_text.call_args.args[0],
                         self.expected_payment("8.00", 1))
        self.assertIsNone(sent["parse_mode"], "Los nombres del selector se muestran literalmente")
        self.assertEqual([b.text for row in sent["reply_markup"].inline_keyboard for b in row],
                         ["Binance Pay", "USDT (BEP20)"])
        self.assertTrue(all(b.url is None and len(b.callback_data.encode()) <= 64
                            for row in sent["reply_markup"].inline_keyboard for b in row))
        self.assertEqual(self.sent(update.effective_message), original_card)
        self.assertNotEqual(self.session().anchor.message_id, 101)
        update.effective_message.reply_text.assert_awaited_once()

    async def test_retry_reply_can_reference_original_card_or_latest_error_message(self):
        await self.open()
        card = self.session().anchor
        await self.type_text("bad", reply_to_message=card)
        error = self.last()
        self.assertEqual(error["reply_markup"].inline_keyboard, ())
        self.assertEqual(self.session().anchor, card)
        retry_id = self.session().retry_message_id
        await self.type_text("1", reply_to_message=self.message(retry_id))
        self.assertEqual(self.session().quantity, 1)
        self.assertIn("Total: $8.00 USD", self.last()["text"])

    async def test_old_notification_quantity_reply_does_not_switch_to_latest_product(self):
        items = await self.items()
        await self.open(items[0])
        old_card = self.session().anchor
        await self.open(items[-1], message=self.message(110))
        self.assertNotEqual(old_card.message_id, self.session().anchor.message_id)
        ignored = await self.type_text("1", reply_to_message=old_card)
        ignored.reply_text.assert_not_awaited()
        self.assertEqual(self.session().product_key, items[-1].key)
        self.assertEqual(self.session().stage, "quantity")
        await self.type_text("1", reply_to_message=self.session().anchor)
        self.assertIn("Total: $10.40 USD", self.last()["text"])

    async def test_payment_tokens_are_bound_to_second_message_not_the_notification(self):
        update = await self.open()
        payment = await self.payment(update)
        route = require_callback(payment["reply_markup"], text="USDT (BEP20)")
        forged = self.update(route, message=update.effective_message)
        await self.handlers.callback(forged, self.context)
        forged.callback_query.edit_message_text.assert_not_awaited()
        self.assertEqual(self.session().stage, "payment")
        result = await self.click(update, route)
        self.assert_checkout(result, 'USDT (BEP20)')

    async def test_duplicate_payment_clicks_and_extra_numbers_create_no_new_messages(self):
        update = await self.open()
        payment = await self.payment(update)
        route = require_callback(payment["reply_markup"], text="Binance Pay")
        await self.click(update, route)
        edits = update.callback_query.edit_message_text.await_count
        await self.click(update, route)
        self.assertEqual(update.callback_query.edit_message_text.await_count, edits)
        ignored = await self.type_text("1")
        ignored.reply_text.assert_not_awaited()
        update.effective_message.reply_text.assert_awaited_once()

    async def test_buy_now_send_timeout_cleans_opening_state_without_retry_or_history_deletion(self):
        item = (await self.items())[0]
        update = self.update("catalog:show:"+item.key)
        update.effective_message.reply_text.side_effect = TimedOut()
        with self.assertRaises(TimedOut):
            await self.handlers.callback(update, self.context)
        update.effective_message.reply_text.assert_awaited_once()
        update.callback_query.edit_message_text.assert_not_awaited()
        self.assertIsNone(self.session())
        with self.assertRaises(TimedOut):
            await self.handlers.start(update, SimpleNamespace(args=["restock_"+item.key]))
        self.assertEqual(update.effective_message.reply_text.await_count, 2)
        self.assertIsNone(self.session())

    async def test_payment_send_timeout_stops_flow_without_duplicate_safe_retry(self):
        await self.open()
        message = self.message(250, text="1")
        message.reply_text.side_effect = TimedOut()
        update = self.update(message=message)
        with self.assertRaises(TimedOut):
            await self.handlers.purchase_message(update, self.context)
        self.assertEqual(self.session().stage, "closed")
        await self.handlers.purchase_message(update, self.context)
        message.reply_text.assert_awaited_once()

    async def test_normal_product_selection_starts_quantity_and_categories_clear_it(self):
        listing = await self.handlers.storefront.render("shop:l:chatgpt:s:1", 101)
        route = require_callback(listing.markup, callback_prefix="shop:p:")
        update = self.update(route)
        await self.handlers.callback(update, self.context)
        update.effective_message.reply_text.assert_awaited_once()
        sent = self.sent(update.effective_message)
        self.assertIn(ORIGINAL, visible_html(sent["text"]))
        self.assertTrue(sent["text"].endswith("Introduce la cantidad que deseas comprar (1–5):"))
        self.assertIsInstance(sent["reply_markup"], ReplyKeyboardRemove)
        self.assertEqual((self.session().card_route, self.session().stage), (route, "quantity"))
        update.callback_query.edit_message_text.assert_not_awaited()
        update.callback_query.data = "shop:categories"
        await self.handlers.callback(update, self.context)
        self.assertIsNone(self.session())
        self.assertTrue(any(b.callback_data.startswith("shop:c:") for row in
                            update.callback_query.edit_message_text.call_args.kwargs["reply_markup"].inline_keyboard for b in row))

    async def test_checkout_html_escapes_product_name_and_preserves_literal_provider_markup(self):
        name = 'ChatGPT <b>MiXeD & "Original"</b> 🧩'
        self.change(name=name)
        update = await self.open()
        sent = self.sent(update.effective_message)
        reader = QuoteReader()
        reader.feed(sent["text"])
        self.assertEqual("".join(reader.quoted), ORIGINAL)
        self.assertTrue(visible_html(sent["text"]).startswith(name+"\n\n"))
        self.assertEqual([tag for tag, attrs in reader.tags], ["b", "b", "blockquote"])

    async def test_old_checkout_callbacks_open_clean_quantity_card_without_old_navigation(self):
        item = (await self.items())[0]
        routes = [f"notice:{action}:{item.key}:1" for action in ("quantity", "summary", "payment")]
        routes += [f"catalog:{action}:{item.key}:0:1" for action in ("quantity", "summary", "payment")]
        routes += [f"catalog:{action}:{item.key}:1" for action in ("quantity", "summary", "payment")]
        routes += [f"shop:{action}:{item.key}:chatgpt:s:0:1" for action in ("q", "r", "pay")]
        for index, route in enumerate(routes):
            update = self.update(route, message=self.message(100+index*10))
            await self.handlers.callback(update, self.context)
            sent = self.sent(update.effective_message)
            self.assertEqual(sent["reply_markup"].to_dict(), {"remove_keyboard": True})
            self.assertIn("Introduce la cantidad", sent["text"])
            self.assertNotIn("Ver resumen", sent["text"])
            self.assertEqual((self.session().product_key, self.session().stage), (item.key, "quantity"))
            update.callback_query.edit_message_text.assert_not_awaited()

    async def test_extreme_stock_and_long_name_keep_caption_valid_and_original_complete(self):
        self.change(name="🧩"*256, stock=Decimal("9"*1200), description=ORIGINAL*40)
        item = (await self.items())[0]
        update = await self.open(item)
        sent = update.effective_message.reply_document.call_args.kwargs
        self.assertLessEqual(len(sent["caption"].encode("utf-16-le"))//2, 1024)
        full = sent["document"].input_file_content.decode("utf-8")
        self.assertIn(item.product.description, full)
        self.assertIn(str(int(item.product.stock)), full)
        self.assertIn("límite completo", sent["caption"])
        self.assertNotIn("/tienda", sent["caption"])
        self.assertNotIn("/tienda", full)
        self.assertEqual(sent["reply_markup"].to_dict(), {"remove_keyboard": True})
