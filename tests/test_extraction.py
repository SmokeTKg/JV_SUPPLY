"""Extracción simulada: no se usan claves reales ni conexiones externas."""

import asyncio
import hashlib
import json
import sqlite3
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from urllib.parse import quote

import httpx

from jv_supply.catalog_media import CatalogImages
from jv_supply.catalog_service import CatalogService
from jv_supply.catalog_ui import CatalogView
from jv_supply.extraction.documents import account_scope, clean_document, parse_document
from jv_supply.extraction.report import coverage_report
from jv_supply.extraction.storage import ExtractionStore
from jv_supply.extraction.sync import CatalogExtractor, SnapshotCatalogProvider
from jv_supply.db.database import Database
from jv_supply.providers.base import ProviderError, ProviderRateLimited, ProviderRegistry
from jv_supply.providers.canboso import CanbosoProvider, PRODUCTS_URL
from tests.test_canboso import envelope, product_payload
from tests.test_catalog_images import image_data, public_test_address


FAKE_KEY = "api-key-ficticia-extraccion+/="


def document() -> str:
    return json.dumps(envelope(), ensure_ascii=False)


class ExtractionTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.store = ExtractionStore(self.root / "extraction")
        self.store.initialize()
        self.now = [1000.0]
        self.provider = SimpleNamespace(catalog_document=AsyncMock(return_value=document()))
        self.extractor = CatalogExtractor(self.provider, self.store, FAKE_KEY,
                                          clock=lambda: self.now[0], origin="simulado")

    async def test_full_document_unknown_fields_order_duplicates_and_invalid_records_are_retained(self) -> None:
        first = product_payload()
        first["unknown"] = {"nested": [True, None, {"future": "conservado"}]}
        second = product_payload()
        second["name"] = "Segundo con el mismo identificador"
        raw = json.dumps({**envelope([first, second, "registro-no-estandar"]), "newEnvelopeField": {"any": 42}}, ensure_ascii=False)
        self.provider.catalog_document.return_value = raw
        result = await self.extractor.sync()
        saved = self.store.snapshot(result.snapshot_id)
        self.assertEqual(saved["document"], raw)
        exported = self.store.root / "snapshots" / f"{result.snapshot_id}.json"
        self.assertEqual(exported.read_text(encoding="utf-8"), raw)
        with self.store.connect() as connection:
            rows = connection.execute("SELECT * FROM extracted_products ORDER BY position").fetchall()
        self.assertEqual([row["position"] for row in rows], [0, 1, 2])
        self.assertEqual(rows[0]["external_id"], rows[1]["external_id"])
        self.assertEqual(parse_document(rows[0]["raw_json"])["unknown"]["nested"][2]["future"], "conservado")
        self.assertEqual(parse_document(rows[2]["raw_json"]), "registro-no-estandar")

    async def test_amounts_are_preserved_without_float_conversion(self) -> None:
        raw = document().replace('"amount": 10000', '"amount": 10000.1234567890123456789')
        self.provider.catalog_document.return_value = raw
        result = await self.extractor.sync()
        with self.store.connect() as connection:
            row = connection.execute("SELECT price_amount,currency FROM extracted_products").fetchone()
        self.assertEqual(tuple(row), ("10000.1234567890123456789", "VND"))
        self.assertEqual(parse_document(self.store.snapshot(result.snapshot_id)["document"])["products"][0]["price"]["amount"], Decimal("10000.1234567890123456789"))

    async def test_known_credentials_are_removed_from_every_export_and_sqlite(self) -> None:
        payload = envelope()
        payload["echo"] = {FAKE_KEY: FAKE_KEY, "url": "https://example.test/?key=" + quote(FAKE_KEY, safe="")}
        self.provider.catalog_document.return_value = json.dumps(payload)
        result = await self.extractor.sync()
        self.assertGreater(self.store.snapshot(result.snapshot_id)["redactions"], 0)
        for path in self.store.root.rglob("*"):
            if path.is_file():
                content = path.read_bytes()
                self.assertNotIn(FAKE_KEY.encode(), content)
                self.assertNotIn(quote(FAKE_KEY, safe="").encode(), content)

    async def test_redaction_keeps_json_numbers_as_numbers(self) -> None:
        cleaned, count = clean_document('{"secret":"test-secret","amount":0.1234567890123456789}', ("test-secret",))
        self.assertEqual(count, 1)
        self.assertEqual(parse_document(cleaned)["amount"], Decimal("0.1234567890123456789"))
        self.assertNotIn('"0.123456789', cleaned)

    async def test_repeated_sync_uses_cache_and_survives_restart(self) -> None:
        first = await self.extractor.sync()
        restarted = CatalogExtractor(self.provider, self.store, FAKE_KEY, clock=lambda: self.now[0], origin="simulado")
        second = await restarted.sync()
        self.assertEqual(first.snapshot_id, second.snapshot_id)
        self.assertTrue(second.cached)
        self.provider.catalog_document.assert_awaited_once()
        report = (self.store.root / "snapshots" / f"{first.snapshot_id}.md").read_text(encoding="utf-8")
        self.assertIn("no es una nueva consulta", report)

    async def test_new_snapshot_is_created_after_interval(self) -> None:
        first = await self.extractor.sync()
        self.now[0] += 61
        second = await self.extractor.sync()
        self.assertNotEqual(first.snapshot_id, second.snapshot_id)
        self.assertEqual(len(list((self.store.root / "snapshots").glob("*.json"))), 2)

    async def test_429_persists_retry_after_without_retries(self) -> None:
        self.provider.catalog_document.side_effect = [ProviderRateLimited(300), document()]
        with self.assertRaises(ProviderRateLimited):
            await self.extractor.sync()
        self.now[0] = 1299
        with self.assertRaises(ProviderRateLimited):
            await self.extractor.sync()
        self.provider.catalog_document.assert_awaited_once()
        self.now[0] = 1300
        self.assertFalse((await self.extractor.sync()).cached)
        self.assertEqual(self.provider.catalog_document.await_count, 2)

    async def test_invalid_response_does_not_overwrite_last_snapshot(self) -> None:
        first = await self.extractor.sync()
        self.now[0] += 61
        self.provider.catalog_document.return_value = '{"success":false,"products":[]}'
        with self.assertRaises(ValueError):
            await self.extractor.sync()
        self.assertEqual(self.store.latest(account_scope(FAKE_KEY))["id"], first.snapshot_id)

    async def test_sqlite_transaction_rolls_back_on_invalid_origin(self) -> None:
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.save(account_scope(FAKE_KEY), document(), 1000, secrets=(FAKE_KEY,), origin="inventado")
        self.assertIsNone(self.store.latest(account_scope(FAKE_KEY)))

    async def test_json_export_can_be_recovered_after_filesystem_failure(self) -> None:
        with patch.object(self.store, "export", side_effect=OSError("disco no disponible")):
            with self.assertRaises(OSError):
                await self.extractor.sync()
        snapshot = self.store.latest(account_scope(FAKE_KEY))
        self.assertEqual(snapshot["exported"], 0)
        self.store.repair_exports()
        self.assertEqual(self.store.snapshot(snapshot["id"])["exported"], 1)
        self.assertTrue((self.store.root / "snapshots" / f"{snapshot['id']}.json").is_file())

    async def test_atomic_claim_limits_concurrent_extractors(self) -> None:
        results = await asyncio.gather(*(asyncio.to_thread(self.store.claim, account_scope(FAKE_KEY), 1000) for _ in range(8)))
        self.assertEqual(sum(result[0] for result in results), 1)

    async def test_global_limit_and_account_isolation(self) -> None:
        await self.extractor.sync()
        other = CatalogExtractor(self.provider, self.store, "otra-clave-ficticia", clock=lambda: self.now[0], origin="simulado")
        with self.assertRaises(ProviderRateLimited):
            await other.sync()
        with self.assertRaises(ProviderError):
            await SnapshotCatalogProvider(self.store, "otra-clave-ficticia").products()

    async def test_report_distinguishes_api_schema_images_and_missing_visual_evidence(self) -> None:
        result = await self.extractor.sync()
        report = coverage_report(self.store, result.snapshot_id)
        self.assertIn("**simulado**", report)
        self.assertIn("respuesta.products[].price.amount", report)
        self.assertIn("Saldo: ruta conocida", report)
        self.assertIn("ninguna evidencia", report)
        self.assertNotIn(FAKE_KEY, report)

    async def test_original_images_are_saved_unchanged_with_provenance_and_digest(self) -> None:
        original = image_data("blue")
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda request: httpx.Response(200, content=original))) as client:
            images = CatalogImages(client=client, address_check=public_test_address)
            self.extractor.images = images
            result = await self.extractor.sync(download_images=True)
        evidence = self.store.images(result.snapshot_id)[0]
        self.assertEqual(evidence["status"], "imagen_publica_del_proveedor")
        self.assertEqual(evidence["digest"], hashlib.sha256(original).hexdigest())
        self.assertEqual((self.store.root / evidence["relative_path"]).read_bytes(), original)
        self.assertEqual(evidence["source_url"], "https://example.test/image.png")

    async def test_image_cache_does_not_extend_original_verification_date(self) -> None:
        self.extractor.images = SimpleNamespace(original=AsyncMock(return_value=image_data()))
        first = await self.extractor.sync(download_images=True)
        self.now[0] += 61
        second = await self.extractor.sync(download_images=True)
        self.extractor.images.original.assert_awaited_once()
        self.assertEqual(self.store.images(first.snapshot_id)[0]["checked_at"], self.store.images(second.snapshot_id)[0]["checked_at"])
        self.now[0] = 4601
        await self.extractor.sync(download_images=True)
        self.assertEqual(self.extractor.images.original.await_count, 2)

    async def test_missing_and_failed_images_are_not_replaced_with_fictional_logos(self) -> None:
        payload = envelope([product_payload(), {"productId": "without-image"}])
        self.provider.catalog_document.return_value = json.dumps(payload)
        self.extractor.images = SimpleNamespace(original=AsyncMock(return_value=None))
        result = await self.extractor.sync(download_images=True)
        self.assertEqual([row["status"] for row in self.store.images(result.snapshot_id)],
                         ["no_disponible_o_no_decodificable", "sin_imagen_declarada"])
        self.now[0] += 61
        await self.extractor.sync(download_images=True)
        self.extractor.images.original.assert_awaited_once()

    async def test_snapshot_adapter_preserves_order_currency_and_existing_markup(self) -> None:
        await self.extractor.sync()
        provider = SnapshotCatalogProvider(self.store, FAKE_KEY)
        database = Database(self.root / "shop.sqlite3")
        database.initialize()
        items, failed = await CatalogService(ProviderRegistry((provider,)), database).items()
        self.assertFalse(failed)
        self.assertEqual(items[0].product.external_id, "original-123")
        self.assertEqual(str(items[0].sale_price), "13000 VND")
        self.assertFalse(items[0].product.market_current)
        listing = await CatalogView(CatalogService(ProviderRegistry((provider,)), database)).render("menu:products")
        self.assertIn("Stock: Por confirmar", listing.markup.inline_keyboard[0][0].text)
        self.assertNotIn("guardados", listing.text)

    async def test_only_documented_products_get_is_called(self) -> None:
        requests = []
        def respond(request: httpx.Request) -> httpx.Response:
            requests.append(request)
            self.assertEqual(request.method, "GET")
            self.assertEqual(str(request.url.copy_with(query=None)), PRODUCTS_URL)
            self.assertEqual(dict(request.url.params), {"key": FAKE_KEY})
            return httpx.Response(200, content=document().encode())
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            provider = CanbosoProvider(FAKE_KEY, client=client)
            extractor = CatalogExtractor(provider, self.store, FAKE_KEY, origin="simulado", clock=lambda: self.now[0])
            await extractor.sync()
        self.assertEqual(len(requests), 1)
