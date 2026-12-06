"""Actualiza datos comerciales sin reordenar ni escribir la extracción base."""

from dataclasses import replace
import time
from collections.abc import Callable

from ..catalog import Product
from .base import CatalogProvider, ProviderError, ProviderRateLimited
from .cache import CachedProvider


def market_values(original: Product, latest: Product, verified: bool) -> Product:
    # El nombre y el emoji de la API se conservan tal como llegan, incluso
    # cuando difieren de la instantánea que fija el orden del catálogo.
    return replace(original, name=latest.name, emoji=latest.emoji,
                   description=latest.description,
                   cost=latest.cost, available=latest.available,
                   stock=latest.stock, sold=latest.sold, market_current=verified)


class LiveSnapshotCatalogProvider:
    provider_id = "canboso"

    def __init__(self, snapshot: CatalogProvider, live: CatalogProvider,
                 clock: Callable[[], float] = time.monotonic, *, current_only: bool = False) -> None:
        self.snapshot = snapshot
        self.live = live
        self.clock = clock
        self.current_only = current_only
        self.manages_cache = isinstance(live, CachedProvider)
        self._retry_at = 0.0
        self._cached: tuple[Product, ...] | None = None

    async def products(self) -> tuple[Product, ...]:
        try:
            original = await self.snapshot.products()
        except ProviderError:
            original = ()  # Una clave nueva puede no tener extracción local todavía.
        previous = {product.external_id: product for product in self._cached or ()}
        fallback = tuple(market_values(product, previous.get(product.external_id, product), False) for product in original)
        if self.current_only and self._cached is not None:
            fallback = tuple(replace(product, market_current=False) for product in self._cached)
        if not self.manages_cache and self.clock() < self._retry_at:
            return self._cached if self._cached is not None else fallback
        self._retry_at = self.clock() + 60
        try:
            current = {product.external_id: product for product in await self.live.products()}
        except ProviderRateLimited as error:
            self._retry_at = self.clock() + max(60, error.retry_after)
            self._cached = fallback
            return fallback
        except ProviderError:
            self._retry_at = self.clock() + 60
            self._cached = fallback
            return fallback
        products = []
        saved_by_id = {product.external_id: product for product in fallback}
        for product in original:
            saved = saved_by_id.get(product.external_id, replace(product, market_current=False))
            latest = current.get(product.external_id)
            if latest is None:
                if not self.current_only:
                    products.append(replace(saved, available=None, stock=None))
            else:
                products.append(market_values(product, latest, latest.market_current is not False))
        # Mantiene las posiciones históricas y añade ofertas reales posteriores.
        original_ids = {product.external_id for product in original}
        if self.current_only:
            products.extend(product for key, product in current.items() if key not in original_ids)
        self._cached = tuple(products)
        return self._cached
