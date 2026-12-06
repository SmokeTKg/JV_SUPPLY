"""Solo presentación: igualdad de contenido salvo espacios y saltos de línea."""

import json
import re
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from jv_supply.bot import BotHandlers
from jv_supply.catalog_ui import text_size
from jv_supply.config import Settings
from jv_supply.db.database import Database
from jv_supply.description_presentation import format_description
from jv_supply.providers.base import ProviderRegistry
from tests.test_catalog import FakeProvider, button_callback
from tests.ui_assertions import legacy_details_callback
from tests.ui_assertions import visible_html
from tests.test_restock_store import verified
from tests.ui_assertions import require_callback


ORIGINAL = ("  ORIGINAL MiXeD™ 🧩 / 30 DÍAS\r\n\r\n"
            "Precio mencionado: $8.00 USD, 13.000 VND.\r\n"
            "Instrucciones:\r\n1. Abrir https://example.test/Activate?Case=MiXeD&x=1%202\r\n"
            "2. No cambiar los datos.\r\n\r\n"
            "⚠ Garantía: 7 días; NO implica reembolso.\r\n"
            "ENGLISH: Keep ORIGINAL terms. Tiếng Việt: giữ nguyên.\r\n"
            "Condiciones:\r\n• No cambiar los datos.\r\n• No cambiar los datos.\r\n"
            "https://example.test/warranty?original=TRUE\r\n  ")


def content(text):
    # Expectativa independiente: ignora solo caracteres de espacio/salto de línea.
    return re.sub(r"\s", "", text)


class DescriptionPresentationTests(unittest.TestCase):
    def test_complex_original_is_preserved_except_whitespace_without_translation_or_rewriting(self):
        rendered = format_description(ORIGINAL)
        self.assertEqual(content(rendered), content(ORIGINAL))
        for literal in ("$8.00 USD", "13.000 VND", "30 DÍAS", "7 días", "NO implica reembolso", "Tiếng Việt: giữ nguyên"):
            self.assertIn(literal, rendered)

    def test_absent_headings_are_never_invented(self):
        original = "  MiXeD™ original 🧩\n\nwww.example.test/path\nsegundo texto sin etiquetas."
        rendered = format_description(original)
        self.assertEqual(content(rendered), content(original))
        for invented in ("Garantía", "Instrucciones", "Descripción", "Warranty", "Instructions", "Description"):
            self.assertNotIn(invented, rendered)

    def test_original_urls_markdown_and_html_remain_literal_and_complete(self):
        original = ('https://example.test/Case?price=8.00&mode=ORIGINAL#Section\r\n'
                    'Activar: [texto original](https://example.test/A?token=SYNTHETIC)\r\n'
                    '<a href="https://example.test/B?x=1&amp;y=2">Texto ORIGINAL</a>\r\n'
                    'tg://resolve?domain=JVSupplyBot\r\nt.me/example/original\r\n')
        rendered = format_description(original)
        urls = r"(?:https?://|tg://|t\.me/)\S+"
        self.assertEqual(re.findall(urls, rendered), re.findall(urls, original))
        self.assertEqual(content(rendered), content(original))
        self.assertIn('&amp;y=2', rendered)

    def test_repeated_phrases_emojis_and_symbols_are_not_deduplicated_or_normalized(self):
        original = "Repetir ⚠️ 👩🏽‍💻 🧩 ™® <literal> & + / 01.00\n" * 3
        rendered = format_description(original)
        self.assertEqual(content(rendered), content(original))
        self.assertEqual(rendered.count("Repetir"), 3)
        self.assertEqual(rendered.count("01.00"), 3)

    def test_layout_is_idempotent_and_preserves_list_indentation_and_existing_headings(self):
        original = "Texto\t\toriginal.\r\n\r\n\r\nInstrucciones:\r\n- Paso UNO.\r\n  • ORIGINAL MiXeD.\r\n\r\n"
        rendered = format_description(original)
        self.assertEqual(format_description(rendered), rendered)
        self.assertEqual(content(rendered), content(original))
        self.assertNotIn("\n\n\n", rendered)
        self.assertIn("\n  • ORIGINAL MiXeD.", rendered)

    def test_all_123_original_descriptions_keep_content_and_fit_without_section_pages(self):
        fixture = Path(__file__).parent / "fixtures/canboso_original_summaries.json"
        products = json.loads(fixture.read_text(encoding="utf-8"))["products"]
        self.assertEqual(len(products), 123)
        for product in products:
            original = product.get("description") or ""
            rendered = format_description(original)
            self.assertEqual(content(rendered), content(original))
            self.assertLessEqual(text_size(product["name"] + "\n\n" + rendered), 4096)


class SingleDetailsPresentationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.database = Database(Path(self.temp.name) / "presentation.sqlite3")
        self.database.initialize()
        self.first = FakeProvider(tuple(replace(verified(index, "3"), name=f"ChatGPT MiXeD™ 🧩 {index}", description=ORIGINAL)
                                        for index in range(13)))
        self.first.provider_id = "canboso"
        self.second = FakeProvider(tuple(replace(verified(index, "5"), name=f"Netflix MiXeD™ {index}", description=ORIGINAL)
                                         for index in range(13)))
        self.second.provider_id = "bite_store"
        self.handlers = BotHandlers(Settings(), self.database, ProviderRegistry((self.first, self.second)))
        self.handlers.users.register(101, "Cliente simulado", None)

    def assert_single_back(self, screen, language="es"):
        self.assertEqual([len(row) for row in screen.markup.inline_keyboard], [1])
        self.assertEqual(screen.markup.inline_keyboard[0][0].text, "⬅️ Volver a ficha" if language == "es" else "⬅️ Back to product")
        self.assertLessEqual(text_size(screen.text), 4096)

    async def test_both_providers_and_languages_show_every_original_word_in_one_screen(self):
        items, _ = await self.handlers.catalog.service.items()
        for item in (items[0], items[13]):
            for language in ("es", "en"):
                card = await self.handlers.catalog.render("catalog:show:" + item.key, language)
                detail = await self.handlers.catalog.render(legacy_details_callback(card), language)
                self.assert_single_back(detail, language)
                self.assertTrue(detail.text.startswith(item.product.name + "\n\n"))
                self.assertEqual(content(detail.text[len(item.product.name + "\n\n"):]), content(ORIGINAL))
                self.assertEqual(item.product.description, ORIGINAL)

    async def test_category_and_filtered_classic_back_button_keeps_product_filter_and_page(self):
        for route in ("shop:l:chatgpt:s:1", "shop:l:all:s:1"):
            listing = await self.handlers.storefront.render(route, 101)
            key = require_callback(listing.markup, callback_prefix="shop:p:")
            card = await self.handlers.storefront.render(key, 101)
            detail = await self.handlers.storefront.render(legacy_details_callback(card), 101)
            self.assert_single_back(detail)
            restored = await self.handlers.storefront.render(button_callback(detail, "⬅️ Volver a ficha"), 101)
            self.assertEqual(restored, card)
            self.assertEqual(button_callback(restored, "Volver a productos"), route)

    async def test_private_notice_full_description_edits_same_message_and_returns_to_exact_offer(self):
        items, _ = await self.handlers.catalog.service.items()
        for item in (items[0], items[13]):
            card = await self.handlers._catalog_screen("catalog:show:" + item.key)
            route = legacy_details_callback(card)
            message = SimpleNamespace(photo=(), reply_text=AsyncMock(), reply_photo=AsyncMock())
            query = SimpleNamespace(data=route, message=message, answer=AsyncMock(), edit_message_text=AsyncMock())
            update = SimpleNamespace(callback_query=query, effective_message=message, effective_chat=SimpleNamespace(type="private", id=101),
                                     effective_user=SimpleNamespace(id=101, first_name="Cliente", username=None))
            with patch.object(self.handlers, "start", new=AsyncMock()) as start:
                await self.handlers.callback(update, None)
                start.assert_not_awaited()
            query.edit_message_text.assert_awaited_once()
            sent = query.edit_message_text.call_args.kwargs
            self.assertEqual(sent["parse_mode"], "HTML")
            self.assertTrue(sent["link_preview_options"].is_disabled)
            values = [value for row in sent["reply_markup"].inline_keyboard for value in row]
            self.assertEqual(len(values), 1)
            self.assertEqual(values[0].callback_data, "notice:show:" + item.key)
            self.assertEqual(content(visible_html(sent["text"])[len(item.product.name + "\n\n"):]), content(ORIGINAL))
            self.assertEqual(await self.handlers._catalog_screen(values[0].callback_data), card)
            message.reply_text.assert_not_awaited()
            message.reply_photo.assert_not_awaited()

    async def test_old_section_callbacks_open_the_same_complete_description_instead_of_partial_text(self):
        item = (await self.handlers.catalog.service.items())[0][14]
        normal = await self.handlers.catalog.render(f"catalog:details:{item.key}:1:0")
        for old in (f"catalog:details:{item.key}:1:99", f"catalog:details:{item.key}:999999"):
            self.assertEqual(await self.handlers.catalog.render(old), normal)
        stored = await self.handlers.storefront.render(f"shop:d:{item.key}:all:s:1:99999", 101)
        self.assertEqual(content(stored.text[len(item.product.name + "\n\n"):]), content(ORIGINAL))
        self.assert_single_back(stored)

    async def test_original_fits_when_optional_extra_spacing_would_exceed_message_limit(self):
        original = "Campo: valor\n" * 300
        product = replace(self.first.products.return_value[0], description=original)
        self.first.products.return_value = (product,)
        item = (await self.handlers.catalog.service.items())[0][0]
        self.assertGreater(text_size(product.name + "\n\n" + format_description(original)), 4096)
        detail = await self.handlers.catalog.render(f"catalog:details:{item.key}:0:0")
        self.assertEqual(detail.text, product.name + "\n\n" + original)
        self.assert_single_back(detail)

    async def test_over_limit_original_is_not_silently_cut_split_or_modified(self):
        original = "ORIGINAL " * 600 + "https://example.test/Complete?Case=UPPER"
        product = replace(self.first.products.return_value[0], description=original)
        self.first.products.return_value = (product,)
        item = (await self.handlers.catalog.service.items())[0][0]
        for language, status in (("es", "supera el límite"), ("en", "exceeds")):
            with self.assertLogs("jv_supply.catalog_ui", level="WARNING") as logs:
                detail = await self.handlers.catalog.render(f"catalog:details:{item.key}:0:0", language)
            self.assertIn(status, detail.text)
            self.assertNotIn(original, detail.text)
            self.assertNotIn("example.test", "".join(logs.output))
            self.assertEqual(item.product.description, original)
            self.assert_single_back(detail, language)

    async def test_missing_description_keeps_existing_neutral_status_and_only_back(self):
        self.first.products.return_value = (replace(self.first.products.return_value[0], description=""),)
        item = (await self.handlers.catalog.service.items())[0][0]
        detail = await self.handlers.catalog.render(f"catalog:details:{item.key}:0:0")
        self.assertEqual(detail.text, item.product.name + "\n\nNo hay una descripción disponible.")
        self.assert_single_back(detail)
        self.assertEqual(item.product.description, "")

    async def test_opening_details_does_not_change_cards_prices_stocks_data_or_order(self):
        items, failed = await self.handlers.catalog.service.items()
        self.assertFalse(failed)
        originals = self.first.products.return_value + self.second.products.return_value
        for item in items:
            card = await self.handlers.catalog.render("catalog:show:" + item.key)
            detail = await self.handlers.catalog.render(legacy_details_callback(card))
            self.assert_single_back(detail)
            self.assertEqual(await self.handlers.catalog.render(button_callback(detail, "⬅️ Volver a ficha")), card)
        self.assertEqual(self.first.products.return_value + self.second.products.return_value, originals)
        self.assertEqual((await self.handlers.catalog.service.items())[0], items)
