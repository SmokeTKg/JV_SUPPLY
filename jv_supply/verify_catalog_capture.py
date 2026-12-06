"""Valida capturas locales con los adaptadores reales, sin API ni mensajes.

Uso: python -m jv_supply.verify_catalog_capture
No abre la base real. El render se verifica sobre SQLite temporal y datos guardados.
"""

import asyncio
import json
import tempfile
from dataclasses import dataclass, replace
from decimal import Decimal
from pathlib import Path

from .catalog_service import CatalogService
from .catalog_ui import CatalogView, PAGE_SIZE
from .db.database import Database
from .extraction.documents import parse_document
from .providers.base import ProviderRegistry
from .providers.bite_store import page_metadata, parse_page_products
from .providers.canboso import parse_product as parse_canboso
from .providers.live_catalog import LiveSnapshotCatalogProvider
from .money import Money
from .product_categories import grouped, LABELS
from .preferences import UserPreferences
from .store_ui import StoreView
from .users import UserRepository


@dataclass
class CapturedProvider:
    provider_id: str
    captured: tuple

    async def products(self):
        return self.captured


async def validate(root=Path(".runtime")):
    manifest = json.loads((root / "bite-catalog-manifest.json").read_text(encoding="utf-8"))
    if manifest.get("complete") is not True:
        raise ValueError("Captura incompleta.")
    bite, seen, expected = [], set(), None
    for index, entry in enumerate(manifest["pages"], 1):
        # Solo archivos locales conocidos de captura; no rutas arbitrarias del manifiesto.
        payload = parse_document((root / f"bite-products-page-{index}.json").read_text(encoding="utf-8"))
        metadata = page_metadata(payload, index)
        if expected is not None and metadata != expected:
            raise ValueError("Las páginas no pertenecen al mismo catálogo.")
        expected = metadata
        for product in parse_page_products(payload):
            if product.external_id in seen:
                raise ValueError("Captura duplicada.")
            seen.add(product.external_id)
            bite.append(replace(product, market_current=False))
    if expected is None or len(manifest["pages"]) != expected[2] or len(bite) != expected[1] or len(bite) != manifest["total"]:
        raise ValueError("Faltan páginas o productos.")
    current = parse_document((root / "canboso-products-live.json").read_text(encoding="utf-8"))
    if current.get("success") is not True or not isinstance(current.get("products"), list):
        raise ValueError("Captura Canboso inválida.")
    canboso = tuple(replace(parse_canboso(data), market_current=False) for data in current["products"])
    if len({product.external_id for product in canboso}) != len(canboso):
        raise ValueError("Captura Canboso duplicada.")
    old_path = Path("data/extraction/snapshots/6fcbfe0e02d44da3b29b0e3002eb52cb.json")
    original = tuple(replace(parse_canboso(data), market_current=False)
                     for data in parse_document(old_path.read_text(encoding="utf-8"))["products"]) if old_path.is_file() else ()
    ordered = LiveSnapshotCatalogProvider(CapturedProvider("canboso", original), CapturedProvider("canboso", canboso), current_only=True)
    with tempfile.TemporaryDirectory() as directory:
        database = Database(Path(directory) / "capture-validation.sqlite3")
        database.initialize()
        service = CatalogService(ProviderRegistry((ordered, CapturedProvider("bite_store", tuple(bite)))), database, Decimal("30"))
        items, failed = await service.items()
        if failed or len(items) != len(bite) + len(canboso) or len({item.key for item in items}) != len(items):
            raise ValueError("No se pudo combinar el catálogo completo.")
        originals = {("canboso", product.external_id): product for product in canboso}
        originals.update({("bite_store", product.external_id): product for product in bite})
        for item in items:
            original = originals[(item.provider_id, item.product.external_id)]
            expected_price = Money(original.cost.amount * Decimal("1.30"), original.cost.currency).rounded()
            if item.product.name != original.name or item.product.description != original.description or item.sale_price != expected_price:
                raise ValueError("Nombre, descripción o precio final incorrectos.")
        view = CatalogView(service)
        pages = (len(items) + PAGE_SIZE - 1) // PAGE_SIZE
        for index in range(pages):
            listing = await view.render(f"catalog:list:{index}")
            buttons = [button for row in listing.markup.inline_keyboard for button in row
                       if button.callback_data.startswith("catalog:show:")]
            if len(buttons) != min(PAGE_SIZE, len(items) - index * PAGE_SIZE):
                raise ValueError("Paginación del catálogo incorrecta.")
        for index, item in enumerate(items):
            card = await view.render(f"catalog:show:{item.key}:{index // PAGE_SIZE}")
            if item.product.name not in card.text or str(item.sale_price) not in card.text:
                raise ValueError("Ficha incompleta.")
        UserRepository(database).register(1, "Validación local", None)
        store = StoreView(service, UserPreferences(database))
        for language in ("es", "en"):
            await store.render("menu:shop", 1, language)
            for category in grouped(items):
                screen = await store.render(f"shop:c:{category}", 1, language)
                if not any(button.callback_data.startswith("shop:p:") for row in screen.markup.inline_keyboard for button in row):
                    raise ValueError("Categoría real sin productos.")
            for page in range(pages):
                screen = await store.render(f"shop:l:all:a:{page}", 1, language)
                buttons = [button for row in screen.markup.inline_keyboard for button in row if button.callback_data.startswith("shop:p:")]
                if len(buttons) != min(PAGE_SIZE, len(items)-page*PAGE_SIZE):
                    raise ValueError("Paginación de tienda incorrecta.")
                if any(len(button.callback_data.encode()) > 64 for row in screen.markup.inline_keyboard for button in row):
                    raise ValueError("Callback demasiado largo.")
    return {"validation": "Adaptadores, precios y navegación con capturas; sin conexión en vivo",
            "canbosoProducts": len(canboso), "biteStoreProducts": len(bite), "combinedOffers": len(items),
            "bitePages": len(manifest["pages"]), "catalogPages": pages, "globalMarkupPercent": 30,
            "biteCurrencies": sorted({product.cost.currency for product in bite}),
            "categories": {LABELS[key]: len(products) for key, products in grouped(items).items()},
            "storeLanguagesChecked": ["es", "en"],
            "biteInStock": sum(product.stock is not None and product.stock > 0 for product in bite),
            "ordersAttempted": 0, "announcementsSent": 0, "realDatabaseModified": False}


def main():
    try:
        print(json.dumps(asyncio.run(validate()), ensure_ascii=False, indent=2))
        return 0
    except Exception:
        print("No se pudo validar la captura completa; no se muestran productos, claves ni datos privados.")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
