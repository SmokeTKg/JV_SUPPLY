"""Categorías juntas y flechas simples; solo Telegram simulado y SQLite temporal."""

import re
import tempfile
import unittest
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from jv_supply.bot import BotHandlers
from jv_supply.catalog_ui import text_size
from jv_supply.config import Settings
from jv_supply.db.database import Database
from jv_supply.money import Money
from jv_supply.product_categories import CATEGORIES, LABELS, grouped
from jv_supply.providers.base import ProviderRegistry
from jv_supply.providers.cache import CachedProvider
from jv_supply.restock import announcement
from jv_supply.store_ui import category_button_rows
from tests.test_catalog import FakeProvider
from tests.test_restock_store import verified
from tests.ui_assertions import require_callback, legacy_details_callback, visible_html


ORIGINAL = 'Original MiXeD™ 🧩\r\nInstrucciones: <literal> & conservar.\nhttps://example.test/Setup?A=1&B=2\nGarantía: 7 días.'


def buttons(screen):
    return [value for row in screen.markup.inline_keyboard for value in row]


def products(screen):
    return [value for value in buttons(screen) if value.callback_data.startswith(("shop:p:", "catalog:show:"))]


def arrows(screen):
    return [row for row in screen.markup.inline_keyboard if any(value.text in ("⬅️", "➡️") for value in row)]


class StoreNavigationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.database = Database(Path(self.temp.name) / "navigation.sqlite3")
        self.database.initialize()
        self.now = [1000.0]
        self.first = FakeProvider(tuple(replace(verified(index, "0" if index%7 == 0 else "5"), name=f"TikTok MiXeD™ 🧩 {index}",
                                               description=ORIGINAL, sold=Decimal(0)) for index in range(25)))
        self.second = FakeProvider(tuple(replace(verified(index, "7"), name=f"Netflix ORIGINAL {index}",
                                                description=ORIGINAL, cost=Money(Decimal(8), "USD")) for index in range(15)))
        self.first.provider_id, self.second.provider_id = "canboso", "bite_store"
        registry = ProviderRegistry(tuple(CachedProvider(provider, clock=lambda: self.now[0]) for provider in (self.first, self.second)))
        self.handlers = BotHandlers(Settings(), self.database, registry)
        self.handlers.users.register(101, "Cliente simulado", None)

    async def render(self, route, language="es"):
        return await self.handlers.storefront.render(route, 101, language)

    def update(self):
        message = SimpleNamespace(photo=(), reply_text=AsyncMock(), reply_photo=AsyncMock())
        query = SimpleNamespace(data="menu:shop", message=message, answer=AsyncMock(), edit_message_text=AsyncMock())
        return SimpleNamespace(callback_query=query, effective_message=message, effective_chat=SimpleNamespace(id=101, type="private"),
                               effective_user=SimpleNamespace(id=101, first_name="Cliente simulado", username=None))

    async def click(self, update, route):
        update.callback_query.data = route
        before = update.callback_query.edit_message_text.await_count
        replies = update.effective_message.reply_text.await_count
        await self.handlers.callback(update, None)
        if self.handlers._purchase_entry(route) is not None:
            self.assertEqual(update.effective_message.reply_text.await_count, replies+1)
            self.assertEqual(update.callback_query.edit_message_text.await_count, before)
            call = update.effective_message.reply_text.call_args
            return {**call.kwargs, "text": call.args[0]}
        self.assertEqual(update.effective_message.reply_text.await_count, replies)
        update.effective_message.reply_photo.assert_not_awaited()
        return update.callback_query.edit_message_text.call_args.kwargs

    def assert_arrows(self, screen, prefix):
        expected = []
        if screen.page > 0:
            expected.append(("⬅️", prefix+str(screen.page-1)))
        if screen.page+1 < screen.pages:
            expected.append(("➡️", prefix+str(screen.page+1)))
        self.assertEqual(len(arrows(screen)), 1 if expected else 0)
        if expected:
            self.assertEqual([(value.text, value.callback_data) for value in arrows(screen)[0]], expected)
            self.assertTrue(all(value.style is None for value in arrows(screen)[0]))
        self.assertFalse(any(re.fullmatch(r"\d+/\d+", value.text) for value in buttons(screen)))
        self.assertFalse(any("Siguiente página" in value.text or "Página anterior" in value.text or "Next page" in value.text or "Previous page" in value.text for value in buttons(screen)))

    async def test_all_configured_categories_open_together_in_two_columns_with_original_order_in_both_languages(self):
        self.first.products.return_value = tuple(replace(verified(index, "3"), name=label + " ORIGINAL") for index, (_, label, _) in enumerate(CATEGORIES)) + (replace(verified(999, "3"), name="Producto sin marca fiable"),)
        self.second.products.return_value = ()
        items, failed = await self.handlers.catalog.service.items()
        self.assertFalse(failed)
        expected = list(grouped(items))
        self.assertEqual(expected, list(LABELS))
        for language in ("es", "en"):
            screen = await self.render("shop:categories", language)
            self.assertEqual((screen.page, screen.pages), (0, 1))
            category_values = [value for value in buttons(screen) if value.callback_data.startswith("shop:c:")]
            self.assertEqual([value.callback_data[7:] for value in category_values], expected)
            names = [LABELS[key] if key != "other" or language == "es" else "Other" for key in expected]
            self.assertEqual([value.text for value in category_values], names)
            self.assertTrue(all(len(row) == 2 for row in screen.markup.inline_keyboard[:-3]))
            self.assertEqual(screen.markup.inline_keyboard[-2][0].callback_data, "shop:c:other")
            self.assertEqual(len(screen.markup.inline_keyboard[-2]), 1)
            self.assertTrue(all(value.style == "primary" for value in category_values))
            self.assertEqual([value.callback_data for value in screen.markup.inline_keyboard[-1]], ["shop:l:all:s:0", "menu:home"])
            self.assertEqual(arrows(screen), [])

    async def test_store_and_legacy_category_callbacks_open_same_panel_without_overwriting_old_grid_preference(self):
        self.handlers.preferences.remember(101, "_grid", 2)
        self.handlers.preferences.remember(101, "tiktok", {"filter":"s", "page":1})
        state = self.handlers.preferences.state(101)
        for language in ("es", "en"):
            expected = await self.render("shop:categories", language)
            for route in ("shop:categories", "shop:cats:0", "shop:cats:1", "shop:cats:2", "shop:cats:999", "shop:cats:invalid"):
                self.assertEqual(await self.render(route, language), expected)
        self.assertEqual(self.handlers.preferences.state(101), state)

    def test_otros_gets_full_row_without_changing_order_or_creating_empty_buttons(self):
        for keys in (("chatgpt", "netflix", "other"), ("chatgpt", "netflix", "spotify", "other")):
            for language in ("es", "en"):
                rows = category_button_rows(dict.fromkeys(keys), language)
                self.assertEqual([value.callback_data for row in rows for value in row], ["shop:c:"+key for key in keys])
                self.assertEqual(len(rows[-1]), 1)
                self.assertEqual(rows[-1][0].text, "Otros" if language == "es" else "Other")
                self.assertTrue(all(1 <= len(row) <= 2 for row in rows))

    async def test_category_color_fallback_keeps_text_order_and_working_callbacks(self):
        for language in ("es", "en"):
            colored = await self.render("shop:categories", language)
            with patch("jv_supply.buttons.STYLE_SUPPORTED", False):
                plain = await self.render("shop:categories", language)
            self.assertEqual([(value.text, value.callback_data) for value in buttons(plain)], [(value.text, value.callback_data) for value in buttons(colored)])
            self.assertTrue(all(value.style is None for value in buttons(plain)))
            self.assertTrue(all(value.style == "primary" for value in buttons(colored) if value.callback_data.startswith("shop:c:")))

    async def test_product_lists_with_one_two_three_and_many_pages_have_only_valid_arrow_buttons(self):
        self.second.products.return_value = ()
        for count in (1, 10, 11, 20, 21, 30, 123):
            self.first.products.return_value = tuple(replace(verified(index, "5"), name=f"TikTok ORIGINAL {index}") for index in range(count))
            self.now[0] += 61
            pages = (count+9)//10
            for language in ("es", "en"):
                for page in range(pages):
                    for category in ("all", "tiktok"):
                        screen = await self.render(f"shop:l:{category}:s:{page}", language)
                        self.assertEqual((screen.total, screen.pages, screen.page), (count, pages, page))
                        self.assertIn((f"Página {page+1}/{pages}" if language=="es" else f"Page {page+1}/{pages}"),screen.text)
                        self.assertEqual(len(products(screen)), min(10, count-page*10))
                        self.assert_arrows(screen, f"shop:l:{category}:s:")

    async def test_base_catalog_uses_simple_arrows_and_keeps_original_product_callbacks(self):
        for language in ("es", "en"):
            for page in range(4):
                screen = await self.handlers.catalog.render(f"catalog:list:{page}", language)
                self.assert_arrows(screen, "catalog:list:")
                self.assertTrue(all(value.callback_data.endswith(":"+str(page)) for value in products(screen)))
                self.assertEqual(len(products(screen)), 10)

    async def test_arrows_selection_and_return_keep_category_filter_and_page_without_duplicate_cards(self):
        for language in ("es", "en"):
            self.handlers.preferences.set_language(101, language)
            update = self.update()
            first = await self.click(update, "shop:l:tiktok:s:0")
            second = await self.click(update, require_callback(first["reply_markup"], text="➡️"))
            last = await self.click(update, require_callback(second["reply_markup"], text="➡️"))
            self.assertFalse(any(value.text == "➡️" for row in last["reply_markup"].inline_keyboard for value in row))
            second = await self.click(update, require_callback(last["reply_markup"], text="⬅️"))
            card = await self.click(update, require_callback(second["reply_markup"], callback_prefix="shop:p:"))
            self.assertIn(ORIGINAL, visible_html(card["text"]))
            self.assertEqual(card["reply_markup"].to_dict(), {"remove_keyboard": True})
            command = self.update()
            command.callback_query = None
            await self.handlers.shop_command(command, None)
            restored = command.effective_message.reply_text.call_args
            self.assertEqual(restored.args[0], second["text"])
            self.assertEqual(restored.kwargs["reply_markup"], second["reply_markup"])
            self.assertIsNone(self.handlers.purchases.get((101, 101)))
            self.assertEqual(update.callback_query.edit_message_text.await_count, 4)

    async def test_old_counter_refresh_and_buy_now_callbacks_still_resolve_without_generating_start(self):
        items, _ = await self.handlers.catalog.service.items()
        item = items[1]
        event = {"kind":"restocked", "provider_id":item.provider_id, "product_id":item.product.external_id, "previous_stock":"0", "stock":str(item.product.stock)}
        _, markup = announcement(item, event, private_chat=True)
        self.assertEqual(markup.inline_keyboard[0][0].text, "Buy Now")
        self.assertEqual(markup.inline_keyboard[0][0].callback_data, "catalog:show:"+item.key)
        update = self.update()
        with patch.object(self.handlers, "start", new=AsyncMock()) as start:
            for route in ("catalog:list:1", "catalog:refresh:1", "shop:l:tiktok:s:1", markup.inline_keyboard[0][0].callback_data):
                sent = await self.click(update, route)
            start.assert_not_awaited()
        self.assertTrue(visible_html(sent["text"]).startswith(item.product.name+"\n\n"))
        self.assertEqual(update.callback_query.edit_message_text.await_count, 3)
        self.assertEqual(sent["reply_markup"].to_dict(), {"remove_keyboard": True})

    async def test_filters_stay_in_one_row_and_never_classify_unknown_or_saved_stock_as_zero(self):
        original = self.first.products.return_value
        self.first.products.return_value = (replace(original[0], stock=None), replace(original[1], stock=Decimal(0)),
                                             replace(original[2], stock=Decimal(5)), replace(original[3], stock=Decimal(0), market_current=False))
        self.second.products.return_value = ()
        for language, labels in (("es", {"s":"✅ Disponibles", "z":"❌ Agotados"}), ("en", {"s":"✅ Available", "z":"❌ Out of stock"})):
            for mode, expected_ids in (("s", {"2"}), ("z", {"1"}), ("s", {"2"}), ("z", {"1"})):
                screen = await self.render(f"shop:l:all:{mode}:99", language)
                self.assertEqual(screen.page, 0)
                self.assertEqual(screen.total, len(expected_ids))
                items, _ = await self.handlers.catalog.service.items()
                found = {item.product.external_id for item in items if item.key in {value.callback_data.split(":")[2] for value in products(screen)}}
                self.assertEqual(found, expected_ids)
                row = screen.markup.inline_keyboard[-2]
                self.assertEqual([value.text for value in row], [("▸ " if key == mode else "")+labels[key] for key in ("s", "z")])
                self.assertEqual(arrows(screen), [])
                self.assertEqual([value.callback_data for value in screen.markup.inline_keyboard[-1]], ["shop:categories", "menu:home"])

    async def test_removed_product_and_category_keep_safe_contextual_return_paths(self):
        listing = await self.render("shop:l:tiktok:s:1")
        old = products(listing)[0].callback_data
        self.first.products.return_value = ()
        self.now[0] += 61
        missing = await self.render(old)
        self.assertEqual([value.callback_data for value in buttons(missing)], ["shop:l:tiktok:s:0"])
        empty = await self.render(buttons(missing)[0].callback_data)
        self.assertEqual((empty.total, empty.pages), (0, 1))
        self.assertEqual(arrows(empty), [])
        self.assertEqual([value.callback_data for value in empty.markup.inline_keyboard[-1]], ["shop:cats:0", "menu:home"])
        grid = await self.render("shop:categories")
        self.assertFalse(any(value.callback_data == "shop:c:tiktok" for value in buttons(grid)))

    async def test_configured_maximum_fits_single_panel_with_valid_callback_lengths_and_short_message(self):
        self.first.products.return_value = tuple(replace(verified(index, "3"), name=label+" ORIGINAL") for index, (_, label, _) in enumerate(CATEGORIES)) + (replace(verified(999, "3"), name="Sin marca fiable"),)
        self.second.products.return_value = ()
        for language in ("es", "en"):
            screen = await self.render("shop:categories", language)
            self.assertEqual(len(buttons(screen)), len(LABELS)+2)
            self.assertEqual((screen.page, screen.pages), (0, 1))
            self.assertLessEqual(text_size(screen.text), 4096)
            self.assertTrue(all(1 <= len(row) <= 2 for row in screen.markup.inline_keyboard))
            self.assertTrue(all(value.text and 1 <= len(value.callback_data.encode("utf-8")) <= 64 and value.url is None for value in buttons(screen)))
            self.assertIsNone(screen.photo)

    async def test_both_providers_keep_original_names_prices_stock_and_complete_quote_with_independent_ids(self):
        items, _ = await self.handlers.catalog.service.items()
        self.assertEqual(items[1].product.external_id, items[26].product.external_id)
        self.assertNotEqual(items[1].key, items[26].key)
        for item, price in ((items[1], "13.00 USD"), (items[26], "10.40 USD")):
            card = await self.handlers._catalog_screen("catalog:show:"+item.key)
            self.assertTrue(card.text.startswith(item.product.name+"\n\n"))
            self.assertIn("Precio: "+price, card.text)
            self.assertIn("Stock: "+str(item.product.stock), card.text)
            self.assertTrue(visible_html(card.html_text).endswith(ORIGINAL))
            self.assertEqual(item.product.description, ORIGINAL)

    async def test_navigation_preserves_commercial_data_notification_audience_and_language(self):
        self.handlers.notifications.register_start(101,101)
        self.handlers.notifications.set_enabled(101,False)
        tables = ("products", "orders", "wallet_movements", "restock_inventory", "restock_events", "restock_batches", "notification_deliveries", "operational_chats", "notification_preferences")
        def snapshot():
            with self.database.connect() as connection:
                return {table:[tuple(row) for row in connection.execute(f"SELECT * FROM {table} ORDER BY rowid").fetchall()] for table in tables}
        before = snapshot()
        original = self.first.products.return_value + self.second.products.return_value
        self.handlers.preferences.set_language(101, "en")
        update = self.update()
        for route in ("menu:shop", "shop:cats:1", "shop:c:tiktok", "shop:l:tiktok:s:1", "shop:all", "shop:l:all:z:0"):
            await self.click(update, route)
        self.assertEqual(snapshot(), before)
        self.assertEqual(self.first.products.return_value + self.second.products.return_value, original)
        self.assertEqual(self.handlers.preferences.language(101), "en")
        self.assertTrue(all(service.task is None for service in self.handlers.restocks.values()))
