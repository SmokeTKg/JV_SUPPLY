"""Carreras y fallos financieros: solo mocks y el SQLite temporal del arnes."""

import asyncio
import sqlite3
import unittest
from contextlib import contextmanager
from decimal import Decimal, localcontext
from unittest.mock import AsyncMock, patch

from jv_supply.bep20 import DepositAllocation, USDT_BSC_CONTRACT
from jv_supply.fulfillment import FulfillmentCoordinator, canboso_delivery
from jv_supply.money import Money
from jv_supply.payments import PaymentAttempts, PaymentReconciliation
from jv_supply.payment_verification import SettlementTerms
from tests.test_wallet_bep20 import CommerceSupport


class FinancialAuditTests(CommerceSupport, unittest.IsolatedAsyncioTestCase):
    def bind_deposit(self, attempt):
        # TXID sintetico estable y exclusivo por intento, incluso entre subtests
        # que comparten SQLite; el soporte general usa una referencia fija.
        txid = self.evidence(attempt, tx='0x'+attempt.id*2)
        deposit = self.deposits.get(attempt.user_id, attempt.id)
        self.engine.bind(attempt.user_id, attempt.id, SettlementTerms(
            'usdt_bep20', txid, 'USDT', 'bsc:56', deposit['recipient'],
            USDT_BSC_CONTRACT, int(deposit['amount_units']), 18))
        return self.transport.transaction.return_value

    def assert_unsettled(self):
        for table in ('payment_receipts', 'payment_credits', 'wallet_movements',
                      'wallet_payment_links', 'orders', 'purchase_jobs'):
            self.assertEqual(self.rows(table), [], table)

    async def test_closing_topup_closes_only_linked_active_attempts_and_keeps_history(self):
        for action in ('cancel', 'reject'):
            with self.subTest(action=action):
                attempt = await self.deposit(key=action)
                linked = self.store.create(101, 'binance_pay', attempt.amount, 'topup',
                    attempt.context_key, action+':historical')
                terminal = self.store.create(101, 'usdt_bep20', attempt.amount, 'topup',
                    attempt.context_key, action+':expired')
                unrelated = self.store.create(101, 'wallet', attempt.amount, 'checkout',
                    attempt.context_key, action+':checkout')
                foreign = await self.deposit(key=action+':foreign', user=202)
                with self.flow.database.connect() as connection:
                    connection.execute("UPDATE payment_attempts SET status='verifying' WHERE id=?", (attempt.id,))
                    connection.execute("UPDATE payment_attempts SET status='expired' WHERE id=?", (terminal.id,))
                history = self.store.events(101, terminal.id)
                self.assertIsNone(self.wallet.cancel_topup(202, attempt.context_key))
                close = (lambda: self.wallet.cancel_topup(101, attempt.context_key)) if action == 'cancel' else (
                    lambda: self.wallet.reject_topup(999, 101, attempt.context_key))
                operation = close()
                self.assertEqual(operation['status'], 'cancelled' if action == 'cancel' else 'rejected')
                self.assertEqual(self.store.get(101, attempt.id).status, 'cancelled')
                self.assertEqual(self.store.get(101, linked.id).status, 'cancelled')
                self.assertEqual(self.store.get(101, unrelated.id).status, 'pending')
                self.assertEqual(self.store.get(202, foreign.id).status, 'pending')
                self.assertEqual(self.store.get(101, terminal.id).status, 'expired')
                self.assertEqual(self.store.events(101, terminal.id), history)
                audit = self.rows('wallet_audit'), self.rows('payment_events')
                self.assertEqual(close(), operation)
                self.assertEqual((self.rows('wallet_audit'), self.rows('payment_events')), audit)
        self.assert_unsettled()

    async def test_topup_closed_during_verification_ignores_late_valid_receipt(self):
        for action in ('cancel', 'reject'):
            with self.subTest(action=action):
                attempt = await self.deposit(key=action)
                evidence = self.bind_deposit(attempt)
                entered, release = asyncio.Event(), asyncio.Event()

                async def delayed(_):
                    entered.set()
                    await release.wait()
                    return evidence

                self.transport.transaction.side_effect = delayed
                task = asyncio.create_task(self.engine.reconcile(101, attempt.id))
                try:
                    await asyncio.wait_for(entered.wait(), 5)
                    self.assertEqual(self.store.get(101, attempt.id).status, 'verifying')
                    if action == 'cancel':
                        self.wallet.cancel_topup(101, attempt.context_key)
                    else:
                        self.wallet.reject_topup(999, 101, attempt.context_key)
                    release.set()
                    self.assertEqual((await asyncio.wait_for(task, 5)).status, 'cancelled')
                finally:
                    release.set()
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)
                self.assert_unsettled()

        bindings = self.rows('payment_bindings')
        self.assertEqual(len(bindings), 2)
        self.assertEqual(len({row['reference'] for row in bindings}), 2)

    async def test_sqlite_failure_rolls_back_topup_closure_and_attempt_audit_together(self):
        attempt = await self.deposit()
        before = self.rows('wallet_audit'), self.rows('payment_events')
        with self.flow.database.connect() as connection:
            connection.execute("CREATE TRIGGER audit_fixture_abort BEFORE UPDATE OF status ON payment_attempts "
                "WHEN NEW.status='cancelled' BEGIN SELECT RAISE(ABORT,'fixture'); END")
        with self.assertRaises(sqlite3.IntegrityError):
            self.wallet.cancel_topup(101, attempt.context_key)
        self.assertEqual(self.wallet.operation(101, attempt.context_key)['status'], 'pending')
        self.assertEqual(self.store.get(101, attempt.id).status, 'pending')
        self.assertEqual((self.rows('wallet_audit'), self.rows('payment_events')), before)
        self.assert_unsettled()
        with self.flow.database.connect() as connection:
            connection.execute('DROP TRIGGER audit_fixture_abort')
        self.wallet.cancel_topup(101, attempt.context_key)
        self.assertEqual(self.store.get(101, attempt.id).status, 'cancelled')

    async def test_stale_pending_response_cannot_undo_a_concurrent_confirmed_simulation(self):
        attempt = await self.deposit()
        evidence = self.bind_deposit(attempt)
        entered, release = asyncio.Event(), asyncio.Event()
        queries = 0

        async def out_of_order(_):
            nonlocal queries
            queries += 1
            if queries == 1:
                entered.set()
                await release.wait()
                return None
            return evidence

        self.transport.transaction.side_effect = out_of_order
        stale = asyncio.create_task(self.engine.reconcile(101, attempt.id))
        try:
            await asyncio.wait_for(entered.wait(), 5)
            self.assertEqual((await self.engine.reconcile(101, attempt.id)).status, 'paid')
            release.set()
            self.assertEqual((await asyncio.wait_for(stale, 5)).status, 'paid')
        finally:
            release.set()
            stale.cancel()
            await asyncio.gather(stale, return_exceptions=True)
        self.assertEqual(self.wallet.available(101).amount, Decimal('8.00'))
        for table in ('payment_receipts', 'payment_credits', 'wallet_movements'):
            self.assertEqual(len(self.rows(table)), 1, table)

        # Un cierre posterior al commit no deshace una acreditacion verificada.
        before = self.rows('wallet_audit'), self.rows('payment_events')
        with self.assertRaises(ValueError):
            self.wallet.cancel_topup(101, attempt.context_key)
        self.assertEqual((self.rows('wallet_audit'), self.rows('payment_events')), before)
        self.assertEqual(self.store.get(101, attempt.id).status, 'paid')
        self.assertEqual(self.wallet.available(101).amount, Decimal('8.00'))
        self.assertEqual(self.rows('orders'), [])
        self.assertEqual(self.rows('purchase_jobs'), [])

    async def test_interrupted_verification_restarts_without_credit_until_evidence_is_rechecked(self):
        attempt = await self.deposit()
        evidence = self.bind_deposit(attempt)
        entered = asyncio.Event()

        async def interrupted(_):
            entered.set()
            await asyncio.Event().wait()

        self.transport.transaction.side_effect = interrupted
        task = asyncio.create_task(self.engine.reconcile(101, attempt.id))
        try:
            await asyncio.wait_for(entered.wait(), 5)
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        self.assertEqual(self.store.get(101, attempt.id).status, 'verifying')
        self.assert_unsettled()
        restarted = PaymentReconciliation(PaymentAttempts(self.flow.database, clock=lambda: self.now[0]),
            self.wallet, self.engine.adapters, actor_id=999, simulation=True)
        self.transport.transaction.side_effect = None
        self.transport.transaction.return_value = evidence
        self.assertEqual((await restarted.reconcile(101, attempt.id)).status, 'paid')
        self.assertEqual((await restarted.reconcile(101, attempt.id)).status, 'paid')
        self.assertEqual(len(self.rows('wallet_movements')), 1)
        self.assertEqual(len(self.rows('payment_credits')), 1)

    async def test_sqlite_abort_before_commit_leaves_no_partial_receipt_credit_or_movement(self):
        attempt = await self.deposit()
        self.bind_deposit(attempt)
        with self.flow.database.connect() as connection:
            connection.execute("CREATE TRIGGER audit_fixture_credit_abort BEFORE INSERT ON payment_credits "
                "BEGIN SELECT RAISE(ABORT,'fixture'); END")
        with self.assertRaises(sqlite3.IntegrityError):
            await self.engine.reconcile(101, attempt.id)
        self.assert_unsettled()
        self.assertEqual(self.store.get(101, attempt.id).status, 'verifying')
        self.assertEqual(len(self.rows('wallet_operations')), 1)
        self.assertEqual(len(self.rows('wallet_audit')), 1)
        with self.flow.database.connect() as connection:
            connection.execute('DROP TRIGGER audit_fixture_credit_abort')
        restarted = PaymentReconciliation(self.store, self.wallet, self.engine.adapters, actor_id=999, simulation=True)
        self.assertEqual((await restarted.reconcile(101, attempt.id)).status, 'paid')
        self.assertEqual(len(self.rows('wallet_movements')), 1)
        self.assertEqual(self.rows('payment_receipts')[0]['source'], 'simulation')

    async def test_lost_response_after_commit_replays_the_persisted_result_without_new_credit(self):
        attempt = await self.deposit()
        self.bind_deposit(attempt)
        real_connect = self.flow.database.connect

        @contextmanager
        def response_lost_after_commit():
            with real_connect() as connection:
                yield connection
                committed_receipt = connection.execute('SELECT 1 FROM payment_receipts WHERE attempt_id=?',
                    (attempt.id,)).fetchone() is not None
            # La transaccion anterior ya termino: no simular un rollback imposible.
            if committed_receipt:
                raise sqlite3.OperationalError('fixture: respuesta perdida despues del commit')

        with patch.object(self.flow.database, 'connect', response_lost_after_commit):
            with self.assertRaises(sqlite3.OperationalError):
                await self.engine.reconcile(101, attempt.id)
        queries = self.transport.transaction.await_count
        restarted = PaymentReconciliation(PaymentAttempts(self.flow.database, clock=lambda: self.now[0]),
            self.wallet, self.engine.adapters, actor_id=999, simulation=True)
        self.assertEqual((await restarted.reconcile(101, attempt.id)).status, 'paid')
        self.assertEqual(self.transport.transaction.await_count, queries)
        self.assertEqual(self.wallet.available(101).amount, Decimal('8.00'))
        for table in ('payment_receipts', 'payment_credits', 'wallet_movements'):
            self.assertEqual(len(self.rows(table)), 1, table)

    async def test_order_cancelled_while_supplier_is_pending_never_delivers_or_refunds_automatically(self):
        self.fund()
        attempt = await self.wallet_attempt()
        await self.wallet_payments.pay(101, attempt.id)
        item = await self.item()
        with self.flow.database.connect() as connection:
            connection.execute('INSERT OR IGNORE INTO providers(id,name) VALUES(?,?)', ('canboso', 'Simulado'))
            connection.execute('INSERT OR IGNORE INTO products(provider_id,external_id,name,original_cost,currency) VALUES(?,?,?,?,?)',
                ('canboso', item.product.external_id, item.product.name, str(item.product.cost.amount), item.product.cost.currency))
        adapter = AsyncMock()

        async def cancelled_during_external_request(request):
            with self.flow.database.connect() as connection:
                connection.execute("UPDATE orders SET status='cancelled' WHERE id=(SELECT order_id "
                    "FROM checkout_fulfillments WHERE attempt_id=?)", (attempt.id,))
            return canboso_delivery(request, 'SIM-CANCELLED', ('SINTETICO SIN VALOR',))

        adapter.fulfill.side_effect = cancelled_during_external_request
        coordinator = FulfillmentCoordinator(self.flow.handlers.orders, {'canboso': adapter},
            simulation=True, actor_id=999, admin_ids=frozenset((999,)))
        order = await coordinator.fulfill(101, attempt.id)
        self.assertEqual(order['status'], 'cancelled')
        self.assertIsNone(self.flow.handlers.orders.delivery(101, order['id']))
        self.assertEqual(self.wallet.available(101).amount, Decimal('0.00'))
        self.assertEqual(self.rows('wallet_purchase_refunds'), [])
        self.assertEqual(self.rows('purchase_jobs')[0]['delivery_state'], 'blocked')
        await coordinator.fulfill(101, attempt.id)
        adapter.fulfill.assert_awaited_once()

    async def test_low_decimal_context_preserves_usd_cents_and_explicit_usdt_quote(self):
        self.deposits.allocator = lambda _: DepositAllocation('0x'+'9'*40, Decimal('7.123456789012345678'))
        with localcontext() as context:
            context.prec = 3
            _, attempt = self.deposits.request_topup(101, Decimal('8.01'), 'exact')
            self.assertEqual(attempt.amount, Money(Decimal('8.01'), 'USD'))
            self.assertEqual(self.deposits.get(101, attempt.id)['amount_units'], '7123456789012345678')
            txid = self.evidence(attempt)
            self.assertEqual((await self.deposits.reconcile(101, attempt.id, txid)).status, 'paid')
            self.assertEqual(self.wallet.available(101).amount, Decimal('8.01'))
        self.assertEqual(self.rows('wallet_movements')[0]['amount'], '8.01')
        self.assertEqual(self.rows('payment_bindings')[0]['amount_units'], '7123456789012345678')
        self.assertEqual(self.rows('orders'), [])
        self.assertEqual(self.rows('purchase_jobs'), [])
