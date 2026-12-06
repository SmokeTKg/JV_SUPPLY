"""IPN HTTP/ASGI real en memoria hasta entrega DEMO; ninguna red ni DB externa."""

import asyncio
from contextlib import closing
from dataclasses import replace
from decimal import Decimal
import hashlib
import hmac
import json
import sqlite3
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import httpx

from jv_supply.ipn_server import (STAGING_FILENAME, ReceiverApplication, ReceiverInbox,
                                 ReceiverSettings, check_staging)
from jv_supply.nowpayments import IPN_PATH, NowPaymentsConfig
from jv_supply.wallet import FinancialOperationsDisabled
from tests.complete_demo_support import CompleteDemo


class IpnDeliveryE2ETests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        # No basta con confiar en el transporte: fallar ante cualquier intento
        # de DNS/conexión externa, incluso si una capa captura su excepción.
        self.network_guards = []
        for target in ('socket.getaddrinfo','socket.create_connection','socket.socket.connect','socket.socket.connect_ex'):
            patcher = patch(target,side_effect=AssertionError('External network forbidden in E2E fixture'))
            guard = patcher.start()
            self.network_guards.append(guard)
            self.addCleanup(patcher.stop)
            self.addCleanup(guard.assert_not_called)

    def environment(self):
        runtime = CompleteDemo(enabled=True, ipn_staging=True)
        self.addCleanup(runtime.close)
        env = SimpleNamespace(runtime=runtime, cases={}, purchase_gates=[], delivery_gates=[])
        env.settings = ReceiverSettings(runtime.database.path,
            NowPaymentsConfig(ipn_secret=runtime.ipn_secret), True)
        self.attach_receiver(env)

        # Si se omite el receptor usando el atajo anterior, el ensayo falla.
        direct_ipn = patch.object(runtime, 'ipn', side_effect=AssertionError('ASGI receiver required'))
        direct_ipn.start()
        self.addCleanup(direct_ipn.stop)

        async def purchase_gate(request):
            attempt_id = request.idempotency_key.removeprefix('checkout:')
            case = env.cases[attempt_id]
            attempt = runtime.attempts.get(case.user,attempt_id)
            self.assertEqual(attempt.status,'paid')
            self.assertEqual(attempt.user_id,case.user)
            self.assertEqual(attempt.purpose,'checkout')
            receipts = [r for r in runtime.rows('payment_receipts') if r['attempt_id']==attempt_id]
            self.assertEqual(len(receipts),1)
            self.assertEqual(receipts[0]['source'],'simulation')
            job = self.job(case)
            self.assertEqual((job['user_id'],job['state']),(case.user,'claimed'))
            self.assertEqual(request.provider_id,case.provider)
            self.assertEqual(request.quantity,case.quantity)
            env.purchase_gates.append(attempt_id)
            self.checkpoint(case,'before_purchase')

        async def delivery_gate(user_id,screen):
            attempt_id = runtime._delivery_attempt.get()
            case = env.cases[attempt_id]
            self.assertEqual(user_id,case.user)
            job = self.job(case)
            self.assertEqual((job['state'],job['delivery_state']),('completed','sending'))
            self.assertEqual(self.order(case)['status'],'completed')
            env.delivery_gates.append(attempt_id)
            self.checkpoint(case,'before_delivery')

        env.purchase_gate = purchase_gate
        env.delivery_gate = delivery_gate
        runtime.before_supplier = purchase_gate
        runtime.before_delivery = delivery_gate
        return env

    def attach_receiver(self,env):
        env.inbox = ReceiverInbox(env.settings,clock=lambda:env.runtime._epoch[0])
        env.app = ReceiverApplication(env.inbox)
        env.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=env.app),
            base_url='https://ipn-e2e.invalid',trust_env=False,follow_redirects=False)
        self.addAsyncCleanup(env.client.aclose)

    async def open_invoice(self,env,*,provider='canboso',user=101,quantity=1):
        runtime = env.runtime
        update = await runtime.select(provider,user_id=user)
        await runtime.quantity(str(quantity),user_id=user)
        await runtime.choose(update,'USDT (BEP20)')
        attempt_id = runtime.fixture.session(user).attempt_id
        self.assertIsNotNone(attempt_id)
        request = runtime.nowpayments.request(user,attempt_id)
        self.assertEqual(request['state'],'created')
        case = SimpleNamespace(env=env,attempt=attempt_id,payment_id=request['payment_id'],user=user,provider=provider,
                               quantity=quantity,trace=[])
        env.cases[attempt_id] = case
        self.checkpoint(case,'invoice_created')
        return case

    def job(self,case):
        return next(row for row in case.env.runtime.rows('purchase_jobs') if row['attempt_id']==case.attempt)

    def order(self,case):
        orders = case.env.runtime.handlers.orders
        with orders.database.connect() as connection:
            row = connection.execute('SELECT order_id FROM checkout_fulfillments WHERE attempt_id=?',
                                     (case.attempt,)).fetchone()
        return orders.detail(case.user,row['order_id']) if row else None

    def checkpoint(self,case,phase):
        runtime = case.env.runtime
        runtime.audit(case.attempt,'asgi_e2e',phase)
        jobs = [r for r in runtime.rows('purchase_jobs') if r['attempt_id']==case.attempt]
        order = self.order(case)
        case.trace.append({'phase':phase,
            'payment':runtime.attempts.get(case.user,case.attempt).status,
            'job':jobs[0]['state'] if jobs else None,
            'delivery':jobs[0]['delivery_state'] if jobs else None,
            'order':order['status'] if order else None})

    async def post(self,case,*,signature_valid=True):
        runtime = case.env.runtime
        # El ID del proveedor es estable incluso si se ensaya un order_id falso.
        # Buscar por el order_id mutable ocultaría el conflicto con StopIteration.
        payload = runtime.payments[case.payment_id]
        body = json.dumps(payload,separators=(',',':')).encode()
        canonical = json.dumps(payload,sort_keys=True,separators=(',',':')).encode()
        signature = hmac.new(runtime.ipn_secret.encode(),canonical,hashlib.sha512).hexdigest()
        if not signature_valid:
            signature = '0'*128
        before = (len(runtime.http_calls),len(runtime.supplier_calls),len(runtime.sent))
        response = await case.env.client.post(IPN_PATH,content=body,
            headers={'Content-Type':'application/json','x-nowpayments-sig':signature})
        # El ACK no consulta APIs, compra ni entrega dentro del webhook.
        self.assertEqual(before,(len(runtime.http_calls),len(runtime.supplier_calls),len(runtime.sent)))
        return response

    def no_purchase(self,env):
        runtime = env.runtime
        for table in ('payment_receipts','purchase_jobs','orders','payment_credits','wallet_movements'):
            self.assertEqual(runtime.rows(table),[],table)
        self.assertEqual(runtime.supplier_calls,[])
        self.assertEqual(runtime.sent,[])

    async def restart(self,env):
        # Solo después de finalizar/cancelar las tareas del propio ensayo.
        await env.client.aclose()
        env.runtime.restart()
        self.attach_receiver(env)
        check_staging(env.runtime.database.path,schema=True)

    async def assert_success(self,provider):
        env = self.environment()
        runtime = env.runtime
        case = await self.open_invoice(env,provider=provider,quantity=2)
        self.no_purchase(env)
        runtime.state(case.attempt,'finished')  # Solo respuesta remota sintética.
        self.assertEqual((await self.post(case)).status_code,200)
        self.assertTrue(env.inbox.wake.is_set())
        self.assertEqual(len(runtime.rows('nowpayments_inbox')),1)
        self.assertEqual(runtime.rows('nowpayments_queue')[0]['generation'],1)
        self.checkpoint(case,'ipn_committed')
        self.no_purchase(env)  # Ni siquiera un IPN finished basta por sí solo.
        calls = len(runtime.http_calls)
        await runtime.poll()  # Worker existente: consulta, concilia y drena jobs.
        self.assertGreater(len(runtime.http_calls),calls)
        self.checkpoint(case,'delivered')
        self.assertEqual(runtime.attempts.get(case.user,case.attempt).status,'paid')
        self.assertEqual((self.job(case)['state'],self.job(case)['delivery_state']),('completed','sent'))
        order = self.order(case)
        self.assertEqual(order['status'],'completed')
        # detail() filtra por propietario, pero no incluye user_id en su vista.
        # Comprobar la identidad persistida, sin inventar campos en esa vista.
        stored_orders = runtime.rows('orders')
        self.assertEqual(len(stored_orders),1)
        self.assertEqual((stored_orders[0]['id'],stored_orders[0]['user_id']),(order['id'],case.user))
        other_user = 202 if case.user == 101 else 101
        self.assertIsNone(runtime.handlers.orders.detail(other_user,order['id']))
        self.assertEqual(len(runtime.rows('payment_receipts')),1)
        self.assertEqual(len(runtime.supplier_calls),1)
        self.assertEqual(runtime.supplier_calls[0][0],provider)
        self.assertEqual(runtime.supplier_calls[0][2],2)
        self.assertEqual([(v[0],v[2]) for v in runtime.sent],[(case.user,case.attempt)])
        runtime.fixture.bot.send_message.assert_awaited_once()
        self.assertEqual(runtime.fixture.bot.send_message.await_args.kwargs['chat_id'],case.user)
        self.assertEqual(runtime.rows('payment_credits'),[])
        self.assertEqual(runtime.rows('wallet_movements'),[])
        self.assertEqual(env.purchase_gates,[case.attempt])
        self.assertEqual(env.delivery_gates,[case.attempt])
        self.assertEqual([r['phase'] for r in case.trace],
            ['invoice_created','ipn_committed','before_purchase','before_delivery','delivered'])
        with runtime.database.connect() as connection:
            statuses = [r[0] for r in connection.execute('SELECT status FROM payment_events WHERE attempt_id=? ORDER BY id',
                                                       (case.attempt,))]
        self.assertIn('verifying',statuses)
        self.assertEqual(statuses[-1],'paid')
        for guard in self.network_guards:
            guard.assert_not_called()
        safe = {'fixture':'ASGI_IPN_E2E_SIMULATION','provider':provider,'transitions':case.trace,
                'payment_events':statuses,'receipts':1,'purchases':1,'private_deliveries':1,'external_network_calls':0}
        encoded = json.dumps(safe,ensure_ascii=False)
        self.assertNotIn(runtime.ipn_secret,encoded)
        self.assertNotIn('SIN VALOR',encoded)
        print(encoded)  # Evidencia solo de estados, nunca datos privados/identificadores.

    async def test_staging_is_canonical_owned_and_shared_by_receiver_and_workers(self):
        env = self.environment()
        runtime = env.runtime
        case = await self.open_invoice(env)
        path = runtime.database.path.resolve()
        self.assertEqual(path.name,STAGING_FILENAME)
        self.assertEqual(path,runtime.database.path)
        self.assertEqual(path,env.inbox.database.path)
        self.assertEqual(path,runtime.nowpayments.database.path)
        self.assertEqual(path,runtime.engine.attempts.database.path)
        check_staging(path,schema=True)
        # La copia origen era solo el fixture inicial. No quedó un pago paralelo.
        origin = path.parent/'purchase-demo.sqlite3'
        with closing(sqlite3.connect(origin.as_uri()+'?mode=ro',uri=True)) as connection:
            self.assertEqual(connection.execute('SELECT COUNT(*) FROM payment_attempts').fetchone()[0],0)
        self.assertEqual(runtime.attempts.get(101,case.attempt).status,'pending')
        with self.assertRaises(FinancialOperationsDisabled):
            CompleteDemo(enabled=True,ipn_staging='external-path-not-accepted')

    async def test_canboso_signed_asgi_ipn_authorizes_one_purchase_and_private_delivery(self):
        await self.assert_success('canboso')

    async def test_bite_store_signed_asgi_ipn_authorizes_one_purchase_and_private_delivery(self):
        await self.assert_success('bite_store')

    async def test_duplicate_ipn_and_concurrent_workers_never_repeat_financial_or_delivery_effects(self):
        env = self.environment()
        runtime = env.runtime
        case = await self.open_invoice(env)
        runtime.state(case.attempt,'finished')
        for _ in range(2):
            self.assertEqual((await self.post(case)).status_code,200)
        self.assertEqual(len(runtime.rows('nowpayments_inbox')),1)
        self.assertEqual(runtime.rows('nowpayments_queue')[0]['generation'],1)
        await asyncio.gather(runtime.poll(),runtime.poll())
        await self.restart(env)
        self.assertEqual((await self.post(case)).status_code,200)
        await runtime.poll()
        self.assertEqual(len(runtime.rows('payment_receipts')),1)
        self.assertEqual(len(runtime.rows('orders')),1)
        self.assertEqual(len(runtime.supplier_calls),1)
        self.assertEqual(len(runtime.sent),1)
        self.assertEqual(runtime.rows('payment_credits'),[])
        self.assertEqual(runtime.rows('wallet_movements'),[])

    async def test_invalid_signature_cannot_enqueue_confirm_buy_or_deliver(self):
        env = self.environment()
        case = await self.open_invoice(env)
        queue_before = env.runtime.rows('nowpayments_queue')
        # Falsificar solo el callback: la API legítima del simulador sigue waiting.
        # Si la API confirmara finished, el polling podría autorizar sin IPN.
        with patch.dict(env.runtime.payments[case.payment_id],payment_status='finished'):
            self.assertEqual((await self.post(case,signature_valid=False)).status_code,400)
        self.assertEqual(env.runtime.rows('nowpayments_inbox'),[])
        self.assertEqual(env.runtime.rows('nowpayments_queue'),queue_before)
        await env.runtime.poll()
        self.no_purchase(env)

    async def test_waiting_confirming_and_confirmed_do_not_authorize_a_purchase(self):
        for status in ('waiting','confirming','confirmed'):
            with self.subTest(status=status):
                env = self.environment()
                case = await self.open_invoice(env)
                env.runtime.state(case.attempt,status)
                self.assertEqual((await self.post(case)).status_code,200)
                await env.runtime.poll()
                self.assertNotEqual(env.runtime.attempts.get(case.user,case.attempt).status,'paid')
                self.no_purchase(env)

    async def test_partial_and_underpaid_finished_never_authorize(self):
        for status in ('partially_paid','finished'):
            with self.subTest(status=status):
                env = self.environment()
                case = await self.open_invoice(env)
                env.runtime.state(case.attempt,status,actually_paid='0.01')
                self.assertEqual((await self.post(case)).status_code,200)
                await env.runtime.poll()
                self.assertNotEqual(env.runtime.attempts.get(case.user,case.attempt).status,'paid')
                self.no_purchase(env)

    async def test_signed_finished_ipn_cannot_override_api_still_waiting(self):
        env = self.environment()
        case = await self.open_invoice(env)
        env.runtime.state(case.attempt,'finished')
        self.assertEqual((await self.post(case)).status_code,200)
        env.runtime.state(case.attempt,'waiting')
        await env.runtime.poll()
        self.no_purchase(env)

    async def test_order_conflict_is_reviewed_and_other_buyer_cannot_claim_delivery(self):
        env = self.environment()
        case = await self.open_invoice(env)
        env.runtime.state(case.attempt,'finished',order_id='a'*32)
        self.assertEqual((await self.post(case)).status_code,200)
        self.assertEqual(env.runtime.nowpayments.request(case.user,case.attempt)['state'],'review')
        await env.runtime.poll()
        self.no_purchase(env)
        env = self.environment()
        case = await self.open_invoice(env)
        env.runtime.state(case.attempt,'finished')
        self.assertEqual((await self.post(case)).status_code,200)
        await env.runtime.nowpayments.process_pending()
        with self.assertRaises(ValueError):
            await env.runtime.check(202,case.attempt)
        await env.runtime.drain(user_id=202)
        self.assertFalse(await env.runtime.output.deliver(202,case.attempt))
        self.assertEqual(env.runtime.supplier_calls,[])
        await env.runtime.drain(user_id=101)
        self.assertEqual([v[0] for v in env.runtime.sent],[101])

    async def test_two_buyers_with_same_amount_receive_only_their_own_order(self):
        env = self.environment()
        first = await self.open_invoice(env,user=101)
        second = await self.open_invoice(env,user=202)
        for case in (first,second):
            env.runtime.state(case.attempt,'finished')
            self.assertEqual((await self.post(case)).status_code,200)
        await env.runtime.poll()
        self.assertEqual({v[2]:v[0] for v in env.runtime.sent},{first.attempt:101,second.attempt:202})
        self.assertEqual(len(env.runtime.supplier_calls),2)
        self.assertEqual(len(env.runtime.rows('payment_receipts')),2)
        self.assertEqual(env.runtime.rows('wallet_movements'),[])

    async def test_restart_after_ipn_commit_before_worker_recovers_without_another_post(self):
        env = self.environment()
        case = await self.open_invoice(env)
        env.runtime.state(case.attempt,'finished')
        self.assertEqual((await self.post(case)).status_code,200)
        self.no_purchase(env)
        await self.restart(env)
        self.assertFalse(env.inbox.wake.is_set())
        await env.runtime.poll()  # Recuperación persistente, no depende de wake.
        self.assertEqual(self.job(case)['delivery_state'],'sent')
        self.assertEqual(len(env.runtime.supplier_calls),1)
        self.assertEqual(len(env.runtime.sent),1)

    async def test_restart_after_payment_before_purchase_does_not_recreate_payment(self):
        env = self.environment()
        case = await self.open_invoice(env)
        env.runtime.state(case.attempt,'finished')
        self.assertEqual((await self.post(case)).status_code,200)
        await env.runtime.nowpayments.process_pending()
        self.assertEqual(self.job(case)['state'],'queued')
        self.assertEqual(env.runtime.supplier_calls,[])
        await self.restart(env)
        await env.runtime.poll()
        self.assertEqual(len(env.runtime.supplier_calls),1)
        self.assertEqual(len(env.runtime.sent),1)
        self.assertEqual(sum(method=='POST' for method,_ in env.runtime.http_calls),1)

    async def test_purchase_timeout_before_or_after_acceptance_is_never_repeated(self):
        for fault,accepted in (('timeout_before_accept',0),('timeout_after_accept',1)):
            with self.subTest(fault=fault):
                env = self.environment()
                case = await self.open_invoice(env)
                env.runtime.state(case.attempt,'finished')
                self.assertEqual((await self.post(case)).status_code,200)
                env.runtime.provider_fault = fault
                await env.runtime.poll()
                await self.restart(env)
                self.assertEqual((await self.post(case)).status_code,200)
                await env.runtime.poll()
                self.assertEqual(self.job(case)['state'],'review')
                self.assertEqual(len(env.runtime.supplier_calls),1)
                self.assertEqual(len(env.runtime.remote_orders),accepted)
                self.assertEqual(env.runtime.sent,[])
                self.assertEqual(len(env.purchase_gates),1)

    async def test_generic_supplier_error_after_authorization_preserves_review(self):
        env = self.environment()
        case = await self.open_invoice(env)
        env.runtime.state(case.attempt,'finished')
        self.assertEqual((await self.post(case)).status_code,200)
        async def rejected(request):
            await env.purchase_gate(request)
            raise RuntimeError('synthetic_supplier_rejection')
        env.runtime.before_supplier = rejected
        await env.runtime.poll()
        await self.restart(env)
        await env.runtime.poll()
        self.assertEqual(self.job(case)['state'],'review')
        self.assertEqual(len(env.purchase_gates),1)
        self.assertEqual(len(env.runtime.supplier_calls),1)
        self.assertEqual(env.runtime.sent,[])

    async def test_uncertain_telegram_result_stays_in_review_without_resending(self):
        env = self.environment()
        case = await self.open_invoice(env)
        env.runtime.state(case.attempt,'finished')
        self.assertEqual((await self.post(case)).status_code,200)
        env.runtime.telegram_fault = 'timeout_after_accept'
        await env.runtime.poll()
        await self.restart(env)
        await env.runtime.poll()
        job = self.job(case)
        self.assertEqual((job['state'],job['delivery_state']),('completed','review'))
        self.assertIsNone(job['telegram_message_id'])
        self.assertEqual(len(env.runtime.supplier_calls),1)
        self.assertEqual(len(env.runtime.sent),1)  # Posible aceptación del simulador, no acuse.
        self.assertEqual(env.runtime.telegram_attempts,1)

    async def test_known_telegram_failure_has_bounded_retry_without_another_purchase(self):
        for fault,delivered in (('known_not_sent_once',True),('known_not_sent_always',False)):
            with self.subTest(fault=fault):
                env = self.environment()
                case = await self.open_invoice(env)
                env.runtime.state(case.attempt,'finished')
                self.assertEqual((await self.post(case)).status_code,200)
                env.runtime.telegram_fault = fault
                await env.runtime.poll()
                await self.restart(env)
                await env.runtime.poll()
                self.assertEqual(env.runtime.telegram_attempts,2)
                self.assertEqual(len(env.runtime.supplier_calls),1)
                self.assertEqual(len(env.runtime.sent),int(delivered))
                self.assertEqual(self.job(case)['delivery_state'],'sent' if delivered else 'review')

    async def test_stock_gone_after_payment_blocks_dispatch_without_wallet_credit(self):
        env = self.environment()
        case = await self.open_invoice(env)
        env.runtime.state(case.attempt,'finished')
        self.assertEqual((await self.post(case)).status_code,200)
        await env.runtime.nowpayments.process_pending()
        product = env.runtime.fixture.first.products.return_value[0]
        env.runtime.fixture.first.products.return_value = (replace(product,stock=Decimal('0')),)
        await env.runtime.drain()
        self.assertEqual(self.job(case)['state'],'review')
        self.assertEqual(env.runtime.supplier_calls,[])
        self.assertEqual(env.runtime.sent,[])
        self.assertEqual(env.runtime.rows('wallet_movements'),[])

    async def test_interruption_during_purchase_preserves_uncertainty_after_restart(self):
        env = self.environment()
        case = await self.open_invoice(env)
        env.runtime.state(case.attempt,'finished')
        self.assertEqual((await self.post(case)).status_code,200)
        entered,release = asyncio.Event(),asyncio.Event()
        async def blocked(request):
            await env.purchase_gate(request)
            entered.set()
            await release.wait()
        env.runtime.before_supplier = blocked
        task = asyncio.create_task(env.runtime.poll())
        try:
            await asyncio.wait_for(entered.wait(),5)
        finally:
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
        self.assertEqual(self.job(case)['state'],'claimed')
        await self.restart(env)
        await env.runtime.poll()
        self.assertEqual(self.job(case)['state'],'review')
        self.assertEqual(len(env.runtime.supplier_calls),1)
        self.assertEqual(env.runtime.sent,[])

    async def test_interruption_during_delivery_never_resends_after_restart(self):
        env = self.environment()
        case = await self.open_invoice(env)
        env.runtime.state(case.attempt,'finished')
        self.assertEqual((await self.post(case)).status_code,200)
        entered,release = asyncio.Event(),asyncio.Event()
        async def blocked(user_id,screen):
            await env.delivery_gate(user_id,screen)
            entered.set()
            await release.wait()
        env.runtime.before_delivery = blocked
        task = asyncio.create_task(env.runtime.poll())
        try:
            await asyncio.wait_for(entered.wait(),5)
        finally:
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
        self.assertEqual(self.job(case)['delivery_state'],'sending')
        await self.restart(env)
        await env.runtime.poll()
        self.assertEqual(self.job(case)['delivery_state'],'review')
        self.assertEqual(env.runtime.telegram_attempts,1)
        self.assertEqual(len(env.runtime.supplier_calls),1)

    async def test_cancelled_attempt_cannot_be_revived_by_a_signed_ipn(self):
        env = self.environment()
        case = await self.open_invoice(env)
        env.runtime.attempts.cancel(case.user,case.attempt)
        env.runtime.state(case.attempt,'finished')
        self.assertEqual((await self.post(case)).status_code,200)
        await env.runtime.poll()
        self.assertEqual(env.runtime.attempts.get(case.user,case.attempt).status,'cancelled')
        self.no_purchase(env)
