"""Paginación y regresos mínimos, con Telegram simulado y SQLite temporal."""

import re
import tempfile
import unittest
from dataclasses import replace
from decimal import Decimal
from html import escape
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

from jv_supply.bot import BotHandlers
from jv_supply.config import Settings
from jv_supply.db.database import Database
from jv_supply.money import Money
from jv_supply.product_categories import CATEGORIES
from jv_supply.providers.base import ProviderRegistry
from jv_supply.providers.cache import CachedProvider
from tests.test_catalog import FakeProvider
from tests.test_restock_store import verified
from tests.ui_assertions import require_callback, legacy_details_callback, visible_html


ORIGINAL = 'ORIGINAL MiXeD™ 🧩\r\nInstrucciones: <literal> & conservar.\nhttps://example.test/Original?A=1&B=2\nGarantía: 7 días.'
LABELS = {
    "es": ("⬅️ Volver a tienda", "⬅️ Volver a categorías", "Menú principal", "Volver a productos"),
    "en": ("⬅️ Back to store", "⬅️ Back to categories", "Main menu", "Back to products"),
}


def buttons(screen):
    return [value for row in screen.markup.inline_keyboard for value in row]


def pagination(screen):
    return [row for row in screen.markup.inline_keyboard if any(value.text in ("⬅️", "➡️") for value in row)]


def products(screen):
    return [value for value in buttons(screen) if value.callback_data.startswith(("shop:p:", "catalog:show:"))]


class CompactPaginationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.database = Database(Path(self.temp.name) / "compact-pagination.sqlite3")
        self.database.initialize()
        self.now = [1000.0]
        self.first = FakeProvider(tuple(replace(verified(index, "0" if index % 7 == 0 else "5"),
                                                 name=f"TikTok MiXeD™ 🧩 {index}", description=ORIGINAL, sold=Decimal(0)) for index in range(25)))
        self.second = FakeProvider(tuple(replace(verified(index, "7"), name=f"Netflix ORIGINAL {index}",
                                                  description=ORIGINAL, cost=Money(Decimal(8), "USD")) for index in range(15)))
        self.first.provider_id, self.second.provider_id = "canboso", "bite_store"
        other = self.second.products.return_value
        self.second.products.return_value = other[:2] + (replace(other[2], stock=None), replace(other[3], stock=Decimal(0), market_current=False)) + other[4:]
        registry = ProviderRegistry(tuple(CachedProvider(provider, clock=lambda: self.now[0]) for provider in (self.first, self.second)))
        self.handlers = BotHandlers(Settings(), self.database, registry)
        self.handlers.users.register(101, "Cliente simulado", None)
        self.store = self.handlers.storefront

    async def render(self, route, language="es"):
        return await self.store.render(route, 101, language)

    def assert_navigation(self, screen, prefix):
        rows = pagination(screen)
        if screen.pages <= 1:
            self.assertEqual(rows, [])
            self.assertFalse(any(value.text in ("⬅️", "➡️", "1/1") for value in buttons(screen)))
            return
        expected = []
        if screen.page > 0:
            expected.append(("⬅️", prefix + str(screen.page - 1)))
        if screen.page + 1 < screen.pages:
            expected.append(("➡️", prefix + str(screen.page + 1)))
        self.assertEqual(len(rows), 1)
        self.assertEqual([(value.text, value.callback_data) for value in rows[0]], expected)
        self.assertTrue(all(value.style is None for value in rows[0]))
        self.assertFalse(any(re.fullmatch(r"\d+/\d+", value.text) for value in buttons(screen)))

    def assert_footer(self, screen, language, category="all", grid=0):
        store, categories, home, _ = LABELS[language]
        if category == "all":
            # CatalogView conserva su pie interno; StoreView ofrece Categorías.
            first = screen.markup.inline_keyboard[-1][0]
            expected = [(store, "menu:shop"), (home, "menu:home")] if first.callback_data == "menu:shop" else [("Categorías" if language=="es" else "Categories", "shop:categories"), (home, "menu:home")]
        else:
            expected = [(categories, f"shop:cats:{grid}"), (home, "menu:home")]
        self.assertEqual([(value.text, value.callback_data) for value in screen.markup.inline_keyboard[-1]], expected)
        self.assertEqual(sum(value.callback_data == "menu:home" for value in buttons(screen)), 1)
        self.assertTrue(all(value.style is None for value in screen.markup.inline_keyboard[-1]))

    def assert_no_redundant_controls(self, screen, *, grid=False):
        values = buttons(screen)
        self.assertFalse(any(value.text in ("Vista clásica", "Classic view", "Actualizar productos", "Refresh products") for value in values))
        forbidden = ("shop:classic", "menu:products") if grid else ("shop:classic", "shop:all", "menu:products")
        self.assertFalse(any(value.callback_data in forbidden for value in values))
        self.assertTrue(all(value.text.strip() and value.callback_data and value.url is None for value in values))
        self.assertTrue(all(len(value.callback_data.encode("utf-8")) <= 64 for value in values))

    async def test_base_catalog_first_middle_and_last_pages_have_one_functional_pagination_row_in_both_languages(self):
        for language in LABELS:
            for page in (0, 1, 3):
                screen = await self.handlers.catalog.render(f"catalog:list:{page}", language)
                self.assertEqual((screen.page, screen.pages, screen.total), (page, 4, 40))
                self.assert_navigation(screen, "catalog:list:")
                self.assert_footer(screen, language)
                self.assert_no_redundant_controls(screen)
                self.assertEqual(len(screen.markup.inline_keyboard), len(products(screen)) + 2)

    async def test_base_catalog_one_to_ten_products_has_no_pagination_even_counter_in_both_languages(self):
        original = self.first.products.return_value
        self.second.products.return_value = ()
        for count in (1, 10):
            self.first.products.return_value = original[:count]
            self.now[0] += 61
            for language in LABELS:
                screen = await self.handlers.catalog.render("catalog:list:0", language)
                self.assertEqual((screen.total, screen.pages, screen.page), (count, 1, 0))
                self.assert_navigation(screen, "catalog:list:")
                self.assert_footer(screen, language)
                self.assertEqual(len(screen.markup.inline_keyboard), count+1)

    async def test_general_listing_keeps_filters_with_single_pagination_and_return_row_on_first_middle_last_pages(self):
        for language in LABELS:
            for page in (0, 1, 3):
                screen = await self.render(f"shop:l:all:s:{page}", language)
                self.assert_navigation(screen, "shop:l:all:s:")
                self.assert_footer(screen, language)
                self.assert_no_redundant_controls(screen)
                filters = [value for value in buttons(screen) if value.callback_data in ("shop:l:all:s:0", "shop:l:all:z:0") and value.text not in ("⬅️", "➡️")]
                self.assertEqual(len(filters), 2)
                self.assertEqual(len(screen.markup.inline_keyboard), len(products(screen)) + 3)
                self.assertFalse(any(value.callback_data.startswith("shop:cats:") for value in buttons(screen)))

    async def test_category_first_middle_last_pages_keep_their_category_and_have_no_global_or_extra_controls(self):
        for language in LABELS:
            for mode in ("s",):
                for page in (0, 1, 2):
                    screen = await self.render(f"shop:l:tiktok:{mode}:{page}", language)
                    self.assertEqual(screen.pages, 3)
                    self.assert_navigation(screen, f"shop:l:tiktok:{mode}:")
                    self.assert_footer(screen, language, "tiktok")
                    self.assert_no_redundant_controls(screen)
                    self.assertEqual(len(screen.markup.inline_keyboard), len(products(screen)) + 3)
                    self.assertFalse(any(":all:" in value.callback_data or value.callback_data == "menu:shop" for value in buttons(screen)))

    async def test_single_page_filters_and_category_have_only_products_filters_if_needed_and_contextual_returns(self):
        for language in LABELS:
            for category in ("all", "tiktok"):
                screen = await self.render(f"shop:l:{category}:z:0", language)
                self.assertEqual(screen.total, 4)
                self.assert_navigation(screen, f"shop:l:{category}:z:")
                self.assert_footer(screen, language, category)
                self.assertEqual(len(screen.markup.inline_keyboard), 4 + 2)

    async def test_empty_filtered_listing_and_missing_category_have_no_misleading_pagination(self):
        self.first.products.return_value = ()
        self.second.products.return_value = ()
        for language in LABELS:
            for category in ("all", "tiktok"):
                screen = await self.render(f"shop:l:{category}:s:99", language)
                self.assertEqual((screen.total, screen.page, screen.pages), (0, 0, 1))
                self.assertEqual(products(screen), [])
                self.assert_navigation(screen, f"shop:l:{category}:s:")
                self.assert_footer(screen, language, category)
                self.assert_no_redundant_controls(screen)

    async def test_category_grid_single_page_hides_pagination_and_combines_only_store_and_menu_returns(self):
        for language in LABELS:
            screen = await self.render("shop:categories", language)
            self.assertEqual(screen.pages, 1)
            self.assert_navigation(screen, "shop:cats:")
            back = "⬅️ Volver a productos" if language == "es" else "⬅️ Back to products"
            self.assertEqual(require_callback(screen.markup, text=back), "shop:l:all:s:0")
            self.assertEqual(len(screen.markup.inline_keyboard), 2)
            self.assert_no_redundant_controls(screen, grid=True)

    async def test_category_grid_first_and_last_pages_share_compact_navigation_and_remember_real_origin(self):
        self.first.products.return_value = tuple(replace(verified(1000+index, "3"), name=label + " ORIGINAL", description=ORIGINAL) for index, (_, label, _) in enumerate(CATEGORIES))
        self.second.products.return_value = ()
        for language in LABELS:
            first = await self.render("shop:cats:0", language)
            self.assertEqual((first.page,first.pages), (0,1))
            for page in (0, 1, 99):
                screen = await self.render(f"shop:cats:{page}", language)
                self.assertEqual(screen, first)
                self.assert_navigation(screen, "shop:cats:")
                self.assertEqual([value.callback_data for value in screen.markup.inline_keyboard[-1]], ["shop:l:all:s:0", "menu:home"])
                self.assert_no_redundant_controls(screen, grid=True)
                listing = await self.render(require_callback(screen.markup, callback_prefix="shop:c:"), language)
                route = require_callback(listing.markup, text=LABELS[language][1])
                self.assertEqual(route, "shop:cats:0")
                self.assertEqual(await self.render(route, language), screen)

    async def test_product_cards_have_one_contextual_return_without_store_menu_filters_or_category_shortcuts(self):
        for language in LABELS:
            for route in ("shop:l:all:s:1", "shop:l:all:z:0", "shop:l:tiktok:s:1", "shop:l:tiktok:z:0"):
                listing = await self.render(route, language)
                card = await self.render(products(listing)[0].callback_data, language)
                back = require_callback(card.markup, text=LABELS[language][3])
                self.assertEqual(back, route)
                self.assertEqual(await self.render(back, language), listing)
                returns = [value for value in buttons(card) if value.callback_data.startswith(("menu:", "shop:l:", "shop:cats:"))]
                self.assertEqual([value.callback_data for value in returns], [route])
                self.assertEqual(len(buttons(card)), 2)  # Consulta existente y único regreso.
                self.assertEqual(pagination(card), [])
                self.assert_no_redundant_controls(card)

    async def test_old_details_and_read_only_preview_return_to_exact_card_without_extra_menus(self):
        for language, preview, back in (("es", "Comprar ahora", "⬅️ Volver a ficha"), ("en", "Buy now", "⬅️ Back to product")):
            listing = await self.render("shop:l:tiktok:s:1", language)
            route = products(listing)[0].callback_data
            card = await self.render(route, language)
            for action in (legacy_details_callback(card), require_callback(card.markup, text=preview)):
                screen = await self.render(action, language)
                self.assertEqual(require_callback(screen.markup, text=back), route)
                self.assertFalse(any(value.callback_data.startswith(("menu:", "shop:cats:", "shop:l:")) for value in buttons(screen)))
                self.assertEqual(await self.render(route, language), card)

    async def test_stock_and_sold_remain_honest_without_owned_status_labels_in_both_languages(self):
        for current, stock in ((True, Decimal(5)), (True, Decimal(0)), (True, None), (False, Decimal(5))):
            product = replace(self.first.products.return_value[0], market_current=current, stock=stock)
            self.first.products.return_value = (product,)
            self.second.products.return_value = ()
            self.now[0] += 61
            for language in LABELS:
                items,_ = await self.handlers.catalog.service.items()
                card = await self.handlers._catalog_screen("catalog:show:"+items[0].key, language)
                shown = str(stock) if current and stock is not None else "Por confirmar" if language == "es" else "Unconfirmed"
                self.assertIn("Stock: " + shown, card.text)
                self.assertNotIn("Estado:", card.text)
                self.assertNotIn("Status:", card.text)
                self.assertEqual(("Vendidos: 0" if language == "es" else "Sold: 0") in card.text, current)
                self.assertIn("<blockquote>" + escape(ORIGINAL, quote=False) + "</blockquote>", card.html_text)

    async def test_original_description_with_status_words_is_not_scrubbed_when_owned_status_row_is_removed(self):
        original = "Estado: Disponible · stock actualizado\nStatus: Available · verified stock\n" + ORIGINAL
        self.first.products.return_value = (replace(self.first.products.return_value[0], description=original),)
        for language in LABELS:
            listing = await self.render("shop:l:tiktok:z:0", language)
            card = await self.render(products(listing)[0].callback_data, language)
            main = card.html_text.split("<blockquote>", 1)[0]
            self.assertNotIn("Estado:", main)
            self.assertNotIn("Status:", main)
            self.assertTrue(visible_html(card.html_text).endswith(original))
            self.assertEqual(self.first.products.return_value[0].description, original)

    def update(self, route):
        message = SimpleNamespace(photo=(), reply_text=AsyncMock(), reply_photo=AsyncMock())
        query = SimpleNamespace(data=route, message=message, answer=AsyncMock(), edit_message_text=AsyncMock())
        return SimpleNamespace(callback_query=query, effective_message=message, effective_chat=SimpleNamespace(id=101, type="private"),
                               effective_user=SimpleNamespace(id=101, first_name="Cliente simulado", username=None))

    async def test_page_counter_reloads_actual_page_and_refreshed_prices_without_extra_refresh_button_or_messages(self):
        for language in LABELS:
            self.handlers.preferences.set_language(101, language)
            listing = await self.render("shop:l:tiktok:s:1", language)
            self.assertFalse(any(value.text == "2/3" for value in buttons(listing)))
            counter = "shop:l:tiktok:s:1"  # Callback válido de un contador antiguo.
            self.first.products.return_value = tuple(replace(product, cost=Money(Decimal(20), "USD"), stock=Decimal(9)) for product in self.first.products.return_value)
            self.now[0] += 61
            update = self.update(counter)
            await self.handlers.callback(update, None)
            update.callback_query.edit_message_text.assert_awaited_once()
            sent = update.callback_query.edit_message_text.call_args.kwargs
            values = [value for row in sent["reply_markup"].inline_keyboard for value in row]
            self.assertTrue(all("26.00 USD · Stock: 9" in value.text for value in values if value.callback_data.startswith("shop:p:")))
            self.assertEqual(self.handlers.preferences.state(101)["tiktok"]["page"], 1)
            self.assertFalse(any(value.text == "2/3" for value in values))
            self.assertNotIn("Actualizar productos", [value.text for value in values])
            update.effective_message.reply_text.assert_not_awaited()
            update.effective_message.reply_photo.assert_not_awaited()

    async def test_repeated_filter_changes_reset_page_update_selection_and_hide_single_page_navigation_in_same_message(self):
        for language, labels in (("es", {"s":"✅ Disponibles", "z":"❌ Agotados"}), ("en", {"s":"✅ Available", "z":"❌ Out of stock"})):
            self.handlers.preferences.set_language(101, language)
            update = self.update("shop:l:all:s:2")
            await self.handlers.callback(update, None)
            for mode in ("z", "s", "z", "s", "z"):
                markup = update.callback_query.edit_message_text.call_args.kwargs["reply_markup"]
                update.callback_query.data = require_callback(markup, text=labels[mode])
                await self.handlers.callback(update, None)
                markup = update.callback_query.edit_message_text.call_args.kwargs["reply_markup"]
                values = [value for row in markup.inline_keyboard for value in row]
                self.assertEqual([value.text for value in values if value.text.startswith("▸ ")], ["▸ " + labels[mode]])
                self.assertEqual(self.handlers.preferences.state(101)["all"], {"filter": mode, "page": 0})
                if mode == "z":
                    self.assertFalse(any(value.text in ("⬅️", "➡️", "1/1") for value in values))
            self.assertEqual(update.callback_query.edit_message_text.await_count, 6)
            update.effective_message.reply_text.assert_not_awaited()
            update.effective_message.reply_photo.assert_not_awaited()

    async def test_disappeared_product_has_only_safe_return_to_its_category_with_clamped_page(self):
        listing = await self.render("shop:l:tiktok:s:2")
        old = products(listing)[0].callback_data
        self.first.products.return_value = self.first.products.return_value[:10]
        self.now[0] += 61
        for language in LABELS:
            missing = await self.render(old, language)
            self.assertEqual([value.callback_data for value in buttons(missing)], ["shop:l:tiktok:s:0"])
            restored = await self.render(buttons(missing)[0].callback_data, language)
            self.assertEqual(restored.pages, 1)
            self.assert_navigation(restored, "shop:l:tiktok:s:")
            self.assertTrue(all(":all:" not in value.callback_data for value in buttons(restored)))

    async def test_dynamic_total_crossing_ten_products_updates_pagination_without_fixed_offer_counts(self):
        original = self.first.products.return_value
        self.second.products.return_value = ()
        for count in (25, 10, 11, 1):
            self.first.products.return_value = original[:count]
            self.now[0] += 61
            screen = await self.render("shop:l:tiktok:s:99")
            eligible = sum(p.stock>0 for p in self.first.products.return_value)
            pages = max(1, (eligible+9)//10)
            self.assertEqual((screen.total, screen.pages, screen.page), (eligible, pages, pages-1))
            self.assert_navigation(screen, "shop:l:tiktok:s:")
            self.assertEqual(len(products(screen)), eligible - (pages-1)*10)

    async def test_compact_navigation_leaves_original_data_balances_orders_restock_and_language_unchanged(self):
        tables = ("products", "orders", "wallet_movements", "restock_inventory", "restock_events", "restock_batches", "notification_deliveries", "operational_chats")
        def snapshot():
            with self.database.connect() as connection:
                return {table: [tuple(row) for row in connection.execute(f"SELECT * FROM {table} ORDER BY rowid").fetchall()] for table in tables}
        before = snapshot()
        original = self.first.products.return_value + self.second.products.return_value
        self.handlers.preferences.set_language(101, "en")
        for route in ("shop:categories", "shop:l:tiktok:s:1", "shop:l:all:s:0", "shop:l:all:z:0", "menu:shop"):
            update = self.update(route)
            await self.handlers.callback(update, None)
            update.callback_query.edit_message_text.assert_awaited_once()
            update.effective_message.reply_text.assert_not_awaited()
        self.assertEqual(snapshot(), before)
        self.assertEqual(self.first.products.return_value + self.second.products.return_value, original)
        self.assertEqual(self.handlers.preferences.language(101), "en")
        self.assertTrue(all(service.task is None for service in self.handlers.restocks.values()))
