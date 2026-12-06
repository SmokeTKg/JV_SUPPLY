"""Catálogos de múltiples proveedores y aplicación de reglas persistentes."""

import asyncio
import hashlib
import os
from dataclasses import dataclass, replace
from decimal import Decimal

from .catalog import Product
from .db.database import Database
from .money import Money
from .pricing import PricingRules, calculate_price
from .providers.base import ProviderError, ProviderRegistry
from .providers.cache import CachedProvider


@dataclass(frozen=True)
class CatalogItem:
    key: str
    provider_id: str
    product: Product
    sale_price: Money


def product_key(provider_id: str, external_id: str) -> str:
    return hashlib.sha256(f"{provider_id}\0{external_id}".encode()).hexdigest()[:24]


class CatalogService:
    def __init__(self, registry: ProviderRegistry, database: Database,
                 global_markup: Decimal = Decimal("30"), *,
                 pricing_mode: str | None = None) -> None:
        self.registry = ProviderRegistry(tuple(
            provider if isinstance(provider, CachedProvider) or getattr(provider, "manages_cache", False) is True else CachedProvider(provider, stale_on_error=True)
            for provider in registry.all()
        ))
        self.database = database
        self.global_markup = global_markup
        self.pricing_mode = (
            pricing_mode if pricing_mode is not None else os.getenv("JV_PRICING_MODE", "standard")
        ).strip().lower()
        if self.pricing_mode not in ("standard", "balanced"):
            raise ValueError("JV_PRICING_MODE debe ser standard o balanced.")

    def _rules(self) -> tuple[dict[tuple[str, str], PricingRules], dict[str, Decimal | None], dict[str, Decimal]]:
        with self.database.connect() as connection:
            rows = connection.execute(
                "SELECT p.provider_id, p.external_id, p.currency, p.manual_price, "
                "p.markup_percent AS product_markup, c.markup_percent AS category_markup, "
                "v.markup_percent AS provider_markup FROM products p "
                "JOIN providers v ON v.id = p.provider_id "
                "LEFT JOIN categories c ON c.id = p.category_id"
            ).fetchall()
            providers = connection.execute("SELECT id, markup_percent FROM providers").fetchall()
            categories = connection.execute("SELECT id, markup_percent FROM categories WHERE markup_percent IS NOT NULL").fetchall()
        provider_rules = {
            row["id"]: Decimal(row["markup_percent"]) if row["markup_percent"] is not None else None
            for row in providers
        }
        rules = {
            (row["provider_id"], row["external_id"]): PricingRules(
                manual_price=Money(Decimal(row["manual_price"]), row["currency"]) if row["manual_price"] is not None else None,
                product_markup=Decimal(row["product_markup"]) if row["product_markup"] is not None else None,
                category_markup=Decimal(row["category_markup"]) if row["category_markup"] is not None else None,
                provider_markup=Decimal(row["provider_markup"]) if row["provider_markup"] is not None else None,
                global_markup=self.global_markup,
            ) for row in rows
        }
        return rules, provider_rules, {row["id"]: Decimal(row["markup_percent"]) for row in categories}

    def _price_products(self, provider_id: str, products: tuple[Product, ...], rule_data: tuple) -> tuple[CatalogItem, ...]:
        rules, provider_rules, category_rules = rule_data
        items = []
        seen = {}
        for product in products:
            if not isinstance(product, Product):
                raise ProviderError("El proveedor no devolvió un catálogo válido.")
            if product.external_id in seen:
                if product != seen[product.external_id]:
                    raise ProviderError("Identificador de producto ambiguo en el proveedor.")
                continue
            seen[product.external_id] = product
            rule = rules.get((provider_id, product.external_id), PricingRules(
                category_markup=category_rules.get(product.category),
                provider_markup=provider_rules.get(provider_id), global_markup=self.global_markup
            ))
            if rule.category_markup is None and product.category in category_rules:
                rule = replace(rule, category_markup=category_rules[product.category])
            quote = (calculate_price(product.cost, rule, pricing_mode="balanced")
                     if self.pricing_mode == "balanced" else calculate_price(product.cost, rule))
            items.append(CatalogItem(product_key(provider_id, product.external_id), provider_id, product, quote.sale_price))
        return tuple(items)

    async def price_products(self, provider_id: str, products: tuple[Product, ...]) -> tuple[CatalogItem, ...]:
        """Cotiza una respuesta ya verificada sin consultar proveedores ni sus cachés."""
        return self._price_products(provider_id, products, await asyncio.to_thread(self._rules))

    async def items(self) -> tuple[tuple[CatalogItem, ...], bool]:
        providers = self.registry.all()
        if not providers:
            return (), False
        results = await asyncio.gather(*(provider.products() for provider in providers), return_exceptions=True)
        try:
            rule_data = await asyncio.to_thread(self._rules)
            items = []
            failed = False
            for provider, products in zip(providers, results):
                if isinstance(products, BaseException):
                    failed = True
                    continue
                try:
                    items.extend(self._price_products(provider.provider_id, products, rule_data))
                except (ProviderError, ValueError, ArithmeticError, TypeError):
                    failed = True
            return tuple(items), failed
        except (ValueError, ArithmeticError):
            raise ProviderError("El catálogo no está disponible temporalmente.") from None
