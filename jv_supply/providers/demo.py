"""Catálogo de prueba explícito, sin red ni transacciones."""

from decimal import Decimal

from ..catalog import Product
from ..money import Money


class DemoProvider:
    provider_id = "demo"

    async def products(self) -> tuple[Product, ...]:
        return (Product("demo-001", "Producto digital de demostración", "Pruebas",
                        Money(Decimal("10.00"), "USD")),)
