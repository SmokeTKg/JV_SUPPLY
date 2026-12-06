"""Un clic, una ficha y cantidad escrita; solo Telegram y proveedores simulados."""

import unittest

from telegram import ReplyKeyboardRemove

from tests import test_purchase_conversation as fixtures
from tests.ui_assertions import require_callback, visible_html


class DirectProductSelectionTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.flow = fixtures.PurchaseConversationTests()
        self.flow.addCleanup = self.addCleanup
        self.flow.setUp()

    async def test_one_click_in_catalog_categories_and_notices_then_one_goes_directly_to_methods(self):
        items = await self.flow.items()
        source_id = 100
        for language in ("es", "en"):
            self.flow.handlers.preferences.set_language(101, language)
            for item, category in ((items[0], "chatgpt"), (items[-1], "netflix")):
                page = items.index(item)//10
                routes = (f"catalog:show:{item.key}:{page}", f"catalog:item:{item.key}:{page}",
                          f"shop:p:{item.key}:all:s:{page}", f"shop:p:{item.key}:{category}:s:0",
                          f"notice:show:{item.key}")
                for route in routes:
                    with self.subTest(language=language, provider=item.provider_id, route=route):
                        source_id += 20
                        update = self.flow.update(route, message=self.flow.message(source_id))
                        await self.flow.handlers.callback(update, self.flow.context)
                        sent = self.flow.sent(update.effective_message)
                        visible = visible_html(sent["text"])
                        prompt = (f"Introduce la cantidad que deseas comprar (1–{int(item.product.stock)}):"
                                  if language == "es" else f"Enter quantity to buy (1–{int(item.product.stock)}):")
                        self.assertTrue(visible.startswith(item.product.name+"\n\n"))
                        self.assertTrue(visible.endswith(prompt))
                        self.assertTrue(visible.endswith(item.product.description+"\n\n"+prompt))
                        self.assertIn(str(item.sale_price), visible)
                        self.assertIn(f"Stock: {item.product.stock}", visible)
                        self.assertIn(("Vendidos: " if language == "es" else "Sold: ")+str(item.product.sold), visible)
                        reader = fixtures.QuoteReader()
                        reader.feed(sent["text"])
                        self.assertEqual("".join(reader.quoted), item.product.description)
                        self.assertIsInstance(sent["reply_markup"], ReplyKeyboardRemove)
                        outside_description = visible.replace(item.product.description, "")
                        self.assertNotIn("Comprar ahora", outside_description)
                        self.assertNotIn("Buy now", outside_description)
                        self.assertNotIn("/tienda", outside_description)
                        update.effective_message.reply_text.assert_awaited_once()
                        update.effective_message.reply_document.assert_not_awaited()
                        update.callback_query.edit_message_text.assert_not_awaited()
                        update.callback_query.edit_message_media.assert_not_awaited()
                        self.flow.next_message = source_id+2
                        await self.flow.type_text("1")
                        payment = self.flow.last()
                        total = ("$" if item.sale_price.currency == "USD" else "")+str(item.sale_price)
                        title = 'JV SUPPLY | CONFIRMAR COMPRA' if language == 'es' else 'JV SUPPLY | CONFIRM PURCHASE'
                        product_label, quantity_label = ('Producto', 'Cantidad') if language == 'es' else ('Product', 'Quantity')
                        prompt = 'Selecciona el método de pago:' if language == 'es' else 'Select a payment method:'
                        self.assertEqual(payment['text'], f'{title}\n\n{product_label}: {item.product.name}\n{quantity_label}: 1\nTotal: {total}\n\n{prompt}')
                        self.assertEqual([len(row) for row in payment["reply_markup"].inline_keyboard], [1, 1])
                        self.assertEqual([button.text for row in payment["reply_markup"].inline_keyboard for button in row],
                                         ["Binance Pay", "USDT (BEP20)"])
                        self.assertEqual((self.flow.session().product_key, self.flow.session().quantity,
                                          self.flow.session().stage), (item.key, 1, "payment"))
                        self.assertEqual(self.flow.sent(update.effective_message), sent)
                        update.effective_message.reply_text.assert_awaited_once()

    async def test_tienda_returns_to_category_filter_and_page_even_after_other_preferences_change(self):
        for language in ("es", "en"):
            self.flow.handlers.preferences.set_language(101, language)
            listing = await self.flow.handlers.storefront.render("shop:l:chatgpt:s:1", 101, language)
            route = require_callback(listing.markup, callback_prefix="shop:p:")
            update = self.flow.update(route)
            await self.flow.handlers.callback(update, self.flow.context)
            self.assertEqual(self.flow.session().card_route, route)
            await self.flow.handlers.storefront.render("shop:l:chatgpt:z:0", 101, language)
            command = self.flow.update(message=self.flow.message(300, text="/tienda"))
            await self.flow.handlers.shop_command(command, self.flow.context)
            restored = self.flow.sent(command.effective_message)
            self.assertEqual(restored["text"], listing.text)
            self.assertEqual(restored["reply_markup"], listing.markup)
            self.assertEqual(self.flow.handlers.preferences.state(101)["chatgpt"], {"filter": "s", "page": 1})
            self.assertIsNone(self.flow.session())
            ignored = await self.flow.type_text("1")
            ignored.reply_text.assert_not_awaited()

    async def test_repeated_selection_in_same_message_does_not_duplicate_card_or_reset_quantity(self):
        item = (await self.flow.items())[0]
        for route in (f"catalog:show:{item.key}:0", f"shop:p:{item.key}:chatgpt:s:0", f"notice:show:{item.key}"):
            self.flow.handlers.purchases.clear((101, 101))
            update = self.flow.update(route)
            await self.flow.handlers.callback(update, self.flow.context)
            session = self.flow.session()
            await self.flow.handlers.callback(update, self.flow.context)
            self.assertIs(self.flow.session(), session)
            update.effective_message.reply_text.assert_awaited_once()
            await self.flow.type_text("1")
            await self.flow.handlers.callback(update, self.flow.context)
            self.assertEqual(self.flow.session().stage, "payment")
            update.effective_message.reply_text.assert_awaited_once()
            update.callback_query.edit_message_text.assert_not_awaited()

    async def test_notice_aliases_share_one_card_and_tienda_has_a_safe_return_without_origin(self):
        item = (await self.flow.items())[-1]
        update = self.flow.update("catalog:show:"+item.key)
        await self.flow.handlers.callback(update, self.flow.context)
        await self.flow.click(update, "notice:show:"+item.key)
        await self.flow.click(update, "catalog:item:"+item.key)
        update.effective_message.reply_text.assert_awaited_once()
        command = self.flow.update(message=self.flow.message(300, text="/tienda"))
        await self.flow.handlers.shop_command(command, self.flow.context)
        listing = await self.flow.handlers.storefront.render("shop:l:all:s:0", 101)
        restored = self.flow.sent(command.effective_message)
        self.assertEqual(restored["text"], listing.text)
        self.assertEqual(restored["reply_markup"], listing.markup)
        self.assertIsNone(self.flow.session())
