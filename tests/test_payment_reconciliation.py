"""Fase 3: evidencia simulada, archivos temporales y ningun servicio externo."""

import asyncio
import sqlite3
import tempfile
import unittest
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from unittest.mock import AsyncMock, patch

from jv_supply.config import Settings
from jv_supply.db.database import Database, SCHEMA_VERSION, SchemaCompatibilityError
from jv_supply.money import Money
from jv_supply.payments import PaymentAttempts, PaymentReconciliation, BinancePayVerifier, UsdtBep20Verifier
from jv_supply.payment_verification import (SettlementTerms, BinancePayConfig, BinanceOrder,
    Bep20Config, ChainReceipt, TokenTransfer)
from jv_supply.users import UserRepository
from jv_supply.wallet import WalletRepository, FinancialOperationsDisabled
from tests import test_wallet_ui as wallet_fixtures
from tests.ui_assertions import require_callback


class ReconciliationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.database = Database(Path(temp.name)/'reconciliation.sqlite3')
        self.database.initialize()
        for owner in (101, 202, 999):
            UserRepository(self.database).register(owner, 'Simulado', None)
        self.now = [1700000000]
        self.store = PaymentAttempts(self.database, clock=lambda: self.now[0])
        self.wallet = WalletRepository(self.database, frozenset((999,)))
        self.transport = AsyncMock()
        self.binance = BinancePayVerifier(BinancePayConfig('fixture-merchant'), self.transport, clock=lambda: self.now[0])
        self.contract, self.recipient = '0x'+'a'*40, '0x'+'b'*40
        self.bep20 = UsdtBep20Verifier(Bep20Config(self.contract, self.recipient), self.transport)
        self.engine = PaymentReconciliation(self.store, self.wallet,
            {'binance_pay': self.binance, 'usdt_bep20': self.bep20}, actor_id=999, simulation=True)

    def attempt(self, *, method='binance_pay', user=101, purpose='checkout', key='fixture'):
        if purpose == 'topup':
            operation = self.wallet.request_topup(user, Decimal('13.00'), key)
            context = operation['id']
        else:
            context = 'product-key'
        return self.store.create(user, method, Money(Decimal('13.00'), 'USD'), purpose, context, key)

    def bind_binance(self, attempt):
        terms = SettlementTerms('binance_pay', attempt.id, 'USD', 'binance_pay', 'fixture-merchant', '', 1300, 2)
        self.engine.bind(attempt.user_id, attempt.id, terms)
        self.transport.query_order.return_value = BinanceOrder('fixture-merchant', attempt.id, 'FIXTURETX', 'USD', Decimal('13.00'), 'PAID')
        return terms

    def bind_chain(self, attempt, *, tx='0x'+'c'*64):
        # Conversion explicita de la simulacion; nunca se presupone USD == USDT.
        terms = SettlementTerms('usdt_bep20', tx, 'USDT', 'bsc:56', self.recipient, self.contract, 13*10**18, 18)
        self.engine.bind(attempt.user_id, attempt.id, terms)
        self.transport.transaction.return_value = ChainReceipt(tx, 56, True, 100, '0x'+'d'*64, '0x'+'d'*64,
            120, 115, self.now[0]+1, (TokenTransfer(self.contract, self.recipient, 13*10**18, 0),))
        return terms

    def count(self, table):
        with self.database.connect() as connection:
            return connection.execute('SELECT COUNT(*) FROM '+table).fetchone()[0]

    async def test_valid_binance_payment_is_audited_without_order_or_credit(self):
        attempt = self.attempt()
        self.bind_binance(attempt)
        self.assertEqual((await self.engine.reconcile(101, attempt.id)).status, 'paid')
        transitions = [(e['previous_status'], e['status']) for e in self.store.events(101, attempt.id) if e['reason']=='state_transition']
        self.assertEqual(transitions, [(None, 'pending'), ('pending', 'verifying'), ('verifying', 'paid')])
        self.assertEqual(self.count('orders'), 0)
        self.assertEqual(self.count('wallet_movements'), 0)

    async def test_valid_bep20_uses_exact_token_units_and_finalized_block(self):
        attempt = self.attempt(method='usdt_bep20')
        self.bind_chain(attempt)
        self.assertEqual((await self.engine.reconcile(101, attempt.id)).status, 'paid')
        self.assertEqual(self.count('payment_receipts'), 1)

    async def test_duplicate_and_concurrent_verification_credits_topup_exactly_once(self):
        attempt = self.attempt(purpose='topup')
        self.bind_binance(attempt)
        results = await asyncio.gather(*(self.engine.reconcile(101, attempt.id) for _ in range(3)))
        self.assertTrue(all(result.status == 'paid' for result in results))
        self.assertEqual((await self.engine.reconcile(101, attempt.id)).status, 'paid')
        self.assertEqual(self.wallet.available(101), Money(Decimal('13.00'), 'USD'))
        self.assertEqual(self.wallet.available(202).amount, Decimal(0))
        self.assertEqual(self.count('wallet_movements'), 1)
        self.assertEqual(self.count('payment_credits'), 1)
        self.assertEqual(self.count('orders'), 0)

    async def test_same_transaction_cannot_pay_two_attempts(self):
        first, second = self.attempt(key='first'), self.attempt(key='second')
        self.bind_binance(first)
        await self.engine.reconcile(101, first.id)
        self.bind_binance(second)
        self.assertEqual((await self.engine.reconcile(101, second.id)).status, 'failed')
        self.assertEqual(self.count('payment_receipts'), 1)

    async def test_wrong_amount_currency_merchant_or_order_never_confirms(self):
        for field, value in (('amount', Decimal('12.99')), ('asset', 'USDT'), ('merchant_id', 'other'), ('merchant_trade_no', 'other')):
            attempt = self.attempt(key=field)
            self.bind_binance(attempt)
            self.transport.query_order.return_value = replace(self.transport.query_order.return_value, **{field: value})
            self.assertEqual((await self.engine.reconcile(101, attempt.id)).status, 'failed')
        self.assertEqual(self.count('payment_receipts'), 0)

    async def test_false_or_old_notification_never_substitutes_provider_authentication(self):
        attempt = self.attempt()
        self.bind_binance(attempt)
        headers = {'BinancePay-Timestamp': str(self.now[0]*1000), 'BinancePay-Nonce': 'nonce',
                   'BinancePay-Certificate-SN': 'certificate', 'BinancePay-Signature': 'invalid'}
        self.transport.verify_signature.return_value = False
        self.assertEqual((await self.engine.reconcile(101, attempt.id, notification=(b'{}', headers))).status, 'pending')
        self.transport.query_order.assert_not_awaited()
        self.transport.verify_signature.return_value = True
        headers['BinancePay-Timestamp'] = str((self.now[0]-301)*1000)
        self.assertEqual((await self.engine.reconcile(101, attempt.id, notification=(b'{}', headers))).status, 'pending')
        self.assertEqual(self.count('payment_receipts'), 0)

    async def test_authenticated_notification_still_queries_matching_order(self):
        attempt = self.attempt()
        self.bind_binance(attempt)
        self.transport.verify_signature.return_value = True
        headers = {'binancepay-timestamp': str(self.now[0]*1000), 'binancepay-nonce': 'nonce',
                   'binancepay-certificate-sn': 'certificate', 'binancepay-signature': 'fixture'}
        result = await self.engine.reconcile(101, attempt.id, notification=(b'{"status":"PAID"}', headers))
        self.assertEqual(result.status, 'paid')
        self.transport.query_order.assert_awaited_once_with(attempt.id)
        self.assertEqual(self.transport.verify_signature.call_args.args[1],
                         str(self.now[0]*1000).encode()+b'\nnonce\n{"status":"PAID"}\n')

    async def test_pending_insufficient_confirmations_and_unfinalized_blocks_remain_pending(self):
        for change in ({'head_number': 103}, {'finalized_number': 99}, None):
            attempt = self.attempt(method='usdt_bep20', key=str(change))
            self.bind_chain(attempt, tx='0x'+attempt.id*2)
            self.transport.transaction.return_value = (replace(self.transport.transaction.return_value, **change) if change else None)
            self.assertEqual((await self.engine.reconcile(101, attempt.id)).status, 'pending')
        self.assertEqual(self.count('payment_receipts'), 0)

    async def test_invalid_chain_or_time_fails_but_contradictory_block_stays_pending(self):
        for index, change in enumerate(({'chain_id': 1}, {'successful': False}, {'canonical_block_hash': '0x'+'e'*64}, {'block_time': self.now[0]-1})):
            attempt = self.attempt(method='usdt_bep20', key=str(index))
            self.bind_chain(attempt, tx='0x'+attempt.id*2)
            self.transport.transaction.return_value = replace(self.transport.transaction.return_value, **change)
            expected='pending' if 'canonical_block_hash' in change else 'failed'
            self.assertEqual((await self.engine.reconcile(101, attempt.id)).status, expected)
        self.assertEqual(self.count('payment_receipts'), 0)

    async def test_invalid_transfer_fails_but_ambiguous_logs_remain_pending(self):
        for index, change in enumerate(({'contract': '0x'+'f'*40}, {'recipient': '0x'+'f'*40}, {'amount_units': 13*10**18-1}, None)):
            attempt = self.attempt(method='usdt_bep20', key=str(index))
            self.bind_chain(attempt, tx='0x'+attempt.id*2)
            receipt = self.transport.transaction.return_value
            transfers = (replace(receipt.transfers[0], **change),) if change else receipt.transfers*2
            self.transport.transaction.return_value = replace(receipt, transfers=transfers)
            self.assertEqual((await self.engine.reconcile(101, attempt.id)).status, 'pending' if change is None else 'failed')
            self.assertEqual(self.count('payment_receipts'),0)

    async def test_expired_cancelled_and_connection_errors_cannot_credit(self):
        attempt = self.attempt(purpose='topup')
        self.bind_binance(attempt)
        self.transport.query_order.side_effect = TimeoutError()
        self.assertEqual((await self.engine.reconcile(101, attempt.id)).status, 'pending')
        self.now[0] += 601
        self.assertEqual((await self.engine.reconcile(101, attempt.id)).status, 'expired')
        other = self.attempt(key='cancelled')
        self.store.cancel(101, other.id)
        self.assertEqual((await self.engine.reconcile(101, other.id)).status, 'cancelled')
        self.assertEqual(self.count('wallet_movements'), 0)

    async def test_expiration_during_provider_query_prevents_late_confirmation(self):
        attempt = self.attempt(purpose='topup')
        self.bind_binance(attempt)
        evidence = self.transport.query_order.return_value
        async def delayed(_):
            self.now[0] += 601
            return evidence
        self.transport.query_order.side_effect = delayed
        self.assertEqual((await self.engine.reconcile(101, attempt.id)).status, 'expired')
        self.assertEqual(self.count('payment_receipts'), 0)
        self.assertEqual(self.count('wallet_movements'), 0)

    def test_order_request_uses_existing_unique_id_and_explicit_settlement_amount(self):
        attempt = self.attempt()
        terms = self.bind_binance(attempt)
        self.assertEqual(self.binance.order_request(attempt, terms),
                         {'merchantTradeNo': attempt.id, 'currency': 'USD', 'orderAmount': '13.00'})
        self.transport.create_order.assert_not_called()

    async def test_owner_and_authorized_actor_are_required(self):
        attempt = self.attempt()
        terms = self.bind_binance(attempt)
        self.assertIsNone(await self.engine.reconcile(202, attempt.id))
        self.assertEqual(self.store.events(202, attempt.id), ())
        with self.assertRaises(ValueError):
            self.engine.bind(202, attempt.id, terms)
        self.engine.actor_id = 202
        with self.assertRaises(PermissionError):
            await self.engine.reconcile(101, attempt.id)
        self.assertEqual(self.count('payment_receipts'), 0)

    async def test_pending_topup_and_production_coordinator_never_change_balance(self):
        operation, attempt = self.store.request_topup(self.wallet, 101, 'binance_pay', Decimal('13.00'), 'a'*32)
        self.assertEqual((operation['status'], attempt.status), ('pending', 'pending'))
        self.assertEqual(self.wallet.available(101).amount, Decimal(0))
        blocked = PaymentReconciliation(self.store, self.wallet, {'binance_pay': self.binance}, actor_id=999)
        with self.assertRaises(FinancialOperationsDisabled):
            await blocked.reconcile(101, attempt.id)
        with self.assertRaises(FinancialOperationsDisabled):
            await self.binance.create_order(attempt, None)
        with self.assertRaises(FinancialOperationsDisabled):
            await UsdtBep20Verifier().verify(attempt)

    async def test_receipt_and_credit_rollback_together_if_ledger_fails(self):
        attempt = self.attempt(purpose='topup')
        self.bind_binance(attempt)
        with patch.object(self.wallet, '_credit_verified_topup', side_effect=RuntimeError('fixture')):
            with self.assertRaises(RuntimeError):
                await self.engine.reconcile(101, attempt.id)
        self.assertEqual(self.count('payment_receipts'), 0)
        self.assertEqual(self.count('wallet_movements'), 0)
        self.assertEqual(self.store.get(101, attempt.id).status, 'verifying')
        self.assertEqual((await self.engine.reconcile(101, attempt.id)).status, 'paid')
        self.assertEqual(self.count('wallet_movements'), 1)

    async def test_two_methods_for_one_topup_cannot_credit_the_request_twice(self):
        first = self.attempt(purpose='topup')
        second = self.store.create(101, 'usdt_bep20', first.amount, 'topup', first.context_key, 'second-method')
        self.bind_binance(first)
        self.bind_chain(second)
        self.assertEqual((await self.engine.reconcile(101, first.id)).status, 'paid')
        self.assertEqual((await self.engine.reconcile(101, second.id)).status, 'failed')
        self.assertEqual(self.count('wallet_movements'), 1)
        self.assertEqual(self.wallet.available(101).amount, Decimal('13.00'))

    async def test_simulation_cannot_target_a_workspace_database_even_with_a_flag(self):
        outside = PaymentAttempts(Database(Path.cwd()/'data'/'must-not-open.sqlite3'))
        blocked = PaymentReconciliation(outside, self.wallet, actor_id=999, simulation=True)
        with self.assertRaises(FinancialOperationsDisabled):
            await blocked.reconcile(101, 'a'*32)

    def test_state_and_audit_guards_prevent_unverified_paid_or_history_rewriting(self):
        attempt = self.attempt()
        for sql in ("UPDATE payment_attempts SET status='paid'", "DELETE FROM payment_events", "UPDATE payment_events SET reason='changed'"):
            with self.assertRaises(sqlite3.IntegrityError), self.database.connect() as connection:
                connection.execute(sql)
        self.assertEqual(self.store.get(101, attempt.id).status, 'pending')

    def test_live_configuration_is_rejected(self):
        with self.assertRaises(ValueError):
            Settings(payment_verification_mode='live').validate_payments()


