"""Coordina lecturas HTTP frescas de productos entre catálogo y restock."""

import asyncio
import math
import time
from collections.abc import Awaitable, Callable

from .base import CatalogProvider, ProviderError, ProviderRateLimited


class FreshProducts:
    def __init__(self, provider: CatalogProvider, *, clock: Callable[[], float] = time.monotonic,
                 sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
                 min_interval: float = 2.01, wait_for_slot: bool = True) -> None:
        if not math.isfinite(min_interval) or min_interval <= 0:
            raise ValueError("Intervalo de proveedor inválido.")
        self.provider, self.provider_id = provider, provider.provider_id
        self.clock, self.sleep = clock, sleep
        self._next = self._retry_at = 0.0
        self._lock = asyncio.Lock()
        self.min_interval, self.wait_for_slot = min_interval, wait_for_slot
        self._generation = 0
        self._last_products = None
        self._completed_at = 0.0
        self.coalesced_reads = 0

    async def products(self) -> tuple:
        generation = self._generation
        async with self._lock:
            if self.clock() < self._retry_at:
                raise ProviderRateLimited(self._retry_at - self.clock())
            # Solo lectores que esperaban la MISMA consulta; las llamadas
            # posteriores siguen pasando por la puerta de límites habitual.
            if generation != self._generation and self._last_products is not None and 0 <= self.clock()-self._completed_at < 1:
                self.coalesced_reads += 1
                return self._last_products
            remaining = self._next - self.clock()
            if remaining > 0:
                # La reserva SQLite se toma antes de entrar aquí. Un desfase
                # subsegundo en el próximo ciclo no debe costar otro minuto.
                # Esperar conserva el intervalo HTTP; nunca anticipa la consulta.
                if not self.wait_for_slot and remaining >= 0.25:
                    raise ProviderRateLimited(remaining, local=True)
                await self.sleep(remaining)
            # Una solicitud cada 2,01 s: menos de 30 por minuto incluso si
            # coinciden el refresco del catálogo y el trabajo de restock.
            self._next = self.clock() + self.min_interval
            try:
                products = await self.provider.products()
            except ProviderRateLimited as error:
                self._retry_at = self.clock() + max(1, error.retry_after)
                raise
            except ProviderError:
                self._retry_at = self.clock() + self.min_interval
                raise
            self._last_products = products
            self._completed_at = self.clock()
            self._generation += 1
            return products
