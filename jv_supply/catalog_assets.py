"""Lectura de originales extraídos y logos locales autorizados por ID exacto."""

import asyncio
import hashlib
import json
import sqlite3
from collections import OrderedDict
from pathlib import Path

from .catalog_media import CatalogImage, normalize_photo, product_photo
from .extraction.documents import account_scope


DEFAULT_MANIFEST = Path(__file__).with_name("assets") / "official_logos.json"
DEFAULT_RESTOCK_MANIFEST = Path(__file__).with_name("assets") / "verified_product_images.json"


class LocalCatalogAssets:
    def __init__(self, root: Path, api_key: str, manifest: Path = DEFAULT_MANIFEST, *,
                 restock_manifest: Path = DEFAULT_RESTOCK_MANIFEST) -> None:
        self.root = root.resolve()
        self.scope = account_scope(api_key)
        self.manifest = manifest
        self.restock_manifest = restock_manifest
        self._cache: OrderedDict[tuple, CatalogImage] = OrderedDict()
        self._lock = asyncio.Lock()

    def _read(self, path: Path, allowed_root: Path, digest: str) -> CatalogImage | None:
        path = path.resolve()
        if not path.is_relative_to(allowed_root.resolve()) or not path.is_file():
            return None
        stat = path.stat()
        if stat.st_size > 5_000_000:
            return None
        key = (str(path), stat.st_mtime_ns, stat.st_size, digest)
        if key in self._cache:
            self._cache.move_to_end(key)
            return self._cache[key]
        original = path.read_bytes()
        if hashlib.sha256(original).hexdigest() != digest:
            return None
        image = normalize_photo(original)
        if image:
            self._cache[key] = image
            while len(self._cache) > 32:
                self._cache.popitem(last=False)
        return image

    def _content_verified(self, product_ref: tuple[str, str], source: str, digest: str) -> bool:
        # El hash y el formato prueban integridad; no prueban relación comercial.
        manifest = self.restock_manifest
        if not manifest.is_file() or manifest.stat().st_size > 256_000:
            return False
        document = json.loads(manifest.read_text(encoding="utf-8"))
        if not isinstance(document, dict) or document.get("version") != 1 or not isinstance(document.get("entries"), list):
            return False
        matches = [entry for entry in document["entries"] if isinstance(entry, dict)
                   and (entry.get("provider_id"), entry.get("product_id")) == product_ref]
        if len(matches) != 1:
            return False
        entry = matches[0]
        return (entry.get("content_verified") is True and entry.get("sha256") == digest
                and product_photo(entry.get("source_url"), product_ref[0]) == source)

    def _provider_image(self, image: str | None, product_ref: tuple[str, str] | None, *,
                        require_product_review: bool = False) -> CatalogImage | None:
        if not product_ref or product_ref[0] != "canboso":
            return None
        database = self.root / "piggyai.sqlite3"
        connection = sqlite3.connect(database.as_uri() + "?mode=ro", uri=True, timeout=5)
        connection.row_factory = sqlite3.Row
        try:
            row = connection.execute(
                "SELECT e.relative_path,e.digest,e.source_url,p.image FROM snapshots s "
                "JOIN extracted_products p ON p.snapshot_id=s.id "
                "JOIN image_evidence e ON e.snapshot_id=p.snapshot_id AND e.position=p.position "
                "WHERE s.scope=? AND s.origin='api' AND p.external_id=? "
                "AND e.status='imagen_publica_del_proveedor' AND e.source_url=? "
                "ORDER BY s.created_at DESC,s.rowid DESC,p.position LIMIT 1",
                (self.scope, product_ref[1], product_photo(image, "canboso")),
            ).fetchone()
        finally:
            connection.close()
        if not row or not row["relative_path"] or not row["digest"]:
            return None
        declared = product_photo(image, "canboso")
        if declared != row["source_url"] or product_photo(row["image"], "canboso") != declared:
            return None
        if require_product_review and not self._content_verified(product_ref, declared, row["digest"]):
            return None
        return self._read(self.root / row["relative_path"], self.root / "images", row["digest"])

    async def provider_image(self, image: str | None, product_ref: tuple[str, str] | None) -> CatalogImage | None:
        async with self._lock:
            try:
                return await asyncio.to_thread(self._provider_image, image, product_ref)
            except (OSError, ValueError, sqlite3.Error):
                return None

    async def restock_image(self, image: str | None, product_ref: tuple[str, str] | None) -> CatalogImage | None:
        """Solo originales cuyo contenido fue revisado para este proveedor e ID.

        No descarga, busca por nombres ni utiliza logos o imágenes de sustitución.
        Una imagen pública de la API no equivale a una imagen comercial aprobada.
        """
        async with self._lock:
            try:
                return await asyncio.to_thread(self._provider_image, image, product_ref, require_product_review=True)
            except (OSError, ValueError, sqlite3.Error):
                return None

    def _official_logo(self, product_ref: tuple[str, str] | None) -> CatalogImage | None:
        if not product_ref or not self.manifest.is_file() or self.manifest.stat().st_size > 256_000:
            return None
        document = json.loads(self.manifest.read_text(encoding="utf-8"))
        if not isinstance(document, dict) or document.get("version") != 1 or not isinstance(document.get("entries"), list):
            return None
        matches = [entry for entry in document["entries"] if isinstance(entry, dict)
                   and (entry.get("provider_id"), entry.get("product_id")) == product_ref]
        if len(matches) != 1:
            return None
        entry = matches[0]
        source = product_photo(entry.get("source_url"), "")
        if entry.get("verified") is not True or not isinstance(entry.get("brand"), str) or not entry["brand"].strip():
            return None
        if not source or not source.startswith("https://") or not isinstance(entry.get("path"), str) or not isinstance(entry.get("sha256"), str):
            return None
        root = self.manifest.parent / "logos"
        return self._read(root / entry["path"], root, entry["sha256"])

    async def official_logo(self, product_ref: tuple[str, str] | None) -> CatalogImage | None:
        async with self._lock:
            try:
                return await asyncio.to_thread(self._official_logo, product_ref)
            except (OSError, ValueError):
                return None
