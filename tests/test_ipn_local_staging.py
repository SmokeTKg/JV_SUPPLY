"""Receptor local aislado por ASGI en memoria: ninguna escucha ni API real."""

from contextlib import redirect_stdout, redirect_stderr
import hashlib
import hmac
from io import StringIO
import json
import logging
from pathlib import Path
import unittest
from unittest.mock import Mock, patch

import httpx

from jv_supply import ipn_local_staging as local
from jv_supply.ipn_server import STAGING_FILENAME, check_staging
from jv_supply.nowpayments import IPN_PATH, MAX_BODY


class LocalIpnStagingTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        for target in ('socket.getaddrinfo', 'socket.create_connection',
                       'socket.socket.connect', 'socket.socket.connect_ex'):
            patcher = patch(target, side_effect=AssertionError('External network forbidden'))
            guard = patcher.start()
            self.addCleanup(patcher.stop)
            self.addCleanup(guard.assert_not_called)

    def runtime(self):
        return self.enterContext(local.LocalStaging())

    async def request(self, runtime, *, method='POST', path=IPN_PATH, payload=None,
                      valid=True, body=None, headers=None):
        payload = local.fixture_payload() if payload is None else payload
        body = json.dumps(payload, separators=(',', ':')).encode() if body is None else body
        signature = hmac.new(local.SYNTHETIC_SECRET.encode(),
            json.dumps(payload, sort_keys=True, separators=(',', ':')).encode(), hashlib.sha512).hexdigest()
        if not valid:
            signature = '0'*128
        if headers is None:
            headers = {'content-type': 'application/json', 'x-nowpayments-sig': signature}
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=runtime.app),
                base_url='https://staging-fixture.invalid', trust_env=False) as client:
            return await client.request(method, path, content=body, headers=headers)

    def counts(self, runtime):
        with runtime.database.connect() as connection:
            return {table: connection.execute('SELECT COUNT(*) FROM '+table).fetchone()[0]
                    for table in ('nowpayments_inbox', 'nowpayments_queue', 'wallets', 'wallet_operations',
                                  'wallet_movements', 'payment_receipts', 'payment_credits',
                                  'purchase_jobs', 'orders')}

    def no_finance(self, runtime):
        counts = self.counts(runtime)
        # El trigger existente crea una Wallet vacía al registrar el usuario
        # sintético. No es una acreditación: conservar el esquema sin relajarlo.
        self.assertEqual(counts['wallets'], 1)
        for table in ('wallet_operations', 'wallet_movements', 'payment_receipts',
                      'payment_credits', 'purchase_jobs', 'orders'):
            self.assertEqual(counts[table], 0, table)
        with runtime.database.connect() as connection:
            self.assertEqual(connection.execute('SELECT user_id FROM wallets').fetchone()[0], local.SYNTHETIC_USER)
            self.assertEqual(connection.execute('SELECT status FROM payment_attempts').fetchone()[0], 'pending')

    async def test_runtime_has_own_temporary_canonical_database_and_marker(self):
        runtime = self.runtime()
        path = runtime.database.path
        self.assertEqual(path.name, STAGING_FILENAME)
        self.assertEqual(path, path.resolve())
        self.assertEqual(path.parent, runtime.root)
        self.assertFalse(path.is_relative_to(Path(local.__file__).resolve().parent.parent))
        check_staging(path, schema=True)
        with self.assertRaises(TypeError):
            local.LocalStaging(database_path='data/jv_supply.sqlite3')
        self.no_finance(runtime)

    async def test_commercial_environment_and_env_factories_are_never_used(self):
        with patch.dict('os.environ', {'DATABASE_PATH': 'data/jv_supply.sqlite3',
                'NOWPAYMENTS_API_KEY': 'never-read-commercial-key',
                'NOWPAYMENTS_IPN_SECRET': 'never-read-commercial-secret',
                'NOWPAYMENTS_REAL_CREATE_ENABLED': 'true', 'NOWPAYMENTS_REAL_CREDIT_ENABLED': 'true'}):
            with patch.object(local.ReceiverSettings, 'from_environment', side_effect=AssertionError('No env')):
                runtime = self.runtime()
        config = runtime.settings.payments
        self.assertEqual(config.api_key, '')
        self.assertEqual(config.ipn_secret, local.SYNTHETIC_SECRET)
        self.assertFalse(config.real_create or config.real_credit or config.real_purchase or config.real_delivery or config.real_outgoing)
        self.no_finance(runtime)

    async def test_health_is_readonly_and_discloses_no_fixture_or_path(self):
        runtime = self.runtime()
        before = self.counts(runtime)
        response = await self.request(runtime, method='GET', path='/healthz')
        self.assertEqual((response.status_code, response.text), (200, 'READY_STAGING'))
        self.assertEqual(before, self.counts(runtime))
        self.no_finance(runtime)

    async def test_signed_finished_is_only_received_without_clients_or_workers(self):
        runtime = self.runtime()
        with patch('jv_supply.nowpayments.PaymentCreationClient', side_effect=AssertionError('No financial client')):
            response = await self.request(runtime)
        self.assertEqual((response.status_code, response.text), (200, 'OK'))
        self.assertEqual(self.counts(runtime)['nowpayments_inbox'], 1)
        self.assertTrue(runtime.inbox.wake.is_set())
        self.no_finance(runtime)

    async def test_duplicate_signed_ipn_is_persistent_and_never_creates_financial_effects(self):
        runtime = self.runtime()
        for _ in range(2):
            self.assertEqual((await self.request(runtime)).status_code, 200)
        self.assertEqual(self.counts(runtime)['nowpayments_inbox'], 1)
        with runtime.database.connect() as connection:
            self.assertEqual(tuple(connection.execute('SELECT state,generation FROM nowpayments_queue').fetchone()), ('pending', 1))
        self.no_finance(runtime)

    async def test_invalid_signature_cannot_persist_event(self):
        runtime = self.runtime()
        self.assertEqual((await self.request(runtime, valid=False)).status_code, 400)
        self.assertEqual(self.counts(runtime)['nowpayments_inbox'], 0)
        self.no_finance(runtime)

    async def test_unassigned_payment_is_rejected(self):
        runtime = self.runtime()
        payload = dict(local.fixture_payload(), payment_id='87659999')
        self.assertEqual((await self.request(runtime, payload=payload)).status_code, 400)
        self.assertEqual(self.counts(runtime)['nowpayments_inbox'], 0)
        self.no_finance(runtime)

    async def test_only_health_and_ipn_routes_and_methods_exist(self):
        runtime = self.runtime()
        for method, path, status in (('GET', '/docs', 404), ('GET', '/metrics', 404),
                                     ('GET', '/', 404), ('POST', '/healthz', 405),
                                     ('GET', IPN_PATH, 405)):
            with self.subTest(method=method, path=path):
                self.assertEqual((await self.request(runtime, method=method, path=path)).status_code, status)
        self.no_finance(runtime)

    async def test_missing_signature_invalid_json_and_wrong_content_type_fail(self):
        runtime = self.runtime()
        self.assertEqual((await self.request(runtime, headers={'content-type': 'application/json'})).status_code, 400)
        self.assertEqual((await self.request(runtime, body=b'{')).status_code, 400)
        self.assertEqual((await self.request(runtime, headers={'content-type': 'text/plain'})).status_code, 415)
        self.no_finance(runtime)

    async def test_oversized_body_is_rejected(self):
        runtime = self.runtime()
        self.assertEqual((await self.request(runtime, body=b'x'*(MAX_BODY+1))).status_code, 413)
        self.assertEqual(self.counts(runtime)['nowpayments_inbox'], 0)
        self.no_finance(runtime)

    async def test_new_session_never_reuses_previous_database_or_events(self):
        with local.LocalStaging() as first:
            previous = first.database.path
            self.assertEqual((await self.request(first)).status_code, 200)
        self.assertFalse(previous.exists())
        second = self.runtime()
        self.assertNotEqual(previous, second.database.path)
        self.assertEqual(self.counts(second)['nowpayments_inbox'], 0)
        self.no_finance(second)

    async def test_guard_rejects_foreign_sqlite_without_opening_it(self):
        runtime = self.runtime()
        guard = local.StagingAuditGuard(runtime.database)
        foreign = runtime.root.parent / 'never-open-commercial.sqlite3'
        for value in (str(foreign), foreign.as_uri()+'?mode=rw', 'data/jv_supply.sqlite3'):
            with self.assertRaises(PermissionError):
                guard('sqlite3.connect', (value,))
        for value in (':memory:', runtime.database.path, runtime.database.path.as_uri()+'?mode=ro'):
            guard('sqlite3.connect', (value,))
        self.assertFalse(foreign.exists())

    async def test_guard_rejects_dotenv_and_foreign_database_files(self):
        runtime = self.runtime()
        guard = local.StagingAuditGuard(runtime.database)
        for value in ('.env', '.env.private', runtime.root.parent/'foreign.sqlite3-wal'):
            with self.assertRaises(PermissionError):
                guard('open', (value, 'r', 0))
        guard('open', (str(runtime.database.path)+'-wal', 'w', 0))

    async def test_guard_blocks_external_network_and_non_loopback_binding(self):
        guard = local.StagingAuditGuard(self.runtime().database)
        for event, args in (('socket.connect', (None, ('203.0.113.1', 443))),
                            ('socket.getaddrinfo', ('api.nowpayments.io', 443, 0, 0, 0)),
                            ('socket.bind', (None, ('0.0.0.0', 8765)))):
            with self.assertRaises(PermissionError):
                guard(event, args)
        guard('socket.connect', (None, ('127.0.0.1', 12345)))
        guard('socket.bind', (None, (local.HOST, local.PORT)))

    async def test_server_configuration_is_loopback_only_and_has_no_access_logs_or_proxies(self):
        uvicorn = Mock()
        app = object()
        local.server_config(uvicorn, app)
        args, kwargs = uvicorn.Config.call_args
        self.assertEqual(args, (app,))
        self.assertEqual((kwargs['host'], kwargs['port'], kwargs['workers']), ('127.0.0.1', 8765, 1))
        self.assertFalse(kwargs['proxy_headers'] or kwargs['access_log'])
        self.assertEqual(kwargs['ws'], 'none')
        self.assertNotIn('env_file', kwargs)

    async def test_check_only_does_not_create_database_bind_socket_or_load_environment(self):
        with patch.object(local, 'load_server', return_value=Mock()), \
             patch.object(local, 'LocalStaging', side_effect=AssertionError('No database')) as runtime, \
             patch.object(local.socket, 'socket', side_effect=AssertionError('No socket')) as listener, \
             redirect_stdout(StringIO()):
            self.assertEqual(local.main(['--check']), 0)
        runtime.assert_not_called()
        listener.assert_not_called()

    async def test_logging_never_emits_messages_arguments_or_exception_data(self):
        record = logging.LogRecord('uvicorn.error', logging.ERROR, '', 1,
            'never-print-secret=%s', ('private-value',), None)
        output = StringIO()
        with redirect_stderr(output):
            local.SafeStagingLog().emit(record)
        self.assertEqual(output.getvalue(), 'IPN STAGING: incidencia interna; nivel=ERROR\n')
