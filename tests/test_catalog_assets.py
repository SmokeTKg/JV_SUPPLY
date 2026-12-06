"""Asociación exacta de originales extraídos y logos locales autorizados."""

import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch
from dataclasses import replace
from types import SimpleNamespace

from jv_supply.bot import build_application
from jv_supply.catalog_assets import DEFAULT_RESTOCK_MANIFEST, LocalCatalogAssets
from jv_supply.catalog_media import CatalogImages, normalize_photo
from jv_supply.config import Settings
from jv_supply.db.database import Database
from jv_supply.catalog_service import CatalogService
from jv_supply.extraction.documents import account_scope
from jv_supply.extraction.storage import ExtractionStore
from jv_supply.providers.base import ProviderRegistry
from jv_supply.providers.canboso import parse_product
from jv_supply.restock import RestockAnnouncer
from tests.test_canboso import envelope, product_payload
from tests.test_catalog_images import image_data


KEY = "ficticia-local-assets"


class LocalAssetTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.store = ExtractionStore(self.root / "extraction")
        self.store.initialize()
        first, second = product_payload(), product_payload()
        second["productId"] = "second-original-id"
        self.snapshot = self.store.save(account_scope(KEY), json.dumps(envelope([first, second])), 1000,
                                        secrets=(KEY,), origin="api")
        self.original = image_data()
        self.digest = hashlib.sha256(self.original).hexdigest()
        self.image_path = self.store.root / "images" / f"{self.digest}.png"
        self.image_path.parent.mkdir()
        self.image_path.write_bytes(self.original)
        for position in (0, 1):
            self.store.save_image(self.snapshot, position, "imagen_publica_del_proveedor", "https://example.test/image.png",
                                  self.digest, f"images/{self.digest}.png", 1000)
        self.manifest = self.root / "assets" / "official_logos.json"
        self.manifest.parent.mkdir()
        self.manifest.write_text('{"version":1,"entries":[]}', encoding="utf-8")
        self.assets = LocalCatalogAssets(self.store.root, KEY, self.manifest)

    async def test_product_id_maps_to_verified_download_without_network(self) -> None:
        images = CatalogImages(local_assets=self.assets)
        result = await images.get("https://example.test/image.png", ("canboso", "original-123"))
        self.assertIsNotNone(result)
        self.assertIsNone(images._client)

    async def test_two_products_can_share_one_original_and_cached_normalization(self) -> None:
        with patch("jv_supply.catalog_assets.normalize_photo", wraps=normalize_photo) as normalize:
            first = await self.assets.provider_image("https://example.test/image.png", ("canboso", "original-123"))
            second = await self.assets.provider_image("https://example.test/image.png", ("canboso", "second-original-id"))
        self.assertIs(first, second)
        normalize.assert_called_once()

    async def test_other_product_account_or_changed_source_cannot_reuse_wrong_image(self) -> None:
        self.assertIsNone(await self.assets.provider_image("https://example.test/image.png", ("canboso", "different-id")))
        self.assertIsNone(await self.assets.provider_image("https://example.test/changed.png", ("canboso", "original-123")))
        other = LocalCatalogAssets(self.store.root, "otra-clave-ficticia", self.manifest)
        self.assertIsNone(await other.provider_image("https://example.test/image.png", ("canboso", "original-123")))

    async def test_tampered_or_missing_file_is_not_presented_as_verified(self) -> None:
        self.image_path.write_bytes(b"tampered")
        self.assertIsNone(await self.assets.provider_image("https://example.test/image.png", ("canboso", "original-123")))
        self.image_path.unlink()
        self.assertIsNone(await self.assets.provider_image("https://example.test/image.png", ("canboso", "original-123")))

    async def test_reading_does_not_modify_original_database_or_files(self) -> None:
        before_database = self.store.path.read_bytes()
        before_json = (self.store.root / "snapshots" / f"{self.snapshot}.json").read_bytes()
        await self.assets.provider_image("https://example.test/image.png", ("canboso", "original-123"))
        self.assertEqual(self.store.path.read_bytes(), before_database)
        self.assertEqual((self.store.root / "snapshots" / f"{self.snapshot}.json").read_bytes(), before_json)
        self.assertEqual(self.image_path.read_bytes(), self.original)

    def official_entry(self) -> dict:
        root = self.manifest.parent / "logos"
        root.mkdir(exist_ok=True)
        (root / "authorized.png").write_bytes(self.original)
        return {"provider_id": "canboso", "product_id": "exact-brand-product", "brand": "Marca de prueba",
                "path": "authorized.png", "sha256": self.digest, "source_url": "https://brand.example.test/official-kit", "verified": True}

    async def test_official_local_logo_requires_exact_product_and_verified_source(self) -> None:
        entry = self.official_entry()
        self.manifest.write_text(json.dumps({"version": 1, "entries": [entry]}), encoding="utf-8")
        self.assertIsNotNone(await self.assets.official_logo(("canboso", "exact-brand-product")))
        self.assertIsNone(await self.assets.official_logo(("canboso", "similar-brand-product")))
        self.assertIsNone(await self.assets.official_logo(("other-provider", "exact-brand-product")))
        entry["verified"] = False
        self.manifest.write_text(json.dumps({"version": 1, "entries": [entry]}), encoding="utf-8")
        self.assertIsNone(await self.assets.official_logo(("canboso", "exact-brand-product")))

    async def test_duplicate_or_traversal_logo_entries_are_rejected(self) -> None:
        entry = self.official_entry()
        self.manifest.write_text(json.dumps({"version": 1, "entries": [entry, entry]}), encoding="utf-8")
        self.assertIsNone(await self.assets.official_logo(("canboso", "exact-brand-product")))
        entry["path"] = "../../private.png"
        self.manifest.write_text(json.dumps({"version": 1, "entries": [entry]}), encoding="utf-8")
        self.assertIsNone(await self.assets.official_logo(("canboso", "exact-brand-product")))

    async def test_official_local_fallback_can_serve_product_without_image(self) -> None:
        self.manifest.write_text(json.dumps({"version": 1, "entries": [self.official_entry()]}), encoding="utf-8")
        images = CatalogImages(local_assets=self.assets)
        self.assertIsNotNone(await images.get(None, ("canboso", "exact-brand-product")))
        self.assertIsNone(images._client)

    async def test_missing_extraction_does_not_create_any_database(self) -> None:
        root = self.root / "missing"
        assets = LocalCatalogAssets(root, KEY, self.manifest)
        self.assertIsNone(await assets.provider_image("https://example.test/image.png", ("canboso", "original-123")))
        self.assertFalse(root.exists())

    def reviewed_entry(self):
        return {"provider_id": "canboso", "product_id": "original-123", "source_url": "https://example.test/image.png",
                "sha256": self.digest, "content_verified": True}

    def set_review(self, entries):
        self.assets.restock_manifest = self.root / "restock-images.json"
        self.assets.restock_manifest.write_text(json.dumps({"version": 1, "entries": entries}), encoding="utf-8")

    async def test_downloaded_image_with_valid_hash_is_not_automatically_approved_for_restock(self):
        self.set_review([])
        self.assertIsNotNone(await self.assets.provider_image("https://example.test/image.png", ("canboso", "original-123")))
        self.assertIsNone(await self.assets.restock_image("https://example.test/image.png", ("canboso", "original-123")))

    async def test_restock_review_requires_exact_provider_product_source_and_original_digest(self):
        entry = self.reviewed_entry()
        self.set_review([entry])
        self.assertIsNotNone(await self.assets.restock_image(entry["source_url"], ("canboso", "original-123")))
        # Incluso si dos IDs comparten el mismo archivo, la aprobación no se comparte.
        self.assertIsNone(await self.assets.restock_image(entry["source_url"], ("canboso", "second-original-id")))
        self.assertIsNone(await self.assets.restock_image(entry["source_url"], ("bite_store", "original-123")))
        for change in ({"sha256": "0" * 64}, {"source_url": "https://example.test/other.png"},
                       {"content_verified": False}, {"provider_id": "bite_store"}):
            with self.subTest(fields=tuple(change)):
                self.set_review([{**entry, **change}])
                self.assertIsNone(await self.assets.restock_image(entry["source_url"], ("canboso", "original-123")))
        self.assertIsNotNone(await self.assets.provider_image(entry["source_url"], ("canboso", "original-123")))

    async def test_restock_revocation_duplicate_or_corrupt_manifest_fails_closed(self):
        entry = self.reviewed_entry()
        self.set_review([entry])
        self.assertIsNotNone(await self.assets.restock_image(entry["source_url"], ("canboso", "original-123")))
        self.set_review([entry, entry])
        self.assertIsNone(await self.assets.restock_image(entry["source_url"], ("canboso", "original-123")))
        self.assets.restock_manifest.write_text("not-json", encoding="utf-8")
        self.assertIsNone(await self.assets.restock_image(entry["source_url"], ("canboso", "original-123")))
        self.assets.restock_manifest.unlink()
        self.assertIsNone(await self.assets.restock_image(entry["source_url"], ("canboso", "original-123")))

    async def test_review_does_not_bypass_missing_or_tampered_original_file(self):
        entry = self.reviewed_entry()
        self.set_review([entry])
        self.image_path.write_bytes(b"wrong-image")
        self.assertIsNone(await self.assets.restock_image(entry["source_url"], ("canboso", "original-123")))
        self.image_path.unlink()
        self.assertIsNone(await self.assets.restock_image(entry["source_url"], ("canboso", "original-123")))

    async def test_application_restock_uses_reviewed_resolver_without_catalog_fallback(self):
        database = Database(self.root / "restock-app.sqlite3")
        database.initialize()
        settings = Settings(token="123456:" + "A" * 35, canboso_api_key=KEY, bite_store_api_key=KEY,
                            extraction_path=self.store.root)
        app = build_application(settings, database)
        product = product_payload()
        with patch.object(LocalCatalogAssets, "restock_image", new=AsyncMock(return_value=None)) as reviewed, \
             patch.object(LocalCatalogAssets, "provider_image", new=AsyncMock(side_effect=AssertionError("No usar originales sin revisión"))):
            try:
                engines = app.bot_data["restock_services"]
                self.assertIsNone(await engines["canboso"].announcer.image(parse_product(product)))
                reviewed.assert_awaited_once_with(product["image"], ("canboso", product["productId"]))
                self.assertIsNone(await engines["bite_store"].announcer.image(parse_product(product)))
            finally:
                await app.post_shutdown(app)

    async def test_unreviewed_supplier_image_sends_text_and_callback_instead_of_photo(self):
        self.set_review([])
        database = Database(self.root / "image-fallback.sqlite3")
        database.initialize()
        product = replace(parse_product(product_payload()), market_current=True)
        items = await CatalogService(ProviderRegistry(()), database).price_products("canboso", (product,))
        event = {"id": "synthetic", "provider_id": "canboso", "product_id": product.external_id,
                 "kind": "restocked", "previous_stock": "0", "stock": str(product.stock)}
        delivery = SimpleNamespace(next_notification_at=lambda channel: 0, claim_batch=lambda *args: "attempt", finish_batch=Mock())
        bot = SimpleNamespace(send_message=AsyncMock(return_value=SimpleNamespace(message_id=5)), send_photo=AsyncMock())
        async def image(candidate):
            return await self.assets.restock_image(candidate.image_url, ("canboso", candidate.external_id))
        announcer = RestockAnnouncer(delivery, bot, "101", image, private_chat=True, clock=lambda: 1000)
        await announcer.publish([event], items, 1000)
        bot.send_message.assert_awaited_once()
        bot.send_photo.assert_not_awaited()
        button = bot.send_message.call_args.kwargs["reply_markup"].inline_keyboard[0][0]
        self.assertIsNone(button.url)
        self.assertEqual(button.callback_data, "catalog:show:" + items[0].key)
        delivery.finish_batch.assert_called_once_with("attempt", "sent", message_id=5)

    def test_known_bouquet_digest_is_not_approved_for_the_chatgpt_product(self):
        manifest = json.loads(DEFAULT_RESTOCK_MANIFEST.read_text(encoding="utf-8"))
        self.assertFalse(any(entry.get("provider_id") == "canboso"
                             and entry.get("product_id") == "6ae497d1d8eb770c7f2802d8"
                             and entry.get("sha256") == "495e17d8559f976cfe836325bab7f821f3ff18c73b6cd1648a337d3cec8b3980"
                             and entry.get("content_verified") is True for entry in manifest["entries"]))

    async def test_snapshot_application_uses_local_products_and_images_without_network(self) -> None:
        database = Database(self.root / "shop.sqlite3")
        database.initialize()
        settings = Settings(token="123456:" + "A" * 35, canboso_api_key=KEY, extraction_path=self.store.root, catalog_source="snapshot")
        with patch("jv_supply.providers.canboso.CanbosoProvider.catalog_document", new=AsyncMock(side_effect=AssertionError("No debe consultar la API"))):
            app = build_application(settings, database)
            handlers = app.handlers[0][0].callback.__self__
            try:
                listing = await handlers.catalog.render("menu:products")
                self.assertEqual(listing.text, "JV Supply | Productos\n\nSelecciona un producto para ver sus detalles.")
                selections = [button for row in listing.markup.inline_keyboard for button in row
                              if button.callback_data.startswith("catalog:show:")]
                self.assertEqual(len(selections), 2)
                self.assertEqual((listing.total, listing.page, listing.pages), (2, 0, 1))
                self.assertFalse(any(button.text in ("1/1", "⬅️", "➡️")
                                    for row in listing.markup.inline_keyboard for button in row))
                items, failed = await handlers.catalog.service.items()
                self.assertFalse(failed)
                self.assertEqual([item.product.external_id for item in items], ["original-123", "second-original-id"])
                self.assertEqual([button.callback_data for button in selections],
                                 [f"catalog:show:{item.key}:0" for item in items])
                handlers.catalog_images._download = AsyncMock(side_effect=AssertionError("No debe descargar imágenes"))
                for button, item in zip(selections, items):
                    card = await handlers.catalog.render(button.callback_data)
                    self.assertTrue(card.text.startswith(item.product.name + "\n\n"))
                    self.assertIsNone(card.photo)
                    asset = await handlers.catalog_images.get("https://example.test/image.png", ("canboso", item.product.external_id))
                    self.assertIsNotNone(asset)
                    self.assertTrue(asset.data)
                self.assertIsNone(handlers.catalog_images._client)
                self.assertIsNone(await handlers.catalog_images.get("https://example.test/missing.png", ("canboso", "missing")))
                handlers.catalog_images._download.assert_not_awaited()
            finally:
                await app.post_shutdown(app)
