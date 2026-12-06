"""Admisión de staging en ASGI/memoria; no certifica cuentas/ACL/firewall Windows."""

from contextlib import redirect_stdout
import asyncio
import hashlib
import hmac
from io import StringIO
import json
import unittest
from unittest.mock import patch

import httpx

from jv_supply.ipn_local_staging import SYNTHETIC_SECRET, fixture_payload
from jv_supply.ipn_staging_hardened import HardenedStaging, StagingLimits
from jv_supply.nowpayments import IPN_PATH


class HardenedStagingTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.clock = [0.0]
        for target in ('socket.getaddrinfo', 'socket.create_connection', 'socket.socket.connect', 'socket.socket.connect_ex'):
            patcher = patch(target, side_effect=AssertionError('No external network'))
            guard = patcher.start()
            self.addCleanup(patcher.stop)
            self.addCleanup(guard.assert_not_called)

    def session(self, **limits):
        return self.enterContext(HardenedStaging(limits=StagingLimits(**limits), clock=lambda: self.clock[0]))

    async def request(self, runtime, *, method='POST', path=IPN_PATH, secret=None, payload=None, body=None, headers=None):
        payload = fixture_payload() if payload is None else payload
        raw = json.dumps(payload, separators=(',', ':')).encode() if body is None else body
        signature = hmac.new((secret or runtime.secret).encode(),
            json.dumps(payload, sort_keys=True, separators=(',', ':')).encode(), hashlib.sha512).hexdigest()
        headers = {'content-type': 'application/json', 'x-nowpayments-sig': signature} if headers is None else headers
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=runtime.app),
                base_url='https://hardened-fixture.invalid', trust_env=False) as client:
            return await client.request(method, path, content=raw, headers=headers)

    def count(self, runtime, table):
        if table not in ('nowpayments_inbox', 'nowpayments_audit', 'orders', 'purchase_jobs', 'payment_receipts', 'wallet_movements', 'payment_credits'):
            raise ValueError('test table')
        with runtime.database.connect() as connection:
            return connection.execute('SELECT count(*) FROM '+table).fetchone()[0]

    def no_finance(self, runtime):
        for table in ('orders', 'purchase_jobs', 'payment_receipts', 'wallet_movements', 'payment_credits'):
            self.assertEqual(self.count(runtime, table), 0, table)
        with runtime.database.connect() as connection:
            self.assertEqual(connection.execute('SELECT status FROM payment_attempts').fetchone()[0], 'pending')

    async def test_each_session_generates_private_random_secret_without_printing(self):
        output = StringIO()
        with redirect_stdout(output):
            first, second = self.session(), self.session()
        self.assertNotEqual(first.secret, second.secret)
        self.assertNotEqual(first.secret, SYNTHETIC_SECRET)
        self.assertEqual(len(first.secret), 64)
        self.assertEqual(output.getvalue(), '')

    async def test_valid_hmac_receives_only_synthetic_fixture_without_financial_effect(self):
        runtime = self.session()
        self.assertEqual((await self.request(runtime)).status_code, 200)
        self.assertEqual(self.count(runtime, 'nowpayments_inbox'), 1)
        self.no_finance(runtime)

    async def test_old_public_secret_and_invalid_hmac_cannot_create_events(self):
        runtime = self.session()
        self.assertEqual((await self.request(runtime, secret=SYNTHETIC_SECRET)).status_code, 400)
        self.assertEqual((await self.request(runtime, secret='different-fictitious-key')).status_code, 400)
        self.assertEqual(self.count(runtime, 'nowpayments_inbox'), 0)
        self.no_finance(runtime)

    async def test_signature_is_mandatory(self):
        runtime = self.session()
        self.assertEqual((await self.request(runtime, headers={'content-type': 'application/json'})).status_code, 400)
        self.assertEqual(self.count(runtime, 'nowpayments_inbox'), 0)

    async def test_repeated_event_has_one_inbox_row_and_one_audit_row(self):
        runtime = self.session()
        for _ in range(3):
            self.assertEqual((await self.request(runtime)).status_code, 200)
        self.assertEqual(self.count(runtime, 'nowpayments_inbox'), 1)
        self.assertEqual(self.count(runtime, 'nowpayments_audit'), 1)
        self.assertEqual(len(runtime.inbox._accepted), 1)
        self.no_finance(runtime)

    async def test_new_signed_nonce_cannot_bypass_event_budget_or_fill_audit(self):
        runtime = self.session()
        for nonce in range(4):
            value = dict(fixture_payload(), arbitrary_nonce=str(nonce))
            self.assertEqual((await self.request(runtime, payload=value)).status_code, 400)
        self.assertEqual(self.count(runtime, 'nowpayments_inbox'), 0)
        self.assertEqual(self.count(runtime, 'nowpayments_audit'), 0)

    async def test_signed_context_conflicts_are_rejected_before_sqlite_audit(self):
        runtime = self.session()
        for field, value in (('order_id', 'a'*32), ('price_amount', '100'),
                              ('pay_currency', 'usdttrc20'), ('payment_id', '87659999')):
            with self.subTest(field=field):
                self.assertEqual((await self.request(runtime, payload=dict(fixture_payload(), **{field: value}))).status_code, 400)
        self.assertEqual(self.count(runtime, 'nowpayments_audit'), 0)
        self.no_finance(runtime)

    async def test_routes_do_not_add_admin_debug_or_confirmation_endpoints(self):
        runtime = self.session()
        for path in ('/admin', '/docs', '/confirm', '/.env'):
            self.assertEqual((await self.request(runtime, method='GET', path=path)).status_code, 404)
        self.assertEqual((await self.request(runtime, method='GET', path='/healthz')).status_code, 200)

    async def test_burst_limit_applies_even_to_health_and_invalid_requests(self):
        runtime = self.session()
        for _ in range(5):
            self.assertEqual((await self.request(runtime, method='GET', path='/healthz')).status_code, 200)
        response = await self.request(runtime)
        self.assertEqual(response.status_code, 429)
        self.assertEqual(response.headers['retry-after'], '60')
        self.assertEqual(self.count(runtime, 'nowpayments_inbox'), 0)

    async def test_minute_limit_recovers_with_simulated_clock(self):
        runtime = self.session(requests_per_minute=2)
        for _ in range(2):
            self.assertEqual((await self.request(runtime, method='GET', path='/healthz')).status_code, 200)
        self.assertEqual((await self.request(runtime)).status_code, 429)
        self.clock[0] += 61
        self.assertEqual((await self.request(runtime, method='GET', path='/healthz')).status_code, 200)

    async def test_total_session_budget_never_resets_when_rate_window_recovers(self):
        runtime = self.session(total_requests=2)
        for _ in range(2):
            self.assertEqual((await self.request(runtime, method='GET', path='/healthz')).status_code, 200)
        self.clock[0] += 61
        self.assertEqual((await self.request(runtime)).status_code, 429)
        self.no_finance(runtime)

    async def test_retention_deadline_rejects_health_and_events_without_writes(self):
        runtime = self.session()
        self.clock[0] = 900
        self.assertEqual((await self.request(runtime)).status_code, 410)
        self.assertEqual((await self.request(runtime, method='GET', path='/healthz')).status_code, 410)
        self.assertEqual(self.count(runtime, 'nowpayments_inbox'), 0)
        self.no_finance(runtime)

    async def test_request_body_has_strict_four_kib_limit(self):
        runtime = self.session()
        self.assertEqual((await self.request(runtime, body=b'x'*4097)).status_code, 413)
        self.assertEqual(self.count(runtime, 'nowpayments_inbox'), 0)

    async def test_slow_body_times_out_without_persisting_an_event(self):
        runtime = self.session()
        never = asyncio.Event()
        messages = []
        async def receive():
            await never.wait()
        async def send(value):
            messages.append(value)
        await asyncio.wait_for(runtime.app({'type': 'http', 'method': 'POST', 'path': IPN_PATH,
            'headers': []}, receive, send), 3)
        self.assertEqual(messages[0]['status'], 408)
        self.assertEqual(self.count(runtime, 'nowpayments_inbox'), 0)

    async def test_limits_cannot_be_weakened_or_set_to_truthy_values(self):
        for values in ({'body_bytes': 65536}, {'session_seconds': 901}, {'total_requests': 121},
                       {'distinct_events': 2}, {'burst': True}, {'requests_per_minute': 0}):
            with self.subTest(values=values):
                with self.assertRaises(ValueError):
                    StagingLimits(**values)

    async def test_simultaneous_requests_keep_one_event_and_bounded_admission(self):
        runtime = self.session()
        results = await asyncio.gather(*(self.request(runtime) for _ in range(10)))
        self.assertEqual(sum(result.status_code == 200 for result in results), 5)
        self.assertEqual(sum(result.status_code == 429 for result in results), 5)
        self.assertEqual(self.count(runtime, 'nowpayments_inbox'), 1)
        self.assertEqual(self.count(runtime, 'nowpayments_audit'), 1)
        self.no_finance(runtime)

    async def test_normal_context_exit_removes_only_its_temporary_database(self):
        with HardenedStaging(clock=lambda: self.clock[0]) as runtime:
            path = runtime.database.path
            self.assertTrue(path.exists())
        self.assertFalse(path.exists())
        self.assertIsNone(runtime.secret)
