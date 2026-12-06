"""Nombres originales de la API, presentación y actualización sin normalizar."""

import copy
import json
import tempfile
import unittest
from dataclasses import replace
from decimal import Decimal
from pathlib import Path

import httpx

from jv_supply.catalog_service import CatalogService
from jv_supply.catalog_ui import CatalogView, text_size
from jv_supply.db.database import Database
from jv_supply.providers.base import ProviderError, ProviderRateLimited, ProviderRegistry
from jv_supply.providers.canboso import CanbosoProvider
from jv_supply.providers.live_catalog import LiveSnapshotCatalogProvider
from tests.test_canboso import FAKE_KEY, envelope, product_payload
from tests.ui_assertions import legacy_details_callback
from tests.test_catalog import FakeProvider, button_callback, example_product


NAMES = (
    "nEtFLiX™ · 4K UHD — 30 DÍAS (1 MES) 🔥",
    "iPhone / eSIM + YouTube Premium®: 90 días",
    "📺 HBO Max & Disney+ [HD] — 1/3/12 meses!",
    "cANva PRO / ChatGPT Plus · SKU-Aa09 #2",
    "Niño: cafe\u0301 / CAFÉ «áÉíÓú» — 7 días 👩🏽‍💻",
    "  Spotify®  Duo — 2 CUENTAS / 60 días  ",
    '<VIP> "Adobe" & iCloud+ · 100 GB — 1 año',
)


class ProductNameTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.database = Database(Path(self.temp.name) / "names.sqlite3")
        self.database.initialize()

    def client(self, products: list[dict]) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(
            lambda request: httpx.Response(200, json=envelope(products))
        ))

    async def test_api_names_and_emojis_are_preserved_exactly(self) -> None:
        payloads = [dict(product_payload(), productId=str(index), name=name, emoji="👩🏽‍💻")
                    for index, name in enumerate(NAMES)]
        original = copy.deepcopy(payloads)
        async with self.client(payloads) as client:
            products = await CanbosoProvider(FAKE_KEY, client=client).products()
        self.assertEqual([product.name for product in products], list(NAMES))
        self.assertEqual([product.emoji for product in products], ["👩🏽‍💻"] * len(NAMES))
        self.assertEqual(payloads, original)

    async def test_buttons_cards_and_details_show_exact_api_names(self) -> None:
        payloads = [dict(product_payload(), productId=str(index), name=name, emoji="🔥")
                    for index, name in enumerate(NAMES)]
        async with self.client(payloads) as client:
            provider = CanbosoProvider(FAKE_KEY, client=client)
            service = CatalogService(ProviderRegistry((provider,)), self.database)
            view = CatalogView(service)
            listing = await view.render("menu:products")
            for index, name in enumerate(NAMES):
                with self.subTest(name=name):
                    button = listing.markup.inline_keyboard[index][0]
                    self.assertEqual(button.text, f"{name} · 13000 VND · Stock: 3")
                    card = await view.render(button.callback_data)
                    self.assertTrue(card.text.startswith(name + "\n\n"))
                    detail = await view.render(legacy_details_callback(card))
                    self.assertTrue(detail.text.startswith(name + "\n\n"))
                    self.assertIn("Precio: 13000 VND", card.text)
                    self.assertIn("Stock: 3", card.text)
                    self.assertNotIn("Precio:", detail.text)
            items, failed = await service.items()
        self.assertFalse(failed)
        self.assertEqual([item.product.name for item in items], list(NAMES))

    async def test_long_name_is_shortened_only_in_button(self) -> None:
        start = "iPhone™ / eSIM + UHD — 30 DÍAS "
        prefix = start + "x" * (119 - text_size(start))
        name = prefix + "🧩 VIP® — 90 días"
        payload = dict(product_payload(), name=name, emoji="📺")
        async with self.client([payload]) as client:
            service = CatalogService(ProviderRegistry((CanbosoProvider(FAKE_KEY, client=client),)), self.database)
            view = CatalogView(service)
            listing = await view.render("menu:products")
            button = listing.markup.inline_keyboard[0][0]
            self.assertEqual(button.text, f"{prefix}… · 13000 VND · Stock: 3")
            card = await view.render(button.callback_data)
            detail = await view.render(legacy_details_callback(card))
            self.assertTrue(card.text.startswith(name + "\n\n"))
            self.assertTrue(detail.text.startswith(name + "\n\n"))
            self.assertLessEqual(text_size(card.text), 4096)
            self.assertLessEqual(text_size(detail.text), 4096)
            items, _ = await service.items()
        self.assertEqual(items[0].product.name, name)
        self.assertEqual(payload["name"], name)

    async def test_auto_mode_prefers_exact_api_name_and_emoji_over_snapshot(self) -> None:
        original = replace(example_product(), external_id="original-123", name="NETFLIX PREMIUM", emoji="📦")
        payload = dict(product_payload(), name=NAMES[0], emoji="🔥")
        async with self.client([payload]) as client:
            live = LiveSnapshotCatalogProvider(FakeProvider((original,)), CanbosoProvider(FAKE_KEY, client=client))
            service = CatalogService(ProviderRegistry((live,)), self.database)
            view = CatalogView(service)
            listing = await view.render("menu:products")
            button = listing.markup.inline_keyboard[0][0]
            self.assertEqual(button.text, f"{NAMES[0]} · 13000 VND · Stock: 3")
            card = await view.render(button.callback_data)
            detail = await view.render(legacy_details_callback(card))
            self.assertTrue(card.text.startswith(NAMES[0]+"\n\n"))
            self.assertTrue(detail.text.startswith(NAMES[0] + "\n\n"))
        self.assertEqual(original.name, "NETFLIX PREMIUM")
        self.assertEqual(original.emoji, "📦")

    async def test_refresh_preserves_order_and_uses_latest_names_without_extra_requests(self) -> None:
        originals = tuple(replace(example_product(index), name=f"NOMBRE ANTIGUO {index}", emoji="📦")
                          for index in range(123))
        latest = FakeProvider(tuple(replace(product, name=f"{NAMES[0]} #{index}", emoji="🔥")
                                    for index, product in enumerate(reversed(originals))))
        provider = LiveSnapshotCatalogProvider(FakeProvider(originals), latest)
        first = await provider.products()
        self.assertEqual(len(first), 123)
        self.assertEqual([product.external_id for product in first], [product.external_id for product in originals])
        expected = {product.external_id: product for product in latest.products.return_value}
        for product in first:
            self.assertEqual(product.name, expected[product.external_id].name)
            self.assertEqual(product.emoji, "🔥")
        self.assertIs(await provider.products(), first)
        latest.products.assert_awaited_once()
        self.assertEqual(originals[0].name, "NOMBRE ANTIGUO 0")

    async def test_failed_refresh_retains_latest_exact_name_and_emoji(self) -> None:
        for error in (ProviderError("No disponible"), ProviderRateLimited(300)):
            with self.subTest(error=type(error).__name__):
                original = replace(example_product(), name="NOMBRE ANTIGUO", emoji="📦")
                updated = replace(original, name=NAMES[0], emoji="🔥", stock=Decimal("7"))
                latest = FakeProvider((updated,))
                latest.products.side_effect = [(updated,), error]
                now = [1000.0]
                provider = LiveSnapshotCatalogProvider(FakeProvider((original,)), latest, clock=lambda: now[0])
                await provider.products()
                now[0] = 1061.0
                saved = (await provider.products())[0]
                self.assertEqual(saved.name, NAMES[0])
                self.assertEqual(saved.emoji, "🔥")
                self.assertEqual(saved.stock, Decimal("7"))
                self.assertFalse(saved.market_current)
                self.assertEqual((await provider.products())[0].name, NAMES[0])
                self.assertEqual(latest.products.await_count, 2)

    async def test_missing_api_emoji_does_not_reconstruct_snapshot_emoji(self) -> None:
        original = replace(example_product(), name="NOMBRE ANTIGUO", emoji="📦")
        updated = replace(original, name=NAMES[1], emoji=None)
        provider = LiveSnapshotCatalogProvider(FakeProvider((original,)), FakeProvider((updated,)))
        product = (await provider.products())[0]
        self.assertEqual(product.name, NAMES[1])
        self.assertIsNone(product.emoji)

    async def test_real_canboso_names_do_not_receive_emoji_codes_as_prefixes(self) -> None:
        fixture = Path(__file__).with_name("fixtures") / "canboso_product_names.json"
        payloads = json.loads(fixture.read_text(encoding="utf-8"))["products"]
        original = copy.deepcopy(payloads)
        prices = ("7.44 USD", "4.46 USD", "1.25 USD", "29.71 USD")
        async with self.client(payloads) as client:
            service = CatalogService(ProviderRegistry((CanbosoProvider(FAKE_KEY, client=client),)), self.database)
            view = CatalogView(service)
            listing = await view.render("menu:products")
            for index, (raw, price) in enumerate(zip(payloads, prices)):
                with self.subTest(code=raw["emoji"], name=raw["name"]):
                    button = listing.markup.inline_keyboard[index][0]
                    self.assertEqual(button.text, f'{raw["name"]} · {price} · Stock: {raw["availability"]["available"]}')
                    card = await view.render(button.callback_data)
                    detail = await view.render(legacy_details_callback(card))
                    self.assertTrue(card.text.startswith(raw["name"]+"\n\n"))
                    self.assertTrue(detail.text.startswith(raw["name"] + "\n\n"))
                    self.assertNotIn(f'{raw["emoji"]} {raw["name"]}', button.text)
                    self.assertNotIn(f'{raw["emoji"]} {raw["name"]}', card.text)
                    self.assertNotIn(f'{raw["emoji"]} {raw["name"]}', detail.text)
            items, failed = await service.items()
        self.assertFalse(failed)
        self.assertEqual([item.product.name for item in items], [raw["name"] for raw in original])
        self.assertEqual([item.product.emoji for item in items], [raw["emoji"] for raw in original])
        self.assertEqual([item.product.cost.amount for item in items],
                         [Decimal(str(raw["price"]["amount"])) for raw in original])
        self.assertEqual(payloads, original)

    async def test_repeated_words_already_in_api_name_are_not_removed(self) -> None:
        name = "gmail Gmail™ + chatgpt CHAT GPT PLUS — 30 días 🔥"
        payload = dict(product_payload(), name=name, emoji="gmail")
        async with self.client([payload]) as client:
            service = CatalogService(ProviderRegistry((CanbosoProvider(FAKE_KEY, client=client),)), self.database)
            view = CatalogView(service)
            listing = await view.render("menu:products")
            button = listing.markup.inline_keyboard[0][0]
            self.assertEqual(button.text, f"{name} · 13000 VND · Stock: 3")
            card = await view.render(button.callback_data)
            self.assertTrue(card.text.startswith(name+"\n\n"))
