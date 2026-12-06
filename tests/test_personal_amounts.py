"""Importes únicos, Binance/Telegram falsos y SQLite temporal; nunca dinero real."""

import asyncio
from dataclasses import replace
from decimal import Decimal, localcontext
import sqlite3
import unittest
from unittest.mock import AsyncMock, patch

import httpx

from jv_supply.binance_personal import (PersonalPayConfig, PersonalPayHistoryClient, diagnose_pay_precision,
                                       parse_account_identity, parse_pay_history)
from jv_supply.config import Settings
from jv_supply.db.database import Database, SCHEMA_VERSION
from jv_supply.fulfillment import FulfillmentCoordinator, DeliveryCoordinator, parse_bite_delivery
from jv_supply.payment_verification import SettlementTerms, VerifiedReceipt
from jv_supply.payments import PaymentReconciliation
from jv_supply.personal_amounts import PersonalAmountReservations, PersonalAmountMonitor, account_scope
from jv_supply.wallet import FinancialOperationsDisabled, IdempotencyConflict, WalletRepository
from scripts.check_binance_pay_history import run
from tests import test_checkout_flow as fixtures
from tests.ui_assertions import require_callback, visible_html


UID = '70000001'
SCOPE = account_scope(UID)


class UniqueAmountTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.setup = fixtures.CheckoutSupport()
        self.setup.addCleanup = self.addCleanup
        self.setup.setUp()
        self.flow = self.setup.flow
        self.now = [1700000000]
        self.attempts = self.flow.handlers.payment_attempts
        self.attempts.clock = lambda: self.now[0]
        self.reservations = PersonalAmountReservations(self.attempts, clock=lambda: self.now[0])
        self.serial = 0

    async def asyncSetUp(self):
        self.item = (await self.flow.items())[0]

    def reserve(self, user_id=101, *, base=Decimal('8.00'), precision=6, key=None, item=None):
        self.serial += 1
        item = item or self.item
        return self.reservations.create_checkout(user_id, item.sale_price.rounded(), item, 1, key or 'unique-'+str(self.serial),
                                                 base_usdt=base, scope=SCOPE, precision=precision)

    def row(self, reservation, **changes):
        row = {'transactionId': 'SYNTHETIC_TX', 'transactionTime': self.now[0]*1000,
               'amount': reservation.display_amount, 'currency': 'USDT', 'orderType': 'C2C',
               'receiverInfo': {'binanceId': UID}, 'payerInfo': {'name': 'Synthetic'}}
        return {**row, **changes}

    def history(self, rows, **changes):
        context = object()
        history = replace(parse_pay_history({'code': '000000', 'success': True, 'data': rows}), authenticated_context=context, **changes)
        return history, parse_account_identity({'uid': int(UID)}, context)

    def observe(self, rows, **changes):
        history, identity = self.history(rows, **changes)
        service = PersonalAmountMonitor(self.reservations, clock=lambda: self.now[0])
        return service.apply_history(SCOPE, history, identity, UID)

    def monitor(self, rows, *, callback=None, enabled=True, sender=None):
        calls = []
        def handler(request):
            calls.append(request.url.path)
            if callback is not None:
                return callback(request)
            return httpx.Response(200, json={'uid': int(UID)} if request.url.path == '/api/v3/account'
                                  else {'code': '000000', 'success': True, 'data': rows})
        monitor = PersonalAmountMonitor(self.reservations, read_enabled=enabled, reminder_sender=sender,
            config_factory=lambda: PersonalPayConfig('SYNTHETIC_KEY', 'SYNTHETIC_SECRET', UID),
            client_factory=lambda config: PersonalPayHistoryClient(config, transport=httpx.MockTransport(handler), clock=lambda: self.now[0]),
            clock=lambda: self.now[0])
        return monitor, calls

    async def test_same_product_two_buyers_have_exact_unique_six_decimal_amounts(self):
        _, first = self.reserve()
        _, second = self.reserve(202)
        self.assertEqual(first.display_amount, '8.000000')
        self.assertEqual(second.display_amount, '8.000001')
        self.assertGreaterEqual(first.amount, Decimal('8.00'))
        self.assertGreaterEqual(second.amount, Decimal('8.00'))
        self.assertFalse(first.can_confirm or first.can_enqueue)

    async def test_ceiling_never_truncates_or_reduces_the_quote(self):
        _, reservation = self.reserve(base=Decimal('8.123456001'))
        self.assertEqual(reservation.display_amount, '8.123457')
        self.assertGreater(reservation.amount, Decimal('8.123456001'))

    async def test_decimal_context_cannot_round_the_reserved_amount(self):
        with localcontext() as context:
            context.prec = 3
            _, reservation = self.reserve(base=Decimal('8.123456'))
            self.assertEqual(reservation.amount, Decimal('8.123456'))

    async def test_configurable_precision_uses_a_common_micro_unit_namespace(self):
        _, first = self.reserve(precision=2)
        _, second = self.reserve(202, precision=6)
        self.assertEqual(first.display_amount, '8.00')
        self.assertEqual(second.display_amount, '8.000001')
        for precision in (0, 7, True):
            with self.assertRaises(ValueError):
                self.reserve(precision=precision)

    async def test_no_float_nonfinite_or_negative_quote_is_accepted(self):
        for amount in (8.0, Decimal('NaN'), Decimal('Infinity'), Decimal('-1'), Decimal('0')):
            with self.subTest(amount=str(amount)), self.assertRaises(ValueError):
                self.reserve(base=amount)
        self.assertEqual(self.setup.rows('payment_attempts'), [])

    async def test_reservation_is_idempotent_but_quote_is_immutable(self):
        first, a = self.reserve(key='same')
        second, b = self.reserve(key='same')
        self.assertEqual((first, a), (second, b))
        with self.assertRaises(IdempotencyConflict):
            self.reserve(key='same', base=Decimal('8.1'))

    async def test_concurrent_process_connections_reserve_distinct_amounts(self):
        def create(owner, key):
            reservations = PersonalAmountReservations(self.attempts, clock=lambda: self.now[0])
            return reservations.create_checkout(owner, self.item.sale_price.rounded(), self.item, 1, key,
                                                 base_usdt=Decimal('8'), scope=SCOPE)[1]
        first, second = await asyncio.gather(asyncio.to_thread(create, 101, 'concurrent-a'), asyncio.to_thread(create, 202, 'concurrent-b'))
        self.assertNotEqual(first.amount, second.amount)

    async def test_failed_reservation_rolls_back_attempt_and_frozen_item(self):
        with self.assertRaises(ValueError):
            self.reserve(base=Decimal('0'))
        self.assertEqual(self.setup.rows('payment_attempts'), [])
        self.assertEqual(self.setup.rows('checkout_items'), [])

    async def test_persistent_reservations_survive_restart_and_cannot_be_deleted(self):
        attempt, reservation = self.reserve()
        self.flow.database.initialize()
        restarted = PersonalAmountReservations(self.attempts, clock=lambda: self.now[0])
        self.assertEqual(restarted.get(101, attempt.id), reservation)
        with self.flow.database.connect() as connection, self.assertRaises(sqlite3.IntegrityError):
            connection.execute('DELETE FROM personal_pay_amounts WHERE attempt_id=?', (attempt.id,))

    async def test_cancelled_amount_is_never_reallocated(self):
        attempt, first = self.reserve()
        self.attempts.cancel(101, attempt.id)
        self.reservations.expire()
        _, second = self.reserve(202)
        self.assertNotEqual(first.amount, second.amount)
        self.assertEqual(self.reservations.get(101, attempt.id).state, 'cancelled')

    async def test_expiry_is_fifteen_minutes_and_preserves_quarantined_amount(self):
        attempt, first = self.reserve()
        self.assertEqual(attempt.expires_at - attempt.created_at, 900)
        self.now[0] += 900
        self.reservations.expire()
        self.assertEqual(self.attempts.get(101, attempt.id).status, 'expired')
        self.assertEqual(self.reservations.get(101, attempt.id).state, 'expired')
        _, second = self.reserve(202)
        self.assertNotEqual(first.amount, second.amount)

    async def test_late_income_does_not_pay_a_new_order(self):
        attempt, first = self.reserve()
        self.now[0] += 901
        self.reservations.expire()
        other, second = self.reserve(202)
        self.observe([self.row(first)])
        self.assertEqual(self.reservations.get(101, attempt.id).reason, 'late_income_requires_review')
        self.assertEqual(self.attempts.get(202, other.id).status, 'pending')
        self.assertIsNone(self.reservations.get(202, second.attempt_id).transaction_key)
        self.assertEqual(self.setup.rows('payment_receipts'), [])

    async def test_matching_positive_income_is_observed_without_order_id_or_confirmation(self):
        attempt, reservation = self.reserve()
        self.observe([self.row(reservation)])
        result = self.reservations.get(101, attempt.id)
        self.assertEqual((result.state, result.reason, result.transaction_key), ('observed', 'buyer_attribution_not_proven', 'SYNTHETIC_TX'))
        self.assertFalse(result.can_confirm or result.can_enqueue)
        for table in ('payment_claims', 'payment_receipts', 'purchase_jobs', 'wallet_movements'):
            self.assertEqual(self.setup.rows(table), [])

    async def test_optional_receiver_uses_verified_history_context_but_never_confirms(self):
        attempt, reservation = self.reserve()
        self.observe([self.row(reservation, receiverInfo={})])
        self.assertEqual(self.reservations.get(101, attempt.id).state, 'observed')
        self.assertEqual(self.attempts.get(101, attempt.id).status, 'pending')

    async def test_wrong_receiver_or_invalid_optional_field_cannot_reserve_a_transaction(self):
        for receiver in ({'binanceId': '80000002'}, {'binanceId': int(UID)}, []):
            attempt, reservation = self.reserve()
            self.observe([self.row(reservation, receiverInfo=receiver)])
            self.assertIsNone(self.reservations.get(101, attempt.id).transaction_key)

    async def test_negative_wrong_currency_or_different_amount_do_not_match(self):
        attempt, reservation = self.reserve()
        for changes in ({'amount': '-8.000000'}, {'currency': 'USD'}, {'amount': '8.00000001'}, {'orderType': 'PAY_REFUND'}):
            self.observe([self.row(reservation, **changes)])
            self.assertIsNone(self.reservations.get(101, attempt.id).transaction_key)

    async def test_rounded_payment_cannot_pay_the_next_unique_order(self):
        first_attempt, first = self.reserve()
        second_attempt, second = self.reserve(202)
        # Un cliente redondea 8.000001 a 8: solo se observa el primer candidato,
        # pero nunca se atribuye ni confirma a ese comprador.
        self.observe([self.row(second, amount='8.00')])
        self.assertEqual(self.reservations.get(101, first_attempt.id).state, 'observed')
        self.assertIsNone(self.reservations.get(202, second_attempt.id).transaction_key)
        self.assertEqual(self.setup.rows('payment_receipts'), [])

    async def test_old_future_and_boundary_timestamp_are_rejected(self):
        attempt, reservation = self.reserve()
        for stamp in (attempt.created_at*1000 - 1, attempt.expires_at*1000, self.now[0]*1000 + 1):
            self.observe([self.row(reservation, transactionTime=stamp)])
            self.assertIsNone(self.reservations.get(101, attempt.id).transaction_key)

    async def test_two_same_amount_incomes_or_duplicate_history_ids_are_ambiguous(self):
        attempt, reservation = self.reserve()
        self.observe([self.row(reservation), self.row(reservation, transactionId='SYNTHETIC_OTHER')])
        self.assertEqual(self.reservations.get(101, attempt.id).state, 'review')
        self.assertIsNone(self.reservations.get(101, attempt.id).transaction_key)
        self.assertEqual(self.observe([self.row(reservation), self.row(reservation)]), 'ambiguous_history')

    async def test_incomplete_or_truncated_history_never_assigns_transactions(self):
        attempt, reservation = self.reserve()
        for changes in ({'potentially_truncated': True}, {'incomplete_records': 1}):
            self.assertEqual(self.observe([self.row(reservation)], **changes), 'history_incomplete_or_truncated')
            self.assertIsNone(self.reservations.get(101, attempt.id).transaction_key)

    async def test_history_and_identity_must_have_same_authenticated_context_and_uid(self):
        attempt, reservation = self.reserve()
        history, _ = self.history([self.row(reservation)])
        identity = parse_account_identity({'uid': int(UID)}, object())
        monitor, _ = self.monitor([])
        self.assertEqual(monitor.apply_history(SCOPE, history, identity, UID), 'authenticated_account_not_matched')
        self.assertIsNone(self.reservations.get(101, attempt.id).transaction_key)

    async def test_repeated_history_does_not_duplicate_events_or_transaction_claims(self):
        attempt, reservation = self.reserve()
        self.observe([self.row(reservation)])
        events = self.attempts.events(101, attempt.id)
        self.observe([self.row(reservation)])
        self.assertEqual(events, self.attempts.events(101, attempt.id))

    async def test_transaction_cannot_move_to_another_order_or_topup(self):
        first, reservation = self.reserve()
        self.observe([self.row(reservation)])
        second, another = self.reserve(202)
        self.observe([self.row(another)])
        self.assertEqual(self.reservations.get(202, second.id).reason, 'transaction_already_used')
        topup = self.attempts.create(202, 'binance_pay', first.amount, 'topup', 'synthetic-topup', 'synthetic-topup')
        with self.flow.database.connect() as connection:
            connection.execute("INSERT INTO payment_bindings VALUES(?,'binance_pay',?,'USDT','binance_pay',?,'','8000000',6)", (topup.id, topup.id, UID))
            connection.execute("UPDATE payment_attempts SET status='verifying' WHERE id=?", (topup.id,))
        with self.flow.database.connect() as connection, self.assertRaises(sqlite3.IntegrityError):
            connection.execute("INSERT INTO payment_receipts VALUES(?,'binance_pay','SYNTHETIC_TX',?,?,202,'simulation')", (topup.id, 'c'*64, self.now[0]))

    async def test_central_monitor_queries_once_for_all_buyers_and_caches_after_restart(self):
        _, first = self.reserve()
        _, second = self.reserve(202)
        monitor, calls = self.monitor([self.row(first), self.row(second, transactionId='SYNTHETIC_OTHER')])
        await asyncio.gather(monitor.tick(), monitor.tick())
        self.assertEqual(calls, ['/api/v3/account', '/sapi/v1/pay/transactions'])
        restarted, new_calls = self.monitor([])
        self.assertEqual(await restarted.tick(), 'account_read_cooldown')
        self.assertEqual(new_calls, [])

    async def test_read_disabled_never_loads_credentials_or_contacts_binance(self):
        self.reserve()
        monitor, calls = self.monitor([], enabled=False)
        monitor.config_factory = lambda: self.fail('No credentials')
        self.assertEqual(await monitor.tick(), 'read_disabled')
        self.assertEqual(calls, [])

    async def test_rate_limit_retry_after_survives_restart(self):
        self.reserve()
        def limited(request):
            return httpx.Response(200, json={'uid': int(UID)}) if request.url.path == '/api/v3/account' else httpx.Response(429, headers={'Retry-After': '900'}, json={'code': -1003})
        monitor, _ = self.monitor([], callback=limited)
        self.assertEqual(await monitor.tick(), 'personal_rate_limit')
        self.now[0] += 301
        restarted, calls = self.monitor([])
        self.assertEqual(await restarted.tick(), 'account_read_cooldown')
        self.assertEqual(calls, [])

    async def test_crash_after_claiming_account_gate_is_not_immediately_repolled(self):
        self.reserve()
        monitor, _ = self.monitor([])
        token = monitor.gate._claim_gate(SCOPE)
        self.assertIsNotNone(token)
        restarted, calls = self.monitor([])
        self.now[0] += 61
        self.assertEqual(await restarted.tick(), 'account_read_cooldown')
        self.assertEqual(calls, [])

    async def test_claimed_reminder_after_process_crash_is_not_sent_twice(self):
        self.reserve()
        self.now[0] += 600
        self.assertEqual(len(self.reservations.claim_reminders()), 1)
        sender = AsyncMock(return_value=True)
        restarted, _ = self.monitor([], enabled=False, sender=sender)
        await restarted.tick()
        sender.assert_not_awaited()

    async def test_monitor_start_stop_does_not_create_duplicate_workers(self):
        monitor, _ = self.monitor([], enabled=False)
        await monitor.start()
        first = monitor._task
        await monitor.start()
        self.assertIs(monitor._task, first)
        await monitor.stop()
        await monitor.stop()
        self.assertIsNone(monitor._task)

    async def test_connection_interrupted_keeps_pending_and_backoff_increases(self):
        attempt, _ = self.reserve()
        def interrupted(request):
            raise httpx.ConnectError('SYNTHETIC PRIVATE TRANSPORT')
        monitor, _ = self.monitor([], callback=interrupted)
        self.assertEqual(await monitor.tick(), 'personal_read_failed')
        self.now[0] += 301
        self.assertEqual(await monitor.tick(), 'personal_read_failed')
        with self.flow.database.connect() as connection:
            self.assertGreaterEqual(connection.execute('SELECT next_allowed_at FROM personal_pay_read_gates').fetchone()[0], self.now[0]+600)
        self.assertEqual(self.attempts.get(101, attempt.id).status, 'pending')

    async def test_reminder_is_once_before_expiry_and_survives_restart(self):
        self.reserve()
        sender = AsyncMock(return_value=True)
        monitor, _ = self.monitor([], enabled=False, sender=sender)
        await monitor.tick()
        sender.assert_not_awaited()
        self.now[0] += 600
        await monitor.tick()
        restarted, _ = self.monitor([], enabled=False, sender=sender)
        await restarted.tick()
        sender.assert_awaited_once()
        self.assertEqual(self.setup.rows('personal_pay_amounts')[0]['reminder_state'], 'sent')

    async def test_uncertain_reminder_is_not_resent(self):
        self.reserve()
        self.now[0] += 600
        sender = AsyncMock(side_effect=TimeoutError('Synthetic uncertain send'))
        monitor, _ = self.monitor([], enabled=False, sender=sender)
        await monitor.tick()
        await monitor.tick()
        sender.assert_awaited_once()
        self.assertEqual(self.setup.rows('personal_pay_amounts')[0]['reminder_state'], 'uncertain')

    async def test_cancelled_expired_and_observed_orders_do_not_receive_reminder(self):
        first, reservation = self.reserve()
        self.observe([self.row(reservation)])
        second, _ = self.reserve(202)
        self.attempts.cancel(202, second.id)
        self.now[0] += 600
        self.assertEqual(self.reservations.claim_reminders(), [])
        self.now[0] += 301
        self.reservations.expire()
        self.assertEqual(self.reservations.claim_reminders(), [])

    async def test_migration_from_v13_is_additive_and_repeatable(self):
        # Base temporal anterior: retirar SOLO el DDL nuevo para reconstruir v13.
        with self.flow.database.connect() as connection:
            before = [tuple(row) for row in connection.execute('SELECT * FROM users')]
            for name in ('personal_amount_owner', 'personal_amount_immutable', 'personal_amount_no_delete', 'personal_amount_transaction', 'personal_receipt_reserved_transaction'):
                connection.execute('DROP TRIGGER '+name)
            connection.execute('DROP TABLE personal_pay_amounts')
            connection.execute('DROP TABLE personal_pay_monitor_cache')
            connection.execute('PRAGMA user_version=13')
        self.flow.database.initialize()
        self.flow.database.initialize()
        with self.flow.database.connect() as connection:
            self.assertEqual(before, [tuple(row) for row in connection.execute('SELECT * FROM users')])
            self.assertEqual(connection.execute('PRAGMA user_version').fetchone()[0], SCHEMA_VERSION)
            self.assertEqual(connection.execute('PRAGMA foreign_key_check').fetchall(), [])

    async def test_precision_diagnostic_is_aggregated_and_does_not_prove_sending_precision(self):
        _, reservation = self.reserve(base=Decimal('8.123456'))
        history, _ = self.history([self.row(reservation)])
        result = diagnose_pay_precision(history)
        self.assertEqual(result.observed_decimal_places, 6)
        self.assertNotIn('SYNTHETIC_TX', result.render())
        self.assertNotIn('8.123456', result.render())
        self.assertIn('NO DEMOSTRADA', result.render())

    async def test_empty_history_or_trailing_zeros_do_not_prove_six_significant_decimals(self):
        history, _ = self.history([])
        empty = diagnose_pay_precision(history)
        self.assertEqual((empty.incoming_usdt_records, empty.observed_decimal_places), (0, 0))
        _, reservation = self.reserve()
        history, _ = self.history([self.row(reservation, amount='8.00000000')])
        self.assertEqual(diagnose_pay_precision(history).observed_decimal_places, 0)

    async def test_precision_cli_is_explicit_read_only_and_makes_one_history_call(self):
        _, reservation = self.reserve(base=Decimal('8.123456'))
        calls = []
        def handler(request):
            calls.append(request.url.path)
            return httpx.Response(200, json={'code': '000000', 'success': True, 'data': [self.row(reservation)]})
        with patch.object(Database, 'connect', side_effect=AssertionError('No SQLite')):
            result, code = await run(['--run', '--precision', '--days', '1'], environ={'BINANCE_PERSONAL_API_KEY': 'SYNTHETIC', 'BINANCE_PERSONAL_API_SECRET': 'SYNTHETIC'}, transport=httpx.MockTransport(handler))
        self.assertEqual(code, 0)
        self.assertEqual(calls, ['/sapi/v1/pay/transactions'])
        self.assertIn('BLOQUEADA', result.render())

    async def test_feature_configuration_requires_explicit_demo_quote_and_is_off_by_default(self):
        self.assertFalse(Settings().binance_unique_amount_enabled)
        with self.assertRaises(ValueError):
            replace(Settings(), binance_unique_amount_enabled=True).validate_payments()
        replace(Settings(), binance_unique_amount_enabled=True, binance_demo_usdt_per_usd=Decimal('1.01')).validate_payments()

    async def enable_telegram(self):
        self.enterContext(patch.dict('os.environ', {'BINANCE_PERSONAL_ACCOUNT_UID': UID}))
        self.flow.handlers.settings = replace(Settings(), binance_unique_amount_enabled=True, binance_demo_usdt_per_usd=Decimal('1.01'))
        self.flow.handlers.personal_amounts = self.reservations

    async def test_telegram_compact_unique_checkout_and_copy_button_safe_html(self):
        await self.enable_telegram()
        # Product admite hasta 256 caracteres: probar el límite sin invalidar el modelo.
        prefix = '<Original & "Largo"> '
        name = prefix + 'L' * (256 - len(prefix))
        item = replace(self.item, product=replace(self.item.product, name=name))
        update, confirmation, screen = await self.setup.begin(item=item)
        # El catálogo conserva su nombre; verificar también el render con entrada especial.
        from jv_supply.payment_ui import unique_binance_checkout_card
        session = replace(self.flow.session(), quoted_item=item)
        attempt = self.attempts.get(101, session.attempt_id)
        reservation = self.reservations.get(101, attempt.id)
        rendered = unique_binance_checkout_card(session, attempt, reservation, 'es')
        self.assertEqual(len(item.product.name), 256)
        self.assertIn(name, rendered.text)
        self.assertIn('&lt;Original &amp; "Largo"&gt;', rendered.html_text)
        self.assertNotIn('\n\n\n', rendered.text)
        self.assertIn('8.080000 USDT', screen['text'])
        self.assertIn('DEMO — No envíes dinero', screen['text'])
        self.assertNotIn('Binance Pay ID:', screen['text'])
        self.assertNotIn('Titular:', screen['text'])
        self.assertNotIn('Enviar el importe', screen['text'])
        rows = screen['reply_markup'].inline_keyboard
        self.assertEqual([row[0].text for row in rows], ['Pay ID', 'Copiar importe', 'Cancelar pago'])
        self.assertEqual(rows[1][0].copy_text.text, '8.080000')
        self.assertEqual(attempt.expires_at - attempt.created_at, 900)

    async def test_pay_id_is_auxiliary_and_does_not_trigger_per_order_history_queries(self):
        await self.enable_telegram()
        update, _, screen = await self.setup.begin()
        self.flow.handlers.personal_pay.enabled = True
        self.flow.handlers.personal_pay.review = AsyncMock(side_effect=AssertionError('No per-order query'))
        await self.flow.click(update, require_callback(screen['reply_markup'], text='Pay ID'))
        await self.flow.type_text('SYNTHETIC_ORDER_ID')
        self.assertIn('Referencia auxiliar registrada', visible_html(self.flow.bot.edit_message_text.call_args.kwargs['text']))
        self.flow.handlers.personal_pay.review.assert_not_awaited()
        self.assertEqual(self.setup.rows('payment_receipts'), [])

    async def test_usdt_checkout_is_unchanged_when_unique_binance_feature_is_enabled(self):
        await self.enable_telegram()
        _, _, screen = await self.setup.begin('USDT (BEP20)')
        self.assertIn('Red: BNB Smart Chain (BEP20)', screen['text'])
        self.assertIn('Monto exacto: pendiente de cotización USDT', screen['text'])
        self.assertEqual(self.setup.rows('personal_pay_amounts'), [])

    async def test_private_user_isolation_and_fifteen_minute_interaction(self):
        await self.enable_telegram()
        update, _, screen = await self.setup.begin()
        session = self.flow.session()
        self.assertIsNone(self.reservations.get(202, session.attempt_id))
        self.flow.now[0] += 650
        await self.flow.click(update, require_callback(screen['reply_markup'], text='Cancelar pago'))
        self.assertEqual(self.attempts.get(101, session.attempt_id).status, 'cancelled')

    async def test_existing_financial_purchase_and_delivery_gates_stay_disabled(self):
        attempt, reservation = self.reserve()
        self.observe([self.row(reservation)])
        with self.assertRaises(FinancialOperationsDisabled):
            await PaymentReconciliation(self.attempts, self.flow.handlers.wallet).reconcile(101, attempt.id)
        adapter, sender = AsyncMock(), AsyncMock()
        with self.assertRaises(FinancialOperationsDisabled):
            await FulfillmentCoordinator(self.flow.handlers.orders, {'canboso': adapter}).fulfill(101, attempt.id)
        with self.assertRaises(FinancialOperationsDisabled):
            await DeliveryCoordinator(self.flow.handlers.orders, sender).deliver(101, attempt.id)
        adapter.fulfill.assert_not_awaited()
        sender.send_private.assert_not_awaited()

    async def test_simulated_settlement_must_use_the_reserved_usdt_quote_and_account(self):
        attempt, reservation = self.reserve()
        self.flow.handlers.users.register(999, 'Synthetic admin', None)
        engine = PaymentReconciliation(self.attempts, WalletRepository(self.flow.database, frozenset((999,))), simulation=True, actor_id=999)
        terms = SettlementTerms('binance_pay', attempt.id, 'USDT', 'binance_pay', UID, '', reservation.amount_micros, 6)
        for invalid in (replace(terms, amount_units=terms.amount_units-1), replace(terms, asset='USD'), replace(terms, recipient='80000002')):
            with self.assertRaises(ValueError):
                engine.bind(101, attempt.id, invalid)
        self.assertEqual(self.setup.rows('payment_bindings'), [])

    async def test_simulated_authorized_payment_uses_existing_job_purchase_delivery_and_history(self):
        item = next(item for item in await self.flow.items() if item.provider_id == 'bite_store')
        attempt, reservation = self.reserve(item=item, base=Decimal('10.400001'))
        self.observe([self.row(reservation)])
        self.flow.handlers.users.register(999, 'Synthetic admin', None)
        class ExplicitSyntheticAuthorization:
            # Autoridad ficticia de prueba independiente; NO derivada del importe.
            async def verify(inner, current, terms, *, notification=None):
                if terms.amount_units != reservation.amount_micros or terms.asset != 'USDT':
                    raise ValueError('Synthetic quote mismatch')
                return VerifiedReceipt('binance_pay', 'SYNTHETIC_TX', 'd'*64)
        engine = PaymentReconciliation(self.attempts, WalletRepository(self.flow.database, frozenset((999,))),
            {'binance_pay': ExplicitSyntheticAuthorization()}, simulation=True, actor_id=999)
        engine.bind(101, attempt.id, SettlementTerms('binance_pay', attempt.id, 'USDT', 'binance_pay', UID, '', reservation.amount_micros, 6))
        self.assertEqual((await engine.reconcile(101, attempt.id)).status, 'paid')
        with self.flow.database.connect() as connection:
            connection.execute("INSERT OR IGNORE INTO providers(id,name) VALUES('bite_store','Synthetic')")
            connection.execute('INSERT OR IGNORE INTO products(provider_id,external_id,name,original_cost,currency) VALUES(?,?,?,?,?)',
                               ('bite_store', item.product.external_id, item.product.name, str(item.product.cost.amount), item.product.cost.currency))
        adapter, sender = AsyncMock(), AsyncMock()
        adapter.fulfill.side_effect = lambda request: parse_bite_delivery({'ok': True, 'orderId': 'SYNTHETIC_PROVIDER', 'amount': request.maximum_cost.amount,
            'status': 'delivered', 'deliveredKeys': ['SYNTHETIC PRIVATE UNIT']}, request, format_id='raw_text')
        sender.send_private.return_value = 707
        purchasing = FulfillmentCoordinator(self.flow.handlers.orders, {'bite_store': adapter}, simulation=True, actor_id=999, admin_ids=frozenset((999,)))
        delivery = DeliveryCoordinator(self.flow.handlers.orders, sender, simulation=True, actor_id=999, admin_ids=frozenset((999,)))
        await purchasing.fulfill(101, attempt.id)
        self.assertTrue(await delivery.deliver(101, attempt.id))
        await purchasing.fulfill(101, attempt.id)
        self.assertFalse(await delivery.deliver(101, attempt.id))
        adapter.fulfill.assert_awaited_once()
        sender.send_private.assert_awaited_once()
        self.assertEqual(len(self.setup.rows('purchase_jobs')), 1)
        self.assertEqual(len(self.setup.rows('orders')), 1)
        self.assertEqual(self.setup.rows('wallet_movements'), [])
