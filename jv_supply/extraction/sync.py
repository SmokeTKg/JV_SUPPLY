"""Sincronización acotada de productos y originales públicos autorizados."""

import asyncio
import hashlib
import time
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass, replace
from io import BytesIO

from PIL import Image

from ..catalog_media import CatalogImages, product_photo
from ..providers.base import ProviderError, ProviderRateLimited
from ..providers.canboso import CanbosoProvider, parse_product
from .documents import account_scope, parse_document
from .report import coverage_report
from .storage import ExtractionStore


@dataclass(frozen=True)
class SyncResult:
    snapshot_id: str
    cached: bool


class CatalogExtractor:
    def __init__(self, provider: CanbosoProvider, store: ExtractionStore, api_key: str, *,
                 images: CatalogImages | None = None, clock: Callable[[], float] = time.time,
                 origin: str = "api", extra_secrets: tuple[str, ...] = ()) -> None:
        if not api_key:
            raise ValueError("Se requiere la clave propia de Canboso.")
        self.provider = provider
        self.store = store
        self.scope = account_scope(api_key)
        self._secrets = (api_key, *extra_secrets)
        self.images = images
        self.clock = clock
        self.origin = origin

    async def sync(self, *, download_images: bool = False) -> SyncResult:
        await asyncio.to_thread(self.store.repair_exports)
        allowed, previous, remaining = await asyncio.to_thread(self.store.claim, self.scope, self.clock())
        if not allowed:
            if previous is None:
                raise ProviderRateLimited(remaining)
            snapshot_id, cached = previous, True
        else:
            try:
                document = await self.provider.catalog_document()
                snapshot_id = await asyncio.to_thread(
                    self.store.save, self.scope, document, self.clock(), secrets=self._secrets, origin=self.origin,
                )
            except ProviderRateLimited as error:
                await asyncio.to_thread(self.store.defer, self.scope, self.clock() + max(60, error.retry_after))
                raise
            except (ProviderError, ValueError):
                await asyncio.to_thread(self.store.defer, self.scope, self.clock() + 60)
                raise
            cached = False
        if download_images:
            await self.harvest_images(snapshot_id)
        report = await asyncio.to_thread(coverage_report, self.store, snapshot_id, cached)
        await asyncio.to_thread(self._save_report, snapshot_id, report)
        return SyncResult(snapshot_id, cached)

    def _save_report(self, snapshot_id: str, report: str) -> None:
        path = self.store.root / "snapshots" / f"{snapshot_id}.md"
        temporary = path.with_suffix(".md.part")
        temporary.write_text(report, encoding="utf-8")
        temporary.replace(path)

    async def harvest_images(self, snapshot_id: str) -> None:
        if self.images is None:
            raise ValueError("No se configuró el descargador de imágenes.")
        snapshot = await asyncio.to_thread(self.store.snapshot, snapshot_id)
        products = parse_document(snapshot["document"])["products"]
        for position, product in enumerate(products):
            image = product.get("image") if isinstance(product, dict) else None
            url = product_photo(image, "canboso") if isinstance(image, str) else None
            status = "sin_imagen_declarada" if not image else "origen_invalido"
            digest, relative = None, None
            checked_at = self.clock()
            if url and "[REDACTADO]" not in image and "%5BREDACTADO%5D" not in url:
                previous = await asyncio.to_thread(self.store.cached_image, url, self.clock())
                path = (self.store.root / previous["relative_path"]).resolve() if previous and previous["relative_path"] else None
                if previous and previous["status"] == "no_disponible_o_no_decodificable":
                    status, checked_at = previous["status"], previous["checked_at"]
                elif path and path.is_relative_to((self.store.root / "images").resolve()) and path.is_file() and hashlib.sha256(await asyncio.to_thread(path.read_bytes)).hexdigest() == previous["digest"]:
                    digest, relative, status = previous["digest"], previous["relative_path"], previous["status"]
                    checked_at = previous["checked_at"]
                else:
                    content = await self.images.original(url, "canboso")
                    status = "no_disponible_o_no_decodificable"
                    if content:
                        digest = hashlib.sha256(content).hexdigest()
                        with Image.open(BytesIO(content)) as picture:
                            extension = {"JPEG": "jpg", "PNG": "png", "WEBP": "webp", "GIF": "gif", "BMP": "bmp", "ICO": "ico"}[picture.format]
                        relative = f"images/{digest}.{extension}"
                        await asyncio.to_thread(self._save_original, relative, content)
                        status = "imagen_publica_del_proveedor"
            await asyncio.to_thread(self.store.save_image, snapshot_id, position, status, url, digest, relative, checked_at)

    def _save_original(self, relative: str, content: bytes) -> None:
        path = self.store.root / relative
        path.parent.mkdir(exist_ok=True)
        temporary = path.with_suffix(path.suffix + ".part")
        temporary.write_bytes(content)
        temporary.replace(path)


class SnapshotCatalogProvider:
    provider_id = "canboso"

    def __init__(self, store: ExtractionStore, api_key: str) -> None:
        self.store = store
        self.scope = account_scope(api_key)

    async def products(self) -> tuple:
        try:
            snapshot = await asyncio.to_thread(self.store.latest, self.scope)
        except (OSError, sqlite3.Error):
            raise ProviderError("No se puede leer la extracción local.") from None
        if not snapshot:
            raise ProviderError("No hay una instantánea de esta cuenta.")
        products = []
        seen = set()
        for raw in parse_document(snapshot["document"])["products"]:
            try:
                product = replace(parse_product(raw), market_current=False)
                if product.external_id not in seen:
                    products.append(product)
                    seen.add(product.external_id)
            except (ValueError, TypeError, ArithmeticError):
                continue
        return tuple(products)