class PaymentV9MigrationTests(unittest.TestCase):
    def test_real_v9_rows_upgrade_once_with_identity_amounts_and_terminal_states_preserved(self):
        with tempfile.TemporaryDirectory() as directory:
            database = Database(Path(directory)/'legacy.sqlite3')
            root = Path(__file__).parents[1]/'jv_supply/db'
            names = ('schema', 'restock', 'notifications', 'operational_chats', 'legacy_recipients', 'catalog_cache', 'storefront', 'wallet', 'payment_attempts_v9')
            with database.connect() as connection:
                connection.executescript('\n'.join((root/(name+'.sql')).read_text(encoding='utf-8') for name in names))
                connection.execute('PRAGMA user_version=9')
            UserRepository(database).register(101, 'Fixture', None)
            for index, status in enumerate(('unpaid', 'expired', 'cancelled')):
                with database.connect() as connection:
                    reference = f'{index+1:032x}'
                    connection.execute("INSERT INTO payment_attempts(id,user_id,method,purpose,context_key,amount_minor,scale,currency,idempotency_key,created_at,expires_at) VALUES(?,101,'binance_pay','checkout','fixture',1300,2,'USD',?,1,601)", (reference, reference))
                    if status != 'unpaid':
                        connection.execute('UPDATE payment_attempts SET status=? WHERE id=?', (status, reference))
            database.initialize()
            database.initialize()
            with database.connect() as connection:
                rows = connection.execute('SELECT id,amount_minor,status FROM payment_attempts ORDER BY id').fetchall()
                self.assertEqual([tuple(row) for row in rows], [(f'{i+1:032x}', 1300, status) for i, status in enumerate(('pending', 'expired', 'cancelled'))])
                self.assertEqual(connection.execute('PRAGMA user_version').fetchone()[0], SCHEMA_VERSION)
                self.assertEqual(connection.execute('SELECT COUNT(*) FROM payment_events').fetchone()[0], 5)
                self.assertEqual(connection.execute('SELECT COUNT(*) FROM wallet_movements').fetchone()[0], 0)


