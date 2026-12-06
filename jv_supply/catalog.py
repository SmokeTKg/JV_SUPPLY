"""Modelos de catálogo independientes de cada API externa."""

from dataclasses import dataclass
from decimal import Decimal

from .money import Money, validate_decimal


@dataclass(frozen=True)
class Product:
    external_id: str
    name: str
    category: str
    cost: Money
    description: str = ""
    available: bool | None = None
    stock: Decimal | None = None
    sold: Decimal | None = None
    product_type: str | None = None
    image_url: str | None = None
    emoji: str | None = None
    promotions: tuple = ()
    purchase_requirements: dict | None = None
    price_text: str | None = None
    market_current: bool | None = None
    normal_price: Money | None = None
    price_type: str | None = None
    quoted_quantity: Decimal | None = None

    def __post_init__(self) -> None:
        if any(not value or len(value) > 256 for value in (
            self.external_id, self.name, self.category
        )):
            raise ValueError("Producto inválido.")
        validate_decimal(self.cost.amount)
        if not isinstance(self.description, str) or len(self.description) > 10000:
            raise ValueError("Descripción de producto inválida.")
        if self.available is not None and type(self.available) is not bool:
            raise ValueError("Disponibilidad de producto inválida.")
        if self.market_current is not None and type(self.market_current) is not bool:
            raise ValueError("Estado de actualización inválido.")
        for quantity in (self.stock, self.sold):
            if quantity is not None and (not isinstance(quantity, Decimal) or not quantity.is_finite() or quantity < 0):
                raise ValueError("Cantidad de producto inválida.")
        if self.normal_price is not None:
            self.cost.require_same_currency(self.normal_price)
            validate_decimal(self.normal_price.amount)
        if self.price_type is not None and (not isinstance(self.price_type, str) or not self.price_type or len(self.price_type) > 256):
            raise ValueError("Tipo de precio inválido.")
        if self.quoted_quantity is not None:
            validate_decimal(self.quoted_quantity)
            if self.quoted_quantity <= 0:
                raise ValueError("Cantidad cotizada inválida.")
