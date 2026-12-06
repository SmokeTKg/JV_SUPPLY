"""Reglas monetarias: prioridad, precisión, comisiones y monedas."""

import unittest
from decimal import Decimal, localcontext

from jv_supply.money import Money
from jv_supply.pricing import PricingRules, calculate_price


class PricingTests(unittest.TestCase):
    def setUp(self) -> None:
        self.cost = Money(Decimal("10.1234"), "USD")

    def test_default_markup_preserves_original_cost(self) -> None:
        quote = calculate_price(self.cost, PricingRules())
        self.assertEqual(quote.sale_price.amount, Decimal("13.16"))
        self.assertEqual(quote.original_cost, self.cost)
        self.assertEqual(quote.source, "global")

    def test_all_priority_levels_and_zero_override(self) -> None:
        cases = (
            (PricingRules(manual_price=Money(Decimal("8"), "USD"), product_markup=Decimal("80"), category_markup=Decimal("70"), provider_markup=Decimal("60")), "manual", "8.00"),
            (PricingRules(product_markup=Decimal("0"), category_markup=Decimal("70"), provider_markup=Decimal("60")), "product", "10.00"),
            (PricingRules(category_markup=Decimal("70"), provider_markup=Decimal("60")), "category", "17.00"),
            (PricingRules(provider_markup=Decimal("60")), "provider", "16.00"),
            (PricingRules(), "global", "13.00"),
        )
        for rules, source, expected in cases:
            with self.subTest(source=source):
                quote = calculate_price(Money(Decimal("10"), "USD"), rules)
                self.assertEqual(quote.source, source)
                self.assertEqual(quote.sale_price.amount, Decimal(expected))

    def test_fees_and_net_profit(self) -> None:
        quote = calculate_price(Money(Decimal("10"), "USD"), PricingRules(),
                                commission_percent=Decimal("5"), fixed_commission=Money(Decimal("0.25"), "USD"))
        self.assertEqual(quote.commission.amount, Decimal("0.90"))
        self.assertEqual(quote.net_profit.amount, Decimal("2.10"))

    def test_loss_is_visible(self) -> None:
        quote = calculate_price(self.cost, PricingRules(manual_price=Money(Decimal("5"), "USD")))
        self.assertEqual(quote.net_profit.amount, Decimal("-5.12"))

    def test_six_decimal_inputs_allow_more_precise_intermediate_results(self) -> None:
        quote = calculate_price(Money(Decimal("0.123456"), "USD"),
                                PricingRules(global_markup=Decimal("30.123456")),
                                commission_percent=Decimal("1.123456"))
        self.assertEqual(quote.sale_price.amount, Decimal("0.16"))
        self.assertEqual(quote.original_cost.amount, Decimal("0.123456"))

    def test_currency_mismatch_is_rejected(self) -> None:
        for kwargs in (
            {"rules": PricingRules(manual_price=Money(Decimal("20"), "HNL"))},
            {"rules": PricingRules(), "fixed_commission": Money(Decimal("1"), "EUR")},
        ):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                calculate_price(self.cost, **kwargs)

    def test_currency_precision_and_half_up(self) -> None:
        for currency, amount, expected in (("USD", "1.005", "1.01"), ("JPY", "1.5", "2"), ("KWD", "1.2345", "1.235")):
            with self.subTest(currency=currency):
                self.assertEqual(Money(Decimal(amount), currency).rounded().amount, Decimal(expected))

    def test_ambient_decimal_context_does_not_change_quote(self) -> None:
        with localcontext() as context:
            context.prec = 6
            quote = calculate_price(Money(Decimal("123456.12"), "USD"), PricingRules())
        self.assertEqual(quote.sale_price.amount, Decimal("160492.96"))

    def test_invalid_numeric_inputs(self) -> None:
        for value in (Decimal("NaN"), Decimal("Infinity"), Decimal("-1"), Decimal("0.0000001"), 1.5):
            with self.subTest(value=value), self.assertRaises(ValueError):
                calculate_price(Money(value, "USD"), PricingRules())
        with self.assertRaises(ValueError):
            calculate_price(self.cost, PricingRules(), commission_percent=Decimal("101"))
        with self.assertRaises(ValueError):
            PricingRules(product_markup=Decimal("-1"))
        with self.assertRaises(ValueError):
            Money(Decimal("1"), "XYZ")
