"""Formato compacto, caché de mercado y edición de mensajes sin compras."""

import tempfile
import unittest
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from jv_supply.bot import BotHandlers
from jv_supply.catalog_media import CatalogImages
from jv_supply.catalog_service import CatalogService
from jv_supply.catalog_ui import CatalogView, CUSTOM_EMOJI_SUPPORTED
from jv_supply.config import Settings
from jv_supply.db.database import Database
from jv_supply.money import Money
from jv_supply.providers.base import ProviderError, ProviderRateLimited, ProviderRegistry
from jv_supply.providers.live_catalog import LiveSnapshotCatalogProvider
from tests.test_catalog import FakeProvider, example_product, first_card, button_callback
from tests.ui_assertions import legacy_details_callback
from tests.ui_assertions import require_callback


class CompactCatalogTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.database = Database(Path(self.temp.name) / "shop.sqlite3")
        self.database.initialize()
        self.provider = FakeProvider(tuple(replace(example_product(index), emoji="🔥", stock=Decimal(index), sold=Decimal("12")) for index in range(123)))
        self.service = CatalogService(ProviderRegistry((self.provider,)), self.database)
        self.view = CatalogView(self.service)

    async def test_one_button_per_product_with_original_name_price_and_stock(self) -> None:
        listing = await self.view.render("menu:products")
        for index, row in enumerate(listing.markup.inline_keyboard[:10]):
            self.assertEqual(len(row), 1)
            self.assertEqual(row[0].text, f"Producto {index} · 13.00 USD · Stock: {index}")
            self.assertIsNone(row[0].url)
        self.assertIsNone(listing.photo)
        self.assertIsNone(listing.product_ref)

    async def test_navigation_counter_refresh_and_menu_are_inline(self) -> None:
        listing = await self.view.render("catalog:list:2")
        self.assertEqual([button.text for button in listing.markup.inline_keyboard[10]], ["⬅️", "➡️"])
        self.assertEqual((listing.page, listing.pages), (2, 13))
        self.assertFalse(any(button.text == "Actualizar productos" for row in listing.markup.inline_keyboard for button in row))
        self.assertEqual(button_callback(listing, "⬅️ Volver a tienda"), "menu:shop")
        self.assertEqual(button_callback(listing, "Menú principal"), "menu:home")

    async def test_refresh_reuses_cache_instead_of_repeating_requests(self) -> None:
        for callback in ("menu:products", "catalog:list:1", "catalog:refresh:1", "catalog:refresh:0"):
            await self.view.render(callback)
        self.provider.products.assert_awaited_once()

    async def test_selected_product_is_compact_summary_with_sold_without_description(self) -> None:
        selected = await first_card(self.view)
        for value in ("Producto 0", "Precio: 13.00 USD", "Stock: 0", "Vendidos: 12"):
            self.assertIn(value, selected.text)
        self.assertNotIn("Estado:", selected.text)
        self.assertIsNone(selected.photo)
        self.assertIsNone(selected.product_ref)
        self.assertIn("Descripción de prueba", selected.text)
        self.assertIn("<blockquote>", selected.html_text)
        self.assertEqual([button.text for row in selected.markup.inline_keyboard for button in row],
                         ["Comprar ahora", "Volver a productos"])
        self.assertEqual(button_callback(selected, "Volver a productos"), "catalog:list:0")

    async def test_missing_description_keeps_details_and_adds_no_icon(self) -> None:
        self.provider.products.return_value = (replace(example_product(), description="", emoji=None),)
        listing = await self.view.render("menu:products")
        self.assertEqual(listing.markup.inline_keyboard[0][0].text, "Producto 0 · 13.00 USD · Stock: Por confirmar")
        selected = await self.view.render(listing.markup.inline_keyboard[0][0].callback_data)
        detail = await self.view.render(legacy_details_callback(selected))
        self.assertIn("No hay una descripción disponible.", detail.text)
        self.assertNotIn("Vendidos:", selected.text)

    async def test_custom_emoji_requires_explicit_enabled_verified_mapping(self) -> None:
        mapping = {("local-test", "0"): "123456789"}
        ordinary = await CatalogView(self.service, custom_icons=mapping).render("menu:products")
        self.assertIsNone(getattr(ordinary.markup.inline_keyboard[0][0], "icon_custom_emoji_id", None))
        enabled = await CatalogView(self.service, custom_icons=mapping, custom_icons_enabled=True).render("menu:products")
        self.assertEqual(getattr(enabled.markup.inline_keyboard[0][0], "icon_custom_emoji_id", None), "123456789" if CUSTOM_EMOJI_SUPPORTED else None)

    async def test_custom_emoji_compatibility_fallback_does_not_use_images(self) -> None:
        with patch("jv_supply.catalog_ui.CUSTOM_EMOJI_SUPPORTED", False):
            listing = await CatalogView(self.service, custom_icons={("local-test", "0"): "123"}, custom_icons_enabled=True).render("menu:products")
        self.assertEqual(listing.markup.inline_keyboard[0][0].text, "Producto 0 · 13.00 USD · Stock: 0")
        self.assertIsNone(listing.photo)

    async def test_failed_market_update_is_visible_without_inventing_zero_stock(self) -> None:
        self.provider.products.return_value = (replace(example_product(), market_current=False),)
        listing = await self.view.render("menu:products")
        self.assertNotIn("guardados", listing.text)
        self.assertIn("Por confirmar", listing.markup.inline_keyboard[0][0].text)


class LiveCatalogTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.original = tuple(replace(example_product(index), stock=Decimal("1")) for index in range(123))
        self.snapshot = FakeProvider(self.original)
        self.latest = FakeProvider(tuple(replace(product, cost=Money(Decimal("20"), "USD"), stock=Decimal("9"), sold=Decimal("40")) for product in reversed(self.original)))
        self.now = [1000.0]
        self.provider = LiveSnapshotCatalogProvider(self.snapshot, self.latest, clock=lambda: self.now[0])

    async def test_refresh_matches_ids_not_api_order_and_keeps_123_originals(self) -> None:
        products = await self.provider.products()
        self.assertEqual([product.external_id for product in products], [product.external_id for product in self.original])
        self.assertEqual(len(products), 123)
        self.assertTrue(all(product.cost.amount == Decimal("20") and product.stock == Decimal("9") and product.sold == Decimal("40") for product in products))
        self.assertEqual(self.original[0].cost.amount, Decimal("10"))
        self.assertEqual(self.original[0].stock, Decimal("1"))

    async def test_repeated_updates_keep_current_values_without_api_calls(self) -> None:
        first = await self.provider.products()
        second = await self.provider.products()
        self.assertIs(first, second)
        self.latest.products.assert_awaited_once()

    async def test_missing_products_keep_their_position_and_unknown_stock(self) -> None:
        self.latest.products.return_value = (self.original[3],)
        products = await self.provider.products()
        self.assertEqual(len(products), 123)
        self.assertIsNone(products[0].stock)
        self.assertIsNone(products[0].available)
        self.assertFalse(products[0].market_current)
        self.assertTrue(products[3].market_current)

    async def test_network_failure_retains_originals_as_explicitly_unverified(self) -> None:
        self.latest.products.side_effect = ProviderError("No disponible")
        products = await self.provider.products()
        self.assertEqual(len(products), 123)
        self.assertTrue(all(product.market_current is False for product in products))
        self.assertEqual(products[0].stock, Decimal("1"))

    async def test_later_failure_keeps_latest_known_values_not_the_old_snapshot(self) -> None:
        current = await self.latest.products()
        self.latest.products.reset_mock()
        self.latest.products.side_effect = [current, ProviderError("No disponible")]
        await self.provider.products()
        self.now[0] = 1061
        saved = await self.provider.products()
        self.assertEqual(saved[0].cost.amount, Decimal("20"))
        self.assertEqual(saved[0].stock, Decimal("9"))
        self.assertFalse(saved[0].market_current)

    async def test_retry_after_is_respected_even_when_original_data_is_returned(self) -> None:
        self.latest.products.side_effect = [ProviderRateLimited(300), self.original]
        await self.provider.products()
        self.now[0] = 1299
        await self.provider.products()
        self.latest.products.assert_awaited_once()
        self.now[0] = 1300
        await self.provider.products()
        self.assertEqual(self.latest.products.await_count, 2)

    async def test_new_products_do_not_reorder_or_mutate_the_original_extraction(self) -> None:
        self.latest.products.return_value = (example_product(999), *self.original)
        products = await self.provider.products()
        self.assertEqual(len(products), 123)
        self.assertNotIn("999", [product.external_id for product in products])


class CompactMessageTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.database = Database(Path(self.temp.name) / "shop.sqlite3")
        self.database.initialize()
        provider = FakeProvider(tuple(replace(example_product(index), stock=Decimal(3)) for index in range(15)))
        self.handlers = BotHandlers(Settings(), self.database, ProviderRegistry((provider,)))
        self.handlers.catalog_images.get = AsyncMock(side_effect=AssertionError("No debe enviar imágenes grandes"))
        self.message = SimpleNamespace(photo=(), reply_text=AsyncMock(), reply_photo=AsyncMock())
        self.query = SimpleNamespace(data="menu:products", message=self.message, answer=AsyncMock(), edit_message_text=AsyncMock(), edit_message_media=AsyncMock())
        self.update = SimpleNamespace(callback_query=self.query, effective_chat=SimpleNamespace(type="private"),
                                      effective_message=self.message, effective_user=SimpleNamespace(id=123, first_name="Cliente", username=None))

    async def test_list_selection_opens_one_quantity_card_and_command_returns_to_catalog(self) -> None:
        await self.handlers.callback(self.update, None)
        initial = self.query.edit_message_text.call_args.kwargs["reply_markup"]
        self.assertNotIn("⬅️", [button.text for row in initial.inline_keyboard for button in row])
        # También se conservan callbacks de los contadores de mensajes antiguos.
        navigation = (("catalog:list:0", 1), ("➡️", 2), ("catalog:list:1", 2), ("⬅️", 1))
        for label, page in navigation:
            with self.subTest(button=label, page=page):
                markup = self.query.edit_message_text.call_args.kwargs["reply_markup"]
                self.query.data = label if label.startswith("catalog:") else require_callback(markup, text=label)
                await self.handlers.callback(self.update, None)
                current = self.query.edit_message_text.call_args.kwargs["reply_markup"]
                self.assertEqual(self.handlers.preferences.state(123)["all"]["page"], page-1)
                self.assertFalse(any(button.text == f"{page}/2" for row in current.inline_keyboard for button in row))
                self.assertNotIn("⬅️" if page == 1 else "➡️", [button.text for row in current.inline_keyboard for button in row])
        listing = self.query.edit_message_text.call_args.kwargs["reply_markup"]
        self.query.data = listing.inline_keyboard[0][0].callback_data
        await self.handlers.callback(self.update, None)
        selected = self.message.reply_text.call_args
        self.assertTrue(selected.args[0].endswith("Introduce la cantidad que deseas comprar (1–3):"))
        self.assertEqual(selected.kwargs["reply_markup"].to_dict(), {"remove_keyboard": True})
        self.message.reply_text.assert_awaited_once()
        await self.handlers.shop_command(self.update, None)
        self.assertEqual(self.message.reply_text.call_args.kwargs["reply_markup"], listing)
        self.assertEqual(self.message.reply_text.await_count, 2)
        self.assertEqual(self.query.edit_message_text.await_count, len(navigation) + 1)
        self.message.reply_photo.assert_not_awaited()
        self.query.edit_message_media.assert_not_awaited()

    async def test_disabled_purchase_only_answers_callback_and_never_changes_balances(self) -> None:
        self.query.data = "catalog:buy_disabled"
        await self.handlers.callback(self.update, None)
        self.query.answer.assert_awaited_once_with("Las compras y los pagos todavía están desactivados.")
        self.query.edit_message_text.assert_not_awaited()
        with self.database.connect() as connection:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM orders").fetchone()[0], 0)
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM wallet_movements").fetchone()[0], 0)
