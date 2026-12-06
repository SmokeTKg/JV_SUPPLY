"""Precisión del texto API y diagnóstico agregado; sin cuenta, dinero o datos reales."""

from dataclasses import replace
from decimal import Decimal, localcontext
import unittest
from unittest.mock import patch

import httpx

from jv_supply.binance_personal import (PersonalPayConfig, PersonalPayError, diagnose_pay_precision, parse_pay_history)
from jv_supply.db.database import Database
from scripts import check_binance_pay_history as diagnostic
from tests import test_binance_personal as fixtures


def history(amounts, **changes):
    rows = [fixtures.row(amount=value, transactionId='SYNTHETIC_'+str(index)) for index, value in enumerate(amounts)]
    return replace(parse_pay_history(fixtures.payload(rows)), authenticated_context=object(), **changes)


class BinancePrecisionTests(unittest.TestCase):
    def test_full_supported_precision_survives_a_small_decimal_context(self):
        raw = '123456789012345678901234567890.12345678'
        with localcontext() as context:
            context.prec = 2
            parsed = history([raw])
            result = diagnose_pay_precision(parsed)
        self.assertIsInstance(parsed.trades[0].amount, Decimal)
        self.assertEqual(parsed.trades[0].amount.as_tuple(), Decimal(raw).as_tuple())
        self.assertEqual(format(parsed.trades[0].amount, 'f'), raw)
        self.assertEqual(result.observed_decimal_places, 8)

    def test_trailing_zeros_and_eight_place_fractions_are_preserved_without_mutation(self):
        values = ['1.23000000', '0.00000001', '1.00012300']
        parsed = history(values)
        before = [trade.amount.as_tuple() for trade in parsed.trades]
        diagnose_pay_precision(parsed)
        self.assertEqual([format(trade.amount, 'f') for trade in parsed.trades], values)
        self.assertEqual([trade.amount.as_tuple() for trade in parsed.trades], before)

    def test_non_string_amounts_are_rejected_instead_of_converted_from_float(self):
        for value in (1.000123, 1, Decimal('1.000123')):
            with self.subTest(value_type=type(value).__name__), self.assertRaises(PersonalPayError):
                parse_pay_history(fixtures.payload([fixtures.row(amount=value)]))

    def test_unsupported_ninth_decimal_is_incomplete_instead_of_silently_rounded(self):
        parsed = replace(parse_pay_history(fixtures.payload([fixtures.row(amount='1.000123456')]), allow_incomplete=True),
                         authenticated_context=object())
        result = diagnose_pay_precision(parsed)
        self.assertEqual(result.incoming_usdt_records, 0)
        self.assertEqual(result.incomplete_records, 1)
        self.assertFalse(result.complete)
        self.assertIn('SIN DATOS', result.render())

    def test_significant_precision_and_returned_representation_have_separate_counts(self):
        parsed = history(['1', '1.23', '1.234', '1.234567', '1.23456789', '1.00000000', '1.23000000', '0.00000100'])
        result = diagnose_pay_precision(parsed)
        self.assertEqual(result.incoming_usdt_records, 8)
        self.assertEqual(result.above_two_count, 4)
        self.assertEqual(result.six_places_count, 2)
        self.assertEqual(result.at_least_six_count, 3)
        self.assertEqual(result.represented_six_or_more_count, 5)
        self.assertEqual(result.significant_distribution, (2, 0, 2, 1, 0, 0, 2, 0, 1))
        self.assertEqual(result.represented_decimal_places, 8)

    def test_only_positive_usdt_c2c_and_pay_records_count_as_received_payments(self):
        rows = [fixtures.row(amount='1.234567', transactionId='SYNTHETIC_VALID'),
                fixtures.row(amount='2.123456', orderType='PAY', transactionId='SYNTHETIC_PAY'),
                fixtures.row(amount='-1.234567'), fixtures.row(amount='0.00000000'),
                fixtures.row(amount='1.234567', currency='BNB'), fixtures.row(amount='1.234567', orderType='PAY_REFUND')]
        parsed = replace(parse_pay_history(fixtures.payload(rows)), authenticated_context=object())
        result = diagnose_pay_precision(parsed)
        self.assertEqual((result.incoming_usdt_records, result.six_places_count), (2, 2))

    def test_empty_or_partial_history_never_proves_completed_transfer_precision(self):
        for parsed in (history([]), history(['1.234567'], potentially_truncated=True)):
            result = diagnose_pay_precision(parsed)
            self.assertIn('PRECISIÓN DE TRANSFERENCIA COMPLETADA: NO COMPROBADA', result.render())
            self.assertIn('ATRIBUCIÓN DEL PAGO AL PEDIDO: PENDIENTE', result.render())
            self.assertFalse(result.can_confirm or result.can_enqueue)
        self.assertFalse(diagnose_pay_precision(history(['1.234567'], potentially_truncated=True)).complete)

    def test_report_discloses_input_evidence_source_and_no_private_amount_or_participants(self):
        result = diagnose_pay_precision(history(['1.000123']))
        rendered = result.render()
        self.assertIn('PRECISIÓN DE ENTRADA COMPROBADA', rendered)
        self.assertIn('comunicada por el propietario', rendered)
        self.assertIn('REDONDEO PREVIO EN BINANCE: NO DETERMINABLE', rendered)
        self.assertIn('INGRESOS CON EXACTAMENTE SEIS DECIMALES SIGNIFICATIVOS: 1', rendered)
        for private in ('1.000123', fixtures.UID, 'SYNTHETIC_', 'PRIVATE', 'private@example.invalid'):
            self.assertNotIn(private, rendered)

    def test_history_without_authenticated_context_is_not_accepted_as_observed_evidence(self):
        with self.assertRaises(PersonalPayError):
            diagnose_pay_precision(replace(history(['1.000123']), authenticated_context=None))


