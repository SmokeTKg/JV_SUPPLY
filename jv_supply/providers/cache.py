"""Caché de catálogo con exclusión mutua y espera entre solicitudes."""

import asyncio
import math
import time
from dataclasses import replace
from collections.abc import Callable

from ..catalog import Product
from .base import CatalogProvider, ProviderError, ProviderRateLimited


class CachedProvider:
    def __init__(self, provider: CatalogProvider, ttl: float = 60,
                 clock: Callable[[], float] = time.monotonic, *, stale_on_error: bool = False) -> None:
        if not math.isfinite(ttl) or ttl < 60:
            raise ValueError("La caché debe durar al menos 60 segundos.")
        self.provider_id = provider.provider_id
        self.provider = provider
        self.ttl = ttl
        self.clock = clock
        self.stale_on_error = stale_on_error
        self._lock = asyncio.Lock()
        self._products: tuple[Product, ...] | None = None
        self._expires = 0.0
        self._retry_at = 0.0

    async def products(self) -> tuple[Product, ...]:
        async with self._lock:
            now = self.clock()
            if self._products is not None and now < self._expires:
                return self._products
            if now < self._retry_at:
                if self.stale_on_error and self._products is not None:
                    return tuple(replace(product, market_current=False) for product in self._products)
                raise ProviderError("El catálogo está temporalmente ocupado. Inténtalo más tarde.")
            self._retry_at = now + 60
            try:
                products = await self.provider.products()
            except ProviderRateLimited as error:
                self._retry_at = self.clock() + max(60, error.retry_after)
                if self.stale_on_error and self._products is not None:
                    self._products = tuple(replace(product, market_current=False) for product in self._products)
                    return self._products
                raise
            except ProviderError:
                self._retry_at = self.clock() + 60
                if self.stale_on_error and self._products is not None:
                    self._products = tuple(replace(product, market_current=False) for product in self._products)
                    return self._products
                raise
            self._products = products
            self._expires = self.clock() + self.ttl
            return products
