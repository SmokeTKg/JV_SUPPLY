"""Prioridad de precios y estimación de comisiones y ganancia neta."""

from dataclasses import dataclass
from decimal import Decimal, localcontext

from .money import Money, round_amount, validate_decimal


@dataclass(frozen=True)
class PricingRules:
    manual_price: Money | None = None
    product_markup: Decimal | None = None
    category_markup: Decimal | None = None
    provider_markup: Decimal | None = None
    global_markup: Decimal = Decimal("30")

    def __post_init__(self) -> None:
        for value in (self.product_markup, self.category_markup,
                      self.provider_markup, self.global_markup):
            if value is not None:
                validate_decimal(value)
                if value > Decimal("10000"):
                    raise ValueError("El recargo máximo es 10000%.")
        if self.manual_price is not None:
            validate_decimal(self.manual_price.amount)


@dataclass(frozen=True)
class PriceQuote:
    original_cost: Money
    sale_price: Money
    commission: Money
    net_profit: Money
    source: str


def _balanced_price_usd(cost: Decimal) -> Decimal:
    """Precio progresivo USD; valores de referencia sin incluir comisiones.

    0.50 -> 1.25; 1 -> 2; 2 -> 3.50; 5 -> 7.50;
    10 -> 14; 20 -> 27; 50 -> 62.50.
    Los tramos continuos evitan saltos de precio al cruzar un umbral.
    """
    if cost <= Decimal("0.50"):
        return max(Decimal("0.69"), cost * Decimal("2.50"))
    if cost <= Decimal("2.00"):
        return cost * Decimal("1.50") + Decimal("0.50")
    if cost <= Decimal("5.00"):
        return Decimal("3.50") + (cost - Decimal("2.00")) * Decimal("4") / Decimal("3")
    if cost <= Decimal("20.00"):
        return cost * Decimal("1.30") + Decimal("1.00")
    if cost <= Decimal("50.00"):
        return Decimal("27.00") + (cost - Decimal("20.00")) * Decimal("35.50") / Decimal("30")
    return cost * Decimal("1.25")


def calculate_price(
    cost: Money,
    rules: PricingRules,
    *,
    commission_percent: Decimal = Decimal("0"),
    fixed_commission: Money | None = None,
    pricing_mode: str = "standard",
) -> PriceQuote:
    validate_decimal(cost.amount)
    validate_decimal(commission_percent)
    if commission_percent > 100:
        raise ValueError("La comisión porcentual debe estar entre 0 y 100.")
    fixed = fixed_commission or Money(Decimal("0"), cost.currency)
    cost.require_same_currency(fixed)
    validate_decimal(fixed.amount)
    with localcontext() as context:
        context.prec = 40
        if rules.manual_price is not None:
            cost.require_same_currency(rules.manual_price)
            sale = rules.manual_price.rounded()
            source = "manual"
        else:
            source, markup = next(
                (source, value) for source, value in (
                    ("product", rules.product_markup),
                    ("category", rules.category_markup),
                    ("provider", rules.provider_markup),
                    ("global", rules.global_markup),
                ) if value is not None
            )
            if (source == "global" and pricing_mode == "balanced"
                    and cost.currency == "USD" and cost.amount > 0):
                # Precios manuales y recargos por producto/categoría/proveedor prevalecen.
                sale = Money(round_amount(_balanced_price_usd(cost.amount), "USD"), "USD")
                source = "balanced"
            else:
                # Las monedas no USD mantienen sus reglas originales sin conversión ficticia.
                sale = Money(round_amount(cost.amount * (1 + markup / 100), cost.currency), cost.currency)
        commission = Money(
            round_amount(sale.amount * commission_percent / 100 + fixed.amount, cost.currency), cost.currency
        )
        profit = Money(sale.amount - cost.amount - commission.amount, cost.currency).rounded()
    return PriceQuote(cost, sale, commission, profit, source)
