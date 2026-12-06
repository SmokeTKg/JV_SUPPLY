"""Navegación con caché pública SQLite; jamás se usa para detectar reposiciones."""

import asyncio
import json
import time
from dataclasses import replace

from .base import ProviderError, ProviderRateLimited
from .cache import CachedProvider
from ..restock_store import decode_product, encode_product


class PublicCatalogCache:
    def __init__(self, database, provider_id, scope):
        self.database, self.provider_id, self.scope = database, provider_id, scope

    def load(self):
        with self.database.connect() as connection:
            row = connection.execute("SELECT verified_at,products_json FROM provider_catalog_cache WHERE provider_id=? AND scope=?",
                                     (self.provider_id, self.scope)).fetchone()
            sync = connection.execute('SELECT last_attempt,last_error FROM restock_sync WHERE provider_id=? AND scope=?',
                                      (self.provider_id,self.scope)).fetchone()
            legacy = connection.execute("SELECT product_json FROM restock_inventory WHERE provider_id=? AND scope=? ORDER BY rowid",
                                        (self.provider_id, self.scope)).fetchall() if row is None else []
        try:
            if row is None:
                # El inventario conserva cantidades anteriores cuando la API no
                # confirma stock. Nunca elevarlo a fresco por la fecha del ciclo.
                return (0, tuple(decode_product(item[0]) for item in legacy)) if legacy else None
            # Un fallo posterior observado por el monitor invalida la etiqueta de
            # frescura, sin borrar cantidades conocidas ni convertirlas en cero.
            failed = sync and sync['last_error'] in {'api_error','api_429','unverified_or_invalid','internal_error'} and sync['last_attempt'] >= row[0]
            return (0 if failed else row[0]), tuple(decode_product(document) for document in json.loads(row[1]))
        except (ValueError, TypeError, KeyError):
            return None

    def save(self, products, verified_at):
        if any(product.market_current is not True for product in products):
            raise ProviderError("La caché solo admite una respuesta verificada.")
        document = json.dumps([encode_product(product) for product in products], ensure_ascii=False)
        with self.database.connect() as connection:
            connection.execute("INSERT INTO provider_catalog_cache VALUES(?,?,?,?) ON CONFLICT(provider_id,scope) DO UPDATE SET "
                               "verified_at=excluded.verified_at,products_json=excluded.products_json "
                               "WHERE excluded.verified_at>=provider_catalog_cache.verified_at",
                               (self.provider_id, self.scope, verified_at, document))

    def retry_at(self):
        with self.database.connect() as connection:
            row = connection.execute('SELECT next_poll,last_error FROM restock_sync WHERE provider_id=? AND scope=?',
                                     (self.provider_id,self.scope)).fetchone()
        return row['next_poll'] if row and row['last_error'] in {'api_429','api_error','unverified_or_invalid','internal_error'} else 0


class PersistentCatalogProvider(CachedProvider):
    def __init__(self, provider, cache, *, clock=time.time):
        super().__init__(provider, clock=clock)
        self.cache = cache

    async def products(self):
        async with self._lock:
            saved = await asyncio.to_thread(self.cache.load)
            now = self.clock()
            if saved is not None and saved[0] > 0 and 0 <= now - saved[0] < self.ttl:
                return tuple(replace(product, market_current=True) for product in saved[1])
            retry_at = max(self._retry_at,await asyncio.to_thread(self.cache.retry_at))
            if now < retry_at:
                if saved is not None:
                    return saved[1]  # decode_product siempre marca guardado/sin verificar.
                raise ProviderRateLimited(retry_at - now)
            try:
                products = await self.provider.products()
            except ProviderError as error:
                self._retry_at = self.clock() + max(60, getattr(error, "retry_after", 60))
                saved = await asyncio.to_thread(self.cache.load)
                if saved is not None:
                    return saved[1]
                raise
            # El inicio de la lectura es una cota conservadora: finalizar tarde
            # no convierte una respuesta antigua en la fotografía más reciente.
            await asyncio.to_thread(self.cache.save, products, now)
            latest = await asyncio.to_thread(self.cache.load)
            if latest is not None and latest[0] == 0:
                return latest[1]  # Un fallo posterior del monitor conserva la marca de desactualizado.
            if latest is not None and latest[0] > now:
                fresh = 0 <= self.clock()-latest[0] < self.ttl
                return tuple(replace(product,market_current=fresh) for product in latest[1])
            if not 0 <= self.clock()-now < self.ttl:
                return tuple(replace(product,market_current=False) for product in products)
            return products
