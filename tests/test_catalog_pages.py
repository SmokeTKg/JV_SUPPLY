"""Lista de diez productos, selección y retorno a la página original."""

import tempfile
import unittest
from dataclasses import replace
from decimal import Decimal
from pathlib import Path

from jv_supply.catalog_service import CatalogService
from jv_supply.catalog_ui import CatalogView, text_size
from jv_supply.db.database import Database
from jv_supply.providers.base import ProviderRegistry
from tests.test_catalog import FakeProvider, example_product
from tests.ui_assertions import require_button, legacy_details_callback


class CatalogPageTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.database = Database(Path(self.temp.name) / "shop.sqlite3")
        self.database.initialize()
        self.provider = FakeProvider(tuple(replace(example_product(index), stock=Decimal(index)) for index in range(123)))
        self.view = CatalogView(CatalogService(ProviderRegistry((self.provider,)), self.database))

    def selections(self, screen):
        return [button for row in screen.markup.inline_keyboard for button in row if button.callback_data.startswith("catalog:show:")]

    def button(self, screen, label: str):
        return require_button(screen.markup, text=label)

    async def test_first_page_contains_ten_names_prices_and_stocks_in_order(self) -> None:
        screen = await self.view.render("menu:products")
        self.assertEqual(screen.text, "JV Supply | Productos\n\nSelecciona un producto para ver sus detalles.")
        self.assertEqual((screen.page, screen.pages, screen.total), (0, 13, 123))
        self.assertIsNone(screen.photo)
        self.assertEqual(len(self.selections(screen)), 10)
        for index, button in enumerate(self.selections(screen)):
            self.assertIn(f"Producto {index} ·", button.text)
            self.assertIn("13.00 USD", button.text)
            self.assertIn(f"Stock: {index}", button.text)
        self.assertNotIn("13.00 USD", screen.text)

    async def test_previous_next_preserve_page_boundaries(self) -> None:
        first = await self.view.render("menu:products")
        second = await self.view.render(self.button(first, "➡️").callback_data)
        self.assertEqual((second.page, second.pages), (1, 13))
        self.assertFalse(any(button.text == "2/13" for row in second.markup.inline_keyboard for button in row))
        self.assertIn("Producto 10 ·", self.selections(second)[0].text)
        previous = await self.view.render(self.button(second, "⬅️").callback_data)
        self.assertEqual(first.text, previous.text)

    async def test_last_page_has_three_products_without_empty_buttons(self) -> None:
        screen = await self.view.render("catalog:list:12")
        self.assertEqual(len(self.selections(screen)), 3)
        self.assertIn("Producto 122 ·", self.selections(screen)[-1].text)
        self.assertFalse(any(button.text == "➡️" for row in screen.markup.inline_keyboard for button in row))
        self.assertEqual((screen.page, screen.pages), (12, 13))
        self.assertFalse(any(button.text == "13/13" for row in screen.markup.inline_keyboard for button in row))

    async def test_selection_and_details_keep_original_page(self) -> None:
        listing = await self.view.render("catalog:list:6")
        card = await self.view.render(self.selections(listing)[4].callback_data)
        self.assertEqual((card.position, card.total), (65, 123))
        self.assertIn("Descripción de prueba", card.text)
        self.assertIn("<blockquote>", card.html_text)
        detail = await self.view.render(legacy_details_callback(card))
        self.assertIn("Descripción de prueba", detail.text)
        card_again = await self.view.render(self.button(detail, "⬅️ Volver a ficha").callback_data)
        self.assertEqual([len(row) for row in detail.markup.inline_keyboard], [1])
        for removed in ("Descripción", "Enlaces", "Anterior detalle", "Siguiente detalle", "1/1", "Explorar tienda"):
            with self.subTest(removed=removed):
                with self.assertRaises(AssertionError) as missing:
                    self.button(detail, removed)
                self.assertIn(repr(removed), str(missing.exception))
                self.assertIn("⬅️ Volver a ficha", str(missing.exception))
                self.assertIn("Botones disponibles", str(missing.exception))
        with self.assertRaises(AssertionError) as missing_prefix:
            require_button(detail.markup, callback_prefix="catalog:missing:")
        self.assertIn("catalog:missing:", str(missing_prefix.exception))
        restored = await self.view.render(self.button(card_again, "Volver a productos").callback_data)
        self.assertEqual(restored.text, listing.text)
        self.assertEqual(self.button(card_again, "Volver a productos").callback_data, "catalog:list:6")

    async def test_client_page_is_encoded_in_callback_without_shared_global_state(self) -> None:
        page_one = await self.view.render("catalog:list:1")
        page_four = await self.view.render("catalog:list:4")
        card_one = await self.view.render(self.selections(page_one)[0].callback_data)
        card_four = await self.view.render(self.selections(page_four)[0].callback_data)
        self.assertEqual(self.button(card_one, "Volver a productos").callback_data, "catalog:list:1")
        self.assertEqual(self.button(card_four, "Volver a productos").callback_data, "catalog:list:4")

    async def test_pages_and_details_use_provider_cache(self) -> None:
        for page in range(13):
            screen = await self.view.render(f"catalog:list:{page}")
            await self.view.render(self.selections(screen)[0].callback_data)
        self.provider.products.assert_awaited_once()

    async def test_invalid_callbacks_do_not_crash_or_open_another_product(self) -> None:
        for callback in ("catalog:list:-1", "catalog:list:99999999", "catalog:list:13", "catalog:show:removed:1"):
            with self.subTest(callback=callback):
                screen = await self.view.render(callback)
                self.assertIsNone(screen.product_ref)
                self.assertEqual(screen.markup.inline_keyboard[-1][0].callback_data, "menu:home")

    async def test_long_names_fit_telegram_without_altering_original_product(self) -> None:
        original = replace(example_product(), name="🧩" * 256)
        self.provider.products.return_value = tuple(replace(original, external_id=str(index)) for index in range(10))
        listing = await self.view.render("menu:products")
        self.assertLessEqual(text_size(listing.text), 4096)
        card = await self.view.render(self.selections(listing)[0].callback_data)
        self.assertIn(original.name, card.text)
        for row in card.markup.inline_keyboard:
            for button in row:
                self.assertLessEqual(len(button.callback_data.encode()), 64)
