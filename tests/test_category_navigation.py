"""Tienda → Categorías → TikTok → Productos, sin saltos implícitos al catálogo general."""

import re
import tempfile
import unittest
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

from jv_supply.bot import BotHandlers
from jv_supply.config import Settings
from jv_supply.db.database import Database
from jv_supply.money import Money
from jv_supply.preferences import UserPreferences
from jv_supply.product_categories import CATEGORIES, category_for
from jv_supply.providers.base import ProviderRegistry
from jv_supply.providers.cache import CachedProvider
from jv_supply.store_ui import StoreView
from jv_supply.telegram_ui import main_menu
from tests.test_catalog import FakeProvider
from tests.test_restock_store import verified
from tests.ui_assertions import require_callback
from tests.ui_assertions import legacy_details_callback


ORIGINAL = "Descripción ORIGINAL MiXeD™.\nInstrucciones:\n1. Abrir https://example.test/TikTok?Original=YES\nGarantía: 7 días."


def buttons(screen):
    return [value for row in screen.markup.inline_keyboard for value in row]


def products(screen):
    return [value for value in buttons(screen) if value.callback_data.startswith("shop:p:")]


class CategoryNavigationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.database = Database(Path(self.temp.name) / "category-navigation.sqlite3")
        self.database.initialize()
        self.now = [1000.0]
        first = (replace(verified(0, "3"), name="TikTok MiXeD™ 🧩 / 30 DÍAS", description=ORIGINAL),
                 replace(verified(1, "0"), name="TikTok ORIGINAL / 90d", description=ORIGINAL))
        first += tuple(replace(verified(100+index, "3"), name=f"ChatGPT ORIGINAL {index}") for index in range(12))
        second = (replace(verified(0, "5"), name="TikTok Coupon / Élite", description=ORIGINAL),
                  replace(verified(1, None), name="TikTok Plus / 1M", description=ORIGINAL))
        second += tuple(replace(verified(100+index, "3"), name=f"Netflix ORIGINAL {index}") for index in range(12))
        self.first, self.second = FakeProvider(first), FakeProvider(tuple(replace(p, cost=Money(Decimal(8), "USD")) for p in second))
        self.first.provider_id, self.second.provider_id = "canboso", "bite_store"
        registry = ProviderRegistry(tuple(CachedProvider(provider, clock=lambda: self.now[0]) for provider in (self.first, self.second)))
        self.handlers = BotHandlers(Settings(), self.database, registry)
        self.handlers.users.register(101, "Cliente simulado", None)
        self.store = self.handlers.storefront
        self.message = SimpleNamespace(photo=(), reply_text=AsyncMock(), reply_photo=AsyncMock())
        self.query = SimpleNamespace(data="menu:shop", message=self.message, answer=AsyncMock(), edit_message_text=AsyncMock())
        self.update = SimpleNamespace(callback_query=self.query, effective_message=self.message,
                                      effective_chat=SimpleNamespace(type="private", id=101),
                                      effective_user=SimpleNamespace(id=101, first_name="Cliente simulado", username=None))

    async def render(self, route, language="es"):
        return await self.store.render(route, 101, language)

    async def click(self, route):
        self.query.data = route
        before = self.query.edit_message_text.await_count
        await self.handlers.callback(self.update, None)
        self.assertEqual(self.query.edit_message_text.await_count, before+1)
        self.message.reply_text.assert_not_awaited()
        self.message.reply_photo.assert_not_awaited()
        return self.query.edit_message_text.call_args.kwargs

    def long_category(self):
        current = tuple(replace(verified(200+index, "0" if index % 3 == 0 else "3"),
                                name=f"TikTok MiXeD™ {index} / 30 DÍAS", description=ORIGINAL) for index in range(36))
        self.first.products.return_value = current + self.first.products.return_value[2:]

    async def category_items(self):
        items, failed = await self.handlers.catalog.service.items()
        self.assertFalse(failed)
        return tuple(item for item in items if category_for(item.product) == "tiktok")

    def assert_scoped(self, screen):
        for value in buttons(screen):
            route = value.callback_data
            self.assertNotIn(":all:", route)
            self.assertNotIn(route, ("shop:all", "shop:classic", "menu:products"))
            self.assertFalse(route.startswith("catalog:"), route)
            self.assertNotIn(value.text, ("Vista clásica", "Classic view", "Ver todos los productos", "View all products"))
            if route.startswith(("shop:p:", "shop:d:", "shop:q:", "shop:r:", "shop:pay:")):
                self.assertEqual(route.split(":")[3], "tiktok")
            elif route.startswith("shop:l:"):
                self.assertEqual(route.split(":")[2], "tiktok")

    async def test_store_entry_offers_two_explicit_choices_in_both_languages_without_fetching_inventory(self):
        for language, category_label in (("es", "Categorías"), ("en", "Categories")):
            screen = await self.render("menu:shop", language)
            values = buttons(screen)
            category_buttons = [value for value in values if value.callback_data.startswith("shop:c:")]
            self.assertEqual(category_buttons, [])
            self.assertEqual([value.callback_data for value in values[-2:]], ["shop:categories", "menu:home"])
            self.assertEqual(values[-2].text, category_label)
            self.assertEqual(screen.page,0)
            self.assertTrue(products(screen))
        self.first.products.assert_awaited_once()
        self.second.products.assert_awaited_once()

    async def test_exact_tienda_categories_tiktok_four_products_back_to_categories_route_in_both_languages(self):
        for language, back in (("es", "⬅️ Volver a categorías"), ("en", "⬅️ Back to categories")):
            self.handlers.preferences.set_language(101, language)
            entry = await self.click(require_callback(main_menu(language), callback_prefix="menu:shop"))
            grid = await self.click(require_callback(entry["reply_markup"], callback_prefix="shop:categories"))
            listing = await self.click(require_callback(grid["reply_markup"], text="TikTok"))
            values = [value for row in listing["reply_markup"].inline_keyboard for value in row if value.callback_data.startswith("shop:p:")]
            expected = tuple(item for item in await self.category_items() if item.product.stock is not None and item.product.stock>0)
            self.assertEqual(len(values), 2)
            self.assertEqual([value.callback_data.split(":")[2] for value in values], [item.key for item in expected])
            self.assertTrue(all(value.text.startswith(item.product.name + " · ") for value, item in zip(values, expected)))
            restored = await self.click(require_callback(listing["reply_markup"], text=back))
            self.assertEqual(restored, grid)

    async def test_every_category_control_keeps_scope_or_returns_to_categories_and_never_opens_general_list(self):
        listing = await self.render("shop:c:tiktok")
        self.assert_scoped(listing)
        for value in buttons(listing):
            if value.callback_data == "menu:home" or value.callback_data.startswith("shop:cats:"):
                continue
            target = await self.render(value.callback_data)
            self.assert_scoped(target)
            if value.callback_data.startswith("shop:p:"):
                detail = await self.render(legacy_details_callback(target))
                self.assert_scoped(detail)
                restored = await self.render(require_callback(detail.markup, text="⬅️ Volver a ficha"))
                self.assertEqual(restored, target)
                self.assert_scoped(await self.render(require_callback(restored.markup, text="Volver a productos")))

    async def test_explicit_view_all_opens_complete_ordered_catalog_with_all_filter_and_dynamic_pagination(self):
        await self.render("shop:l:all:z:1")
        entry = await self.render("menu:shop")
        listing = entry
        items, _ = await self.handlers.catalog.service.items()
        items = tuple(item for item in items if item.product.market_current is True and item.product.stock is not None and item.product.stock>0)
        self.assertEqual((listing.page, listing.total), (0, len(items)))
        self.assertIn("▸ ✅ Disponibles", [value.text for value in buttons(listing)])
        found = []
        for page in range(listing.pages):
            screen = await self.render(f"shop:l:all:s:{page}")
            found.extend(value.callback_data.split(":")[2] for value in products(screen))
            self.assertEqual(len(products(screen)), min(10, len(items)-page*10))
        self.assertEqual(found, [item.key for item in items])

    async def test_general_filters_remain_functional_and_unknown_stock_is_not_exhausted(self):
        items, _ = await self.handlers.catalog.service.items()
        for mode in ("s", "z", "s", "z", "s"):
            expected = tuple(item for item in items if item.product.market_current is True and item.product.stock is not None and
                             (item.product.stock > 0 if mode == "s" else item.product.stock == 0))
            screen = await self.render(f"shop:l:all:{mode}:0")
            self.assertEqual(screen.total, len(expected))
            self.assertEqual(screen.page, 0)
            self.assertEqual(sum(value.text.startswith("▸ ") for value in buttons(screen)), 1)
            self.assertTrue(all(any(value.callback_data == f"shop:l:all:{target}:0" for value in buttons(screen)) for target in ("s", "z")))
            found = []
            for page in range(screen.pages):
                found.extend(value.callback_data.split(":")[2] for value in products(await self.render(f"shop:l:all:{mode}:{page}")))
            self.assertEqual(found, [item.key for item in expected])

    async def test_single_page_category_and_single_page_global_filter_have_no_inactive_arrows(self):
        for route in ("shop:c:tiktok", "shop:l:all:z:0"):
            screen = await self.render(route)
            self.assertEqual(screen.pages, 1)
            self.assertFalse(any(value.text in ("⬅️", "➡️") for value in buttons(screen)))
            self.assertFalse(any(value.text == "1/1" for value in buttons(screen)))
            self.assertEqual(await self.render(route), screen)

    async def test_multiple_category_pages_hide_boundary_arrows_and_keep_all_products_in_original_order(self):
        self.long_category()
        expected = tuple(item for item in await self.category_items() if item.product.stock is not None and item.product.stock>0)
        found = []
        for page in range(3):
            screen = await self.render(f"shop:l:tiktok:s:{page}")
            self.assert_scoped(screen)
            self.assertEqual((screen.page, screen.pages, screen.total), (page, 3, len(expected)))
            arrows = {value.text for value in buttons(screen) if value.text in ("⬅️", "➡️")}
            self.assertEqual(arrows, {"➡️"} if page == 0 else {"⬅️"} if page == 2 else {"⬅️", "➡️"})
            found.extend(value.callback_data.split(":")[2] for value in products(screen))
        self.assertEqual(found, [item.key for item in expected])

    async def test_category_filtered_second_page_survives_card_details_and_back(self):
        self.long_category()
        listing = await self.render("shop:l:tiktok:s:1")
        self.assertGreater(listing.total, 10)
        card = await self.render(products(listing)[0].callback_data)
        detail = await self.render(legacy_details_callback(card))
        self.assertEqual([value.text for value in buttons(detail)], ["⬅️ Volver a ficha"])
        restored = await self.render(require_callback(detail.markup, text="⬅️ Volver a ficha"))
        self.assertEqual(restored, card)
        route = require_callback(restored.markup, text="Volver a productos")
        self.assertEqual(route, "shop:l:tiktok:s:1")
        self.assertEqual(await self.render(route), listing)

    async def test_back_to_categories_preserves_grid_page_and_store_entry_resumes_it(self):
        self.first.products.return_value = tuple(replace(verified(1000+index, "3"), name=label + " ORIGINAL")
                                                 for index, (_, label, _) in enumerate(CATEGORIES))
        first = await self.render("shop:cats:0")
        self.assertEqual((first.page,first.pages), (0,1))
        self.assertNotIn("⬅️", [value.text for value in buttons(first)])
        self.assertNotIn("➡️", [value.text for value in buttons(first)])
        self.assertEqual(await self.render("shop:cats:999"), first)
        grid = await self.render("shop:cats:1")
        listing = await self.render(require_callback(grid.markup, text="TikTok"))
        route = require_callback(listing.markup, text="⬅️ Volver a categorías")
        self.assertEqual(route, "shop:cats:0")
        self.assertEqual(await self.render(route), grid)
        entry = await self.render("shop:categories")
        self.assertEqual(entry, grid)

    async def test_category_filter_and_page_survive_reentry_and_restart_without_touching_other_context(self):
        self.long_category()
        for language in ("es", "en"):
            self.handlers.preferences.set_language(101, language)
            for mode in ("s", "z"):
                with self.subTest(language=language, mode=mode):
                    await self.render("shop:l:all:z:0", language)
                    listing = await self.render(f"shop:l:tiktok:{mode}:1", language)
                    self.assertEqual(listing.page, 1)
                    card_route = products(listing)[0].callback_data
                    state = self.handlers.preferences.state(101)
                    self.assertEqual(state["tiktok"], {"filter": mode, "page": 1})
                    self.assertEqual(state["all"], {"filter": "z", "page": 0})
                    grid = await self.render("shop:categories", language)

                    # Recrear la vista no borra el estado ni invalida los regresos guardados.
                    reopened = StoreView(self.handlers.catalog.service, UserPreferences(Database(self.database.path)))
                    self.assertEqual(reopened.preferences.state(101), state)
                    self.assertEqual(reopened.preferences.language(101), language)
                    card = await reopened.render(card_route, 101, language)
                    detail = await reopened.render(legacy_details_callback(card), 101, language)
                    back_card = "⬅️ Volver a ficha" if language == "es" else "⬅️ Back to product"
                    restored = await reopened.render(require_callback(detail.markup, text=back_card), 101, language)
                    self.assertEqual(restored, card)
                    back_list = "Volver a productos" if language == "es" else "Back to products"
                    route = require_callback(restored.markup, text=back_list)
                    self.assertEqual(route, f"shop:l:tiktok:{mode}:1")
                    self.assertEqual(await reopened.render(route, 101, language), listing)
                    self.assertEqual(reopened.preferences.state(101), state)

                    # Elegir TikTok de nuevo es una entrada nueva, siempre en Disponibles 0.
                    fresh = await reopened.render(require_callback(grid.markup, text="TikTok"), 101, language)
                    expected = await self.render("shop:l:tiktok:s:0", language)
                    self.assertEqual(fresh, expected)
                    self.assertEqual(reopened.preferences.state(101),
                                     {**state, "tiktok": {"filter": "s", "page": 0}})

    async def test_disappeared_category_and_old_product_button_never_fall_back_to_all_products(self):
        listing = await self.render("shop:c:tiktok")
        old = products(listing)[0].callback_data
        self.first.products.return_value = self.first.products.return_value[2:]
        self.second.products.return_value = self.second.products.return_value[2:]
        self.now[0] += 61
        empty = await self.render("shop:c:tiktok")
        self.assertEqual(empty.total, 0)
        self.assertEqual(products(empty), [])
        self.assert_scoped(empty)
        missing = await self.render(old)
        self.assertIn("ya no está disponible", missing.text)
        self.assertEqual(require_callback(missing.markup, text="⬅️ Volver a productos"), "shop:l:tiktok:s:0")
        self.assert_scoped(missing)

    async def test_old_classic_button_opens_choice_screen_instead_of_accidentally_leaving_category_for_all(self):
        await self.render("shop:c:tiktok")
        state = self.handlers.preferences.state(101)
        for language in ("es", "en"):
            old = await self.render("shop:classic", language)
            self.assertEqual(old, await self.render("menu:shop", language))
            self.assertTrue(products(old))
        self.assertEqual(self.handlers.preferences.state(101)["tiktok"], state["tiktok"])
        self.assertEqual(self.handlers.preferences.state(101)["all"], {"filter":"s","page":0})

    async def test_general_totals_follow_later_growth_and_removals_without_fixed_inventory_counts(self):
        original = self.first.products.return_value
        for current in (original, original + (replace(verified(999, "4"), name="Spotify ORIGINAL nuevo"),), original[:3]):
            self.first.products.return_value = current
            self.now[0] += 61
            screen = await self.render("shop:all")
            expected = sum(p.market_current is True and p.stock is not None and p.stock>0 for p in current+self.second.products.return_value)
            self.assertEqual((screen.total, screen.pages, screen.page), (expected, (expected+9)//10, 0))

    async def test_same_original_ids_resolve_independently_and_existing_colors_and_descriptions_are_preserved(self):
        listing = await self.render("shop:c:tiktok")
        items = {item.key: item for item in await self.category_items()}
        keys = [value.callback_data.split(":")[2] for value in products(listing)]
        self.assertEqual(len(set(keys)), 2)
        self.assertEqual([value.style for value in products(listing)], ["success", "success"])
        for value in products(listing):
            item = items[value.callback_data.split(":")[2]]
            card = await self.render(value.callback_data)
            self.assertTrue(card.text.startswith(item.product.name + "\n\n"))
            self.assertIn("13.00 USD" if item.provider_id == "canboso" else "10.40 USD", card.text)
            detail = await self.render(legacy_details_callback(card))
            self.assertEqual(re.sub(r"\s", "", detail.text[len(item.product.name+"\n\n"):]), re.sub(r"\s", "", ORIGINAL))
            self.assertEqual(item.product.description, ORIGINAL)

    async def test_navigation_does_not_change_commercial_data_restock_state_or_language(self):
        tables = ("products", "orders", "wallet_movements", "restock_inventory", "restock_events", "restock_batches", "notification_deliveries", "operational_chats")
        def snapshot():
            with self.database.connect() as connection:
                return {table: [tuple(row) for row in connection.execute(f"SELECT * FROM {table} ORDER BY rowid").fetchall()] for table in tables}
        before = snapshot()
        originals = self.first.products.return_value + self.second.products.return_value
        self.handlers.preferences.set_language(101, "en")
        for route in ("menu:shop", "shop:categories", "shop:c:tiktok", "shop:cats:0", "menu:shop", "shop:all", "shop:l:all:s:1"):
            await self.click(route)
        self.assertEqual(snapshot(), before)
        self.assertEqual(self.first.products.return_value + self.second.products.return_value, originals)
        self.assertEqual(self.handlers.preferences.language(101), "en")
        self.assertTrue(all(service.task is None for service in self.handlers.restocks.values()))
