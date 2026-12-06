"""Solo HTTP simulado: sin cuentas, APIs financieras, bot o SQLite comercial."""

from contextlib import redirect_stdout
from datetime import UTC, datetime, timedelta
from decimal import Decimal, localcontext
from email.utils import format_datetime
import io
import logging
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

import httpx

from scripts import check_nowpayments_small_payments as diagnostic


KEY = 'synthetic-nowpayments-secret-never-display'


class Clock:
    def __init__(self):
        self.elapsed = 0.0
        self.waits = []

    def monotonic(self):
        return self.elapsed

    def now(self):
        return datetime(2026, 11, 3, 12, tzinfo=UTC) + timedelta(seconds=self.elapsed)

    def sleep(self, seconds):
        self.waits.append(seconds)
        self.elapsed += seconds


class SmallPaymentsDiagnosticTests(unittest.TestCase):
    def setUp(self):
        self.requests = []
        self.timer = Clock()
        self.minimum = '0.10'

    def response(self, request):
        path, params = request.url.path, request.url.params
        if path.endswith('/currencies'):
            return httpx.Response(200, json={'currencies': ['btc', 'usdtbsc', 'usdterc20']})
        if path.endswith('/merchant/coins'):
            return httpx.Response(200, json={'selectedCurrencies': ['USDTBSC']})
        if path.endswith('/full-currencies'):
            return httpx.Response(200, json={'currencies': [{'code': 'usdtbsc', 'enable': True, 'network': 'bsc'}]})
        if path.endswith('/min-amount'):
            return httpx.Response(200, json={'currency_from': 'usdtbsc', 'currency_to': 'usdtbsc',
                                            'min_amount': self.minimum, 'fiat_equivalent': '0.099'})
        with localcontext() as context:
            context.prec = 78
            estimate = Decimal(params['amount']) * Decimal('0.998')
        return httpx.Response(200, json={'currency_from': 'usd', 'currency_to': 'usdtbsc',
                                        'amount_from': params['amount'], 'estimated_amount': str(estimate)})

    def run_diagnostic(self, override=None, **changes):
        def answer(request):
            self.requests.append(request)
            custom = override(request) if override else None
            return custom if custom is not None else self.response(request)
        options = dict(live=True, environ={diagnostic.API_KEY_VARIABLE: KEY},
                       transport=httpx.MockTransport(answer), clock=self.timer.now,
                       monotonic=self.timer.monotonic, sleep=self.timer.sleep)
        options.update(changes)
        return diagnostic.diagnose(**options)

    def test_default_simulation_never_reads_credentials_or_uses_real_network(self):
        class PrivateEnvironment:
            def get(self, *args):
                raise AssertionError('No leer credenciales en simulación')
        with patch.object(httpx.HTTPTransport, 'handle_request', side_effect=AssertionError('Red prohibida')):
            report = diagnostic.diagnose(environ=PrivateEnvironment())
        self.assertFalse(report.live)
        self.assertEqual(report.requests, 10)
        self.assertFalse(report.issues)
        self.assertIn('DATOS FICTICIOS', diagnostic.render(report))
        self.assertEqual(tuple(report.estimates), diagnostic.PRICES)

    def test_simulated_six_prices_are_exact_and_do_not_assume_usd_usdt_parity(self):
        report = diagnostic.diagnose()
        self.assertEqual(report.minimum.value, Decimal('0.10000000'))
        self.assertEqual(report.fixed_minimum.value, Decimal('0.20000000'))
        for price in diagnostic.PRICES:
            with self.subTest(price=price):
                self.assertNotEqual(report.estimates[price].value, price)
                self.assertIsInstance(report.estimates[price].value, Decimal)
        self.assertEqual(report.estimates[Decimal('0.77')].value, Decimal('0.76846'))

    def test_minimum_below_smallest_estimate_passes_only_the_variable_minimum(self):
        report = self.run_diagnostic()
        self.assertEqual(diagnostic.comparison(report, Decimal('0.77')),
                         'SUPERA MÍNIMO VARIABLE; VIABILIDAD PENDIENTE')
        rendered = diagnostic.render(report)
        self.assertIn('No disponible mediante estas consultas', rendered)
        self.assertIn('liquidación real NO VERIFICADA', rendered)
        self.assertIn('sin importe exigible', rendered)

    def test_minimum_above_smallest_estimate_does_not_pass(self):
        self.minimum = '0.80'
        report = self.run_diagnostic()
        self.assertEqual(diagnostic.comparison(report, Decimal('0.77')), 'NO SUPERA MÍNIMO')
        self.assertIn('SUPERA MÍNIMO VARIABLE', diagnostic.comparison(report, Decimal('1.00')))

    def test_equal_minimum_is_not_reported_as_strictly_above(self):
        self.minimum = '0.76846'
        report = self.run_diagnostic()
        self.assertEqual(diagnostic.comparison(report, Decimal('0.77')), 'NO SUPERA MÍNIMO')

    def test_other_usdt_networks_do_not_make_usdtbsc_available(self):
        def override(request):
            if request.url.path.endswith('/currencies'):
                return httpx.Response(200, json={'currencies': ['usdterc20', 'usdttrc20']})
        report = self.run_diagnostic(override)
        self.assertIs(report.available, False)
        self.assertEqual(report.requests, 2)
        self.assertFalse(report.estimates)
        self.assertEqual(diagnostic.comparison(report, Decimal('0.77')), 'NO DISPONIBLE')

    def test_currency_not_enabled_for_merchant_stops_estimates(self):
        def override(request):
            if request.url.path.endswith('/merchant/coins'):
                return httpx.Response(200, json={'selectedCurrencies': ['BTC']})
        report = self.run_diagnostic(override)
        self.assertIs(report.available, True)
        self.assertIs(report.merchant_enabled, False)
        self.assertEqual(report.requests, 2)
        self.assertEqual(diagnostic.comparison(report, Decimal('1.00')), 'NO DISPONIBLE')

    def test_unrecognized_merchant_response_does_not_claim_account_approval(self):
        def override(request):
            if request.url.path.endswith('/merchant/coins'):
                return httpx.Response(200, json={'unexpected_shape': ['usdtbsc']})
        report = self.run_diagnostic(override)
        self.assertIsNone(report.merchant_enabled)
        self.assertEqual(diagnostic.comparison(report, Decimal('0.77')), 'DISPONIBILIDAD NO VERIFICADA')
        self.assertIn(('/merchant/coins', 'invalid_response', None), report.issues)

    def test_missing_estimate_stays_unknown_and_other_prices_remain_independent(self):
        def override(request):
            if request.url.path.endswith('/estimate') and request.url.params['amount'] == '0.77':
                return httpx.Response(200, json={'currency_from': 'usd', 'currency_to': 'usdtbsc', 'amount_from': '0.77'})
        report = self.run_diagnostic(override)
        self.assertIsNone(report.estimates[Decimal('0.77')].value)
        self.assertEqual(diagnostic.comparison(report, Decimal('0.77')), 'DESCONOCIDO')
        self.assertIsNotNone(report.estimates[Decimal('10')].value)

    def test_dynamic_minimum_is_refetched_on_next_run_without_cache(self):
        first = self.run_diagnostic()
        self.minimum = '0.90'
        second = self.run_diagnostic()
        self.assertNotEqual(first.minimum.value, second.minimum.value)
        self.assertIn('SUPERA MÍNIMO VARIABLE', diagnostic.comparison(first, Decimal('0.77')))
        self.assertEqual(diagnostic.comparison(second, Decimal('0.77')), 'NO SUPERA MÍNIMO')

    def test_401_stops_the_batch_without_retries_or_private_error_text(self):
        report = self.run_diagnostic(lambda request: httpx.Response(401, json={'message': KEY}))
        self.assertEqual(report.requests, 1)
        self.assertEqual(report.issues, [('/currencies', 'unauthorized', None)])
        self.assertNotIn(KEY, diagnostic.render(report))

    def test_403_preserves_unknown_instead_of_marking_currency_disabled(self):
        report = self.run_diagnostic(lambda request: httpx.Response(403, text=KEY))
        self.assertIsNone(report.available)
        self.assertIsNone(report.merchant_enabled)
        self.assertEqual(report.requests, 1)
        self.assertEqual(report.issues[0][1], 'forbidden')

    def test_429_long_retry_after_stops_all_further_requests(self):
        report = self.run_diagnostic(lambda request: httpx.Response(429, headers={'Retry-After': '60'}, text=KEY))
        self.assertEqual(report.requests, 1)
        self.assertEqual(report.issues, [('/currencies', 'rate_limit', 60)])
        self.assertFalse(self.timer.waits)
        self.assertIn('60', diagnostic.render(report))

    def test_429_short_retry_after_is_respected_then_recovers_with_one_retry(self):
        def override(request):
            if len(self.requests) == 1:
                return httpx.Response(429, headers={'Retry-After': '3'})
        report = self.run_diagnostic(override)
        self.assertEqual(report.requests, 11)
        self.assertFalse(report.issues)
        self.assertEqual(self.timer.waits[0], 3)
        self.assertTrue(all(wait >= 1 for wait in self.timer.waits))

    def test_retry_after_http_date_or_missing_header_does_not_retry_early(self):
        for value, expected in ((format_datetime(self.timer.now() + timedelta(seconds=60), usegmt=True), 61),
                                ('invalid', 60)):
            with self.subTest(value=value):
                report = self.run_diagnostic(lambda request: httpx.Response(429, headers={'Retry-After': value}))
                self.assertEqual(report.requests, 1)
                self.assertEqual(report.issues[0][2], expected)

    def test_timeout_has_one_bounded_retry_and_no_false_results(self):
        def timeout(request):
            raise httpx.ReadTimeout(KEY, request=request)
        report = self.run_diagnostic(timeout)
        self.assertEqual(report.requests, 2)
        self.assertEqual(report.issues[0][1], 'timeout')
        self.assertIsNone(report.minimum.value)
        self.assertNotIn(KEY, diagnostic.render(report))

    def test_connection_failure_and_server_errors_are_bounded_and_sanitized(self):
        def disconnect(request):
            raise httpx.ConnectError(KEY, request=request)
        for override, reason in ((disconnect, 'network'),
                                 (lambda request: httpx.Response(503, text=KEY), 'api_error')):
            with self.subTest(reason=reason):
                report = self.run_diagnostic(override)
                # Fallo de red: dos intentos y parada. 503 sin pausa: dos en
                # /currencies y dos en su alternativa, que luego detiene el lote.
                self.assertEqual(report.requests, 2 if reason == 'network' else 4)
                self.assertEqual(report.issues[0][1], reason)
                self.assertNotIn(KEY, diagnostic.render(report))

    def test_missing_api_key_makes_zero_requests_and_names_only_environment_variable(self):
        report = self.run_diagnostic(environ={})
        self.assertEqual(report.requests, 0)
        self.assertFalse(self.requests)
        self.assertEqual(report.issues[0][1], 'missing_key')
        self.assertIn('NOWPAYMENTS_API_KEY', diagnostic.render(report))
        self.assertIsNone(report.minimum.value)

    def test_invalid_api_key_is_not_echoed_or_sent(self):
        for key in ('short', KEY + '\n', KEY + ' '):
            with self.subTest(key='invalid fixture'):
                report = self.run_diagnostic(environ={diagnostic.API_KEY_VARIABLE: key})
                self.assertEqual(report.requests, 0)
                self.assertEqual(report.issues[0][1], 'invalid_key')
                self.assertNotIn(key, diagnostic.render(report))

    def test_json_numeric_tokens_keep_decimal_precision_even_with_small_global_context(self):
        value = '0.770000000000000001'
        def override(request):
            if request.url.path.endswith('/estimate'):
                return httpx.Response(200, content='{"currency_from":"usd","currency_to":"usdtbsc",'
                                      '"amount_from":' + request.url.params['amount'] + ',"estimated_amount":' + value + '}')
        with localcontext() as context:
            context.prec = 6
            report = self.run_diagnostic(override)
        self.assertEqual(report.estimates[Decimal('0.77')].value, Decimal(value))
        self.assertIn(value, diagnostic.render(report))
        for bad in (0.77, True, 'NaN', 'Infinity', '-1', '0', '1e-99'):
            with self.subTest(value=repr(bad)), self.assertRaises(diagnostic.DiagnosticError):
                diagnostic.exact_decimal(bad)

    def test_every_request_is_get_to_the_four_allowed_paths_without_bodies_or_key_in_url(self):
        report = self.run_diagnostic()
        self.assertEqual(report.requests, 10)
        self.assertEqual({request.url.path for request in self.requests},
                         {'/v1/currencies', '/v1/merchant/coins', '/v1/min-amount', '/v1/estimate'})
        for request in self.requests:
            self.assertEqual(request.method, 'GET')
            self.assertEqual(request.url.host, 'api.nowpayments.io')
            self.assertEqual(request.url.scheme, 'https')
            self.assertEqual(request.headers['x-api-key'], KEY)
            self.assertNotIn(KEY, str(request.url))
            self.assertFalse(request.content)
            if request.url.path.endswith('/min-amount'):
                self.assertEqual(request.url.params['currency_from'], 'usdtbsc')
                self.assertEqual(request.url.params['currency_to'], 'usdtbsc')
                self.assertEqual(request.url.params['fiat_equivalent'], 'usd')
        self.assertEqual(len(self.timer.waits), 9)
        self.assertTrue(all(wait >= 1 for wait in self.timer.waits))

    def test_forbidden_paths_hosts_and_parameters_cannot_issue_any_request(self):
        with diagnostic.ReadOnlyClient(KEY, transport=httpx.MockTransport(
                lambda request: self.fail('Solicitud prohibida'))) as client:
            for path, params in (('/payment', {}), ('/invoice', {}), ('/auth', {}),
                                 ('https://example.invalid/estimate', {}),
                                 ('/currencies', {'apikey': KEY}),
                                 ('/min-amount', {'currency_from': 'usdttrc20'}),
                                 ('/estimate', {'amount': '1000', 'currency_from': 'usd', 'currency_to': 'usdtbsc'})):
                with self.subTest(path=path), self.assertRaises(diagnostic.DiagnosticError):
                    client.get(path, params)
            self.assertEqual(client.requests, 0)

    def test_redirect_never_forwards_credentials_to_another_host(self):
        report = self.run_diagnostic(lambda request: httpx.Response(302, headers={'Location': 'https://example.invalid'}))
        self.assertEqual(report.requests, 1)
        self.assertEqual(report.issues[0][1], 'redirect')
        self.assertEqual([request.url.host for request in self.requests], ['api.nowpayments.io'])

    def test_wrong_response_currency_or_price_is_not_used_as_an_estimate(self):
        for changes in ({'currency_to': 'usdttrc20'}, {'currency_from': 'eur'}, {'amount_from': '123'}):
            def override(request):
                if request.url.path.endswith('/estimate'):
                    data = {'currency_from': 'usd', 'currency_to': 'usdtbsc',
                            'amount_from': request.url.params['amount'], 'estimated_amount': '1'}
                    data.update(changes)
                    return httpx.Response(200, json=data)
            with self.subTest(changes=changes):
                report = self.run_diagnostic(override)
                self.assertTrue(all(snapshot.value is None for snapshot in report.estimates.values()))

    def test_invalid_duplicate_nonfinite_and_oversized_json_fail_closed(self):
        for body, reason in (('{', 'invalid_response'), ('[]', 'invalid_response'),
                             ('{"currencies":[],"currencies":["usdtbsc"]}', 'invalid_response'),
                             ('{"amount":NaN}', 'invalid_response'),
                             ('x' * (diagnostic.MAX_RESPONSE_BYTES + 1), 'response_too_large')):
            with self.subTest(reason=reason):
                report = self.run_diagnostic(lambda request: httpx.Response(200, content=body))
                self.assertEqual(report.issues[0][1], reason)
                self.assertIsNone(report.available)

    def test_private_provider_bodies_and_headers_do_not_escape_to_report_or_logs(self):
        output = io.StringIO()
        handler = logging.StreamHandler(output)
        logger = logging.getLogger('httpx')
        old_level = logger.level
        logger.addHandler(handler)
        logger.setLevel(logging.INFO)
        try:
            report = self.run_diagnostic(lambda request: httpx.Response(401, text=KEY + ' PRIVATE-DATA',
                                                                       headers={'Sensitive': KEY}))
        finally:
            logger.removeHandler(handler)
            logger.setLevel(old_level)
        combined = repr(report) + diagnostic.render(report) + output.getvalue()
        self.assertNotIn(KEY, combined)
        self.assertNotIn('PRIVATE-DATA', combined)

    def test_independent_script_does_not_open_sqlite_or_modify_files(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            for name in ('.env', 'ledger.sqlite', 'bep20_qr.png'):
                (root / name).write_bytes(b'private-placeholder-do-not-touch')
            original = {path.name: path.read_bytes() for path in root.iterdir()}
            cwd = os.getcwd()
            try:
                os.chdir(root)
                with patch.object(sqlite3, 'connect', side_effect=AssertionError('SQLite prohibido')):
                    report = self.run_diagnostic()
                    output = diagnostic.render(report)
            finally:
                os.chdir(cwd)
            self.assertFalse(report.issues)
            self.assertIn('No se crean pagos', output)
            self.assertEqual(original, {path.name: path.read_bytes() for path in root.iterdir()})

    def test_fixed_minimum_failure_is_distinct_from_variable_estimates(self):
        def override(request):
            if request.url.path.endswith('/min-amount') and request.url.params['is_fixed_rate'] == 'true':
                return httpx.Response(400, json={'message': 'fixed unavailable'})
        report = self.run_diagnostic(override)
        self.assertIsNotNone(report.minimum.value)
        self.assertIsNone(report.fixed_minimum.value)
        self.assertEqual(len(report.estimates), 6)
        self.assertIn('NO aporta aquí una cotización fija', diagnostic.render(report))

    def test_each_snapshot_has_local_utc_query_time_and_no_invented_validity(self):
        report = self.run_diagnostic()
        self.assertNotEqual(report.minimum.queried_at, report.estimates[Decimal('10')].queried_at)
        for snapshot in (report.minimum, report.fixed_minimum, *report.estimates.values()):
            self.assertEqual(datetime.fromisoformat(snapshot.queried_at).utcoffset(), timedelta(0))
        self.assertIn('sin importe exigible ni vigencia garantizada', diagnostic.render(report))

    def test_cli_default_and_live_flag_require_no_secret_on_command_line(self):
        output = io.StringIO()
        with redirect_stdout(output), patch.object(httpx.HTTPTransport, 'handle_request',
                                                  side_effect=AssertionError('Red prohibida')):
            self.assertEqual(diagnostic.main([]), 0)
        self.assertIn('SIMULADO', output.getvalue())
        output = io.StringIO()
        with patch.dict(os.environ, {}, clear=True), redirect_stdout(output):
            self.assertEqual(diagnostic.main(['--live-readonly']), 2)
        self.assertIn('Falta NOWPAYMENTS_API_KEY', output.getvalue())

    def test_successful_currencies_records_http_status_without_claiming_full_service_health(self):
        report = self.run_diagnostic()
        self.assertIs(report.available, True)
        self.assertEqual(report.availability_source, '/currencies')
        self.assertEqual(report.http_observations[0].status, 200)
        self.assertEqual(report.http_observations[0].body_kind, 'JSON VÁLIDO')
        self.assertNotIn('/v1/full-currencies', [request.url.path for request in self.requests])
        self.assertIn('Estado integral del servicio global: NO VERIFICADO', diagnostic.render(report))

    def test_404_preserves_exact_http_status_and_uses_full_currencies_without_leaking_body(self):
        def override(request):
            if request.url.path == '/v1/currencies':
                return httpx.Response(404, json={'code': 'NOT_FOUND', 'message': KEY + ' PRIVATE-DATA'})
        report = self.run_diagnostic(override)
        self.assertEqual(report.requests, 11)
        self.assertIs(report.available, True)
        self.assertIs(report.merchant_enabled, True)
        self.assertEqual(report.availability_source, '/full-currencies')
        self.assertEqual(report.http_observations[0].status, 404)
        self.assertEqual(report.http_observations[0].provider_code, 'NOT_FOUND')
        self.assertEqual(report.http_observations[0].body_kind, 'JSON OMITIDO')
        self.assertIn('/full-currencies', diagnostic.ALLOWED_PATHS)
        self.assertEqual({request.url.path for request in self.requests},
                         {'/v1' + path for path in diagnostic.ALLOWED_PATHS})
        rendered = diagnostic.render(report)
        self.assertIn('HTTP 404', rendered)
        self.assertNotIn(KEY, repr(report) + rendered)
        self.assertNotIn('PRIVATE-DATA', repr(report) + rendered)

    def test_large_detailed_currency_list_after_404_allows_account_minimum_and_all_estimates(self):
        values=[{'code':'asset'+str(index),'enable':True,'logo_url':KEY+'x'*500} for index in range(350)]
        values.append({'code':'USDTBSC','enable':True,'network':'bsc','private_extra':KEY})
        def override(request):
            if request.url.path=='/v1/currencies':
                return httpx.Response(404)
            if request.url.path=='/v1/full-currencies':
                response=httpx.Response(200,json={'currencies':values})
                self.assertGreater(len(response.content),diagnostic.MAX_RESPONSE_BYTES)
                return response
        report=self.run_diagnostic(override)
        self.assertIs(report.available,True)
        self.assertIs(report.merchant_enabled,True)
        self.assertIsNotNone(report.minimum.value)
        self.assertTrue(all(report.estimates[price].value is not None for price in diagnostic.PRICES))
        self.assertEqual(report.availability_source,'/full-currencies')
        self.assertTrue(all(request.method=='GET' for request in self.requests))
        self.assertIn('API Key aceptada en GET /merchant/coins: SÍ',diagnostic.render(report))
        self.assertNotIn(KEY,repr(report)+diagnostic.render(report))

    def test_detailed_reader_retains_only_currency_metadata(self):
        with diagnostic.ReadOnlyClient(KEY,transport=httpx.MockTransport(lambda request:httpx.Response(200,json={
                'currencies':[{'code':'usdtbsc','enable':True,'network':'bsc','logo_url':KEY}],
                'private_extra':KEY}))) as client:
            payload=client.get('/full-currencies')
        self.assertEqual(payload,{'currencies':[{'code':'usdtbsc','enable':True,'network':'bsc'}]})
        self.assertNotIn(KEY,repr(payload))

    def test_detailed_catalog_over_its_own_limit_does_not_block_independent_estimates(self):
        def override(request):
            if request.url.path=='/v1/currencies':
                return httpx.Response(404)
            if request.url.path=='/v1/full-currencies':
                return httpx.Response(200,content=b'x'*(diagnostic.MAX_CURRENCY_RESPONSE_BYTES+1))
        report=self.run_diagnostic(override)
        self.assertIsNone(report.available)
        self.assertIs(report.merchant_enabled,True)
        self.assertIn(('/full-currencies','response_too_large',None),report.issues)
        self.assertEqual(len(report.estimates),len(diagnostic.PRICES))
        self.assertTrue(all(value.value is not None for value in report.estimates.values()))
        self.assertEqual(diagnostic.commercial_result(report,Decimal('0.77')),diagnostic.PENDING)

    def test_truncated_or_duplicate_detailed_json_never_confirms_currency_from_a_valid_prefix(self):
        for body in ('{"currencies":[{"code":"usdtbsc","enable":true}]',
                     '{"currencies":[{"code":"usdtbsc","enable":true}],"currencies":[]}'):
            def override(request):
                if request.url.path=='/v1/currencies':
                    return httpx.Response(404)
                if request.url.path=='/v1/full-currencies':
                    return httpx.Response(200,text=body)
            with self.subTest(body=body):
                report=self.run_diagnostic(override)
                self.assertIsNone(report.available)
                self.assertIs(report.merchant_enabled,True)
                self.assertIsNotNone(report.estimates[Decimal('0.77')].value)

    def test_full_currency_authentication_rejection_still_stops_all_further_requests(self):
        def override(request):
            return httpx.Response(404 if request.url.path=='/v1/currencies' else 401,json={'message':KEY})
        report=self.run_diagnostic(override)
        self.assertEqual([request.url.path for request in self.requests],['/v1/currencies','/v1/full-currencies'])
        self.assertIsNone(report.available)
        self.assertIsNone(report.merchant_enabled)
        self.assertFalse(report.estimates)
        self.assertIn('API Key aceptada en GET /merchant/coins: NO VERIFICADA',diagnostic.render(report))
        self.assertNotIn(KEY,diagnostic.render(report))

    def test_report_separates_estimate_dynamic_minimum_final_payment_and_fees(self):
        text=diagnostic.render(self.run_diagnostic())
        for label in ('Estimación /estimate: orientativa','Mínimo /min-amount: umbral dinámico',
                      'Importe final de pago: NO DISPONIBLE',diagnostic.NET_UNVERIFIED):
            self.assertIn(label,text)

    def test_invalid_currencies_json_can_recover_using_detailed_currency_flags(self):
        def override(request):
            if request.url.path == '/v1/currencies':
                return httpx.Response(200, content='{')
        report = self.run_diagnostic(override)
        self.assertIs(report.available, True)
        self.assertEqual(report.availability_source, '/full-currencies')
        self.assertEqual(report.http_observations[0].reason, 'invalid_response')
        self.assertEqual(report.requests, 11)

    def test_repeated_5xx_without_retry_after_uses_one_bounded_fallback(self):
        def override(request):
            if request.url.path == '/v1/currencies':
                return httpx.Response(503, json={'message': KEY})
        report = self.run_diagnostic(override)
        self.assertEqual(report.requests, 12)
        self.assertEqual([item.status for item in report.http_observations[:3]], [503, 503, 200])
        self.assertEqual([item.path for item in report.http_observations[:3]],
                         ['/currencies', '/currencies', '/full-currencies'])
        self.assertIs(report.available, True)
        self.assertIsNotNone(report.minimum.value)

    def test_authentication_and_rate_limit_never_trigger_a_bypass_via_fallback(self):
        for status in (401, 403, 429):
            with self.subTest(status=status):
                requests_before = len(self.requests)
                report = self.run_diagnostic(lambda request: httpx.Response(status, headers={'Retry-After': '60'}))
                self.assertEqual(report.requests, 1)
                self.assertEqual([request.url.path for request in self.requests[requests_before:]], ['/v1/currencies'])
                self.assertIsNone(report.available)
                self.assertEqual(report.http_observations[0].status, status)

    def test_global_disabled_and_account_enabled_are_distinct_verified_conditions(self):
        def override(request):
            if request.url.path == '/v1/currencies':
                return httpx.Response(404)
            if request.url.path == '/v1/full-currencies':
                return httpx.Response(200, json={'currencies': [{'code': 'usdtbsc', 'enable': False, 'network': 'bsc'}]})
        report = self.run_diagnostic(override)
        self.assertIs(report.available, False)
        self.assertIs(report.merchant_enabled, True)
        self.assertEqual(report.requests, 3)
        self.assertEqual(diagnostic.commercial_result(report, Decimal('0.77')), diagnostic.NOT_VIABLE)

    def test_missing_ambiguous_or_non_boolean_enable_stays_unknown(self):
        entries = (
            [{'code': 'usdtbsc'}],
            [{'code': 'usdtbsc', 'enable': 'false'}],
            [{'code': 'usdtbsc', 'enable': True}, {'code': 'usdtbsc', 'enable': False}],
            [{'code': 'usdtbsc', 'enable': True, 'network': 'eth'}],
        )
        for values in entries:
            def override(request):
                if request.url.path == '/v1/currencies':
                    return httpx.Response(404)
                if request.url.path == '/v1/full-currencies':
                    return httpx.Response(200, json={'currencies': values})
            with self.subTest(values=values):
                report = self.run_diagnostic(override)
                self.assertIsNone(report.available)
                self.assertIs(report.merchant_enabled, True)
                self.assertEqual(diagnostic.commercial_result(report, Decimal('0.77')), diagnostic.PENDING)

    def test_complete_detailed_list_without_usdtbsc_does_not_confuse_other_networks(self):
        def override(request):
            if request.url.path == '/v1/currencies':
                return httpx.Response(404)
            if request.url.path == '/v1/full-currencies':
                return httpx.Response(200, json={'currencies': [{'code': 'usdttrc20', 'enable': True}]})
        report = self.run_diagnostic(override)
        self.assertIs(report.available, False)
        self.assertFalse(report.estimates)

    def test_full_currencies_accepts_documented_root_array_and_only_sends_get(self):
        def override(request):
            if request.url.path == '/v1/currencies':
                return httpx.Response(410)
            if request.url.path == '/v1/full-currencies':
                return httpx.Response(200, json=[{'code': 'USDTBSC', 'enable': True, 'network': 'BSC'}])
        report = self.run_diagnostic(override)
        self.assertIs(report.available, True)
        for request in self.requests:
            self.assertEqual(request.method, 'GET')
            self.assertEqual(request.url.host, 'api.nowpayments.io')
            self.assertFalse(request.content)
        with diagnostic.ReadOnlyClient(KEY, transport=httpx.MockTransport(
                lambda request: self.fail('Parámetros de alternativa no autorizados'))) as client:
            with self.assertRaises(diagnostic.DiagnosticError):
                client.get('/full-currencies', {'api-key': KEY})

    def test_variable_and_fixed_minimum_and_fiat_equivalent_remain_separate(self):
        def override(request):
            if request.url.path.endswith('/min-amount'):
                fixed = request.url.params['is_fixed_rate'] == 'true'
                return httpx.Response(200, json={'currency_from': 'usdtbsc', 'currency_to': 'usdtbsc',
                    'min_amount': '8.50' if fixed else '0.09', 'fiat_equivalent': '8.49' if fixed else '0.0899'})
        report = self.run_diagnostic(override)
        self.assertEqual(report.minimum.value, Decimal('0.09'))
        self.assertEqual(report.fixed_minimum.value, Decimal('8.50'))
        self.assertEqual(report.minimum.fiat_equivalent, Decimal('0.0899'))
        self.assertEqual(diagnostic.minimum_passed(report, Decimal('0.77')), 'SÍ')
        self.assertEqual(diagnostic.commercial_result(report, Decimal('0.77')), diagnostic.PENDING)
        self.assertIn('Equivalente USD del mínimo fijo: 8.49', diagnostic.render(report))

    def test_wrong_minimum_currency_never_compares_usd_against_usdt(self):
        def override(request):
            if request.url.path.endswith('/min-amount'):
                return httpx.Response(200, json={'currency_from': 'usd', 'currency_to': 'usdtbsc', 'min_amount': '0.01'})
        report = self.run_diagnostic(override)
        self.assertIsNone(report.minimum.value)
        self.assertEqual(diagnostic.minimum_passed(report, Decimal('0.77')), 'NO VERIFICADO')
        self.assertEqual(diagnostic.commercial_result(report, Decimal('0.77')), diagnostic.PENDING)

    def test_unknown_fees_and_untrusted_estimate_extras_never_become_net_income(self):
        def override(request):
            if request.url.path.endswith('/estimate'):
                return httpx.Response(200, json={'currency_from': 'usd', 'currency_to': 'usdtbsc',
                    'amount_from': request.url.params['amount'], 'estimated_amount': '0.999999999999999999',
                    'outcome_amount': '666.123456789', 'fee': '0', 'account_verified': True})
        report = self.run_diagnostic(override)
        for price in diagnostic.PRICES:
            self.assertEqual(diagnostic.commercial_result(report, price), diagnostic.PENDING)
        rendered = diagnostic.render(report)
        self.assertIn(diagnostic.NET_UNVERIFIED, rendered)
        self.assertIn('tarifa de cuenta NO VERIFICADA', rendered)
        self.assertNotIn('666.123456789', rendered)
        self.assertNotIn('| ' + diagnostic.VIABLE + ' |', rendered)

    def test_unknown_error_codes_and_arbitrary_private_fields_are_never_echoed(self):
        for code in (KEY, [KEY], {'secret': KEY}):
            def override(request):
                if request.url.path == '/v1/currencies':
                    return httpx.Response(422, json={'code': code, 'message': KEY})
            with self.subTest(code_type=type(code).__name__):
                report = self.run_diagnostic(override)
                self.assertIs(report.available, True)
                self.assertEqual(report.http_observations[0].status, 422)
                self.assertEqual(report.http_observations[0].provider_code, 'NO EXPUESTO')
                self.assertNotIn(KEY, repr(report) + diagnostic.render(report))

    def test_both_global_routes_failing_does_not_infer_availability_from_account_or_estimates(self):
        def override(request):
            if request.url.path in ('/v1/currencies', '/v1/full-currencies'):
                return httpx.Response(404, json={'message': 'not available'})
        report = self.run_diagnostic(override)
        self.assertIsNone(report.available)
        self.assertIs(report.merchant_enabled, True)
        self.assertEqual(report.availability_source, '')
        self.assertIsNotNone(report.estimates[Decimal('0.77')].value)
        self.assertEqual(diagnostic.commercial_result(report, Decimal('0.77')), diagnostic.PENDING)

    def test_large_error_body_is_omitted_but_http_status_survives(self):
        def override(request):
            if request.url.path == '/v1/currencies':
                return httpx.Response(404, text=KEY * 500)
        report = self.run_diagnostic(override)
        self.assertEqual(report.http_observations[0].status, 404)
        self.assertEqual(report.http_observations[0].body_kind, 'CUERPO OMITIDO POR TAMAÑO')
        self.assertNotIn(KEY, repr(report) + diagnostic.render(report))
        self.assertIs(report.available, True)

    def test_partial_detailed_catalog_is_not_assumed_complete(self):
        def override(request):
            if request.url.path == '/v1/currencies':
                return httpx.Response(404)
            if request.url.path == '/v1/full-currencies':
                return httpx.Response(200, json={'currencies': [{'code': 'btc', 'enable': True}], 'has_more': True})
        report = self.run_diagnostic(override)
        self.assertIsNone(report.available)
        self.assertEqual(diagnostic.commercial_result(report, Decimal('0.77')), diagnostic.PENDING)

    def test_server_retry_after_prevents_immediate_alternative_query(self):
        for status in (503, 404):
            with self.subTest(status=status):
                report = self.run_diagnostic(lambda request: httpx.Response(status, headers={'Retry-After': '60'}))
                self.assertEqual(report.requests, 1)
                self.assertEqual(report.issues[0], ('/currencies', 'api_error', 60))
                self.assertIsNone(report.available)
                self.assertNotIn('/v1/full-currencies', [request.url.path for request in self.requests])

    def test_commercial_classification_keeps_unknown_and_boundary_cases_pending(self):
        report = self.run_diagnostic()
        self.assertEqual(diagnostic.commercial_result(report, Decimal('0.77')), diagnostic.PENDING)
        self.minimum = '0.80'
        report = self.run_diagnostic()
        self.assertEqual(diagnostic.commercial_result(report, Decimal('0.77')), diagnostic.NOT_VIABLE)
        self.minimum = '0.76846'
        report = self.run_diagnostic()
        self.assertEqual(diagnostic.commercial_result(report, Decimal('0.77')), diagnostic.PENDING)


if __name__ == '__main__':
    unittest.main()
