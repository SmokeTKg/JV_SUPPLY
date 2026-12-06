"""Navegación y envío de fichas sin conexiones a Telegram ni proveedores."""

import tempfile
import re
import unittest
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx
from telegram import InputFile
from telegram.error import BadRequest, TimedOut

from jv_supply.catalog_delivery import show_catalog, show_text
from jv_supply.catalog_media import CatalogImage, CatalogImages, product_photo
from jv_supply.catalog_service import CatalogService
from jv_supply.catalog_ui import CatalogScreen, CatalogView, text_size
from jv_supply.db.database import Database
from jv_supply.money import Money
from jv_supply.providers.base import ProviderRegistry
from jv_supply.telegram_ui import back_menu
from tests.test_catalog import FakeProvider, example_product, first_card, button_callback
from tests.ui_assertions import legacy_details_callback


class CardTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.database = Database(Path(self.temp.name) / "test.sqlite3")
        self.database.initialize()

    def view(self, products: tuple) -> CatalogView:
        self.provider = FakeProvider(products)
        return CatalogView(CatalogService(ProviderRegistry((self.provider,)), self.database))

    async def test_no_sorting_filtering_or_availability_changes(self) -> None:
        products = (
            replace(example_product(7, "Z"), name="Nombre Z original", available=False, stock=Decimal("0")),
            replace(example_product(2, "A"), name="Nombre A original", available=None),
            replace(example_product(9, "M"), name="Nombre M original", available=True),
        )
        view = self.view(products)
        listing = await view.render("menu:products")
        selections = [button for row in listing.markup.inline_keyboard for button in row if button.callback_data.startswith("catalog:show:")]
        for index, product in enumerate(products):
            screen = await view.render(selections[index].callback_data)
            self.assertIn(product.name, screen.text)
            self.assertEqual((screen.position, screen.total), (index+1, 3))
            if index == 0:
                self.assertIn("Stock: 0", screen.text)
            if index == 1:
                self.assertIn("Stock: Por confirmar", screen.text)
        self.provider.products.assert_awaited_once()

    async def test_currency_and_final_price_formats_are_preserved(self) -> None:
        for currency, expected in (("USD", "13.00 USD"), ("VND", "13 VND"), ("KWD", "13.000 KWD")):
            with self.subTest(currency=currency):
                product = replace(example_product(), cost=Money(Decimal("10"), currency))
                view = self.view((product,))
                listing = await view.render("menu:products")
                selection = listing.markup.inline_keyboard[0][0]
                self.assertIn(expected, selection.text)
                self.assertNotIn(expected, listing.text)
                screen = await view.render(selection.callback_data)
                self.assertIn(f"Precio: {expected}", screen.text)
                detail = await view.render(legacy_details_callback(screen))
                self.assertIn("Descripción de prueba", detail.text)
                self.assertNotIn("Precio:", detail.text)

    async def test_missing_logo_leaves_card_without_image(self) -> None:
        screen = await first_card(self.view((example_product(),)))
        self.assertIsNone(screen.photo)
        self.assertEqual([button.text for row in screen.markup.inline_keyboard for button in row],
                         ["Comprar ahora", "Volver a productos"])

    async def test_caption_limit_and_full_unicode_details(self) -> None:
        description = "Información original 🧩 " * 120
        product = replace(example_product(), name="🧩" * 256, description=description)
        view = self.view((product,))
        screen = await first_card(view)
        self.assertLessEqual(text_size(screen.text), 4096)
        self.assertIn(product.name, screen.text)
        self.assertIn("13.00 USD", screen.text)
        callback = legacy_details_callback(screen)
        fragments = []
        while callback:
            detail = await view.render(callback)
            self.assertLessEqual(text_size(detail.text), 4096)
            fragments.append(detail.text[len(product.name + "\n\n"):])
            callback = next((button.callback_data for row in detail.markup.inline_keyboard for button in row
                             if button.text == "Siguiente detalle"), None)
        self.assertEqual(re.sub(r"\s", "", "".join(fragments)), re.sub(r"\s", "", description))
        self.assertEqual([len(row) for row in detail.markup.inline_keyboard], [1])

    async def test_warranty_is_not_invented_and_explicit_description_is_preserved(self) -> None:
        screen = await self.view((example_product(),)).render("menu:products")
        self.assertNotIn("garantía", screen.text.lower())
        product = replace(example_product(), description="Garantía: 7 días, según proveedor.")
        view = self.view((product,))
        screen = await first_card(view)
        self.assertIn(product.description, screen.text)
        self.assertIn("<blockquote>", screen.html_text)
        detail = await view.render(legacy_details_callback(screen))
        self.assertIn(product.description, detail.text)

    async def test_invalid_detail_page_and_expired_product_are_safe(self) -> None:
        view = self.view((example_product(),))
        screen = await first_card(view)
        callback = legacy_details_callback(screen)
        old_section = await view.render(callback[:-1] + "999999")
        self.assertIn("Descripción de prueba", old_section.text)
        self.assertEqual([row[0].text for row in old_section.markup.inline_keyboard], ["⬅️ Volver a ficha"])
        for invalid in (callback[:-1] + "9999999", callback[:-1] + "-1", "catalog:show:expired"):
            result = await view.render(invalid)
            self.assertIsNone(result.photo)
            self.assertEqual(result.markup.inline_keyboard[-1][0].callback_data, "menu:home")