class BinancePrecisionCliTests(unittest.IsolatedAsyncioTestCase):
    async def test_one_read_only_pay_query_with_optional_identity_and_no_database(self):
        calls = []
        def response(request):
            calls.append((request.method, request.url.path))
            return httpx.Response(200, json={'uid': int(fixtures.UID)} if request.url.path == '/api/v3/account'
                                  else fixtures.payload([fixtures.row(amount='1.000123')]))
        environment = {'BINANCE_PERSONAL_API_KEY': fixtures.KEY, 'BINANCE_PERSONAL_API_SECRET': fixtures.SECRET,
                       'BINANCE_PERSONAL_ACCOUNT_UID': fixtures.UID}
        with patch.object(Database, 'connect', side_effect=AssertionError('No SQLite')):
            result, code = await diagnostic.run(['--run', '--precision', '--verify-account', '--days', '1'],
                                               environ=environment, transport=httpx.MockTransport(response))
        self.assertEqual(code, 0)
        self.assertEqual(calls, [('GET', '/api/v3/account'), ('GET', '/sapi/v1/pay/transactions')])
        self.assertEqual(result.six_places_count, 1)
        self.assertIn('ATRIBUCIÓN DEL PAGO AL PEDIDO: PENDIENTE', result.render())
        for private in (fixtures.KEY, fixtures.SECRET, fixtures.UID, fixtures.REFERENCE, '1.000123'):
            self.assertNotIn(private, result.render())

    async def test_precision_without_explicit_run_reads_no_credentials_or_network(self):
        def forbidden(request):
            self.fail('No network')
        with patch.object(PersonalPayConfig, 'from_environment', side_effect=AssertionError('No credentials')):
            result, code = await diagnostic.run(['--precision'], transport=httpx.MockTransport(forbidden))
        self.assertEqual(code, 2)
        self.assertIn('No se hizo ninguna consulta.', result.render())

    async def test_api_error_keeps_precision_and_attribution_limits_without_private_response(self):
        result, code = await diagnostic.run(['--run', '--precision'],
            environ={'BINANCE_PERSONAL_API_KEY': fixtures.KEY, 'BINANCE_PERSONAL_API_SECRET': fixtures.SECRET},
            transport=httpx.MockTransport(lambda request: httpx.Response(401, json={'code': -2015, 'msg': 'PRIVATE API BODY'})))
        self.assertEqual(code, 1)
        self.assertTrue(result.history_error)
        self.assertIn('LECTURA DEL HISTORIAL: ERROR', result.render())
        self.assertIn('PRECISIÓN DE TRANSFERENCIA COMPLETADA: NO COMPROBADA', result.render())
        self.assertNotIn('PRIVATE API BODY', result.render())

    async def test_wrong_authenticated_owner_stops_before_reading_pay_history(self):
        calls = []
        def response(request):
            calls.append(request.url.path)
            return httpx.Response(200, json={'uid': 80000002})
        result, code = await diagnostic.run(['--run', '--precision', '--verify-account'],
            environ={'BINANCE_PERSONAL_API_KEY': fixtures.KEY, 'BINANCE_PERSONAL_API_SECRET': fixtures.SECRET,
                     'BINANCE_PERSONAL_ACCOUNT_UID': fixtures.UID}, transport=httpx.MockTransport(response))
        self.assertEqual((code, calls), (1, ['/api/v3/account']))
        self.assertTrue(result.history_error)
        self.assertFalse(result.can_confirm or result.can_enqueue)
