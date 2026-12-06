"""Extractor explícito: no se inicia con el bot ni acepta claves por argumentos."""

import argparse
import asyncio
from pathlib import Path

from ..catalog_media import CatalogImages
from ..config import Settings
from ..providers.base import ProviderError, ProviderRateLimited
from ..providers.canboso import CanbosoProvider
from ..security import configure_logging
from .storage import ExtractionStore
from .sync import CatalogExtractor


async def run(settings: Settings, arguments: argparse.Namespace) -> int:
    if not settings.canboso_api_key:
        raise ValueError("Configure CANBOSO_API_KEY en .env.")
    workspace = Path(__file__).resolve().parents[2]
    root = (workspace / arguments.output).resolve()
    if not root.is_relative_to(workspace) or not root.is_relative_to((workspace / "data").resolve()):
        raise ValueError("La extracción debe guardarse dentro de data/ de JV-Supply.")
    store = ExtractionStore(root)
    await asyncio.to_thread(store.initialize)
    provider = CanbosoProvider(settings.canboso_api_key, timeout=settings.canboso_timeout)
    images = CatalogImages()
    extractor = CatalogExtractor(provider, store, settings.canboso_api_key,
                                 images=images, extra_secrets=(settings.token,))
    try:
        while True:
            delay = arguments.interval
            try:
                result = await extractor.sync(download_images=arguments.images)
                print(f"Instantánea {result.snapshot_id}; caché: {'sí' if result.cached else 'no'}.")
                print("JSON, SQLite e informe disponibles en el directorio de extracción.")
            except ProviderRateLimited as error:
                delay = max(delay, error.retry_after)
                print("Proveedor limitado; se respetará la espera sin reintentos continuos.")
                if not arguments.watch:
                    return 1
            except ProviderError:
                print("No se pudo consultar el catálogo; no se sustituyeron los datos anteriores.")
                if not arguments.watch:
                    return 1
            if not arguments.watch:
                return 0
            await asyncio.sleep(delay)
    finally:
        await images.aclose()
        await provider.aclose()


def main() -> int:
    parser = argparse.ArgumentParser(description="Extracción autorizada de productos Canboso, solo lectura.")
    parser.add_argument("--output", default="data/extraction", help="Directorio dentro del proyecto.")
    parser.add_argument("--images", action="store_true", help="Guardar originales públicos declarados en product.image.")
    parser.add_argument("--watch", action="store_true", help="Sincronizar periódicamente en primer plano.")
    parser.add_argument("--interval", type=int, default=300, help="Intervalo, mínimo 60 segundos.")
    arguments = parser.parse_args()
    if arguments.interval < 60:
        parser.error("El intervalo mínimo es de 60 segundos.")
    try:
        settings = Settings.load()
        configure_logging(settings.log_level, settings.token, settings.canboso_api_key)
        return asyncio.run(run(settings, arguments))
    except KeyboardInterrupt:
        return 0
    except Exception as error:
        print(f"No se completó la extracción ({type(error).__name__}). Revisa configuración, permisos y conectividad.")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