class ImageTests(unittest.TestCase):
    def test_protocol_relative_and_root_relative_images(self) -> None:
        self.assertEqual(product_photo("//cdn.example.test/photo.png", "canboso"), "https://cdn.example.test/photo.png")
        self.assertEqual(product_photo("images/logo.png", "canboso"), "https://canboso.com/images/logo.png")

    def test_only_explicit_product_image_urls_are_resolved(self) -> None:
        url = "https://images.example.test/original.png"
        self.assertEqual(product_photo(url, "canboso"), url)
        self.assertEqual(product_photo("/uploads/original.png", "canboso"), "https://canboso.com/uploads/original.png")
        for invalid in (None, "", "file:///private.env", "javascript:alert(1)", "http://127.0.0.1/logo", "https://user:pass@example.test/photo"):
            with self.subTest(invalid=invalid):
                self.assertIsNone(product_photo(invalid, "canboso"))

    def test_invalid_urls_and_local_files_are_not_used(self) -> None:
        for image in ("file:///C:/private.png", "C:\\private.png", "https://[bad", "https://example.test:invalid/photo"):
            with self.subTest(image=image):
                self.assertIsNone(product_photo(image, "canboso"))

    def test_malformed_urls_and_ipv6_literals_return_none(self) -> None:
        for image in (
            "https://[bad", "http://[", "//[broken/logo.png", "https://[not-ip]/logo.png",
            "https://[2606:4700::1111/logo.png", "https://[::1]]/logo.png",
            "https://[2606:4700:4700::1111]]/logo.png", "https://[2606:4700:4700::1111]extra/logo.png",
            "https:///logo.png", "https:logo.png", "https://", "https://example.test:99999/logo.png",
        ):
            with self.subTest(image=image):
                self.assertIsNone(product_photo(image, "canboso"))

    def test_unsafe_schemes_and_local_paths_return_none(self) -> None:
        for image in (
            "file:///etc/logo.png", "file:///C:/logo.png", "C:/logos/logo.png", "C:\\logos\\logo.png",
            "\\\\server\\share\\logo.png", "~/logos/logo.png", "data:image/png;base64,AAAA",
            "ftp://example.test/logo.png", "javascript:alert(1)", "https://example.test/\nlogo.png",
        ):
            with self.subTest(image=image):
                self.assertIsNone(product_photo(image, "canboso"))

    def test_local_and_non_public_hosts_are_rejected(self) -> None:
        for host in (
            "localhost", "localhost.", "cdn.localhost", "cdn.local", "cdn.localdomain",
            "metadata.google.internal", "server.lan", "router.home.arpa", "intranet",
            "127.0.0.1", "10.0.0.1", "169.254.169.254", "0.0.0.0", "224.0.0.1",
            "[::1]", "[fe80::1]", "[fc00::1]", "[ff02::1]", "[::ffff:127.0.0.1]",
            "2130706433", "127.1", "bad_host.example.test", "example.test..",
        ):
            with self.subTest(host=host):
                self.assertIsNone(product_photo(f"https://{host}/logo.png", "canboso"))

    def test_valid_canboso_paths_and_public_ipv6_are_preserved(self) -> None:
        cases = (
            ("/uploads/logo.png", "https://canboso.com/uploads/logo.png"),
            ("uploads/logo.png", "https://canboso.com/uploads/logo.png"),
            ("/uploads/Logo original.png?v=1", "https://canboso.com/uploads/Logo%20original.png?v=1"),
            ("https://canboso.com/logo.png", "https://canboso.com/logo.png"),
            ("//cdn.example.test/logo.png", "https://cdn.example.test/logo.png"),
            ("https://[2606:4700:4700::1111]/logo.png", "https://[2606:4700:4700::1111]/logo.png"),
        )
        for image, expected in cases:
            with self.subTest(image=image):
                self.assertEqual(product_photo(image, "canboso"), expected)

    def test_urljoin_value_error_is_handled(self) -> None:
        with patch("jv_supply.catalog_media.urljoin", side_effect=ValueError("Invalid IPv6 URL")):
            self.assertIsNone(product_photo("/uploads/logo.png", "canboso"))

    def test_invalid_httpx_url_is_handled(self) -> None:
        with patch("jv_supply.catalog_media.httpx.URL", side_effect=httpx.InvalidURL("Invalid URL")):
            self.assertIsNone(product_photo("https://canboso.com/logo.png", "canboso"))


class DeliveryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        result = SimpleNamespace(photo=(SimpleNamespace(file_id="telegram-real-logo"),))
        self.message = SimpleNamespace(photo=(), reply_photo=AsyncMock(return_value=result), reply_text=AsyncMock())
        self.query = SimpleNamespace(message=self.message, edit_message_media=AsyncMock(return_value=result),
                                     edit_message_caption=AsyncMock(), edit_message_text=AsyncMock(), edit_message_reply_markup=AsyncMock())
        self.asset = CatalogImage(b"validated-real-logo", "real-logo-digest")
        self.images = CatalogImages()
        self.images.get = AsyncMock(return_value=self.asset)
        self.screen = CatalogScreen("Producto 1 de 1\nPrecio: 13.00 USD", back_menu(), "https://example.test/logo.png")

    async def test_text_message_becomes_photo_card(self) -> None:
        await show_catalog(self.query, self.screen, self.images)
        self.query.edit_message_media.assert_awaited_once()
        media = self.query.edit_message_media.call_args.kwargs["media"]
        self.assertEqual(media.caption, self.screen.text)
        self.assertIsInstance(media.media, InputFile)

    async def test_expired_telegram_file_id_retries_with_original_bytes(self) -> None:
        self.images.remember(self.asset, SimpleNamespace(photo=(SimpleNamespace(file_id="expired-file-id"),)))
        self.query.edit_message_media.side_effect = [BadRequest("Wrong file identifier/http url specified"), True]
        await show_catalog(self.query, self.screen, self.images)
        self.assertEqual(self.query.edit_message_media.await_count, 2)
        self.assertIsInstance(self.query.edit_message_media.call_args.kwargs["media"].media, InputFile)
        self.message.reply_text.assert_not_awaited()

    async def test_uneditable_message_sends_new_photo_and_retires_keyboard(self) -> None:
        self.query.edit_message_media.side_effect = BadRequest("Message can't be edited")
        await show_catalog(self.query, self.screen, self.images)
        self.message.reply_photo.assert_awaited_once()
        self.query.edit_message_reply_markup.assert_awaited_once_with(reply_markup=None)

    async def test_photo_failure_falls_back_to_usable_text(self) -> None:
        self.query.edit_message_media.side_effect = BadRequest("Media invalid")
        self.message.reply_photo.side_effect = BadRequest("Media invalid")
        self.query.edit_message_text.side_effect = BadRequest("Message can't be edited")
        await show_catalog(self.query, self.screen, self.images)
        self.message.reply_text.assert_awaited_once()

    async def test_return_to_menu_from_photo_uses_text_and_removes_old_buttons(self) -> None:
        self.message.photo = ("photo",)
        await show_text(self.query, "Menú principal", back_menu())
        self.query.edit_message_text.assert_not_awaited()
        self.message.reply_text.assert_awaited_once()
        self.query.edit_message_reply_markup.assert_awaited_once_with(reply_markup=None)

    async def test_unchanged_media_is_not_sent_twice(self) -> None:
        self.query.edit_message_media.side_effect = BadRequest("Message is not modified")
        await show_catalog(self.query, self.screen, self.images)
        self.query.edit_message_media.assert_awaited_once()
        self.message.reply_photo.assert_not_awaited()

    async def test_unchanged_text_is_not_sent_twice(self) -> None:
        self.query.edit_message_text.side_effect = BadRequest("Message is not modified")
        await show_text(self.query, "Ficha de producto", back_menu())
        self.query.edit_message_text.assert_awaited_once()
        self.message.reply_text.assert_not_awaited()
        self.message.reply_photo.assert_not_awaited()
        self.query.edit_message_reply_markup.assert_not_awaited()

    async def test_network_timeout_is_not_retried_to_avoid_duplicate_messages(self) -> None:
        self.query.edit_message_media.side_effect = TimedOut()
        with self.assertRaises(TimedOut):
            await show_catalog(self.query, self.screen, self.images)
        self.query.edit_message_media.assert_awaited_once()
        self.message.reply_photo.assert_not_awaited()

    async def test_missing_or_invalid_image_shows_text_without_any_placeholder(self) -> None:
        self.images.get.return_value = None
        await show_catalog(self.query, self.screen, self.images)
        self.query.edit_message_media.assert_not_awaited()
        self.message.reply_photo.assert_not_awaited()
        self.query.edit_message_text.assert_awaited_once()

    async def test_existing_logo_reuses_file_id_and_caption_edits(self) -> None:
        await show_catalog(self.query, self.screen, self.images)
        await show_catalog(self.query, self.screen, self.images)
        self.assertEqual(self.query.edit_message_media.call_args.kwargs["media"].media, "telegram-real-logo")
        self.message.photo = (SimpleNamespace(file_id="telegram-real-logo"),)
        await show_catalog(self.query, self.screen, self.images)
        self.query.edit_message_caption.assert_awaited_once()
