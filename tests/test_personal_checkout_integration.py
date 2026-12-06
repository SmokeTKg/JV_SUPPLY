"""Checkout persistente y entrega por dobles explícitos. Nunca dinero/proveedores reales."""

import asyncio
from dataclasses import replace
from decimal import Decimal
import sqlite3
import unittest
from unittest.mock import AsyncMock, patch

import httpx

from jv_supply.binance_personal import PersonalPayConfig, PersonalPayHistoryClient, parse_account_identity, parse_pay_history
from jv_supply.config import Settings
from jv_supply.db.database import Database, SCHEMA_VERSION
from jv_supply.fulfillment import (FulfillmentCoordinator, DeliveryCoordinator, parse_bite_delivery, canboso_delivery, BITE_DELIVERY_FORMATS)
from jv_supply.payment_ui import checkout_card
from jv_supply.payments import PaymentReconciliation
from jv_supply.personal_amounts import PersonalAmountReservations, PersonalAmountMonitor, account_scope
from jv_supply.personal_reconciliation import (PersonalPayCheckoutCoordinator, PersonalSettlementAuthorization,
                                               PersonalAmountAuthorizationAdapter)
from jv_supply.wallet import FinancialOperationsDisabled, WalletRepository
from tests import test_checkout_flow as fixtures
from tests.ui_assertions import require_callback


UID = '70000001'
SCOPE = account_scope(UID)


class PersonalCheckoutIntegrationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.setup = fixtures.CheckoutSupport()
        self.setup.addCleanup = self.addCleanup
        self.setup.setUp()
        self.flow = self.setup.flow
        self.now = [1700000000]
        self.attempts = self.flow.handlers.payment_attempts
        self.attempts.clock = lambda: self.now[0]
        self.reservations = PersonalAmountReservations(self.attempts, clock=lambda: self.now[0])
        self.flow.handlers.personal_amounts = self.reservations
        self.flow.handlers.settings = replace(Settings(), binance_checkout_preview=True)
        self.flow.handlers.users.register(999, 'Synthetic admin', None)
        self.calls, self.records, self.checking_states = [], [], []
        self.source = AsyncMock()
        self.source.verify.return_value = None
        self.fulfillment_adapter, self.sender = AsyncMock(), AsyncMock()
        self.sender.send_private.return_value = 707
        self.monitor = self.make_monitor()
        self.service = self.make_service()
        self.flow.handlers.personal_checkout = self.service

    def make_monitor(self, handler=None):
        def response(request):
            self.calls.append(request.url.path)
            if request.url.path == '/api/v3/account':
                return httpx.Response(200, json={'uid': int(UID)})
            with self.flow.database.connect() as connection:
                self.checking_states.extend(row[0] for row in connection.execute('SELECT state FROM personal_pay_state'))
            return httpx.Response(200, json={'code': '000000', 'success': True, 'data': self.records})
        return PersonalAmountMonitor(self.reservations, read_enabled=True,
            config_factory=lambda: PersonalPayConfig('SYNTHETIC_KEY', 'SYNTHETIC_SECRET', UID),
            client_factory=lambda config: PersonalPayHistoryClient(config, clock=lambda: self.now[0], transport=httpx.MockTransport(handler or response)),
            clock=lambda: self.now[0])

    def make_service(self, *, monitor=None, source='fixture', quote=None):
        engine = PaymentReconciliation(self.attempts, WalletRepository(self.flow.database, frozenset((999,))), simulation=True, actor_id=999)
        fulfillment = FulfillmentCoordinator(self.flow.handlers.orders,
            {'bite_store': self.fulfillment_adapter, 'canboso': self.fulfillment_adapter}, simulation=True, actor_id=999, admin_ids=frozenset((999,)))
        delivery = DeliveryCoordinator(self.flow.handlers.orders, self.sender, simulation=True, actor_id=999, admin_ids=frozenset((999,)))
        return PersonalPayCheckoutCoordinator(self.reservations, monitor or self.monitor, engine=engine,
            # Cotización expresamente sintética del fixture; nunca tipo de cambio real.
            quote_source=quote or (lambda total, item, quantity: total.amount), account_uid=UID,
            authorizer=self.source if source == 'fixture' else source, fulfillment=fulfillment, delivery=delivery, simulation=True)

    def state(self, user_id=101, attempt_id=None):
        return self.reservations.status(user_id, attempt_id or self.flow.session().attempt_id)['state']

    def row(self, reservation, **changes):
        return {'transactionId': 'SYNTHETIC_TX', 'transactionTime': self.now[0]*1000, 'amount': reservation.display_amount,
                'currency': 'USDT', 'orderType': 'C2C', 'receiverInfo': {'binanceId': UID}, 'payerInfo': {'name': 'Synthetic'}, **changes}

    async def begin(self, provider='canboso', quantity='1'):
        item = next(item for item in await self.flow.items() if item.provider_id == provider)
        update, confirmation, card = await self.setup.begin(item=item, quantity=quantity)
        session = self.flow.session()
        reservation = self.reservations.get(101, session.attempt_id)
        self.records = [self.row(reservation)]
        with self.flow.database.connect() as connection:
            connection.execute('INSERT OR IGNORE INTO providers(id,name) VALUES(?,?)', (provider, 'Synthetic'))
            connection.execute('INSERT OR IGNORE INTO products(provider_id,external_id,name,original_cost,currency) VALUES(?,?,?,?,?)',
                               (provider, item.product.external_id, item.product.name, str(item.product.cost.amount), item.product.cost.currency))
        return update, reservation, card

    def proof(self, attempt, terms):
        with self.flow.database.connect() as connection:
            row = connection.execute('SELECT * FROM personal_pay_candidate_evidence WHERE attempt_id=?', (attempt.id,)).fetchone()
        return PersonalSettlementAuthorization(attempt_id=attempt.id, buyer_id=attempt.user_id,
            transaction_id=row['transaction_key'], account_uid=UID, asset='USDT', amount_units=terms.amount_units,
            decimals=terms.decimals, received_at_ms=row['received_at_ms'], candidate_hash=row['evidence_hash'], evidence_hash='d'*64,
            buyer_order_proven=True, finality_proven=True, send_precision_proven=True)

    async def test_checkout_reserves_attempt_amount_and_terms_atomically_with_same_id(self):
        _, reservation, card = await self.begin(quantity='2')
        session = self.flow.session()
        self.assertEqual(session.attempt_id, reservation.attempt_id)
        self.assertEqual(session.binance_preview.id, reservation.attempt_id)
        self.assertIn(reservation.attempt_id, card['text'])
        terms = self.attempts.settlement_terms(101, reservation.attempt_id)
        self.assertEqual((terms.asset, terms.amount_units, terms.decimals), ('USDT', reservation.amount_micros, 6))
        self.assertEqual(self.state(), 'PENDING')
        self.assertEqual(len(self.setup.rows('payment_attempts')), 1)
        self.assertEqual(len(self.setup.rows('checkout_items')), 1)
        self.assertEqual(self.setup.rows('payment_receipts'), [])

    async def test_binding_failure_rolls_back_attempt_item_and_reservation(self):
        item = (await self.flow.items())[0]
        with patch.object(self.service.engine, 'bind', side_effect=ValueError('Synthetic binding failure')):
            with self.assertRaises(ValueError):
                await self.service.open(101, item.sale_price.rounded(), item, 1, 'atomic-failure')
        for name in ('payment_attempts', 'checkout_items', 'personal_pay_amounts', 'payment_bindings'):
            self.assertEqual(self.setup.rows(name), [])

    async def test_amount_match_and_authenticated_context_still_leave_pending_without_authorization(self):
        _, reservation, _ = await self.begin()
        self.service = self.make_service(source=None)
        await self.service.run_once()
        self.assertIn('CHECKING', self.checking_states)
        self.assertEqual(self.state(), 'PENDING')
        self.assertEqual(self.reservations.get(101, reservation.attempt_id).state, 'observed')
        self.assertEqual(len(self.setup.rows('personal_pay_candidate_evidence')), 1)
        self.assertEqual(self.setup.rows('payment_receipts'), [])
        self.assertEqual(self.setup.rows('purchase_jobs'), [])
        self.fulfillment_adapter.fulfill.assert_not_awaited()

    async def test_endpoint_schema_has_no_buyer_order_finality_or_sending_precision_authorization(self):
        _, _, _ = await self.begin()
        await self.monitor.tick()
        self.source.verify.return_value = {'status': 'PAID', 'transactionId': 'SYNTHETIC_TX', 'buyer_order_proven': True}
        result = await self.service.reconcile(101, self.flow.session().attempt_id)
        self.assertEqual(result['state'], 'PENDING')
        self.assertEqual(self.setup.rows('payment_receipts'), [])

    async def test_every_independent_authorization_condition_is_required(self):
        await self.begin()
        await self.monitor.tick()
        attempt = self.attempts.get(101, self.flow.session().attempt_id)
        terms = self.attempts.settlement_terms(101, attempt.id)
        original = self.proof(attempt, terms)
        for changes in ({'buyer_order_proven': False}, {'finality_proven': False}, {'send_precision_proven': False},
                        {'buyer_id': 202}, {'attempt_id': 'f'*32}, {'account_uid': '80000002'}, {'asset': 'BNB'},
                        {'amount_units': terms.amount_units+1}, {'transaction_id': 'SYNTHETIC_OTHER'},
                        {'received_at_ms': original.received_at_ms-1}, {'candidate_hash': 'e'*64}):
            with self.subTest(changes=changes):
                self.source.verify.return_value = replace(original, **changes)
                self.assertEqual((await self.service.reconcile(101, attempt.id))['state'], 'PENDING')
        self.assertEqual(self.setup.rows('payment_receipts'), [])

    async def test_full_simulated_binance_purchase_delivery_uses_existing_jobs_and_history_once(self):
        _, reservation, _ = await self.begin('bite_store')
        self.source.verify.side_effect = self.proof
        self.fulfillment_adapter.fulfill.side_effect = lambda request: parse_bite_delivery({'ok': True, 'orderId': 'SYNTHETIC_BITE',
            'amount': request.maximum_cost.amount, 'status': 'delivered', 'deliveredKeys': ['SYNTHETIC UNIT']}, request, format_id='raw_text')
        await self.service.run_once()
        self.assertEqual(self.state(), 'VERIFIED')
        self.assertEqual(len(self.setup.rows('payment_receipts')), 1)
        self.assertEqual(len(self.setup.rows('purchase_jobs')), 1)
        self.assertEqual(self.setup.rows('purchase_jobs')[0]['delivery_state'], 'sent')
        self.assertEqual(len(self.flow.handlers.orders.recent(101)), 1)
        restarted = self.make_service()
        await restarted.run_once()
        self.fulfillment_adapter.fulfill.assert_awaited_once()
        self.sender.send_private.assert_awaited_once()
        self.assertEqual(len(BITE_DELIVERY_FORMATS), 13)
        self.assertEqual(self.setup.rows('wallet_movements'), [])
        self.assertEqual(reservation.attempt_id, self.setup.rows('purchase_jobs')[0]['attempt_id'])

    async def test_canboso_keeps_its_independent_delivery_parser(self):
        await self.begin('canboso')
        self.source.verify.side_effect = self.proof
        self.fulfillment_adapter.fulfill.side_effect = lambda request: canboso_delivery(request, 'SYNTHETIC_CANBOSO', ('SYNTHETIC UNIT',))
        await self.service.run_once()
        self.assertEqual(self.state(), 'VERIFIED')
        self.assertEqual(self.setup.rows('orders')[0]['status'], 'completed')

    async def test_restart_after_payment_before_purchase_recovers_persistent_job(self):
        await self.begin('canboso')
        self.source.verify.side_effect = self.proof
        await self.monitor.tick()
        await self.service.reconcile(101, self.flow.session().attempt_id)
        self.assertEqual(self.setup.rows('purchase_jobs')[0]['state'], 'queued')
        self.fulfillment_adapter.fulfill.side_effect = lambda request: canboso_delivery(request, 'SYNTHETIC_RESTART', ('SYNTHETIC UNIT',))
        await self.make_service().run_once()
        self.assertEqual(self.setup.rows('purchase_jobs')[0]['delivery_state'], 'sent')
        self.fulfillment_adapter.fulfill.assert_awaited_once()

    async def test_uncertain_supplier_response_is_not_bought_again_after_restart(self):
        await self.begin()
        self.source.verify.side_effect = self.proof
        self.fulfillment_adapter.fulfill.side_effect = TimeoutError('Synthetic uncertain purchase')
        await self.service.run_once()
        await self.make_service().run_once()
        self.assertEqual(self.setup.rows('purchase_jobs')[0]['state'], 'review')
        self.fulfillment_adapter.fulfill.assert_awaited_once()
        self.sender.send_private.assert_not_awaited()

    async def test_ambiguous_income_never_calls_independent_authorizer_or_supplier(self):
        _, reservation, _ = await self.begin()
        self.records.append(self.row(reservation, transactionId='SYNTHETIC_OTHER'))
        await self.service.run_once()
        self.assertEqual(self.state(), 'AMBIGUOUS')
        self.source.verify.assert_not_awaited()
        self.fulfillment_adapter.fulfill.assert_not_awaited()

    async def test_repeated_transaction_id_in_history_projects_ambiguous_without_receipts(self):
        await self.begin()
        self.records.append(dict(self.records[0]))
        await self.service.run_once()
        self.assertEqual(self.state(), 'AMBIGUOUS')
        self.assertEqual(self.setup.rows('personal_pay_candidate_evidence'), [])
        self.source.verify.assert_not_awaited()

    async def test_another_users_verified_transaction_cannot_pay_a_second_order(self):
        _, first, _ = await self.begin()
        self.source.verify.side_effect = self.proof
        await self.monitor.tick()
        await self.service.reconcile(101, first.attempt_id)
        self.service.fulfillment = None  # Esta prueba solo comprueba la exclusividad financiera.
        item = (await self.flow.items())[0]
        second, reserved = await self.service.open(202, item.sale_price.rounded(), item, 1, 'reuse-second')
        self.now[0] += 301
        self.records = [self.row(reserved)]  # Mismo transactionId del primer recibo.
        await self.service.run_once()
        self.assertEqual(self.reservations.get(202, second.id).reason, 'transaction_already_used')
        self.assertEqual(self.state(202, second.id), 'PENDING')
        self.assertEqual(len(self.setup.rows('payment_receipts')), 1)
        self.assertEqual(len(self.setup.rows('purchase_jobs')), 1)

    async def test_changed_observed_fields_are_detected_and_evidence_remains_immutable(self):
        _, reservation, _ = await self.begin()
        await self.monitor.tick()
        before = self.setup.rows('personal_pay_candidate_evidence')
        self.now[0] += 301
        self.records = [self.row(reservation)]  # Mismo ID y monto, fecha contradictoria.
        await self.monitor.tick()
        self.assertEqual(self.state(), 'AMBIGUOUS')
        self.assertEqual(before, self.setup.rows('personal_pay_candidate_evidence'))
        self.assertEqual(self.setup.rows('payment_receipts'), [])

    async def test_ambiguity_arriving_during_authorization_blocks_atomic_commit(self):
        _, reservation, _ = await self.begin()
        await self.monitor.tick()
        async def race(attempt, terms):
            proof = self.proof(attempt, terms)
            history = parse_pay_history({'code': '000000', 'success': True, 'data': self.records+[self.row(reservation, transactionId='SYNTHETIC_OTHER')]})
            marker = object()
            self.monitor.apply_history(SCOPE, replace(history, authenticated_context=marker), parse_account_identity({'uid': int(UID)}, marker), UID)
            return proof
        self.source.verify.side_effect = race
        self.assertEqual((await self.service.reconcile(101, reservation.attempt_id))['state'], 'AMBIGUOUS')
        self.assertEqual(self.setup.rows('payment_receipts'), [])
        self.assertEqual(self.setup.rows('purchase_jobs'), [])

    async def test_incomplete_history_never_creates_candidate_or_authorized_order(self):
        _, reservation, _ = await self.begin()
        self.records.append({'amount': '8.00'})
        await self.service.run_once()
        self.assertEqual(self.state(), 'PENDING')
        self.assertEqual(self.setup.rows('personal_pay_candidate_evidence'), [])
        self.assertEqual(self.setup.rows('purchase_jobs'), [])

    async def test_wrong_asset_outgoing_recipient_or_old_timestamp_remain_pending(self):
        _, reservation, _ = await self.begin()
        for changes in ({'currency': 'USD'}, {'amount': '-'+reservation.display_amount}, {'receiverInfo': {'binanceId': '80000002'}},
                        {'transactionTime': reservation.created_at*1000-1}):
            marker = object()
            history = replace(parse_pay_history({'code': '000000', 'success': True, 'data': [self.row(reservation, **changes)]}), authenticated_context=marker)
            self.monitor.apply_history(SCOPE, history, parse_account_identity({'uid': int(UID)}, marker), UID)
            await self.service.reconcile(101, reservation.attempt_id)
            self.assertEqual(self.state(), 'PENDING')
        self.assertEqual(self.setup.rows('payment_receipts'), [])

    async def test_optional_receiver_is_not_fabricated_or_treated_as_buyer_proof(self):
        _, reservation, _ = await self.begin()
        self.records = [self.row(reservation, receiverInfo={})]
        await self.service.run_once()
        self.assertEqual(self.setup.rows('personal_pay_candidate_evidence')[0]['recipient_evidence'], 'authenticated_context')
        self.assertEqual(self.state(), 'PENDING')

    async def test_rate_limit_preserves_pending_and_shared_gate_after_restart(self):
        await self.begin()
        def limited(request):
            return httpx.Response(200, json={'uid': int(UID)}) if request.url.path == '/api/v3/account' else httpx.Response(429, headers={'Retry-After': '900'}, json={'code': -1003})
        await self.make_service(monitor=self.make_monitor(limited)).run_once()
        self.assertEqual(self.state(), 'PENDING')
        self.now[0] += 301
        count = len(self.calls)
        await self.make_service().run_once()
        self.assertEqual(len(self.calls), count)

    async def test_connection_error_cannot_authorize_a_previously_observed_candidate(self):
        await self.begin()
        await self.monitor.tick()
        self.now[0] += 301
        def broken(request):
            raise httpx.ConnectError('Synthetic connection interruption')
        service = self.make_service(monitor=self.make_monitor(broken))
        self.source.verify.side_effect = self.proof
        await service.run_once()
        self.assertEqual(self.state(), 'PENDING')
        self.source.verify.assert_not_awaited()
        self.assertEqual(self.setup.rows('payment_receipts'), [])

    async def test_stale_cache_requires_new_central_read_before_independent_authorization(self):
        await self.begin()
        await self.monitor.tick()
        self.now[0] += 301
        self.source.verify.side_effect = self.proof
        self.assertEqual((await self.service.reconcile(101, self.flow.session().attempt_id))['state'], 'PENDING')
        self.source.verify.assert_not_awaited()
        self.assertEqual(self.setup.rows('purchase_jobs'), [])

    async def test_restart_after_checking_lease_recovers_without_frequent_requests(self):
        await self.begin()
        self.monitor.gate._claim_gate(SCOPE)
        self.monitor._checking(SCOPE)
        self.assertEqual(self.state(), 'CHECKING')
        await self.make_service().run_once()
        self.assertEqual(self.calls, [])
        self.now[0] += 301
        await self.make_service().run_once()
        self.assertEqual(self.state(), 'PENDING')

    async def test_central_query_handles_two_buyers_without_per_order_requests(self):
        _, first, _ = await self.begin()
        item = (await self.flow.items())[0]
        second, another = await self.service.open(202, item.sale_price.rounded(), item, 1, 'second-owner')
        self.records.append(self.row(another, transactionId='SYNTHETIC_OTHER'))
        await self.service.run_once()
        self.assertEqual(self.calls.count('/sapi/v1/pay/transactions'), 1)
        self.assertNotEqual(first.amount_micros, another.amount_micros)
        self.assertEqual(self.state(202, second.id), 'PENDING')
        self.assertIsNone(self.reservations.status(202, first.attempt_id))

    async def test_cancel_expiry_and_api_failure_use_the_existing_state_machine(self):
        update, reservation, card = await self.begin()
        await self.flow.click(update, require_callback(card['reply_markup'], text='Cancel Payment'))
        self.assertEqual(self.state(), 'FAILED')
        self.assertEqual(self.attempts.get(101, reservation.attempt_id).status, 'cancelled')
        await self.begin()
        self.now[0] += 900
        await self.service.run_once()
        self.assertEqual(self.state(), 'EXPIRED')
        self.assertEqual(self.setup.rows('payment_receipts'), [])

    async def test_state_is_a_database_projection_not_an_independent_mutable_machine(self):
        await self.begin()
        with self.flow.database.connect() as connection:
            self.assertEqual(connection.execute("SELECT type FROM sqlite_master WHERE name='personal_pay_state'").fetchone()[0], 'view')
            with self.assertRaises(sqlite3.OperationalError):
                connection.execute("UPDATE personal_pay_state SET state='VERIFIED'")
            with self.assertRaises(sqlite3.IntegrityError):
                connection.execute("UPDATE payment_attempts SET status='paid'")
        self.assertEqual(self.state(), 'PENDING')

    async def test_candidate_cannot_be_updated_deleted_or_applied_to_another_payment(self):
        await self.begin()
        await self.monitor.tick()
        for statement in ('UPDATE personal_pay_candidate_evidence SET evidence_hash=\''+'c'*64+'\'', 'DELETE FROM personal_pay_candidate_evidence'):
            with self.flow.database.connect() as connection, self.assertRaises(sqlite3.IntegrityError):
                connection.execute(statement)
        self.assertEqual(self.setup.rows('payment_receipts'), [])

    async def test_live_adapter_and_coordinator_remain_disabled_without_explicit_temp_simulation(self):
        _, reservation, _ = await self.begin()
        disabled = PersonalPayCheckoutCoordinator(self.reservations, self.monitor)
        with self.assertRaises(FinancialOperationsDisabled):
            await disabled.run_once()
        with self.assertRaises(FinancialOperationsDisabled):
            await PersonalAmountAuthorizationAdapter(self.flow.database, self.source).verify(self.attempts.get(101, reservation.attempt_id),
                self.attempts.settlement_terms(101, reservation.attempt_id))
        self.source.verify.assert_not_awaited()

    async def test_projection_renders_current_status_without_changing_approved_card_structure(self):
        _, _, card = await self.begin()
        await self.service.run_once()
        rendered = await self.flow.handlers._checkout_screen(self.flow.session(), None, 'es')
        self.assertIn('💳 BINANCE PAY CHECKOUT', rendered.text)
        self.assertIn('Demostración pendiente.', rendered.text)
        self.assertIn('No es una cotización ni una obligación de pago.', rendered.text)
        self.assertEqual([row[0].text for row in rendered.markup.inline_keyboard], ['Pay ID', 'Copy Amount', 'Cancel Payment'])

    async def test_v14_migration_preserves_reservation_and_commercial_data(self):
        await self.begin()
        tables = ('users', 'payment_attempts', 'payment_bindings', 'personal_pay_amounts', 'orders', 'wallet_movements')
        before = {table: self.setup.rows(table) for table in tables}
        with self.flow.database.connect() as connection:
            connection.execute('DROP VIEW personal_pay_state')
            connection.execute('DROP TABLE personal_pay_candidate_evidence')
            connection.execute('PRAGMA user_version=14')
        self.flow.database.initialize()
        self.flow.database.initialize()
        self.assertEqual(before, {table: self.setup.rows(table) for table in tables})
        with self.flow.database.connect() as connection:
            self.assertEqual(connection.execute('PRAGMA user_version').fetchone()[0], SCHEMA_VERSION)
            self.assertEqual(connection.execute('PRAGMA foreign_key_check').fetchall(), [])
