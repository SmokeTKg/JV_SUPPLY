"""Conexiones preparadas, SQLite propia y transportes en memoria; cero red real."""

import asyncio
from decimal import Decimal
import hashlib
import hmac
import json
import unittest
from unittest.mock import Mock, patch

import httpx

from jv_supply.bot import BotHandlers
from jv_supply.checkout_integration import CheckoutIntegration
from jv_supply.config import Settings
from jv_supply.ipn_server import ReceiverApplication, ReceiverInbox, ReceiverSettings
from jv_supply.money import Money
from jv_supply.nowpayments import IPN_PATH, NowPaymentsConfig
from jv_supply.wallet import FinancialOperationsDisabled
from tests.complete_demo_support import CompleteDemo


class CheckoutIntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        for target in ('socket.getaddrinfo', 'socket.create_connection',
                       'socket.socket.connect', 'socket.socket.connect_ex'):
            patcher = patch(target, side_effect=AssertionError('External network forbidden'))
            guard = patcher.start()
            self.addCleanup(patcher.stop)
            self.addCleanup(guard.assert_not_called)

    def demo(self):
        runtime = CompleteDemo(enabled=True, ipn_staging=True)
        self.addCleanup(runtime.close)
        return runtime

    async def opened(self, runtime, *, user=101, provider='canboso'):
        update = await runtime.select(provider, user_id=user)
        await runtime.quantity('1', user_id=user)
        await runtime.choose(update, 'USDT (BEP20)')
        return update, runtime.fixture.session(user).attempt_id

    async def post(self, runtime, attempt_id):
        request = runtime.nowpayments.request(101, attempt_id) or runtime.nowpayments.request(202, attempt_id)
        payload = runtime.payments[request['payment_id']]
        body = json.dumps(payload, separators=(',', ':')).encode()
        signature = hmac.new(runtime.ipn_secret.encode(),
            json.dumps(payload, sort_keys=True, separators=(',', ':')).encode(), hashlib.sha512).hexdigest()
        settings = ReceiverSettings(runtime.database.path, NowPaymentsConfig(ipn_secret=runtime.ipn_secret), True)
        app = ReceiverApplication(ReceiverInbox(settings, clock=lambda: runtime._epoch[0]))
        before = (len(runtime.http_calls), len(runtime.supplier_calls), len(runtime.sent))
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                    base_url='https://checkout-fixture.invalid', trust_env=False) as client:
            response = await client.post(IPN_PATH, content=body,
                headers={'content-type': 'application/json', 'x-nowpayments-sig': signature})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(before, (len(runtime.http_calls), len(runtime.supplier_calls), len(runtime.sent)))

    def no_purchase(self, runtime):
        self.assertEqual(runtime.supplier_calls, [])
        self.assertEqual(runtime.sent, [])
        self.assertEqual(runtime.rows('orders'), [])
        self.assertEqual(runtime.rows('payment_receipts'), [])
        self.assertEqual(runtime.rows('payment_credits'), [])
        self.assertEqual(runtime.rows('wallet_movements'), [])

    async def test_disabled_default_rejects_every_port_before_dependency_access(self):
        scope, dispatch = Mock(), Mock()
        adapter = CheckoutIntegration(scope=scope, dispatch=dispatch)
        with self.assertRaises(FinancialOperationsDisabled):
            adapter.open(101, None, None, 1, 'synthetic')
        for call in (lambda: adapter.pay(101, '0'*32),
                     lambda: adapter.open_usdt(101, None, None, 1, 'synthetic', None),
                     lambda: adapter.check(101, '0'*32), adapter.process_pending,
                     lambda: adapter.dispatch_paid(101, '0'*32)):
            with self.assertRaises(FinancialOperationsDisabled):
                await call()
        scope.assert_not_called()
        dispatch.assert_not_called()

    async def test_truthy_values_cannot_enable_simulation(self):
        for value in (1, 'true', None):
            with self.subTest(value=value):
                scope = Mock()
                adapter = CheckoutIntegration(simulation=value, scope=scope, dispatch=Mock())
                with self.assertRaises(FinancialOperationsDisabled):
                    await adapter.process_pending()
                scope.assert_not_called()

    async def test_regular_bot_handlers_never_construct_or_inject_the_adapter(self):
        runtime = self.demo()
        with patch.object(CheckoutIntegration, '__init__', side_effect=AssertionError('No commercial injection')):
            handlers = BotHandlers(Settings(), runtime.database, runtime.fixture.registry)
        self.assertIsNone(handlers.wallet_payments)
        self.assertIsNone(handlers.bep20.engine)
        self.assertFalse(hasattr(handlers, 'checkout'))
        self.no_purchase(runtime)

    async def test_providing_valid_dependencies_does_not_implicitly_enable_adapter(self):
        runtime = self.demo()
        adapter = CheckoutIntegration(database=runtime.database, wallet=runtime.checkout.wallet,
            nowpayments=runtime.nowpayments, scope=runtime._checkout_scope, dispatch=runtime._dispatch)
        with self.assertRaises(FinancialOperationsDisabled):
            await adapter.process_pending()
        self.no_purchase(runtime)
        self.assertEqual(runtime.http_calls, [])

    async def test_different_wallet_and_payment_scopes_are_rejected(self):
        first, second = self.demo(), self.demo()
        adapter = CheckoutIntegration(database=first.database, wallet=second.checkout.wallet,
            nowpayments=first.nowpayments, scope=first._checkout_scope,
            dispatch=first._dispatch, simulation=True)
        with self.assertRaises(FinancialOperationsDisabled):
            await adapter.process_pending()
        with patch.object(first.nowpayments, 'database', second.database):
            with self.assertRaises(FinancialOperationsDisabled):
                await first.checkout.process_pending()
        with patch.object(first.checkout.wallet, 'wallet', second.wallet):
            with self.assertRaises(FinancialOperationsDisabled):
                await first.checkout.process_pending()
        self.no_purchase(first)
        self.no_purchase(second)
        self.assertEqual(first.http_calls + second.http_calls, [])

    async def test_non_mock_nowpayments_transport_is_rejected_before_any_query(self):
        runtime = self.demo()
        with patch.object(runtime.client, 'transport', object()):
            with self.assertRaises(FinancialOperationsDisabled):
                await runtime.checkout.process_pending()
        self.assertEqual(runtime.http_calls, [])
        self.no_purchase(runtime)

    async def test_restart_invalidates_old_adapter_and_recovers_with_current_scope(self):
        runtime = self.demo()
        _, attempt_id = await self.opened(runtime)
        runtime.state(attempt_id, 'finished')
        await self.post(runtime, attempt_id)
        previous = runtime.checkout
        runtime.restart()
        with self.assertRaises(FinancialOperationsDisabled):
            await previous.check(101, attempt_id)
        await runtime.poll()
        self.assertEqual(len(runtime.supplier_calls), 1)
        self.assertEqual(len(runtime.sent), 1)
        self.assertEqual(len(runtime.rows('payment_receipts')), 1)

    async def test_closed_fixture_cannot_be_reused(self):
        runtime = self.demo()
        runtime.close()
        with self.assertRaises(FinancialOperationsDisabled):
            await runtime.checkout.process_pending()

    async def test_wallet_callbacks_use_existing_atomic_ledger_and_one_purchase_per_provider(self):
        for provider in ('canboso', 'bite_store'):
            with self.subTest(provider=provider):
                runtime = self.demo()
                runtime.seed_wallet(101, Decimal('20'))
                update = await runtime.select(provider)
                await runtime.quantity('1')
                total = runtime.fixture.session().quoted_total.amount
                await runtime.choose(update, 'Wallet')
                await runtime.click(update, 'walletpay')
                await runtime.click(update, 'walletpay')
                await runtime.drain()
                self.assertEqual(runtime.wallet.available(101).amount, Decimal('20')-total)
                self.assertEqual(sum(r['kind']=='debit' for r in runtime.rows('wallet_movements')), 1)
                self.assertEqual(len(runtime.rows('payment_receipts')), 1)
                self.assertEqual(runtime.rows('payment_credits'), [])
                self.assertEqual(len(runtime.supplier_calls), 1)
                self.assertEqual(runtime.supplier_calls[0][0], provider)
                self.assertEqual([v[0] for v in runtime.sent], [101])

    async def test_insufficient_wallet_never_credits_or_purchases(self):
        runtime = self.demo()
        update = await runtime.select()
        await runtime.quantity('1')
        await runtime.choose(update, 'Wallet')
        await runtime.click(update, 'walletpay')
        self.assertEqual(runtime.wallet.available(101).amount, Decimal('0'))
        self.no_purchase(runtime)

    async def test_signed_asgi_events_duplicate_and_out_of_order_keep_one_purchase(self):
        for provider in ('canboso', 'bite_store'):
            with self.subTest(provider=provider):
                runtime = self.demo()
                _, attempt_id = await self.opened(runtime, provider=provider)
                await self.post(runtime, attempt_id)  # waiting, persistido antes de finished.
                self.no_purchase(runtime)
                runtime.state(attempt_id, 'finished')
                await self.post(runtime, attempt_id)
                await self.post(runtime, attempt_id)
                await runtime.poll()
                runtime.state(attempt_id, 'waiting')
                await self.post(runtime, attempt_id)
                runtime.restart()
                await runtime.poll()
                self.assertEqual(runtime.attempts.get(101, attempt_id).status, 'paid')
                self.assertEqual(len(runtime.supplier_calls), 1)
                self.assertEqual(len(runtime.sent), 1)
                self.assertEqual(len(runtime.rows('payment_receipts')), 1)
                self.assertEqual(runtime.rows('wallet_movements'), [])

    async def test_unpaid_and_nonterminal_payments_cannot_dispatch(self):
        for status in ('waiting', 'confirming', 'confirmed', 'partially_paid', 'failed', 'expired'):
            with self.subTest(status=status):
                runtime = self.demo()
                _, attempt_id = await self.opened(runtime)
                await runtime.checkout.dispatch_paid(101, attempt_id)
                runtime.state(attempt_id, status)
                await self.post(runtime, attempt_id)
                await runtime.poll()
                await runtime.checkout.dispatch_paid(101, attempt_id)
                self.no_purchase(runtime)

    async def test_another_buyer_or_wrong_method_cannot_check_pay_or_dispatch(self):
        runtime = self.demo()
        _, attempt_id = await self.opened(runtime)
        for call in (lambda: runtime.checkout.check(202, attempt_id),
                     lambda: runtime.checkout.dispatch_paid(202, attempt_id),
                     lambda: runtime.checkout.pay(101, attempt_id)):
            with self.assertRaises(ValueError):
                await call()
        self.no_purchase(runtime)

    async def test_wallet_topup_stays_distinct_from_product_and_credits_once(self):
        runtime = self.demo()
        operation = runtime.wallet.request_topup(202, Decimal('8'), 'scope-topup')
        attempt = runtime.attempts.create(202, 'usdt_bep20', Money(Decimal('8'), 'USD'),
            'topup', operation['id'], 'scope-topup')
        await runtime.nowpayments.create_request(202, attempt.id, runtime.fees())
        runtime.state(attempt.id, 'finished')
        await self.post(runtime, attempt.id)
        await runtime.poll()
        await runtime.checkout.dispatch_paid(202, attempt.id)
        runtime.restart()
        await self.post(runtime, attempt.id)
        await runtime.poll()
        self.assertEqual(runtime.wallet.available(202).amount, Decimal('8'))
        self.assertEqual(len(runtime.rows('payment_credits')), 1)
        self.assertEqual(len(runtime.rows('wallet_movements')), 1)
        self.assertEqual(runtime.rows('purchase_jobs'), [])
        self.assertEqual(runtime.supplier_calls, [])
        self.assertEqual(runtime.sent, [])

    async def test_uncertain_purchase_never_repeats_after_recovery(self):
        for fault in ('timeout_before_accept', 'timeout_after_accept'):
            with self.subTest(fault=fault):
                runtime = self.demo()
                _, attempt_id = await self.opened(runtime)
                runtime.state(attempt_id, 'finished')
                await self.post(runtime, attempt_id)
                runtime.provider_fault = fault
                await runtime.poll()
                runtime.restart()
                await runtime.poll()
                self.assertEqual(runtime.rows('purchase_jobs')[0]['state'], 'review')
                self.assertEqual(len(runtime.supplier_calls), 1)
                self.assertEqual(runtime.sent, [])

    async def test_delivery_failures_never_cause_second_purchase(self):
        for fault, expected_attempts, state in (('known_not_sent_once', 2, 'sent'),
                                                ('timeout_after_accept', 1, 'review')):
            with self.subTest(fault=fault):
                runtime = self.demo()
                _, attempt_id = await self.opened(runtime)
                runtime.state(attempt_id, 'finished')
                await self.post(runtime, attempt_id)
                runtime.telegram_fault = fault
                await runtime.poll()
                runtime.restart()
                await runtime.poll()
                self.assertEqual(len(runtime.supplier_calls), 1)
                self.assertEqual(runtime.telegram_attempts, expected_attempts)
                self.assertEqual(runtime.rows('purchase_jobs')[0]['delivery_state'], state)

    async def test_concurrent_equal_amount_buyers_remain_separate_and_idempotent(self):
        runtime = self.demo()
        _, first = await self.opened(runtime, user=101)
        _, second = await self.opened(runtime, user=202)
        for attempt_id in (first, second):
            runtime.state(attempt_id, 'finished')
            await self.post(runtime, attempt_id)
        await asyncio.gather(runtime.poll(), runtime.poll())
        runtime.restart()
        await runtime.poll()
        self.assertEqual({v[2]: v[0] for v in runtime.sent}, {first: 101, second: 202})
        self.assertEqual(len(runtime.supplier_calls), 2)
        self.assertEqual(len(runtime.rows('payment_receipts')), 2)
        self.assertEqual(runtime.rows('payment_credits'), [])

    async def test_lost_ipn_uses_persistent_status_query_without_recreating_payment(self):
        runtime = self.demo()
        _, attempt_id = await self.opened(runtime)
        await runtime.checkout.check(101, attempt_id)  # waiting, próximo intento +60.
        runtime.state(attempt_id, 'finished')
        runtime.restart()
        runtime.advance(61)
        await runtime.poll()
        self.assertEqual(len(runtime.supplier_calls), 1)
        self.assertEqual(len(runtime.sent), 1)
        self.assertEqual(sum(method=='POST' for method, _ in runtime.http_calls), 1)
