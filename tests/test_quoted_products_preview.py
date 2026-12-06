"""Citas nativas y consulta de compra: sin pagos, pedidos ni Telegram reales."""

import json
import tempfile
import unittest
from dataclasses import replace
from decimal import Decimal
from html import escape
from html.parser import HTMLParser
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from telegram import InlineKeyboardMarkup, ReplyKeyboardRemove
from telegram.error import BadRequest, TimedOut

from jv_supply.bot import BotHandlers
from jv_supply.catalog_delivery import show_catalog, reply_screen
from jv_supply.catalog_ui import CatalogScreen, text_size
from jv_supply.config import Settings
from jv_supply.money import Money
from jv_supply.db.database import Database
from jv_supply.providers.base import ProviderRegistry
from jv_supply.providers.cache import CachedProvider
from jv_supply.providers.canboso import parse_product
from jv_supply.purchase_preview import PurchasePreview, quote, quantity_value
from jv_supply.restock import announcement
from tests.test_catalog import FakeProvider
from tests.test_restock_store import verified
from tests.ui_assertions import require_callback, visible_html, legacy_details_callback


ORIGINAL = ('  MiXeD™ 🧩 / 30 DÍAS\r\n\r\n'
            'Precio original mencionado: $8.00 USD.\n'
            'Instrucciones: <b>literal</b> & NO traducir.\n'
            'https://example.test/A?Case=UPPER&x=1%202#Original\n'
            '⚠ Garantía: 7 días, sin reembolso.\n'
            'Repetido. Repetido.\nENGLISH / Tiếng Việt.  ')


