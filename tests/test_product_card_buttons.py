"""Compatibilidad de fichas históricas y entrada directa; todo está simulado.

Los renderizadores antiguos conservan su teclado interno. BotHandlers intercepta
la selección pública para abrir cantidad sin mostrar esa ficha intermedia.
"""

import unittest
from dataclasses import replace
from decimal import Decimal
from unittest.mock import patch

from telegram import ReplyKeyboardRemove

from jv_supply.buttons import STYLE_SUPPORTED
from jv_supply.restock import announcement
from tests import test_purchase_conversation as fixtures
from tests.ui_assertions import legacy_details_callback, require_callback, visible_html


class ProductCardButtonTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.flow = fixtures.PurchaseConversationTests()
        self.flow.addCleanup = self.addCleanup
        self.flow.setUp()

    def assert_buttons(self, markup, language="es"):
        self.assertEqual([len(row) for row in markup.inline_keyboard], [1, 1])
        labels = ["Comprar ahora", "Volver a productos"] if language == "es" else ["Buy now", "Back to products"]
        self.assertEqual([value.text for row in markup.inline_keyboard for value in row], labels)
        for row in markup.inline_keyboard:
            self.assertIsNone(row[0].url)
            self.assertTrue(row[0].callback_data)
            self.assertLessEqual(len(row[0].callback_data.encode()), 64)

    async def test_every_card_in_both_providers_and_languages_has_only_two_full_width_buttons(self):
        for language in ("es", "en"):
            for index, item in enumerate(await self.flow.items()):
                with self.subTest(language=language, provider=item.provider_id, index=index):
                    page = index//10
                    card = await self.flow.handlers.catalog.render(f"catalog:show:{item.key}:{page}", language)
                    self.assert_buttons(card.markup, language)
                    self.assertEqual([value.callback_data for row in card.markup.inline_keyboard for value in row],
                                     [f"catalog:quantity:{item.key}:{page}:1", f"catalog:list:{page}"])
                    self.assertTrue(card.text.startswith(item.product.name+"\n\n"))
                    self.assertIn(str(item.sale_price), card.text)
                    reader = fixtures.QuoteReader()
                    reader.feed(card.html_text)
                    self.assertEqual("".join(reader.quoted), item.product.description)
                    self.assertIsNone(card.markup.inline_keyboard[1][0].style)

    async def test_category_filter_and_page_survive_two_button_cards_for_both_providers(self):
        for provider, category in ((self.flow.first, "ChatGPT"), (self.flow.second, "Netflix")):
            template = provider.products.return_value[0]
            provider.products.return_value = tuple(replace(template, external_id=str(index), name=f"{category} ORIGINAL {index}",
                                                          stock=Decimal(5 if index < 22 else 0)) for index in range(44))
        for language in ("es", "en"):
            self.flow.handlers.preferences.set_language(101, language)
            for category in ("all", "chatgpt", "netflix"):
                for mode in ("s", "z"):
                    route = f"shop:l:{category}:{mode}:1"
                    listing = await self.flow.handlers.storefront.render(route, 101, language)
                    card_route = require_callback(listing.markup, callback_prefix="shop:p:")
                    card = await self.flow.handlers.storefront.render(card_route, 101, language)
                    self.assert_buttons(card.markup, language)
                    self.assertEqual(card.markup.inline_keyboard[1][0].callback_data, route)
                    self.assertEqual(card.markup.inline_keyboard[0][0].callback_data,
                                     card_route.replace("shop:p:", "shop:q:")+":1")
                    # Otro mensaje puede cambiar las preferencias guardadas. El
                    # regreso pertenece a esta ficha, no a la última vista abierta.
                    other_mode = "z" if mode == "s" else "s"
                    await self.flow.handlers.storefront.render(f"shop:l:{category}:{other_mode}:0", 101, language)
                    restored = await self.flow.handlers.storefront.render(card.markup.inline_keyboard[1][0].callback_data, 101, language)
                    self.assertEqual(restored, listing)
                    self.assertEqual(self.flow.handlers.preferences.state(101)[category], {"filter": mode, "page": 1})

    async def test_buy_now_starts_quantity_directly_and_then_only_the_two_demo_methods(self):
        items = await self.flow.items()
        with self.flow.database.connect() as connection:
            tables = ("wallet_movements", "wallet_operations", "orders", "order_details", "restock_inventory", "restock_events")
            before = {name: [tuple(row) for row in connection.execute("SELECT * FROM "+name)] for name in tables}
        for language in ("es", "en"):
            self.flow.handlers.preferences.set_language(101, language)
            for item in (items[0], items[-1]):
                for method in ("Binance Pay", "USDT (BEP20)"):
                    self.flow.handlers.purchases.clear((101, 101))
                    route = f"shop:p:{item.key}:all:s:{items.index(item)//10}"
                    update = self.flow.update(route)
                    await self.flow.handlers.callback(update, self.flow.context)
                    update.callback_query.edit_message_text.assert_not_awaited()
                    first = self.flow.sent(update.effective_message)
                    self.assertTrue(visible_html(first["text"]).startswith(item.product.name+"\n\n"))
                    reader = fixtures.QuoteReader()
                    reader.feed(first["text"])
                    self.assertEqual("".join(reader.quoted), item.product.description)
                    self.assertIsInstance(first["reply_markup"], ReplyKeyboardRemove)
                    self.assertEqual(self.flow.session().product_key, item.key)
                    update.effective_message.reply_text.assert_awaited_once()
                    await self.flow.type_text("1")
                    payment = self.flow.last()
                    self.assertEqual([value.text for row in payment["reply_markup"].inline_keyboard for value in row],
                                     ["Binance Pay", "USDT (BEP20)"])
                    self.assertIn(str(item.sale_price), payment["text"])
                    stopped = await self.flow.click(update, require_callback(payment["reply_markup"], text=method))
                    self.flow.assert_checkout(stopped, method, language)
        with self.flow.database.connect() as connection:
            self.assertEqual({name: [tuple(row) for row in connection.execute("SELECT * FROM "+name)] for name in tables}, before)

    async def test_zero_and_unknown_stock_keep_the_card_but_cannot_enter_a_purchase(self):
        for stock, current in ((Decimal(0), True), (None, True), (Decimal(5), False)):
            self.flow.change(stock=stock, market_current=current)
            item = (await self.flow.items())[0]
            card = await self.flow.handlers.catalog.render(f"catalog:show:{item.key}:0")
            self.assert_buttons(card.markup)
            update = self.flow.update(card.markup.inline_keyboard[0][0].callback_data)
            await self.flow.handlers.callback(update, self.flow.context)
            self.assertIsNone(self.flow.session())
            sent = self.flow.sent(update.effective_message)
            self.assertIn("No hay stock confirmado", sent["text"])
            ignored = await self.flow.type_text("1")
            ignored.reply_text.assert_not_awaited()

    async def test_long_descriptions_remain_complete_without_creating_a_third_button(self):
        original = fixtures.ORIGINAL*30
        for provider in (self.flow.first, self.flow.second):
            provider.products.return_value = (replace(provider.products.return_value[0], description=original),)
        for language in ("es", "en"):
            for item in await self.flow.items():
                card = await self.flow.handlers.catalog.render(f"catalog:show:{item.key}:0", language)
                self.assert_buttons(card.markup, language)
                self.assertEqual(card.document_text, original)
                self.assertIsNone(card.html_text)
                self.assertEqual(item.product.description, original)
                self.assertLessEqual(len(card.text.encode("utf-16-le"))//2, 1024)

    async def test_buy_button_uses_official_green_with_a_functional_sdk_fallback(self):
        item = (await self.flow.items())[0]
        route = f"shop:p:{item.key}:chatgpt:s:0"
        card = await self.flow.handlers.storefront.render(route, 101)
        self.assertEqual(card.markup.inline_keyboard[0][0].style, "success" if STYLE_SUPPORTED else None)
        with patch("jv_supply.buttons.STYLE_SUPPORTED", False):
            fallback = await self.flow.handlers.storefront.render(route, 101)
        self.assert_buttons(fallback.markup)
        self.assertEqual([value.callback_data for row in fallback.markup.inline_keyboard for value in row],
                         [value.callback_data for row in card.markup.inline_keyboard for value in row])
        self.assertTrue(all(value.style is None for row in fallback.markup.inline_keyboard for value in row))

    async def test_legacy_notice_card_uses_two_buttons_without_changing_the_actual_announcement(self):
        items = await self.flow.items()
        for language in ("es", "en"):
            for item in (items[0], items[-1]):
                for kind in ("restocked", "new"):
                    event = {"kind": kind, "provider_id": item.provider_id, "product_id": item.product.external_id,
                             "stock": str(item.product.stock), "previous_stock": "0" if kind == "restocked" else None}
                    original = announcement(item, event, private_chat=True)
                    card = await self.flow.handlers._catalog_screen("notice:show:"+item.key, language)
                    self.assert_buttons(card.markup, language)
                    self.assertEqual(card.markup.inline_keyboard[1][0].callback_data, "menu:shop")
                    self.assertEqual(card.markup.inline_keyboard[0][0].callback_data, f"notice:quantity:{item.key}:1")
                    self.assertEqual(announcement(item, event, private_chat=True), original)
                    self.assertEqual(original[1].inline_keyboard[0][0].text, "Buy Now")

    async def test_old_details_callbacks_return_to_the_same_simplified_product_card(self):
        for language in ("es", "en"):
            listing = await self.flow.handlers.storefront.render("shop:l:chatgpt:s:1", 101, language)
            card = await self.flow.handlers.storefront.render(require_callback(listing.markup, callback_prefix="shop:p:"), 101, language)
            detail = await self.flow.handlers.storefront.render(legacy_details_callback(card), 101, language)
            self.assertEqual([len(row) for row in detail.markup.inline_keyboard], [1])
            restored = await self.flow.handlers.storefront.render(detail.markup.inline_keyboard[0][0].callback_data, 101, language)
            self.assertEqual(restored, card)
            self.assert_buttons(restored.markup, language)
            self.assertEqual(restored.markup.inline_keyboard[1][0].callback_data, "shop:l:chatgpt:s:1")
