"""Contrato de catálogo; no expone operaciones de compra."""

from typing import Protocol

from ..catalog import Product


class ProviderError(Exception):
    """Error seguro de integración, sin credenciales ni cuerpos externos."""


class ProviderRateLimited(ProviderError):
    def __init__(self, retry_after: float, *, local: bool = False) -> None:
        super().__init__("El catálogo está temporalmente ocupado. Inténtalo más tarde.")
        self.retry_after = retry_after
        self.local = local


class CatalogProvider(Protocol):
    provider_id: str

    async def products(self) -> tuple[Product, ...]: ...


class ProviderRegistry:
    def __init__(self, providers: tuple[CatalogProvider, ...]) -> None:
        self._providers: dict[str, CatalogProvider] = {}
        for provider in providers:
            if not provider.provider_id or provider.provider_id in self._providers:
                raise ValueError("Identificador de proveedor vacío o duplicado.")
            self._providers[provider.provider_id] = provider

    def all(self) -> tuple[CatalogProvider, ...]:
        return tuple(self._providers.values())

    def get(self, provider_id: str) -> CatalogProvider:
        try:
            return self._providers[provider_id]
        except KeyError:
            raise ProviderError("Proveedor no disponible.") from None
