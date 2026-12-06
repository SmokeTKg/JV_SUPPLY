"""Fichas uniformes y descripciones completas independientes del proveedor."""

import re
import tempfile
import unittest
from dataclasses import replace
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path

from jv_supply.catalog_service import CatalogService
from jv_supply.catalog_ui import CatalogView, PAGE_SIZE, description_chunks, text_size
from jv_supply.db.database import Database
from jv_supply.extraction.documents import parse_document
from jv_supply.money import Money
from jv_supply.providers.base import ProviderRegistry
from jv_supply.providers.cache import CachedProvider
from jv_supply.providers.canboso import parse_product
from tests.test_catalog import FakeProvider, button_callback, example_product, first_card
from tests.ui_assertions import legacy_details_callback


def summary_products(count):
    currencies = ("USD", "VND", "KWD")
    return tuple(replace(
        example_product(index, f"Categoría {index % 5}"),
        name=("🧩" * 200 if index % 2 else "iPhone™ / CodeX ") + f"{index} — 30 DÍAS",
        # Descripción extensa que cabe íntegra, como las capturas reales actuales.
        description=f"DESCRIPCIÓN EXCLUSIVA {index}\n" + "Condiciones originales.\n" * 80,
        cost=Money(Decimal("10"), currencies[index % 3]),
        stock=Decimal(index), sold=None if index % 3 == 0 else Decimal(index),
        market_current=(True, False, None)[index % 3],
    ) for index in range(count))


class ProductSummaryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.database = Database(Path(self.temp.name) / "summaries.sqlite3")
        self.database.initialize()

    def view(self, products: tuple) -> CatalogView:
        return CatalogView(CatalogService(ProviderRegistry((FakeProvider(products),)), self.database))

    def provider(self, provider_id, products):
        provider = FakeProvider(products)
        provider.provider_id = provider_id
        return provider

    def assert_short_card(self, card, product, position, total, page, provider_label=None):
        heading = product.name
        self.assertEqual((card.position, card.total), (position, total))
        self.assertNotIn("\nProveedor:", card.text)
        # Expectativa monetaria independiente del motor de precios y de su configuración.
        precision = {"USD": "0.01", "VND": "1", "KWD": "0.001"}[product.cost.currency]
        sale = (product.cost.amount * Decimal("1.30")).quantize(Decimal(precision), rounding=ROUND_HALF_UP)
        stock = str(product.stock) if product.stock is not None and product.market_current is True else "Por confirmar"
        summary = [f"Precio: {sale} {product.cost.currency}", f"Stock: {stock}"]
        if product.sold is not None and product.market_current is True:
            summary.append(f"Vendidos: {product.sold}")
        expected = heading + "\n\n" + "\n".join(summary) + "\n\nLas compras y los pagos todavía están desactivados."
        if product.description:
            expected += "\n\n" + product.description
        self.assertEqual(card.text, expected)
        self.assertLessEqual(text_size(card.text), 4096)
        if product.description:
            self.assertIn("<blockquote>", card.html_text)
        self.assertEqual([len(row) for row in card.markup.inline_keyboard], [1, 1])
        self.assertEqual([row[0].text for row in card.markup.inline_keyboard],
                         ["Comprar ahora", "Volver a productos"])
        self.assertEqual(button_callback(card, "Volver a productos"), f"catalog:list:{page}")
        self.assertIsNone(card.photo)
        self.assertIsNone(card.product_ref)
        return heading

    async def test_all_123_cards_have_same_short_structure_across_providers(self) -> None:
        prices = ("13.00 USD", "13 VND", "13.000 KWD")
        products = summary_products(123)
        split = len(products) // 2
        first = FakeProvider(products[:split])
        second = FakeProvider(products[split:])
        second.provider_id = "second-provider"
        service = CatalogService(ProviderRegistry((first, second)), self.database)
        view = CatalogView(service)
        for page in range((len(products) + PAGE_SIZE - 1) // PAGE_SIZE):
            listing = await view.render(f"catalog:list:{page}")
            selections = [button for row in listing.markup.inline_keyboard for button in row
                          if button.callback_data.startswith("catalog:show:")]
            self.assertEqual(len(selections), min(PAGE_SIZE, len(products) - page * PAGE_SIZE))
            for offset, button in enumerate(selections):
                index = page * PAGE_SIZE + offset
                product = products[index]
                with self.subTest(product=index, provider=0 if index < split else 1):
                    card = await view.render(button.callback_data)
                    self.assertTrue(card.text.startswith(product.name + "\n\n"))
                    self.assertEqual((card.position,card.total),(index+1,len(products)))
                    self.assertNotIn("Proveedor:",card.text)
                    stock = str(index) if product.market_current is True else "Por confirmar"
                    self.assertIn(f"Precio: {prices[index % 3]}\nStock: {stock}\n", card.text)
                    self.assertEqual("Vendidos:" in card.text, product.sold is not None and product.market_current is True)
                    self.assertNotIn("\nEstado: ", card.text)
                    self.assertIn(product.description, card.text)
                    self.assertIn("<blockquote>", card.html_text)
                    self.assertLessEqual(text_size(card.text), 4096)
                    self.assertEqual([len(row) for row in card.markup.inline_keyboard], [1, 1])
                    self.assertEqual([row[0].text for row in card.markup.inline_keyboard],
                                     ["Comprar ahora", "Volver a productos"])
                    self.assertEqual(button_callback(card, "Volver a productos"), f"catalog:list:{page}")
                    self.assertIsNone(card.photo)
                    self.assertIsNone(card.product_ref)
        items, failed = await service.items()
        self.assertFalse(failed)
        self.assertEqual(tuple(item.product for item in items), products)
        first.products.assert_awaited_once()
        second.products.assert_awaited_once()

    async def test_original_123_canboso_cards_remain_independent_of_live_catalog(self) -> None:
        fixture = parse_document((Path(__file__).parent / "fixtures/canboso_original_summaries.json").read_text(encoding="utf-8"))
        self.assertEqual(len(fixture["products"]), 123)
        products = tuple(replace(parse_product(raw), market_current=False) for raw in fixture["products"])
        provider = self.provider("canboso", products)
        service = CatalogService(ProviderRegistry((provider,)), self.database)
        view = CatalogView(service)
        items, failed = await service.items()
        self.assertFalse(failed)
        self.assertEqual(tuple(item.product for item in items), products)
        for index, item in enumerate(items):
            with self.subTest(position=index + 1):
                card = await view.render(f"catalog:show:{item.key}:{index // PAGE_SIZE}")
                self.assert_short_card(card, products[index], index + 1, len(products), index // PAGE_SIZE)
                self.assertNotIn("\nProveedor:", card.text)
        provider.products.assert_awaited_once()

    async def test_all_271_canboso_and_bite_cards_and_details_use_the_same_structure(self) -> None:
        canboso = summary_products(124)
        bite = tuple(replace(product, description=f"Descripción original {index}\n⚠ Condiciones del proveedor.")
                     for index, product in enumerate(summary_products(147)))
        products = canboso + bite
        providers = (self.provider("canboso", canboso), self.provider("bite_store", bite))
        service = CatalogService(ProviderRegistry(providers), self.database)
        view = CatalogView(service)
        items, failed = await service.items()
        self.assertFalse(failed)
        self.assertEqual(PAGE_SIZE, 10)
        self.assertEqual(tuple(item.product for item in items), products)
        self.assertEqual(len({item.key for item in items}), len(products))
        for page in range((len(products) + PAGE_SIZE - 1) // PAGE_SIZE):
            listing = await view.render(f"catalog:list:{page}")
            buttons = [button for row in listing.markup.inline_keyboard for button in row
                       if button.callback_data.startswith("catalog:show:")]
            self.assertEqual(len(buttons), min(PAGE_SIZE, len(products) - page * PAGE_SIZE))
            for offset, button in enumerate(buttons):
                index = page * PAGE_SIZE + offset
                label = "Canboso" if index < len(canboso) else "Bite Store"
                with self.subTest(position=index + 1, provider=label):
                    card = await view.render(button.callback_data)
                    heading = self.assert_short_card(card, products[index], index + 1, len(products), page, label)
                    detail = await view.render(legacy_details_callback(card))
                    self.assertTrue(detail.text.startswith(heading + "\n\n"))
                    self.assertNotIn("Descripción del proveedor", detail.text)
                    self.assertEqual(button_callback(detail, "⬅️ Volver a ficha"), button.callback_data)
                    self.assertEqual([row[0].text for row in detail.markup.inline_keyboard], ["⬅️ Volver a ficha"])
                    if index >= len(canboso):
                        self.assertEqual(detail.text, heading + "\n\n" + products[index].description)
                    self.assertLessEqual(text_size(detail.text), 4096)
        for provider in providers:
            provider.products.assert_awaited_once()

    async def test_numbering_tracks_123_124_271_offers_and_later_growth_and_removals(self) -> None:
        canboso, bite = summary_products(124), summary_products(148)
        first, second = self.provider("canboso", ()), self.provider("bite_store", ())
        now = [1000.0]
        service = CatalogService(ProviderRegistry(tuple(
            CachedProvider(provider, clock=lambda: now[0]) for provider in (first, second)
        )), self.database)
        view = CatalogView(service)
        original_bite_callback = None
        original_bite_page = None
        # Se cambia la respuesta simulada y transcurre el TTL normal; no se toca la caché real.
        for canboso_count, bite_count in ((123, 0), (124, 0), (124, 147), (124, 148), (114, 148)):
            first.products.return_value = canboso[:canboso_count]
            second.products.return_value = bite[:bite_count]
            expected = first.products.return_value + second.products.return_value
            total = len(expected)
            now[0] += 61
            with self.subTest(total=total):
                items, failed = await service.items()
                self.assertFalse(failed)
                self.assertEqual(tuple(item.product for item in items), expected)
                pages = (total + PAGE_SIZE - 1) // PAGE_SIZE
                positions = {0, canboso_count - 1, total - 1}
                if bite_count:
                    positions.add(canboso_count)
                for index in sorted(positions):
                    page = index // PAGE_SIZE
                    listing = await view.render(f"catalog:list:{page}")
                    self.assertEqual((listing.page, listing.pages, listing.total),(page,pages,total))
                    label = None if not bite_count else "Canboso" if index < canboso_count else "Bite Store"
                    # También verifica los enlaces que calculan la página a partir del índice.
                    card = await view.render(f"catalog:show:{items[index].key}")
                    heading = self.assert_short_card(card, expected[index], index + 1, total, page, label)
                    detail = await view.render(legacy_details_callback(card))
                    self.assertTrue(detail.text.startswith(heading + "\n\n"))
                if bite_count:
                    if original_bite_callback is None:
                        original_bite_page = canboso_count // PAGE_SIZE
                        original_bite_callback = f"catalog:show:{items[canboso_count].key}:{original_bite_page}"
                    # Un botón ya emitido conserva el producto, pero actualiza índice y total.
                    saved = await view.render(original_bite_callback)
                    self.assert_short_card(saved, bite[0], canboso_count + 1, total, original_bite_page, "Bite Store")
        self.assertEqual(first.products.await_count, 5)
        self.assertEqual(second.products.await_count, 5)

    async def test_long_description_round_trips_with_unicode_lines_and_warranty(self) -> None:
        description = ("  Información original 👩🏽‍💻\r\n\r\n"
                       "- Primera condición.\n- Segunda condición.\n"
                       "⚠️ Garantía: 7 días; excepciones según proveedor.\n"
                       "<b>Texto literal & símbolos</b>\n\n") * 15
        product = replace(example_product(), name="🧩" * 256, description=description)
        view = self.view((product,))
        card = await first_card(view)
        self.assertIn("Información original", card.text)
        callback = legacy_details_callback(card)
        detail = await view.render(callback)
        self.assertTrue(detail.text.startswith(product.name + "\n\n"))
        self.assertLessEqual(text_size(detail.text), 4096)
        body = detail.text[len(product.name + "\n\n"):]
        self.assertEqual(re.sub(r"\s", "", body), re.sub(r"\s", "", description))
        self.assertEqual([row[0].text for row in detail.markup.inline_keyboard], ["⬅️ Volver a ficha"])
        self.assertLessEqual(len(detail.markup.inline_keyboard[0][0].callback_data.encode()), 64)
        self.assertEqual(product.description, description)

    async def test_no_description_uses_same_buttons_and_neutral_details(self) -> None:
        product = replace(example_product(), description="", product_type="account",
                          purchase_requirements={"private": "DO-NOT-DISPLAY-PRIVATE-FIELD"})
        view = self.view((product,))
        card = await first_card(view)
        self.assertEqual([row[0].text for row in card.markup.inline_keyboard],
                         ["Comprar ahora", "Volver a productos"])
        detail = await view.render(legacy_details_callback(card))
        self.assertTrue(detail.text.endswith("No hay una descripción disponible."))
        self.assertEqual([row[0].text for row in detail.markup.inline_keyboard],
                         ["⬅️ Volver a ficha"])
        for screen in (card, detail):
            self.assertNotIn("DO-NOT-DISPLAY-PRIVATE-FIELD", screen.text)
            self.assertNotIn("garantía", screen.text)
            self.assertIsNone(screen.photo)

    async def test_availability_distinguishes_current_saved_and_unknown_stock(self) -> None:
        cases = ((True, Decimal("4")), (True, Decimal("0")),
                 (False, Decimal("4")), (False, None),
                 (None, Decimal("4")), (True, None))
        for verified, stock in cases:
            with self.subTest(verified=verified, stock=stock):
                product = replace(example_product(), stock=stock, market_current=verified, available=None)
                card = await first_card(self.view((product,)))
                self.assertNotIn("Estado:", card.text)
                self.assertIn(f"Stock: {stock if stock is not None and verified is True else 'Por confirmar'}\n", card.text)
                self.assertNotIn("None", card.text)

    async def test_sold_is_optional_and_zero_is_preserved(self) -> None:
        for sold in (None, Decimal("0"), Decimal("123")):
            with self.subTest(sold=sold):
                card = await first_card(self.view((replace(example_product(), sold=sold),)))
                self.assertEqual("Vendidos:" in card.text, sold is not None)
                if sold is not None:
                    self.assertIn(f"Vendidos: {sold}\n", card.text)

    async def test_old_detail_section_returns_full_text_and_original_card_and_catalog_page(self) -> None:
        products = tuple(replace(example_product(index), description="Condición original.\n" * 150)
                         for index in range(123))
        view = self.view(products)
        listing = await view.render("catalog:list:11")
        card = await view.render(listing.markup.inline_keyboard[7][0].callback_data)
        self.assertEqual((card.position, card.total), (118, 123))
        detail = await view.render(legacy_details_callback(card))
        later = await view.render(legacy_details_callback(card)[:-1] + "9")
        self.assertEqual(later, detail)
        restored_card = await view.render(button_callback(later, "⬅️ Volver a ficha"))
        restored_list = await view.render(button_callback(restored_card, "Volver a productos"))
        self.assertEqual(restored_card.text, card.text)
        self.assertEqual(restored_list.text, listing.text)
        self.assertEqual(restored_list.markup, listing.markup)
        self.assertEqual(button_callback(restored_card, "Volver a productos"), "catalog:list:11")

    def test_description_chunks_prefer_lines_and_preserve_whitespace(self) -> None:
        description = "Primera línea.\n\n  Segunda línea.\nTercera línea.\n\nFinal  "
        fragments = description_chunks(description, 36)
        self.assertEqual("".join(fragments), description)
        self.assertTrue(all(text_size(fragment) <= 36 for fragment in fragments))
        self.assertTrue(fragments[0].endswith("\n"))

    async def test_legacy_callbacks_still_open_uniform_cards_and_details(self) -> None:
        view = self.view(tuple(example_product(index) for index in range(15)))
        items, _ = await view.service.items()
        card = await view.render(f"catalog:item:{items[12].key}")
        detail = await view.render(f"catalog:details:{items[12].key}:0")
        self.assertEqual((card.position, card.total), (13, 15))
        self.assertEqual(button_callback(card, "Volver a productos"), "catalog:list:1")
        restored = await view.render(button_callback(detail, "⬅️ Volver a ficha"))
        self.assertEqual(button_callback(restored, "Volver a productos"), "catalog:list:1")
        self.assertIn("Descripción de prueba", detail.text)
