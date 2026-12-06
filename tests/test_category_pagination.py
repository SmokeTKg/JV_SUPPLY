"""Compatibilidad de índices antiguos: ahora todas las categorías van juntas."""

import tempfile
import unittest
from collections import OrderedDict
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from jv_supply.bot import BotHandlers
from jv_supply.config import Settings
from jv_supply.db.database import Database
from jv_supply.product_categories import CATEGORIES, LABELS as CATEGORY_LABELS, grouped
from jv_supply.providers.base import ProviderRegistry
from jv_supply.store_ui import category_pagination_rows
from tests.test_catalog import FakeProvider
from tests.test_restock_store import verified
from tests.ui_assertions import require_callback


TEXTS = {
    "es": ("Siguiente página ➡️ · 1/2", "⬅️ Página anterior · 2/2"),
    "en": ("Next page ➡️ · 1/2", "⬅️ Previous page · 2/2"),
}


def nav_rows(screen):
    return [row for row in screen.markup.inline_keyboard if any(value.callback_data.startswith("shop:cats:") for value in row)]


class CategoryPaginationRowsTests(unittest.TestCase):
    def test_single_page_has_no_pagination_in_either_language(self):
        for language in TEXTS:
            self.assertEqual(category_pagination_rows(0, 1, language), [])

    def test_two_pages_first_page_has_one_wide_next_button_with_exact_text_and_callback(self):
        for language in TEXTS:
            self.assertEqual(category_pagination_rows(0, 2, language), [])

    def test_two_pages_last_page_has_one_wide_previous_button_with_exact_text_and_callback(self):
        for language in TEXTS:
            self.assertEqual(category_pagination_rows(1, 2, language), [])

    def test_three_or_more_pages_have_only_usable_arrows_and_functional_counter_in_one_row(self):
        for language in TEXTS:
            for pages in (3, 4, 7):
                for page in range(pages):
                    with self.subTest(language=language, pages=pages, page=page):
                        self.assertEqual(category_pagination_rows(page, pages, language), [])


class CategoryPaginationIntegrationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.database = Database(Path(self.temp.name) / "category-pages.sqlite3")
        self.database.initialize()
        self.provider = FakeProvider(tuple(replace(verified(1000+index, "3"), name=label + " ORIGINAL") for index, (_, label, _) in enumerate(CATEGORIES[:24])))
        self.provider.provider_id = "canboso"
        self.handlers = BotHandlers(Settings(), self.database, ProviderRegistry((self.provider,)))
        self.handlers.users.register(101, "Cliente simulado", None)

    async def render(self, route, language="es"):
        return await self.handlers.storefront.render(route, 101, language)

    def update(self):
        message = SimpleNamespace(photo=(), reply_text=AsyncMock(), reply_photo=AsyncMock())
        query = SimpleNamespace(data="shop:cats:0", message=message, answer=AsyncMock(), edit_message_text=AsyncMock())
        return SimpleNamespace(callback_query=query, effective_message=message, effective_chat=SimpleNamespace(id=101, type="private"),
                               effective_user=SimpleNamespace(id=101, first_name="Cliente simulado", username=None))

    def assert_footer(self, screen, language):
        label = "⬅️ Volver a productos" if language == "es" else "⬅️ Back to products"
        home = "Menú principal" if language == "es" else "Main menu"
        self.assertEqual([(value.text, value.callback_data) for value in screen.markup.inline_keyboard[-1]],
                         [(label, "shop:l:all:s:0"), (home, "menu:home")])
        self.assertEqual([value.style for value in screen.markup.inline_keyboard[-1]], [None, None])

    async def test_two_page_grid_preserves_category_names_order_and_exactly_one_navigation_button_above_footer(self):
        items, failed = await self.handlers.catalog.service.items()
        self.assertFalse(failed)
        expected = list(grouped(items))
        self.assertGreater(len(expected), 16)
        for language, texts in TEXTS.items():
            for page in (0, 1):
                screen = await self.render(f"shop:cats:{page}", language)
                self.assertEqual((screen.page, screen.pages), (0, 1))
                self.assertEqual(nav_rows(screen), [])
                self.assert_footer(screen, language)
                category_buttons = [value for row in screen.markup.inline_keyboard for value in row if value.callback_data.startswith("shop:c:")]
                self.assertEqual([value.text for value in category_buttons], [CATEGORY_LABELS[key] for key in expected])
                self.assertEqual([value.callback_data[7:] for value in category_buttons], expected)
                self.assertTrue(all(value.style == "primary" for value in category_buttons))
                self.assertTrue(all(value.text and len(value.callback_data.encode()) <= 64 for value in category_buttons))

    async def test_single_page_grid_has_only_categories_and_store_menu_footer_with_no_hidden_page_controls(self):
        self.provider.products.return_value = (replace(verified(0, "3"), name="TikTok ORIGINAL"),)
        for language in TEXTS:
            screen = await self.render("shop:cats:0", language)
            self.assertEqual((screen.page, screen.pages, screen.total), (0, 1, 1))
            self.assertEqual(nav_rows(screen), [])
            self.assertEqual(len(screen.markup.inline_keyboard), 2)
            self.assertEqual(screen.markup.inline_keyboard[0][0].callback_data, "shop:c:tiktok")
            self.assert_footer(screen, language)

    async def test_wide_button_callbacks_edit_same_message_and_keep_grid_origin_when_returning_from_a_category(self):
        for language, texts in TEXTS.items():
            self.handlers.preferences.set_language(101, language)
            self.handlers.preferences.remember(101, "_grid", 1)
            update = self.update()
            for route, page in (("shop:cats:0", 0), ("shop:cats:1", 1), ("shop:cats:0", 0)):
                update.callback_query.data = route
                await self.handlers.callback(update, None)
                sent = update.callback_query.edit_message_text.call_args.kwargs
                self.assertFalse(any(value.callback_data.startswith("shop:cats:") for row in sent["reply_markup"].inline_keyboard for value in row))
                self.assertEqual(self.handlers.preferences.state(101)["_grid"], 1)
            grid = sent
            update.callback_query.data = require_callback(grid["reply_markup"], callback_prefix="shop:c:")
            await self.handlers.callback(update, None)
            listing = update.callback_query.edit_message_text.call_args.kwargs
            back = "⬅️ Volver a categorías" if language == "es" else "⬅️ Back to categories"
            update.callback_query.data = require_callback(listing["reply_markup"], text=back)
            self.assertEqual(update.callback_query.data, "shop:cats:0")
            await self.handlers.callback(update, None)
            self.assertEqual(update.callback_query.edit_message_text.call_args.kwargs, grid)
            self.assertEqual(update.callback_query.edit_message_text.await_count, 5)
            update.effective_message.reply_text.assert_not_awaited()
            update.effective_message.reply_photo.assert_not_awaited()

    async def test_future_three_page_grid_uses_existing_callbacks_without_changing_category_order(self):
        # Catálogo exclusivamente simulado para ejercer una futura tercera página.
        self.provider.products.return_value = tuple(replace(verified(index, "3"), name=f"Simulado {index}") for index in range(35))
        items, _ = await self.handlers.catalog.service.items()
        groups = OrderedDict((f"cat{index}", (item,)) for index, item in enumerate(items))
        labels = {key: f"Categoría simulada {index}" for index, key in enumerate(groups)}
        with patch("jv_supply.store_ui.grouped", return_value=groups), patch("jv_supply.store_ui.LABELS", labels):
            for language in TEXTS:
                for page in range(3):
                    screen = await self.render(f"shop:cats:{page}", language)
                    self.assertEqual((screen.page, screen.pages), (0, 1))
                    self.assertEqual(nav_rows(screen), [])
                    self.assert_footer(screen, language)
                    found = [value.callback_data[7:] for row in screen.markup.inline_keyboard for value in row if value.callback_data.startswith("shop:c:")]
                    self.assertEqual(found, list(groups))
                    self.assertEqual(await self.render("shop:categories", language), screen)

    async def test_old_or_invalid_grid_pages_clamp_safely_to_one_usable_wide_navigation_button(self):
        for language, texts in TEXTS.items():
            for route, page in (("shop:cats:999", 1), ("shop:cats:invalid", 0), ("shop:cats:-1", 0)):
                screen = await self.render(route, language)
                self.assertEqual((screen.page, screen.pages), (0, 1))
                self.assertEqual(nav_rows(screen), [])
                self.assertEqual(screen, await self.render("shop:categories", language))
