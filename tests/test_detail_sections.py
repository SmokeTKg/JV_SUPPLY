"""Organizador universal sin traducción, reordenación ni pérdida de texto original."""

import json
import re
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

from jv_supply.bot import BotHandlers
from jv_supply.catalog_ui import description_chunks, text_size
from jv_supply.config import Settings
from jv_supply.db.database import Database
from jv_supply.detail_sections import description_sections
from jv_supply.providers.base import ProviderRegistry
from tests.test_catalog import FakeProvider, button_callback
from tests.ui_assertions import legacy_details_callback
from tests.test_restock_store import verified
from tests.ui_assertions import require_callback


DESCRIPTION = ("Descripción:\nNombre original MiXeD™ 🧩.\n\n"
               "Instrucciones:\n1. Abrir la aplicación.\n2. Seguir los pasos originales.\n\n"
               "Enlaces:\nhttps://example.test/setup?lang=es&mode=original\n\n"
               "Condiciones:\n⚠ No cambiar los datos de acceso.\n\n"
               "Garantía: 7 días, según las condiciones originales.  ")
KINDS = ["description", "instructions", "links", "terms", "warranty"]


class DescriptionSectionTests(unittest.TestCase):
    def test_spanish_headings_separate_five_sections_without_changing_a_single_character(self):
        sections = description_sections(DESCRIPTION)
        self.assertEqual([section.kind for section in sections], KINDS)
        self.assertEqual("".join(section.text for section in sections), DESCRIPTION)

    def test_english_headings_and_markdown_are_classified_only_on_an_internal_copy(self):
        original = ("**Description:** ORIGINAL MiXeD™\r\n\r\n"
                    "🧩 INSTRUCTIONS\r\n1. Original instructions.\r\n"
                    "Links:\r\nhttps://example.test/A?Case=UPPER\r\n"
                    "Terms and conditions:\r\nOriginal restrictions.\r\n"
                    "**Warranty**: No replacements after 7 days.  ")
        sections = description_sections(original)
        self.assertEqual([section.kind for section in sections], KINDS)
        self.assertEqual("".join(section.text for section in sections), original)

    def test_empty_freeform_whitespace_and_unrecognized_text_do_not_invent_sections_or_warranties(self):
        for original in ("", "  \r\n", "Texto ORIGINAL libre sin encabezados.\n<no modificar> & símbolos.\n  ",
                         "No warranty is provided. Keep https://example.test/A inside this sentence."):
            with self.subTest(text=original):
                sections = description_sections(original)
                self.assertEqual(len(sections), 1)
                self.assertEqual(sections[0].text, original)

    def test_repeated_nonadjacent_headings_fall_back_to_preserving_the_whole_original_block(self):
        original = "Descripción:\nPrimera.\nInstrucciones:\nPaso uno.\nDescripción:\nContinuación original."
        sections = description_sections(original)
        self.assertEqual(len(sections), 1)
        self.assertEqual(sections[0].text, original)

    def test_standalone_links_are_separated_but_instruction_and_warranty_links_keep_their_context(self):
        original = ("Presentación original.\nhttps://example.test/info\n"
                    "Instrucciones:\nhttps://example.test/activate\n"
                    "Garantía:\nhttps://example.test/warranty\n")
        sections = description_sections(original)
        self.assertEqual([section.kind for section in sections], ["description", "links", "instructions", "warranty"])
        self.assertIn("https://example.test/activate", sections[2].text)
        self.assertIn("https://example.test/warranty", sections[3].text)
        self.assertEqual("".join(section.text for section in sections), original)

    def test_leading_blanks_unicode_lists_crlf_and_trailing_spaces_round_trip(self):
        original = " \r\n\r\n⚠️ Garantía: 7 días 👩🏽‍💻\r\n• excepción ORIGINAL.\r\n  "
        sections = description_sections(original)
        self.assertEqual([section.kind for section in sections], ["warranty"])
        self.assertEqual(sections[0].text, original)

    def test_all_original_123_descriptions_remain_exact_and_in_their_original_order(self):
        fixture = Path(__file__).parent / "fixtures/canboso_original_summaries.json"
        products = json.loads(fixture.read_text(encoding="utf-8"))["products"]
        self.assertEqual(len(products), 123)
        for product in products:
            original = product.get("description") or ""
            with self.subTest(product_id=product["productId"]):
                self.assertEqual("".join(section.text for section in description_sections(original)), original)

    def test_link_that_fits_on_a_page_is_not_cut_at_the_message_boundary(self):
        link = "https://example.test/activate?Original=" + "X" * 30
        original = "Instrucciones: " + "texto " * 15 + link + "\n⚠ Condición original.  "
        fragments = description_chunks(original, 120)
        self.assertEqual("".join(fragments), original)
        self.assertTrue(all(text_size(fragment) <= 120 for fragment in fragments))
        self.assertEqual(sum(link in fragment for fragment in fragments), 1)


class OrganizedDetailsTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.database = Database(Path(self.temp.name) / "details.sqlite3")
        self.database.initialize()
        self.first = FakeProvider(tuple(replace(verified(index, "3"), name=f"ChatGPT MiXeD™ 🧩 {index}", description=DESCRIPTION)
                                        for index in range(12)))
        self.first.provider_id = "canboso"
        self.second = FakeProvider(tuple(replace(verified(index, "4"), name=f"Netflix MiXeD™ {index}", description=DESCRIPTION)
                                         for index in range(12)))
        self.second.provider_id = "bite_store"
        self.handlers = BotHandlers(Settings(), self.database, ProviderRegistry((self.first, self.second)))
        self.handlers.users.register(101, "Cliente simulado", None)

    async def collect(self, route, render, next_text, name):
        seen, fragments = set(), []
        while route:
            self.assertNotIn(route, seen)
            seen.add(route)
            screen = await render(route)
            self.assertTrue(screen.text.startswith(name + "\n\n"))
            self.assertLessEqual(text_size(screen.text), 4096)
            fragments.append(screen.text[len(name + "\n\n"):])
            for row in screen.markup.inline_keyboard:
                for value in row:
                    self.assertLessEqual(len(value.callback_data.encode()), 64)
            route = next((value.callback_data for row in screen.markup.inline_keyboard for value in row
                          if value.text == next_text), None)
        return "".join(fragments)

    async def test_single_message_for_both_providers_and_languages_preserves_originals_and_prices(self):
        items, _ = await self.handlers.catalog.service.items()
        for item in (items[0], items[12]):
            for language in ("es", "en"):
                card = await self.handlers.catalog.render("catalog:show:" + item.key, language)
                self.assertIn("13.00 USD", card.text)
                self.assertIn(DESCRIPTION, card.text)
                self.assertIn("<blockquote>", card.html_text)
                route = legacy_details_callback(card)
                first = await self.handlers.catalog.render(route, language)
                texts = [value.text for row in first.markup.inline_keyboard for value in row]
                self.assertEqual(texts, ["⬅️ Volver a ficha" if language == "es" else "⬅️ Back to product"])
                async def render(route):
                    return await self.handlers.catalog.render(route, language)
                presented = await self.collect(route, render, "Siguiente detalle" if language == "es" else "Next section", item.product.name)
                self.assertEqual(re.sub(r"\s", "", presented), re.sub(r"\s", "", DESCRIPTION))
                self.assertEqual(item.product.description, DESCRIPTION)

    async def test_over_limit_description_is_kept_intact_without_silent_truncation_or_sections(self):
        original = "Descripción:\nTexto original.\n\nInstrucciones:\n" + "• Paso 🧩 https://example.test/A?case=UPPER  \r\n" * 190
        self.first.products.return_value = (replace(self.first.products.return_value[0], description=original),)
        item = (await self.handlers.catalog.service.items())[0][0]
        card = await self.handlers.catalog.render("catalog:show:" + item.key)
        route = legacy_details_callback(card)
        screen = await self.handlers.catalog.render(route)
        self.assertIn("supera el límite", screen.text)
        self.assertLessEqual(text_size(screen.text), 4096)
        self.assertEqual([row[0].text for row in screen.markup.inline_keyboard], ["⬅️ Volver a ficha"])
        self.assertEqual(item.product.description, original)

    async def test_category_and_filtered_classic_returns_survive_single_details_screen(self):
        for context in ("shop:l:chatgpt:s:1", "shop:l:all:s:1"):
            async def render(route):
                return await self.handlers.storefront.render(route, 101)
            listing = await render(context)
            selection = require_callback(listing.markup, callback_prefix="shop:p:")
            card = await render(selection)
            details = await render(legacy_details_callback(card))
            self.assertIn("Garantía: 7 días", details.text)
            restored = await render(button_callback(details, "⬅️ Volver a ficha"))
            self.assertEqual(restored, card)
            self.assertEqual(button_callback(restored, "Volver a productos"), context)
            self.assertEqual(await render(button_callback(restored, "Volver a productos")), listing)

    async def test_private_notice_details_edit_same_message_with_only_back_and_without_start(self):
        item = (await self.handlers.catalog.service.items())[0][12]
        card = await self.handlers._catalog_screen("catalog:show:" + item.key)
        first = await self.handlers._catalog_screen(legacy_details_callback(card))
        route = legacy_details_callback(card)
        self.assertTrue(route.startswith("notice:details:"))
        message = SimpleNamespace(photo=(), reply_text=AsyncMock(), reply_photo=AsyncMock())
        query = SimpleNamespace(data=route, message=message, answer=AsyncMock(), edit_message_text=AsyncMock())
        update = SimpleNamespace(callback_query=query, effective_message=message,
                                 effective_chat=SimpleNamespace(type="private", id=101),
                                 effective_user=SimpleNamespace(id=101, first_name="Cliente", username=None))
        await self.handlers.callback(update, None)
        query.edit_message_text.assert_awaited_once()
        rendered = query.edit_message_text.call_args.kwargs
        self.assertIn("Garantía: 7 días", rendered["text"])
        routes = {value.callback_data for row in rendered["reply_markup"].inline_keyboard for value in row}
        self.assertEqual(routes, {"notice:show:" + item.key})
        self.assertEqual(len(rendered["reply_markup"].inline_keyboard), 1)
        self.assertTrue(all("start" not in route for route in routes))
        message.reply_text.assert_not_awaited()
        message.reply_photo.assert_not_awaited()

    async def test_missing_description_keeps_neutral_message_and_no_invented_section_tabs(self):
        self.first.products.return_value = (replace(self.first.products.return_value[0], description=""),)
        item = (await self.handlers.catalog.service.items())[0][0]
        for language, expected in (("es", "No hay una descripción disponible."), ("en", "No description is available.")):
            detail = await self.handlers.catalog.render(f"catalog:details:{item.key}:0:0", language)
            self.assertEqual(detail.text, item.product.name + "\n\n" + expected)
            self.assertEqual([len(row) for row in detail.markup.inline_keyboard], [1])
