"""Importes explícitos y reglas monetarias sin conversión implícita."""

from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP, localcontext


CURRENCY_DECIMALS = {"USD": 2, "HNL": 2, "EUR": 2, "JPY": 0, "VND": 0, "KWD": 3}
MAX_AMOUNT = Decimal("999999999999.999999")


def round_amount(amount: Decimal, currency: str) -> Decimal:
    if currency not in CURRENCY_DECIMALS:
        raise ValueError("Moneda no configurada.")
    with localcontext() as context:
        context.prec = 40
        return amount.quantize(Decimal(1).scaleb(-CURRENCY_DECIMALS[currency]), rounding=ROUND_HALF_UP)


def validate_decimal(value: Decimal, *, nonnegative: bool = True) -> Decimal:
    if not isinstance(value, Decimal) or not value.is_finite():
        raise ValueError("Se requiere un Decimal finito.")
    if abs(value) > MAX_AMOUNT or (nonnegative and value < 0):
        raise ValueError("Importe fuera de los límites permitidos.")
    if value.as_tuple().exponent < -6:
        raise ValueError("Se permiten como máximo seis decimales de entrada.")
    return value


@dataclass(frozen=True)
class Money:
    amount: Decimal
    currency: str

    def __post_init__(self) -> None:
        validate_decimal(self.amount, nonnegative=False)
        if self.currency not in CURRENCY_DECIMALS:
            raise ValueError("Moneda no configurada; defina su precisión antes de usarla.")

    def rounded(self) -> "Money":
        return Money(round_amount(self.amount, self.currency), self.currency)

    def require_same_currency(self, other: "Money") -> None:
        if self.currency != other.currency:
            raise ValueError("Las monedas difieren; se requiere conversión explícita.")

    def __str__(self) -> str:
        return f"{self.rounded().amount} {self.currency}"