class QuoteReader(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.tags, self.quoted, self.depth = [], [], 0
    def handle_starttag(self, tag, attrs):
        self.tags.append((tag, attrs))
        if tag == "blockquote":
            self.depth += 1
    def handle_endtag(self, tag):
        if tag == "blockquote":
            self.depth -= 1
    def handle_data(self, text):
        if self.depth:
            self.quoted.append(text)


def rows(screen):
    return [value for row in screen.markup.inline_keyboard for value in row]


class QuotedProductTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.database = Database(Path(self.temp.name) / "quotes.sqlite3")
        self.database.initialize()
        self.now = [1000.0]
        self.first = FakeProvider(tuple(replace(verified(index, "5"), name=f"ChatGPT MiXeD™ 🧩 {index}", description=ORIGINAL, sold=Decimal(0)) for index in range(15)))
        self.second = FakeProvider(tuple(replace(verified(index, "7"), name=f"Netflix MiXeD™ {index}", description=ORIGINAL, cost=Money(Decimal(8), "USD")) for index in range(15)))
        self.first.provider_id, self.second.provider_id = "canboso", "bite_store"
        registry = ProviderRegistry(tuple(CachedProvider(provider, clock=lambda: self.now[0]) for provider in (self.first, self.second)))
        self.handlers = BotHandlers(Settings(), self.database, registry)
        self.handlers.users.register(101, "Cliente simulado", None)

    async def items(self):
        return (await self.handlers.catalog.service.items())[0]

    def update(self, data, chat_type="private"):
        message = SimpleNamespace(message_id=100, photo=(), reply_text=AsyncMock(), reply_photo=AsyncMock())
        message.reply_text.return_value = SimpleNamespace(message_id=150, photo=(), document=None)
        query = SimpleNamespace(data=data, message=message, answer=AsyncMock(), edit_message_text=AsyncMock(), edit_message_reply_markup=AsyncMock())
        return SimpleNamespace(callback_query=query, effective_message=message, effective_chat=SimpleNamespace(id=101, type=chat_type),
                               effective_user=SimpleNamespace(id=101, first_name="Cliente simulado", username=None))

    async def click(self, update, route):
        session = self.handlers.purchases.get((101, 101))
        if route.startswith("demo:") and session is not None:
            update.callback_query.message = session.anchor
        update.callback_query.data = route
        before = update.callback_query.edit_message_text.await_count
        replies = update.effective_message.reply_text.await_count
        await self.handlers.callback(update, None)
        if update.effective_message.reply_text.await_count > replies:
            self.assertEqual(update.callback_query.edit_message_text.await_count, before)
            call = update.effective_message.reply_text.call_args
            return {**call.kwargs, "text": call.args[0] if call.args else call.kwargs["text"]}
        if self.handlers._purchase_entry(route) is not None:
            self.assertEqual(update.callback_query.edit_message_text.await_count, before)
            call = update.effective_message.reply_text.call_args
            return {**call.kwargs, "text": call.args[0] if call.args else call.kwargs["text"]}
        self.assertEqual(update.callback_query.edit_message_text.await_count, before+1)
        update.effective_message.reply_photo.assert_not_awaited()
        sent = update.callback_query.edit_message_text.call_args.kwargs
        return {**sent, 'text': visible_html(sent['text']) if sent.get('parse_mode') == 'HTML' else sent['text']}

    async def type_quantity(self, update, text):
        message = SimpleNamespace(message_id=201, text=text, reply_text=AsyncMock())
        message.reply_text.return_value = SimpleNamespace(message_id=202, photo=(), document=None)
        incoming = SimpleNamespace(effective_message=message, effective_chat=update.effective_chat,
                                   effective_user=update.effective_user)
        bot = SimpleNamespace(edit_message_text=AsyncMock(), edit_message_media=AsyncMock(), edit_message_reply_markup=AsyncMock())
        await self.handlers.purchase_message(incoming, SimpleNamespace(bot=bot))
        bot.edit_message_text.assert_not_awaited()
        message.reply_text.assert_awaited_once()
        call = message.reply_text.call_args
        text = call.args[0] if call.args else call.kwargs["text"]
        return {**call.kwargs, "text": visible_html(text) if call.kwargs["parse_mode"] == "HTML" else text}

    def assert_quote(self, screen, original):
        self.assertIsNotNone(screen.html_text)
        reader = QuoteReader()
        reader.feed(screen.html_text)
        self.assertEqual(reader.tags, [("blockquote", [])])
        self.assertEqual("".join(reader.quoted), original)
        self.assertEqual(visible_html(screen.html_text), screen.text)
        self.assertLessEqual(text_size(screen.text), 4096)

    async def test_both_providers_and_languages_keep_all_original_description_and_main_data_in_one_quote_card(self):
        items = await self.items()
        for item in (items[0], items[15]):
            for language in ("es", "en"):
                card = await self.handlers.catalog.render("catalog:show:" + item.key, language)
                self.assert_quote(card, ORIGINAL)
                self.assertTrue(card.text.startswith(item.product.name + "\n\n"))
                self.assertIn(str(item.sale_price), card.text)
                self.assertIn(str(item.product.stock), card.text)
                self.assertFalse(any(value.text in ("Ver detalles", "View details", "Anterior detalle", "Siguiente detalle") for value in rows(card)))
                self.assertEqual(item.product.description, ORIGINAL)

    async def test_malicious_html_and_name_are_literal_and_cannot_escape_or_nest_the_quote(self):
        malicious = '</blockquote><a href="javascript:example">NO</a><script>ORIGINAL</script> &copy; <b>texto</b>'
        product = replace(self.first.products.return_value[0], name='ChatGPT <tag> & "MiXeD"', description=malicious)
        self.first.products.return_value = (product,)
        item = (await self.items())[0]
        card = await self.handlers.catalog.render("catalog:show:" + item.key)
        self.assert_quote(card, malicious)
        self.assertIn(escape(product.name, quote=False), card.html_text)
        self.assertNotIn('<a href=', card.html_text)
        self.assertNotIn('<script>', card.html_text)

    async def test_entity_expansion_is_measured_after_parsing_without_losing_original_content(self):
        original = "<>&" * 900
        self.first.products.return_value = (replace(self.first.products.return_value[0], description=original),)
        item = (await self.items())[0]
        card = await self.handlers.catalog.render("catalog:show:" + item.key)
        self.assertGreater(len(card.html_text), 4096)
        self.assert_quote(card, original)

    async def test_empty_description_does_not_invent_quote_guarantees_or_provider_text(self):
        self.first.products.return_value = (replace(self.first.products.return_value[0], description=""),)
        item = (await self.items())[0]
        card = await self.handlers.catalog.render("catalog:show:" + item.key)
        self.assertIsNone(card.html_text)
        self.assertNotIn("Garantía", card.text)
        self.assertNotIn("Descripción del proveedor", card.text)
        self.assertIn("desactivados", card.text)

    async def test_description_over_message_limit_remains_intact_with_explicit_details_fallback(self):
        original = "ORIGINAL " * 600
        self.first.products.return_value = (replace(self.first.products.return_value[0], description=original),)
        item = (await self.items())[0]
        card = await self.handlers.catalog.render("catalog:show:" + item.key)
        self.assertLessEqual(text_size(card.text), 4096)
        self.assertEqual(card.document_text, original)
        self.assertLessEqual(text_size(card.text), 1024)
        route = legacy_details_callback(card)
        detail = await self.handlers.catalog.render(route)
        self.assertIn("supera el límite", detail.text)
        self.assertEqual(detail.document_text, original)
        self.assertEqual(item.product.description, original)
        self.assertNotIn("ORIGINAL ORIGINAL", card.text)

    async def test_description_that_fits_alone_uses_one_necessary_details_fallback_with_full_quote(self):
        product = self.first.products.return_value[0]
        original = "O" * (4096 - text_size(product.name + "\n\n"))
        self.first.products.return_value = (replace(product, description=original),)
        item = (await self.items())[0]
        card = await self.handlers.catalog.render("catalog:show:" + item.key)
        self.assertEqual(card.document_text, original)
        self.assertEqual([value.text for value in rows(card)], ["Comprar ahora", "Volver a productos"])
        detail = await self.handlers.catalog.render(legacy_details_callback(card))
        self.assert_quote(detail, original)
        self.assertEqual(text_size(detail.text), 4096)

    async def test_longest_names_and_large_stock_values_keep_document_caption_within_telegram_limit(self):
        product = replace(self.first.products.return_value[0], name="🧩"*256, stock=Decimal("9"*200), sold=Decimal("9"*200), description="ORIGINAL "*600)
        self.first.products.return_value = (product,)
        item = (await self.items())[0]
        for language in ("es", "en"):
            card = await self.handlers.catalog.render("catalog:show:" + item.key, language)
            self.assertEqual(card.document_text, product.description)
            self.assertTrue(card.text.startswith(product.name + "\n\n"))
            self.assertLessEqual(text_size(card.text), 1024)

    async def test_sold_zero_and_verified_stock_remain_honest_without_inventing_sales_from_cached_data(self):
        item = (await self.items())[0]
        card = await self.handlers.catalog.render("catalog:show:" + item.key)
        self.assertIn("Vendidos: 0\n", card.text)
        self.first.products.return_value = (replace(self.first.products.return_value[0], market_current=False),)
        self.now[0] += 61
        card = await self.handlers.catalog.render("catalog:show:" + item.key)
        self.assertIn("Stock: Por confirmar", card.text)
        self.assertNotIn("Vendidos:", card.text)
        self.assert_quote(card, ORIGINAL)

    async def test_original_123_descriptions_are_quoted_without_any_text_or_order_changes(self):
        data = json.loads((Path(__file__).parent / "fixtures/canboso_original_summaries.json").read_text(encoding="utf-8"), parse_float=Decimal)["products"]
        self.first.products.return_value = tuple(replace(parse_product(raw), market_current=False) for raw in data)
        self.second.products.return_value = ()
        items = await self.items()
        self.assertEqual(len(items), 123)
        for item, raw in zip(items, data):
            card = await self.handlers.catalog.render("catalog:show:" + item.key)
            self.assertEqual(item.product.name, raw["name"])
            if item.product.description:
                self.assert_quote(card, item.product.description)

    async def test_buy_now_notifications_stay_short_and_resolve_same_original_ids_for_both_providers(self):
        items = await self.items()
        for item in (items[0], items[15]):
            for kind in ("restocked", "new"):
                event = {"kind": kind, "provider_id": item.provider_id, "product_id": item.product.external_id,
                         "previous_stock": "0" if kind != "new" else None, "stock": str(item.product.stock)}
                for private in (True, False):
                    text, markup = announcement(item, event, private_chat=private)
                    values = [value for row in markup.inline_keyboard for value in row]
                    self.assertEqual(len(values), 1)
                    self.assertEqual(values[0].text, "Buy Now")
                    self.assertEqual(values[0].style, "success")
                    self.assertNotIn(ORIGINAL, text)
                    self.assertNotIn("<blockquote>", text)
                    self.assertLess(text_size(text), 1000)
                    self.assertEqual(values[0].callback_data, "catalog:show:" + item.key if private else None)
                    self.assertEqual(values[0].url, None if private else "https://t.me/JVSupplyBot?start=restock_" + item.key)

    async def test_private_buy_now_opens_quote_product_without_start_or_duplicate_reply(self):
        items = await self.items()
        for item in (items[0], items[15]):
            update = self.update("catalog:show:" + item.key)
            with patch.object(self.handlers, "start", new=AsyncMock()) as start:
                sent = await self.click(update, update.callback_query.data)
                start.assert_not_awaited()
            self.assertEqual(sent["parse_mode"], "HTML")
            self.assertIn(item.product.name, visible_html(sent["text"]))
            self.assertIn(ORIGINAL, visible_html(sent["text"]))

    async def test_read_only_quantity_summary_payment_flow_stops_with_no_enabled_payment_methods(self):
        item = (await self.items())[0]
        update = self.update("catalog:show:" + item.key)
        product = await self.click(update, update.callback_query.data)
        self.assertIn("Introduce la cantidad que deseas comprar (1–5)", visible_html(product["text"]))
        summary = await self.type_quantity(update, "2")
        self.assertEqual(summary['text'],f'JV SUPPLY | CONFIRMAR COMPRA\n\nProducto: {item.product.name}\nCantidad: 2\nTotal: $26.00 USD\n\nSelecciona el método de pago:')
        self.assertEqual(self.handlers.purchases.get((101, 101)).quantity, 2)
        payment = summary
        self.assertIsInstance(product["reply_markup"], ReplyKeyboardRemove)
        self.assertEqual(sum(len(row) for row in payment["reply_markup"].inline_keyboard), 2)
        self.assertEqual([[value.text for value in row] for row in payment["reply_markup"].inline_keyboard],
                         [["Wallet"],["USDT (BEP20)"]])
        for row in payment["reply_markup"].inline_keyboard:
            for value in row:
                self.assertIsNone(value.url)
                self.assertNotIn("confirm", value.callback_data)
                self.assertNotIn(value.text, ("Binance Pay", "PayPal", "Stripe", "Pagar", "Confirmar compra"))
                self.assertFalse(value.callback_data.startswith("demo:binance:"))
        terminal = await self.click(update, require_callback(payment["reply_markup"], text="Wallet"))
        self.assertTrue(terminal['text'].startswith('JV SUPPLY | WALLET'))
        self.assertIn(item.product.name, terminal['text'])
        self.assertIn('Total: 26.00 USD', terminal['text'])
        self.assertIn('Saldo insuficiente. Recarga mediante USDT (BEP20).',terminal['text'])
        self.assertIn('Modo demostración. No se debitará saldo ni se comprarán productos reales.',terminal['text'])

    async def test_saved_english_language_applies_to_private_preview_and_return_without_translating_description(self):
        self.handlers.preferences.set_language(101, "en")
        item = (await self.items())[15]
        update = self.update("catalog:show:" + item.key)
        card = await self.click(update, update.callback_query.data)
        self.assertIn("Enter quantity to buy (1–7):", visible_html(card["text"]))
        summary = await self.type_quantity(update, "1")
        self.assertEqual(summary['text'],f'JV SUPPLY | CONFIRM PURCHASE\n\nProduct: {item.product.name}\nQuantity: 1\nTotal: $10.40 USD\n\nSelect a payment method:')
        self.assertEqual([b.text for row in summary["reply_markup"].inline_keyboard for b in row],
                         ["Wallet","USDT (BEP20)"])
        self.assertEqual([len(row) for row in summary["reply_markup"].inline_keyboard], [1,1])
        self.assertFalse(any(b.text == "Binance Pay" or b.callback_data.startswith("demo:binance:")
                             for row in summary["reply_markup"].inline_keyboard for b in row))
        terminal = await self.click(update,require_callback(summary['reply_markup'],text='USDT (BEP20)'))
        self.assertTrue(terminal['text'].startswith('USDT (BEP20) | CHECKOUT'))
        self.assertIn('Status: Awaiting payment', terminal['text'])
        normal = await self.handlers._catalog_screen("notice:show:"+item.key, "en")
        self.assertIn(ORIGINAL, visible_html(normal.html_text))
        self.assertEqual(require_callback(normal.markup, text="Back to products"), "menu:shop")
        self.assertEqual(self.handlers.preferences.language(101), "en")

    async def test_category_filter_page_survives_all_preview_steps_and_return_to_product(self):
        listing = await self.handlers.storefront.render("shop:l:chatgpt:s:1", 101)
        route = require_callback(listing.markup, callback_prefix="shop:p:")
        card = await self.handlers.storefront.render(route, 101)
        quantity = await self.handlers.storefront.render(require_callback(card.markup, text="Comprar ahora"), 101)
        summary = await self.handlers.storefront.render(require_callback(quantity.markup, text="Ver resumen"), 101)
        payment = await self.handlers.storefront.render(require_callback(summary.markup, text="Ver estado de pago"), 101)
        for screen in (quantity, summary, payment):
            back = require_callback(screen.markup, text="⬅️ Volver a ficha")
            self.assertEqual(back, route)
            restored = await self.handlers.storefront.render(back, 101)
            self.assertEqual(restored, card)
            self.assertEqual(require_callback(restored.markup, text="Volver a productos"), "shop:l:chatgpt:s:1")
            self.assertTrue(all(len(value.callback_data.encode()) <= 64 for value in rows(screen)))

    async def test_every_step_requires_current_positive_sufficient_stock_even_for_forged_payment_callback(self):
        for stock, current in ((None, True), (Decimal(0), True), (Decimal(1), False), (Decimal(1), True)):
            self.first.products.return_value = (replace(self.first.products.return_value[0], stock=stock, market_current=current),)
            self.now[0] += 61
            item = (await self.items())[0]
            for stage in ("quantity", "summary", "payment"):
                screen = await self.handlers.catalog.render(f"catalog:{stage}:{item.key}:0:2")
                self.assertIn("No hay stock confirmado suficiente", screen.text)
                self.assertEqual([value.text for value in rows(screen)], ["⬅️ Volver a ficha"])

    def test_quantity_parser_rejects_zero_negative_fractional_non_ascii_and_oversized_input(self):
        for value in ("0", "-1", "1.5", "NaN", "١", "1000", "1"*100, None, True):
            with self.subTest(quantity=value), self.assertRaises(ValueError):
                quantity_value(value)
        self.assertEqual(quantity_value("999"), 999)

    async def test_new_stock_or_price_is_rechecked_before_later_summary_and_no_units_are_reserved(self):
        item = (await self.items())[0]
        self.first.products.return_value = (replace(self.first.products.return_value[0], cost=Money(Decimal("6.15"), "USD")),)
        self.now[0] += 61
        summary = await self.handlers.catalog.render(f"catalog:summary:{item.key}:0:3")
        self.assertIn("Precio unitario: 8.00 USD", summary.text)
        self.assertIn("Total estimado: 24.00 USD", summary.text)
        self.first.products.return_value = (replace(self.first.products.return_value[0], stock=Decimal(1)),)
        self.now[0] += 61
        payment = await self.handlers.catalog.render(f"catalog:payment:{item.key}:0:3")
        self.assertIn("No hay stock confirmado suficiente", payment.text)
        self.assertEqual(self.first.products.return_value[0].stock, Decimal(1))

    async def test_preview_preserves_currency_global_markup_and_provider_identity_without_mutating_costs(self):
        for currency, cost, unit, total in (("USD", "6.15", "8.00", "24.00"), ("VND", "10000", "13000", "39000"), ("KWD", "6.15", "7.995", "23.985")):
            product = replace(self.first.products.return_value[0], cost=Money(Decimal(cost), currency))
            item = (await self.handlers.catalog.service.price_products("canboso", (product,)))[0]
            result = quote(item, 3)
            self.assertIsInstance(result, PurchasePreview)
            self.assertEqual((result.provider_id, result.original_id), ("canboso", product.external_id))
            self.assertEqual(str(result.unit_price), f"{unit} {currency}")
            self.assertEqual(str(result.estimated_total), f"{total} {currency}")
            self.assertEqual(product.cost.amount, Decimal(cost))

    async def test_estimated_total_overflow_is_explained_without_inventing_stock_or_creating_checkout(self):
        product = replace(self.first.products.return_value[0], cost=Money(Decimal("700000000000"), "USD"))
        self.first.products.return_value = (product,)
        item = (await self.items())[0]
        screen = await self.handlers.catalog.render(f"catalog:summary:{item.key}:0:2")
        self.assertIn("No se puede calcular esta consulta", screen.text)
        self.assertNotIn("No hay stock", screen.text)
        self.assertEqual([value.text for value in rows(screen)], ["⬅️ Volver a ficha"])
        self.assertEqual(product.stock, Decimal(5))

    async def test_preview_and_buy_now_callbacks_do_not_expose_product_data_in_groups(self):
        item = (await self.items())[0]
        for route in ("catalog:show:" + item.key, f"catalog:payment:{item.key}:0:1", f"notice:quantity:{item.key}:1"):
            update = self.update(route, chat_type="group")
            await self.handlers.callback(update, None)
            update.callback_query.edit_message_text.assert_not_awaited()
            update.effective_message.reply_text.assert_not_awaited()

    async def test_unknown_deleted_and_malformed_checkout_callbacks_are_safe(self):
        for route in ("catalog:payment:" + "f"*24 + ":0:1", "catalog:payment:" + "a"*24 + ":0:0", "notice:quantity:bad:2"):
            screen = await self.handlers._catalog_screen(route)
            self.assertTrue(screen.text)
            self.assertNotIn("Confirmar", screen.text)
            self.assertFalse(any(value.callback_data.startswith("catalog:confirm") for value in rows(screen)))

    async def test_all_preview_steps_leave_database_balances_orders_events_and_recipient_preferences_unchanged(self):
        tables = ("products", "orders", "order_details", "wallet_movements", "restock_inventory", "restock_events", "restock_batches", "notification_deliveries", "operational_chats")
        def snapshot():
            with self.database.connect() as connection:
                return {table: [tuple(row) for row in connection.execute(f"SELECT * FROM {table} ORDER BY rowid").fetchall()] for table in tables}
        before = snapshot()
        item = (await self.items())[15]
        update = self.update("catalog:show:" + item.key)
        for route in ("catalog:show:" + item.key, f"notice:quantity:{item.key}:2", f"notice:summary:{item.key}:2", f"notice:payment:{item.key}:2", "notice:show:" + item.key):
            if route.startswith(("notice:quantity:", "notice:summary:", "notice:payment:")):
                before_edits = update.callback_query.edit_message_text.await_count
                update.callback_query.data = route
                await self.handlers.callback(update, None)
                self.assertEqual(update.callback_query.edit_message_text.await_count, before_edits)
                update.effective_message.reply_text.assert_awaited_once()
            else:
                await self.click(update, route)
        self.assertEqual(snapshot(), before)
        self.assertTrue(all(service.task is None for service in self.handlers.restocks.values()))


class HtmlDeliveryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.message = SimpleNamespace(photo=(), reply_text=AsyncMock(), reply_photo=AsyncMock())
        self.query = SimpleNamespace(message=self.message, edit_message_text=AsyncMock(), edit_message_reply_markup=AsyncMock())
        self.screen = CatalogScreen("Producto\n\n" + ORIGINAL, InlineKeyboardMarkup([]), html_text="Producto\n\n<blockquote>" + escape(ORIGINAL, quote=False) + "</blockquote>")
        self.images = SimpleNamespace(get=AsyncMock(side_effect=AssertionError("No usar imágenes")))

    async def test_html_is_edited_in_same_message_with_native_blockquote_and_no_extra_reply(self):
        await show_catalog(self.query, self.screen, self.images)
        sent = self.query.edit_message_text.call_args.kwargs
        self.assertEqual(sent["text"], self.screen.html_text)
        self.assertEqual(sent["parse_mode"], "HTML")
        self.message.reply_text.assert_not_awaited()

    async def test_explicit_html_rejection_falls_back_to_complete_plain_text_on_same_message(self):
        self.query.edit_message_text.side_effect = [BadRequest("Can't parse entities: unsupported start tag blockquote"), None]
        await show_catalog(self.query, self.screen, self.images)
        self.assertEqual(self.query.edit_message_text.await_count, 2)
        fallback = self.query.edit_message_text.call_args.kwargs
        self.assertEqual(fallback["text"], self.screen.text)
        self.assertIsNone(fallback["parse_mode"])
        self.message.reply_text.assert_not_awaited()

    async def test_not_modified_html_does_not_retry_or_duplicate_messages(self):
        self.query.edit_message_text.side_effect = BadRequest("Message is not modified")
        await show_catalog(self.query, self.screen, self.images)
        self.query.edit_message_text.assert_awaited_once()
        self.message.reply_text.assert_not_awaited()

    async def test_network_timeout_does_not_retry_or_send_a_duplicate_message(self):
        self.query.edit_message_text.side_effect = TimedOut()
        with self.assertRaises(TimedOut):
            await show_catalog(self.query, self.screen, self.images)
        self.query.edit_message_text.assert_awaited_once()
        self.message.reply_text.assert_not_awaited()

    async def test_uneditable_message_sends_one_quote_reply_and_retires_old_keyboard(self):
        self.query.edit_message_text.side_effect = BadRequest("Message can't be edited")
        await show_catalog(self.query, self.screen, self.images)
        self.message.reply_text.assert_awaited_once()
        self.assertEqual(self.message.reply_text.call_args.kwargs["parse_mode"], "HTML")
        self.query.edit_message_reply_markup.assert_awaited_once_with(reply_markup=None)

    async def test_deep_link_reply_html_rejection_preserves_full_text_and_callbacks(self):
        self.message.reply_text.side_effect = [BadRequest("Can't parse entities"), None]
        await reply_screen(self.message, self.screen)
        self.assertEqual(self.message.reply_text.await_count, 2)
        self.assertEqual(self.message.reply_text.call_args.args[0], self.screen.text)
        self.assertEqual(self.message.reply_text.call_args.kwargs["reply_markup"], self.screen.markup)
        self.assertIsNone(self.message.reply_text.call_args.kwargs["parse_mode"])

    async def test_oversized_original_is_attached_byte_for_byte_by_editing_same_message(self):
        screen = replace(self.screen, text="Producto\n\nOriginal completo adjunto.", html_text=None, document_text=ORIGINAL*20)
        self.query.edit_message_media = AsyncMock()
        self.message.reply_document = AsyncMock()
        await show_catalog(self.query, screen, self.images)
        self.query.edit_message_media.assert_awaited_once()
        media = self.query.edit_message_media.call_args.kwargs["media"]
        self.assertEqual(media.media.input_file_content.decode("utf-8"), ORIGINAL*20)
        self.assertEqual(media.media.filename, "descripcion-original.txt")
        self.assertEqual(media.caption, screen.text)
        self.assertIsNone(media.parse_mode)
        self.message.reply_text.assert_not_awaited()
        self.message.reply_document.assert_not_awaited()

    async def test_uneditable_document_sends_one_complete_attachment_and_retires_old_keyboard(self):
        screen = replace(self.screen, text="Completo adjunto", html_text=None, document_text=ORIGINAL*20)
        self.query.edit_message_media = AsyncMock(side_effect=BadRequest("Message can't be edited"))
        self.message.reply_document = AsyncMock()
        await show_catalog(self.query, screen, self.images)
        self.message.reply_document.assert_awaited_once()
        sent = self.message.reply_document.call_args.kwargs
        self.assertEqual(sent["document"].input_file_content.decode("utf-8"), ORIGINAL*20)
        self.assertEqual(sent["reply_markup"], screen.markup)
        self.query.edit_message_reply_markup.assert_awaited_once_with(reply_markup=None)
        self.message.reply_text.assert_not_awaited()

    async def test_document_timeout_or_not_modified_never_sends_duplicate_attachment(self):
        screen = replace(self.screen, text="Completo adjunto", html_text=None, document_text=ORIGINAL*20)
        for error in (TimedOut(), BadRequest("Message is not modified")):
            self.query.edit_message_media = AsyncMock(side_effect=error)
            self.message.reply_document = AsyncMock()
            if isinstance(error, TimedOut):
                with self.assertRaises(TimedOut):
                    await show_catalog(self.query, screen, self.images)
            else:
                await show_catalog(self.query, screen, self.images)
            self.message.reply_document.assert_not_awaited()
            self.message.reply_text.assert_not_awaited()

    async def test_return_from_document_uses_one_text_reply_when_media_cannot_be_converted_to_text(self):
        self.message.document = SimpleNamespace(file_id="simulated-original-description")
        await show_catalog(self.query, self.screen, self.images)
        self.query.edit_message_text.assert_not_awaited()
        self.message.reply_text.assert_awaited_once()
        self.assertEqual(self.message.reply_text.call_args.kwargs["text"], self.screen.html_text)
        self.query.edit_message_reply_markup.assert_awaited_once_with(reply_markup=None)

    async def test_channel_deep_link_with_oversized_description_returns_one_document_with_same_product_callbacks(self):
        screen = replace(self.screen, text="Completo adjunto", html_text=None, document_text=ORIGINAL*20)
        self.message.reply_document = AsyncMock()
        await reply_screen(self.message, screen)
        self.message.reply_document.assert_awaited_once()
        self.message.reply_text.assert_not_awaited()
        self.assertEqual(self.message.reply_document.call_args.kwargs["document"].input_file_content.decode("utf-8"), ORIGINAL*20)