class TopupPhase3Tests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.flow = wallet_fixtures.WalletUiTests()
        self.flow.addCleanup = self.addCleanup
        self.flow.setUp()

    async def test_amount_then_method_creates_pending_request_visible_only_to_owner_without_credit(self):
        for language, method in (('es', 'USDT (BEP20)'), ('en', 'USDT (BEP20)')):
            self.flow.handlers.preferences.set_language(101, language)
            update, call = await self.flow.draft()
            self.assertEqual([b.text for row in call.kwargs['reply_markup'].inline_keyboard for b in row], ['USDT (BEP20)'])
            route = require_callback(call.kwargs['reply_markup'], text=method)
            _, pending = await self.flow.click(route, message=update.effective_message.reply_text.return_value)
            self.assertIn('Status: Pending' if language == 'en' else 'Estado: Pendiente', pending['text'])
            self.assertIn('Payment is not available yet.' if language == 'en' else 'El pago todavía no está disponible.', pending['text'])
            _, history = await self.flow.click('wallet:history:0')
            self.assertIn('12.34 USD', history['text'])
            self.assertEqual(self.flow.handlers.wallet.available(101).amount, Decimal(0))
            _, foreign = await self.flow.click('wallet:history:0', user=202)
            self.assertNotIn('12.34', foreign['text'])
        self.assertEqual(self.flow.operations(), (2, 0, 0))

    async def test_duplicate_or_second_method_selection_creates_only_one_pending_attempt(self):
        update, call = await self.flow.draft()
        message = update.effective_message.reply_text.return_value
        routes = [b.callback_data for row in call.kwargs['reply_markup'].inline_keyboard for b in row]
        await asyncio.gather(*(self.flow.click(route, message=message) for route in routes))
        await self.flow.click(routes[0], message=message)
        with self.flow.database.connect() as connection:
            self.assertEqual(connection.execute('SELECT COUNT(*) FROM payment_attempts').fetchone()[0], 1)
        self.assertEqual(self.flow.operations(), (1, 0, 0))

    async def test_foreign_owner_or_wrong_message_cannot_select_a_topup_method(self):
        update, call = await self.flow.draft()
        route = require_callback(call.kwargs['reply_markup'], text='USDT (BEP20)')
        await self.flow.click(route, user=202, message=update.effective_message.reply_text.return_value)
        await self.flow.click(route, message=self.flow.message())
        self.assertEqual(self.flow.operations(), (0, 0, 0))

    async def test_failed_attempt_creation_rolls_back_request_and_keeps_retry_possible(self):
        update, call = await self.flow.draft()
        route = require_callback(call.kwargs['reply_markup'], text='USDT (BEP20)')
        with patch.object(self.flow.handlers.payment_attempts, 'create', side_effect=RuntimeError('fixture')):
            with self.assertRaises(RuntimeError):
                await self.flow.click(route, message=update.effective_message.reply_text.return_value)
        self.assertEqual(self.flow.operations(), (0, 0, 0))
        await self.flow.click(route, message=update.effective_message.reply_text.return_value)
        self.assertEqual(self.flow.operations(), (1, 0, 0))
