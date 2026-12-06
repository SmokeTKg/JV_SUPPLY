"""Distingue la caché verificada de valores guardados tras fallos o ausencias."""

import tempfile
import unittest
from dataclasses import replace
from decimal import Decimal
from pathlib import Path

from jv_supply.catalog_service import CatalogService
from jv_supply.catalog_ui import CatalogView
from jv_supply.db.database import Database
from jv_supply.money import Money
from jv_supply.providers.base import ProviderError, ProviderRateLimited, ProviderRegistry
from jv_supply.providers.cache import CachedProvider
from jv_supply.providers.live_catalog import LiveSnapshotCatalogProvider
from tests.test_catalog import FakeProvider, button_callback, example_product
from tests.ui_assertions import legacy_details_callback


class MarketFreshnessTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.database = Database(Path(self.temp.name) / "freshness.sqlite3")
        self.database.initialize()
        self.original = replace(example_product(), name="Gmail (New) - Login All", emoji="gmail", stock=Decimal("1"))
        self.updated = replace(self.original, cost=Money(Decimal("20"), "USD"), stock=Decimal("9"))
        self.latest = FakeProvider((self.updated,))
        self.now = [1000.0]
        self.live = LiveSnapshotCatalogProvider(FakeProvider((self.original,)), self.latest, clock=lambda: self.now[0])
        cached = CachedProvider(self.live, clock=lambda: self.now[0])
        self.view = CatalogView(CatalogService(ProviderRegistry((cached,)), self.database))

    async def test_verified_data_stays_verified_while_reused_from_cache(self) -> None:
        listing = await self.view.render("menu:products")
        self.now[0] = 1059.0
        cached = await self.view.render("catalog:refresh:0")
        self.assertEqual(cached.text, listing.text)
        button = cached.markup.inline_keyboard[0][0]
        self.assertEqual(button.text, "Gmail (New) - Login All · 26.00 USD · Stock: 9")
        self.assertNotIn("sin verificación actual", cached.text)
        card = await self.view.render(button.callback_data)
        self.assertIn("Stock: 9\n", card.text)
        self.assertNotIn("guardados", card.text)
        self.latest.products.assert_awaited_once()

    async def test_failed_refresh_identifies_saved_stock_without_changing_price(self) -> None:
        for error in (ProviderError("No disponible"), ProviderRateLimited(300)):
            with self.subTest(error=type(error).__name__):
                self.set_live_failure(error)
                await self.view.render("menu:products")
                self.now[0] = 1061.0
                saved = await self.view.render("catalog:refresh:0")
                self.assertNotIn("guardados", saved.text)
                button = saved.markup.inline_keyboard[0][0]
                self.assertEqual(button.text, "Gmail (New) - Login All · 26.00 USD · Stock: Por confirmar")
                card = await self.view.render(button.callback_data)
                detail = await self.view.render(legacy_details_callback(card))
                self.assertIn("Stock: Por confirmar\n", card.text)
                self.assertIn("Precio: 26.00 USD", card.text)
                self.assertNotIn("Estado:", card.text)
                self.assertIn("Stock: Por confirmar", card.text)
                self.assertIn(self.original.description, detail.text)
                self.assertNotIn("Stock:", detail.text)
                self.now[0] = 1120.0
                await self.view.render("catalog:refresh:0")
                self.assertEqual(self.latest.products.await_count, 2)
                self.assertEqual(self.original.stock, Decimal("1"))
                self.assertEqual(self.updated.stock, Decimal("9"))

    def set_live_failure(self, error: ProviderError) -> None:
        self.now[0] = 1000.0
        self.latest = FakeProvider((self.updated,))
        self.latest.products.side_effect = [(self.updated,), error]
        live = LiveSnapshotCatalogProvider(FakeProvider((self.original,)), self.latest, clock=lambda: self.now[0])
        cached = CachedProvider(live, clock=lambda: self.now[0])
        self.view = CatalogView(CatalogService(ProviderRegistry((cached,)), self.database))

    async def test_product_missing_in_live_response_has_unknown_stock_not_zero(self) -> None:
        self.latest.products.side_effect = [(self.updated,), ()]
        await self.view.render("menu:products")
        self.now[0] = 1061.0
        listing = await self.view.render("catalog:refresh:0")
        button = listing.markup.inline_keyboard[0][0]
        self.assertEqual(button.text, "Gmail (New) - Login All · 26.00 USD · Stock: Por confirmar")
        self.assertNotIn("guardados", listing.text)
        card = await self.view.render(button.callback_data)
        self.assertIn("Stock: Por confirmar", card.text)
        self.assertIn("Precio: 26.00 USD", card.text)
        self.assertNotIn("Stock: 0", card.text)
