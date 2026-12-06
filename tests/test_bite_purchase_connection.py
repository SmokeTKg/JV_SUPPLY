"""Contrato HTTP Bite real y coordinadores existentes, todos los extremos falsos.

No supone contratos de compra Canboso ni autoriza fuentes simulation en vivo.
"""

import asyncio
from dataclasses import replace
from decimal import Decimal
import json
import sqlite3
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import httpx

from jv_supply.fulfillment import FulfillmentRequest, FulfillmentResult, canboso_delivery
from jv_supply.checkout_integration import CheckoutIntegration
from jv_supply.money import Money
from jv_supply.providers.bite_purchase import BitePurchase, PurchaseRejected, PurchaseUncertain
from jv_supply.wallet import FinancialOperationsDisabled
from tests.complete_demo_support import CompleteDemo


class BitePurchaseConnectionTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        for target in ('socket.getaddrinfo','socket.create_connection','socket.socket.connect','socket.socket.connect_ex'):
            patcher=patch(target,side_effect=AssertionError('External network forbidden'))
            guard=patcher.start()
            self.addCleanup(patcher.stop)
            self.addCleanup(guard.assert_not_called)
        self.calls=[]
        self.mode='delivered'
        self.runtime=None
        self.response_amount=None
        self.supplier_order_ids={}
        self.forced_order_id=None

    def client(self):
        return BitePurchase('synthetic-bite-contract-key',enabled=True,contract_approved=True,testing=True,
            transport=httpx.MockTransport(self.http))

    def request(self):
        return FulfillmentRequest('bite_store','87',1,'checkout:'+'a'*32,Money(Decimal('2'),'USD'),'automatic')

    def http(self,request):
        self.calls.append(request)
        self.assertEqual(request.url.host,'reseller.bite-store.com')
        self.assertIn(request.method,('POST','GET'))
        if request.method=='GET' and request.url.path=='/v1/balance':
            self.assertEqual(request.headers['x-api-key'],'synthetic-bite-contract-key')
            self.assertNotIn('Idempotency-Key',request.headers)
            # El esquema oficial de este endpoint es {}: no inventar campos.
            return httpx.Response(self.mode if type(self.mode) is int else 200,content=b'{}')
        amount=Decimal('2')
        if request.method=='POST':
            self.assertEqual(request.url.path,'/v1/orders')
            self.assertRegex(request.headers['Idempotency-Key'],r'^checkout:[a-f0-9]{32}$')
            payload=json.loads(request.content)
            self.assertEqual(set(payload),{'productId','quantity'})
            if self.runtime:
                reference=request.headers['Idempotency-Key'].removeprefix('checkout:')
                with self.runtime.database.connect() as c:
                    row=c.execute('SELECT a.user_id,a.status,j.state,i.external_id,i.quantity,i.unit_cost FROM payment_attempts a '
                        'JOIN payment_receipts r ON r.attempt_id=a.id JOIN purchase_jobs j ON j.attempt_id=a.id '
                        'JOIN checkout_items i ON i.attempt_id=a.id WHERE a.id=?',(reference,)).fetchone()
                self.assertIsNotNone(row,'No supplier POST without authenticated payment receipt')
                self.assertEqual((row['status'],row['state']),('paid','claimed'))
                self.assertEqual(payload,{'productId':row['external_id'],'quantity':row['quantity']})
                amount=Decimal(row['unit_cost'])*row['quantity']
        elif self.runtime:
            with self.runtime.database.connect() as c:
                row=c.execute('SELECT i.unit_cost,i.quantity FROM checkout_items i JOIN checkout_fulfillments f ON f.attempt_id=i.attempt_id '
                    "JOIN orders o ON o.id=f.order_id WHERE i.provider_id='bite_store' AND o.provider_order_id=?",
                    (request.url.path.rsplit('/',1)[1],)).fetchone()
            self.assertIsNotNone(row)
            amount=Decimal(row['unit_cost'])*row['quantity']
        if self.mode=='timeout':
            raise httpx.ReadTimeout('synthetic-timeout',request=request)
        if self.mode=='connection':
            raise httpx.ConnectError('synthetic-connect-failure',request=request)
        if type(self.mode) is int:
            return httpx.Response(self.mode,headers={'Retry-After':'180'} if self.mode==429 else {},
                json={'error':'synthetic-sensitive-provider-response'})
        if self.mode=='invalid_json':
            return httpx.Response(200,content=b'{')
        if self.mode=='duplicates':
            return httpx.Response(200,content=b'{"ok":true,"amount":2,"amount":1}')
        if request.method=='POST':
            # Compras independientes reciben referencias distintas; repetir la
            # MISMA clave conserva su ID. Solo el caso adversarial fuerza reuse.
            order_id=self.supplier_order_ids.setdefault(request.headers['Idempotency-Key'],
                str(42+len(self.supplier_order_ids)))
        else:
            order_id=request.url.path.rsplit('/',1)[1]
        units=['SYNTHETIC | NO COMMERCIAL VALUE']
        data={'ok':True,'orderId':self.forced_order_id or order_id,'amount':None,
            'status':self.mode,'deliveredKeys':units}
        if self.mode=='incomplete':
            data.update(status='delivered',deliveredKeys=[])
        if self.mode=='wrong_id':
            data.update(orderId=str(int(order_id)+1),status='delivered')
        # JSON numerico exacto: ni siquiera el fixture pasa costes por float/int.
        value=amount if self.response_amount is None else self.response_amount
        return httpx.Response(200,content=json.dumps(data).replace('"amount": null','"amount": '+str(value)).encode())

    def fixture(self):
        runtime=CompleteDemo(enabled=True)
        self.addCleanup(runtime.close)
        runtime.fixture.second.products.return_value=tuple(replace(p,product_type='automatic',quoted_quantity=Decimal(1))
            for p in runtime.fixture.second.products.return_value)
        self.runtime=runtime
        client=self.client()
        runtime.purchase.adapters['bite_store']=client
        return runtime,client

    async def open(self,runtime,method='USDT (BEP20)',user=101):
        update=await runtime.select('bite_store',user_id=user)
        await runtime.quantity('1',user_id=user)
        await runtime.choose(update,method)
        return update,runtime.fixture.session(user).attempt_id

    async def authorize(self,runtime,attempt_id,user=101):
        runtime.state(attempt_id,'finished',ipn=True)
        result=await runtime.check(user,attempt_id)
        self.assertIsNotNone(result,'The first authenticated reconciliation must produce a result')
        self.assertEqual(result.status,'paid')

    def reason(self,runtime,reference):
        with runtime.database.connect() as c:
            return [r[0] for r in c.execute('SELECT reason FROM payment_events WHERE attempt_id=?',(reference,))]

    def restart(self,runtime,client):
        runtime.restart()
        runtime.purchase.adapters['bite_store']=client

    def connect_existing(self,runtime,sender=None):
        # Se conecta el modulo de aplicacion, sin _dispatch del arnes ni otro
        # motor. Telegram se sustituye por el puerto minimo existente.
        if sender is None:
            sender=AsyncMock(return_value=991)
        runtime.output.sender=SimpleNamespace(send_private=sender)
        runtime.checkout=CheckoutIntegration(database=runtime.database,wallet=runtime.checkout.wallet,
            nowpayments=runtime.nowpayments,scope=runtime._checkout_scope,purchase=runtime.purchase,
            delivery=runtime.output,preflight=runtime._preflight,simulation=True)
        runtime.handlers.wallet_payments=runtime.checkout
        return sender

    async def test_exact_contract_and_decimal_delivery_without_buying_a_real_product(self):
        result=await self.client().fulfill(self.request())
        self.assertEqual((result.status,result.provider_order_id,result.quantity),('completed','42',1))
        self.assertEqual(result.units,('SYNTHETIC | NO COMMERCIAL VALUE',))
        self.assertEqual(len(self.calls),1)

    async def test_documented_post_rejections_are_distinct_from_uncertainty(self):
        for status,code in ((401,'authentication_failed'),(402,'insufficient_balance'),(403,'purchase_forbidden'),
                (404,'product_unavailable'),(409,'stock_insufficient'),(422,'invalid_request')):
            self.mode=status
            with self.subTest(status=status),self.assertRaises(PurchaseRejected) as error:
                await self.client().fulfill(self.request())
            self.assertEqual((error.exception.code,error.exception.http_status),(code,status))
            self.assertNotIn('synthetic-sensitive-provider-response',str(error.exception))
        self.assertEqual(len(self.calls),6)

    async def test_timeouts_connection_5xx_rate_limit_and_invalid_json_are_not_retried(self):
        for mode in ('timeout','connection',500,429,'invalid_json','duplicates'):
            self.mode=mode
            before=len(self.calls)
            with self.subTest(mode=mode),self.assertRaises(PurchaseUncertain):
                await self.client().fulfill(self.request())
            self.assertEqual(len(self.calls),before+1)

    async def test_retry_after_is_preserved_without_another_http_attempt(self):
        self.mode=429
        client=self.client()
        with self.assertRaises(PurchaseUncertain):
            await client.fulfill(self.request())
        with self.assertRaises(PurchaseUncertain):
            await client.fulfill(self.request())
        self.assertEqual(len(self.calls),1)

    async def test_missing_idempotency_unknown_mode_and_wrong_provider_never_reach_http(self):
        for change in ({'idempotency_key':''},{'delivery_format':'manual'},{'delivery_format':'file'},
                {'provider_id':'canboso'},{'maximum_cost':Money(Decimal(0),'USD')}):
            with self.subTest(change=change),self.assertRaises(ValueError):
                await self.client().fulfill(replace(self.request(),**change))
        self.assertEqual(self.calls,[])

    async def test_get_failure_does_not_assert_that_original_purchase_was_rejected(self):
        self.mode=402
        with self.assertRaises(PurchaseUncertain) as error:
            await self.client().recover(self.request(),'42')
        self.assertEqual(error.exception.order_id,'42')
        self.assertEqual(self.calls[0].method,'GET')

    async def test_incomplete_delivery_preserves_known_order_for_get_and_rejects_wrong_order(self):
        self.mode='incomplete'
        with self.assertRaises(PurchaseUncertain) as error:
            await self.client().fulfill(self.request())
        self.assertEqual(error.exception.order_id,'42')
        self.mode='wrong_id'
        with self.assertRaises(PurchaseUncertain) as error:
            await self.client().recover(self.request(),'42')
        self.assertEqual(error.exception.order_id,'42')

    async def test_unpaid_and_pending_nowpayments_never_reach_supplier(self):
        runtime,client=self.fixture()
        _,reference=await self.open(runtime)
        await runtime.checkout.dispatch_paid(101,reference)
        runtime.state(reference,'confirmed')
        result=await runtime.check(101,reference)
        self.assertNotEqual(result.status,'paid')
        await runtime.drain()
        self.assertEqual(self.calls,[])
        self.assertEqual(runtime.sent,[])

    async def test_nowpayments_duplicate_receipt_and_restart_keep_one_purchase_and_delivery(self):
        runtime,client=self.fixture()
        _,reference=await self.open(runtime,user=202)
        await self.authorize(runtime,reference,202)
        await runtime.drain()
        receipts=runtime.rows('payment_receipts')
        queue=runtime.rows('nowpayments_queue')
        api_calls=list(runtime.http_calls)
        self.assertEqual(len(receipts),1)
        self.assertEqual(queue[0]['state'],'done')
        self.assertEqual(runtime.nowpayments.request(202,reference)['state'],'reconciled')
        # Repetir el mismo IPN firmado no crea trabajo ni otra autorizacion.
        # None significa que no se adquirio un lease, no que falte el pago.
        self.assertEqual(runtime.ipn(reference),'duplicate')
        self.assertIsNone(await runtime.check(202,reference))
        paid=runtime.attempts.get(202,reference)
        self.assertIsNotNone(paid)
        self.assertEqual((paid.status,paid.user_id),('paid',202))
        self.assertIsNone(runtime.attempts.get(101,reference))
        self.assertEqual(runtime.rows('payment_receipts'),receipts)
        self.assertEqual(runtime.rows('nowpayments_queue'),queue)
        self.assertEqual(runtime.http_calls,api_calls)
        self.restart(runtime,client)
        self.assertIsNone(await runtime.check(202,reference))
        self.assertEqual(runtime.attempts.get(202,reference).status,'paid')
        self.assertEqual(runtime.rows('payment_receipts'),receipts)
        self.assertEqual(runtime.rows('nowpayments_queue'),queue)
        self.assertEqual(runtime.http_calls,api_calls)
        await runtime.drain()
        self.assertEqual(len(self.calls),1)
        self.assertEqual([sent[0] for sent in runtime.sent],[202])
        self.assertEqual(len(runtime.rows('payment_receipts')),1)
        self.assertEqual(runtime.rows('payment_credits'),[])
        self.assertEqual(runtime.rows('wallet_movements'),[])
        order=runtime.rows('orders')[0]
        self.assertIsNone(runtime.handlers.orders.delivery(101,order['id']))
        self.assertEqual(runtime.rows('purchase_jobs')[0]['delivery_state'],'sent')

    async def test_wallet_payment_reuses_the_same_supplier_adapter_once(self):
        runtime,client=self.fixture()
        runtime.seed_wallet(101,Decimal('50'))
        update,reference=await self.open(runtime,method='Wallet')
        await runtime.click(update,'walletpay')
        balance=runtime.wallet.available(101).amount
        await runtime.click(update,'walletpay')
        await runtime.drain()
        self.assertEqual(runtime.wallet.available(101).amount,balance)
        self.assertEqual(len(self.calls),1)
        self.assertEqual([sent[0] for sent in runtime.sent],[101])
        self.assertEqual(len(runtime.rows('payment_receipts')),1)
        self.assertEqual(runtime.rows('payment_credits'),[])

    async def test_stock_out_after_payment_does_not_purchase(self):
        runtime,client=self.fixture()
        _,reference=await self.open(runtime)
        await self.authorize(runtime,reference)
        runtime.fixture.second.products.return_value=tuple(replace(p,stock=Decimal(0),available=False)
            for p in runtime.fixture.second.products.return_value)
        await runtime.drain()
        self.assertEqual(self.calls,[])
        self.assertEqual(runtime.sent,[])

    async def test_supplier_balance_rejection_has_one_persistent_reason_and_no_delivery(self):
        runtime,client=self.fixture()
        _,reference=await self.open(runtime)
        await self.authorize(runtime,reference)
        self.mode=402
        await runtime.drain()
        self.restart(runtime,client)
        await runtime.drain()
        self.assertEqual(len(self.calls),1)
        self.assertEqual(self.reason(runtime,reference).count('supplier_insufficient_balance'),1)
        self.assertEqual(runtime.rows('purchase_jobs')[0]['state'],'review')


        self.assertEqual(runtime.sent,[])

    async def test_uncertain_purchase_survives_restart_and_is_never_posted_again(self):
        runtime,client=self.fixture()
        _,reference=await self.open(runtime)
        await self.authorize(runtime,reference)
        self.mode='timeout'
        await runtime.drain()
        self.restart(runtime,client)
        self.mode='delivered'
        await runtime.drain()
        self.assertEqual(len(self.calls),1)
        self.assertEqual(self.reason(runtime,reference).count('supplier_uncertain'),1)
        self.assertEqual(runtime.sent,[])

    async def test_restart_during_purchase_marks_interruption_without_second_purchase(self):
        runtime,client=self.fixture()
        _,reference=await self.open(runtime)
        await self.authorize(runtime,reference)
        async def cancelled(request):
            self.calls.append(request)
            raise asyncio.CancelledError()
        client.transport=httpx.MockTransport(cancelled)
        with self.assertRaises(asyncio.CancelledError):
            await runtime.purchase.fulfill(101,reference)
        self.restart(runtime,client)
        await runtime.drain()
        self.assertEqual(self.reason(runtime,reference).count('supplier_interrupted'),1)
        self.assertEqual(runtime.rows('purchase_jobs')[0]['state'],'review')
        self.assertEqual(len(self.calls),1)
        self.assertEqual(runtime.sent,[])

    async def test_failed_private_delivery_never_buys_or_sends_again_after_restart(self):
        runtime,client=self.fixture()
        _,reference=await self.open(runtime)
        await self.authorize(runtime,reference)
        runtime.telegram_fault='timeout_after_accept'
        await runtime.drain()
        self.restart(runtime,client)
        await runtime.drain()
        self.assertEqual(len(self.calls),1)
        self.assertEqual(runtime.telegram_attempts,1)
        self.assertEqual(runtime.rows('purchase_jobs')[0]['delivery_state'],'review')

    async def test_database_failure_after_supplier_response_keeps_order_id_for_get_recovery(self):
        runtime,client=self.fixture()
        _,reference=await self.open(runtime)
        await self.authorize(runtime,reference)
        with patch.object(runtime.handlers.orders,'_complete_paid_checkout',side_effect=sqlite3.OperationalError('synthetic')):
            with self.assertRaises(sqlite3.OperationalError):
                await runtime.purchase.fulfill(101,reference)
        self.assertEqual(runtime.rows('orders')[0]['provider_order_id'],'42')
        self.assertEqual(runtime.rows('purchase_jobs')[0]['state'],'review')
        request=replace(self.request(),external_id=runtime.fixture.second.products.return_value[0].external_id,
            maximum_cost=runtime.fixture.second.products.return_value[0].cost,idempotency_key='checkout:'+reference)
        client.pause=0
        result=await client.recover(request,'42')
        runtime.handlers.orders._complete_paid_checkout(101,reference,result)
        await runtime.drain()
        self.assertEqual([r.method for r in self.calls],['POST','GET'])
        self.assertEqual(runtime.rows('purchase_jobs')[0]['delivery_state'],'sent')

    async def test_simulated_payment_cannot_authorize_a_live_supplier_client(self):
        runtime,client=self.fixture()
        _,reference=await self.open(runtime)
        await self.authorize(runtime,reference)
        live=BitePurchase('synthetic-key-not-a-real-credential',enabled=True,contract_approved=True)
        with patch.object(live,'fulfill',new=AsyncMock()) as commercial:
            runtime.purchase.adapters['bite_store']=live
            with self.assertRaises(FinancialOperationsDisabled):
                await runtime.purchase.fulfill(101,reference)
            commercial.assert_not_awaited()
        self.assertEqual(runtime.sent,[])

    async def test_documented_balance_get_never_interprets_unknown_fields_as_spendable_usd(self):
        self.assertEqual(await self.client().balance_document(),{})
        self.assertEqual([(r.method,r.url.path) for r in self.calls],[('GET','/v1/balance')])

    async def test_failed_balance_get_does_not_fall_back_to_zero_or_invent_funds(self):
        for code in (401,429,502):
            self.mode=code
            with self.subTest(code=code),self.assertRaises(PurchaseUncertain):
                await self.client().balance_document()
        self.assertEqual(len(self.calls),3)
        self.assertTrue(all(r.method=='GET' for r in self.calls))

    async def test_full_decimal_cost_is_preserved_without_rounding_the_supplier_response(self):
        self.response_amount=Decimal('2.000123')
        request=replace(self.request(),maximum_cost=Money(self.response_amount,'USD'))
        result=await self.client().fulfill(request)
        self.assertEqual(result.status,'completed')
        self.response_amount+=Decimal('0.000001')
        with self.assertRaises(PurchaseUncertain) as error:
            await self.client().fulfill(request)
        self.assertEqual(error.exception.order_id,'42')

    async def test_authentication_missing_product_and_stock_rejections_are_persisted_once(self):
        for code,reason in ((401,'supplier_authentication_failed'),(404,'supplier_product_unavailable'),
                (409,'supplier_stock_insufficient')):
            with self.subTest(code=code):
                runtime,client=self.fixture()
                _,reference=await self.open(runtime)
                await self.authorize(runtime,reference)
                before=len(self.calls)
                self.mode=code
                await runtime.drain()
                self.restart(runtime,client)
                await runtime.drain()
                self.assertEqual(len(self.calls),before+1)
                self.assertEqual(self.reason(runtime,reference).count(reason),1)
                self.assertEqual(runtime.rows('purchase_jobs')[0]['state'],'review')
                self.assertEqual(runtime.sent,[])
                self.assertEqual(runtime.rows('wallet_movements'),[])

    async def test_price_changed_since_payment_is_held_before_supplier_post(self):
        runtime,client=self.fixture()
        _,reference=await self.open(runtime)
        await self.authorize(runtime,reference)
        runtime.fixture.second.products.return_value=tuple(replace(p,cost=Money(Decimal('8.01'),'USD'))
            for p in runtime.fixture.second.products.return_value)
        await runtime.drain()
        self.assertEqual(self.calls,[])
        self.assertEqual(runtime.sent,[])
        self.assertEqual(runtime.rows('purchase_jobs')[0]['state'],'review')

    async def test_cost_changed_in_purchase_response_retains_id_without_delivering_or_rebuying(self):
        runtime,client=self.fixture()
        _,reference=await self.open(runtime)
        await self.authorize(runtime,reference)
        self.response_amount=Decimal('8.01')
        await runtime.drain()
        self.restart(runtime,client)
        await runtime.drain()
        self.assertEqual(len(self.calls),1)
        self.assertEqual(runtime.rows('orders')[0]['provider_order_id'],'42')
        self.assertEqual(runtime.rows('purchase_jobs')[0]['state'],'review')
        self.assertEqual(runtime.sent,[])

    async def test_concurrent_dispatches_cannot_purchase_the_same_paid_order_twice(self):
        runtime,client=self.fixture()
        _,reference=await self.open(runtime)
        await self.authorize(runtime,reference)
        entered,release=asyncio.Event(),asyncio.Event()
        async def slow(request):
            entered.set()
            await release.wait()
            return self.http(request)
        client.transport=httpx.MockTransport(slow)
        first=asyncio.create_task(runtime.checkout.dispatch_paid(101,reference))
        ready=asyncio.create_task(entered.wait())
        try:
            # Si el despacho falla antes de HTTP, propagar su error, no esperar
            # un evento imposible ni ocultarlo aumentando timeouts.
            await asyncio.wait((first,ready),return_when=asyncio.FIRST_COMPLETED)
            if not entered.is_set():
                await first
                self.fail('Supplier request was never entered')
            await runtime.checkout.dispatch_paid(101,reference)
        finally:
            release.set()
            ready.cancel()
            await asyncio.gather(ready,return_exceptions=True)
            await first
        self.assertEqual(len(self.calls),1)
        self.assertEqual(runtime.telegram_attempts,1)
        self.assertEqual([row[0] for row in runtime.sent],[101])

    async def test_one_supplier_order_cannot_deliver_two_different_products_to_two_buyers(self):
        runtime,client=self.fixture()
        original=runtime.fixture.second.products.return_value[0]
        runtime.fixture.second.products.return_value=(original,replace(original,external_id='88'))
        _,first=await self.open(runtime)
        await self.authorize(runtime,first)
        await runtime.drain()
        other=next(i for i in await runtime.catalog() if i.provider_id=='bite_store' and i.product.external_id=='88')
        update=await runtime.fixture.open(other,user_id=202)
        await runtime.quantity('1',user_id=202)
        await runtime.choose(update,'USDT (BEP20)')
        second=runtime.fixture.session(202).attempt_id
        await self.authorize(runtime,second,202)
        # Respuesta contradictoria del proveedor: repite el ID de la compra 1.
        self.forced_order_id=runtime.rows('orders')[0]['provider_order_id']
        with self.assertRaisesRegex(ValueError,'^supplier_reference_conflict$'):
            await runtime.drain()
        self.assertEqual(len(self.calls),2)
        self.assertEqual(len(set(self.supplier_order_ids.values())),2)
        self.assertEqual([row[0] for row in runtime.sent],[101])
        self.assertEqual(self.reason(runtime,second).count('supplier_reference_conflict'),1)
        other_order=next(o for o in runtime.rows('orders') if o['user_id']==202)
        self.assertIsNone(other_order['provider_order_id'])
        self.assertIsNone(runtime.handlers.orders.delivery(202,other_order['id']))
        self.restart(runtime,client)
        await runtime.drain()
        self.assertEqual(len(self.calls),2)

    async def test_equal_order_ids_from_different_providers_remain_independent_at_repository_boundary(self):
        # Verifica solo la frontera normalizada existente de Canboso; no supone
        # una respuesta HTTP, autenticacion o endpoint de recuperacion Canboso.
        runtime,client=self.fixture()
        _,first=await self.open(runtime)
        await self.authorize(runtime,first)
        await runtime.drain()
        update=await runtime.select('canboso',user_id=202)
        await runtime.quantity('1',user_id=202)
        await runtime.choose(update,'USDT (BEP20)')
        second=runtime.fixture.session(202).attempt_id
        await self.authorize(runtime,second,202)
        _,request,claimed=runtime.handlers.orders._prepare_paid_checkout(202,second)
        self.assertTrue(claimed)
        result=canboso_delivery(request,'42',('SYNTHETIC | CANBOSO NORMALIZED BOUNDARY',))
        runtime.handlers.orders._complete_paid_checkout(202,second,result)
        await runtime.drain()
        self.assertEqual(len(self.calls),1)
        self.assertEqual([row[0] for row in runtime.sent],[101,202])
        self.assertTrue(all(o['provider_order_id']=='42' for o in runtime.rows('orders')))

    async def test_wrong_buyer_or_provider_cannot_attach_delivery_to_a_paid_order(self):
        runtime,client=self.fixture()
        _,reference=await self.open(runtime)
        await self.authorize(runtime,reference)
        order,request,claimed=runtime.handlers.orders._prepare_paid_checkout(101,reference)
        result=FulfillmentResult('canboso',request.external_id,'42',1,'completed',('SYNTHETIC',))
        self.assertTrue(claimed)
        with self.assertRaises(ValueError):
            runtime.handlers.orders._complete_paid_checkout(101,reference,result)
        with self.assertRaises(ValueError):
            runtime.handlers.orders._complete_paid_checkout(202,reference,replace(result,provider_id='bite_store'))
        self.assertIsNone(runtime.handlers.orders.delivery(101,order['id']))
        self.assertIsNone(runtime.handlers.orders.delivery(202,order['id']))
        self.assertEqual(self.calls,[])
        self.assertEqual(runtime.sent,[])

    async def test_connected_polling_reconciles_buys_and_delivers_once_without_harness_dispatch(self):
        runtime,client=self.fixture()
        sender=self.connect_existing(runtime)
        _,reference=await self.open(runtime,user=202)
        runtime.state(reference,'finished',ipn=True)
        await runtime.checkout.process_pending()
        self.assertEqual(runtime.attempts.get(202,reference).status,'paid')
        self.assertEqual(len(self.calls),1)
        self.assertEqual(sender.await_count,1)
        self.assertEqual(sender.await_args.args[0],202)
        self.assertIn('SYNTHETIC',sender.await_args.args[1].text)
        self.assertEqual(runtime.rows('purchase_jobs')[0]['delivery_state'],'sent')
        self.assertEqual(runtime.ipn(reference),'duplicate')
        await runtime.checkout.process_pending()
        self.assertEqual(await runtime.checkout.resume_orders(),0)
        self.assertEqual(len(self.calls),1)
        self.assertEqual(sender.await_count,1)
        self.assertEqual(len(runtime.rows('payment_receipts')),1)
        self.assertEqual(runtime.rows('payment_credits'),[])
        self.assertEqual(runtime.rows('wallet_movements'),[])

    async def test_connected_wallet_uses_one_existing_debit_and_delivery(self):
        runtime,client=self.fixture()
        sender=self.connect_existing(runtime)
        runtime.seed_wallet(101,Decimal('50'))
        update,_=await self.open(runtime,method='Wallet')
        await runtime.click(update,'walletpay')
        balance=runtime.wallet.available(101).amount
        await runtime.click(update,'walletpay')
        await runtime.checkout.resume_orders()
        self.assertEqual(runtime.wallet.available(101).amount,balance)
        self.assertEqual(len(self.calls),1)
        self.assertEqual(sender.await_count,1)
        self.assertEqual(sender.await_args.args[0],101)
        self.assertEqual(len(runtime.rows('payment_receipts')),1)
        self.assertEqual(len([m for m in runtime.rows('wallet_movements') if m['kind']=='debit']),1)

    async def test_connected_partial_and_insufficient_wallet_payments_do_not_purchase(self):
        runtime,client=self.fixture()
        sender=self.connect_existing(runtime)
        _,reference=await self.open(runtime)
        runtime.state(reference,'partially_paid',ipn=True)
        await runtime.checkout.process_pending()
        self.assertNotEqual(runtime.attempts.get(101,reference).status,'paid')
        update,_=await self.open(runtime,method='Wallet',user=202)
        await runtime.click(update,'walletpay')
        await runtime.checkout.resume_orders()
        self.assertEqual(self.calls,[])
        sender.assert_not_awaited()
        self.assertEqual(runtime.rows('payment_receipts'),[])
        self.assertEqual(runtime.rows('wallet_movements'),[])

    async def test_connected_restart_resumes_paid_job_with_one_purchase(self):
        runtime,client=self.fixture()
        sender=self.connect_existing(runtime)
        _,reference=await self.open(runtime)
        await self.authorize(runtime,reference)
        self.assertEqual(self.calls,[])
        self.restart(runtime,client)
        self.connect_existing(runtime,sender)
        await asyncio.gather(runtime.checkout.resume_orders(),runtime.checkout.resume_orders())
        self.assertEqual(len(self.calls),1)
        self.assertEqual(sender.await_count,1)
        self.assertEqual(runtime.rows('purchase_jobs')[0]['delivery_state'],'sent')

    async def test_connected_stock_or_price_change_is_held_before_post(self):
        for change in ({'stock':Decimal(0),'available':False},{'cost':Money(Decimal('8.01'),'USD')}):
            with self.subTest(change=change):
                runtime,client=self.fixture()
                sender=self.connect_existing(runtime)
                _,reference=await self.open(runtime)
                await self.authorize(runtime,reference)
                runtime.fixture.second.products.return_value=tuple(replace(p,**change)
                    for p in runtime.fixture.second.products.return_value)
                await runtime.checkout.resume_orders()
                self.assertEqual(runtime.rows('purchase_jobs')[0]['state'],'review')
                self.assertEqual(self.calls,[])
                sender.assert_not_awaited()

    async def test_connected_recovery_uses_stored_id_and_original_buyer_without_second_post(self):
        runtime,client=self.fixture()
        sender=self.connect_existing(runtime)
        _,reference=await self.open(runtime,user=202)
        await self.authorize(runtime,reference,202)
        self.mode='incomplete'
        await runtime.checkout.resume_orders()
        sender.assert_not_awaited()
        self.assertEqual(runtime.rows('orders')[0]['provider_order_id'],'42')
        self.restart(runtime,client)
        self.connect_existing(runtime,sender)
        self.assertEqual(await runtime.checkout.resume_orders(),0)
        with self.assertRaises(ValueError):
            await runtime.checkout.recover_purchase(101,reference)
        self.assertEqual(len(self.calls),1)
        self.mode='delivered'
        client.pause=0
        self.assertTrue(await runtime.checkout.recover_purchase(202,reference))
        self.assertEqual([r.method for r in self.calls],['POST','GET'])
        self.assertEqual(sender.await_count,1)
        self.assertEqual(sender.await_args.args[0],202)
        await runtime.checkout.resume_orders()
        self.assertEqual(sender.await_count,1)
        self.assertEqual(runtime.rows('purchase_jobs')[0]['delivery_state'],'sent')

    async def test_connected_unknown_purchase_and_uncertain_delivery_never_repeat(self):
        runtime,client=self.fixture()
        sender=self.connect_existing(runtime)
        _,reference=await self.open(runtime)
        await self.authorize(runtime,reference)
        self.mode='timeout'
        await runtime.checkout.resume_orders()
        self.restart(runtime,client)
        self.connect_existing(runtime,sender)
        await runtime.checkout.resume_orders()
        with self.assertRaises(ValueError):
            await runtime.checkout.recover_purchase(101,reference)
        self.assertEqual(len(self.calls),1)
        sender.assert_not_awaited()
        self.mode='delivered'
        update,second=await self.open(runtime,user=202)
        await self.authorize(runtime,second,202)
        sender.side_effect=TimeoutError('synthetic-private-delivery-uncertain')
        await runtime.checkout.resume_orders()
        self.restart(runtime,client)
        self.connect_existing(runtime,sender)
        await runtime.checkout.resume_orders()
        self.assertEqual(len(self.calls),2)
        self.assertEqual(sender.await_count,1)
        second_job=next(j for j in runtime.rows('purchase_jobs') if j['attempt_id']==second)
        self.assertEqual(second_job['delivery_state'],'review')

    async def test_connected_ports_reject_other_database_or_external_dispatch(self):
        first,client=self.fixture()
        second,_=self.fixture()
        self.connect_existing(first)
        first.checkout.delivery=second.output
        with self.assertRaises(FinancialOperationsDisabled):
            await first.checkout.resume_orders()
        external=AsyncMock()
        ambiguous=CheckoutIntegration(database=first.database,wallet=first.checkout.wallet,nowpayments=first.nowpayments,
            scope=first._checkout_scope,purchase=first.purchase,delivery=first.output,preflight=first._preflight,
            dispatch=external,simulation=True)
        with self.assertRaises(FinancialOperationsDisabled):
            await ambiguous.resume_orders()
        external.assert_not_awaited()
        self.assertEqual(self.calls,[])

    async def test_connected_missing_canboso_contract_never_falls_back_to_bite(self):
        runtime,client=self.fixture()
        sender=self.connect_existing(runtime)
        runtime.purchase.adapters.pop('canboso')
        update=await runtime.select('canboso')
        await runtime.quantity('1')
        await runtime.choose(update,'USDT (BEP20)')
        reference=runtime.fixture.session(101).attempt_id
        await self.authorize(runtime,reference)
        await runtime.checkout.resume_orders()
        self.assertEqual(runtime.rows('purchase_jobs')[0]['state'],'review')
        self.assertEqual(self.calls,[])
        sender.assert_not_awaited()
        with self.assertRaises(ValueError):
            await runtime.checkout.recover_purchase(101,reference)

    async def test_connected_simulation_cannot_invoke_a_live_bite_purchase_client(self):
        runtime,client=self.fixture()
        sender=self.connect_existing(runtime)
        _,reference=await self.open(runtime)
        await self.authorize(runtime,reference)
        live=BitePurchase('synthetic-key-never-used',enabled=True,contract_approved=True)
        with patch.object(live,'fulfill',new=AsyncMock()) as commercial:
            runtime.purchase.adapters['bite_store']=live
            with self.assertRaises(FinancialOperationsDisabled):
                await runtime.checkout.resume_orders()
            commercial.assert_not_awaited()
        sender.assert_not_awaited()
        self.assertEqual(self.calls,[])
        self.assertEqual(runtime.rows('purchase_jobs')[0]['state'],'review')


class BiteAvailableBalanceTests(unittest.IsolatedAsyncioTestCase):
    """Solo GET de saldo con transportes falsos; sin SQLite ni compras."""

    def setUp(self):
        self.balance_calls=[]
        for target in ('socket.getaddrinfo','socket.create_connection','socket.socket.connect','socket.socket.connect_ex'):
            patcher=patch(target,side_effect=AssertionError('No real network'))
            guard=patcher.start()
            self.addCleanup(patcher.stop)
            self.addCleanup(guard.assert_not_called)

    def balance_client(self,body,status=200):
        def get(request):
            self.assertEqual((request.method,request.url.path),('GET','/v1/balance'))
            self.assertEqual(request.url.host,'reseller.bite-store.com')
            self.balance_calls.append(request.method)
            if status=='timeout':
                raise httpx.ReadTimeout('synthetic',request=request)
            return httpx.Response(status,content=body.encode())
        return BitePurchase('synthetic-balance-key',enabled=True,contract_approved=True,testing=True,
            transport=httpx.MockTransport(get))

    async def test_zero_balance_is_verified_usd_even_when_points_are_positive(self):
        for points in (0,10000):
            client=self.balance_client('{"balance":0,"points":'+str(points)+',"currency":"USD","pointsPerDollar":10}')
            result=await client.available_balance()
            self.assertIsNotNone(result)
            self.assertEqual(result,Money(Decimal('0'),'USD'))

    async def test_positive_decimal_balance_preserves_precision_without_adding_points(self):
        client=self.balance_client('{"balance":12.345678,"points":10000,"currency":"USD","pointsPerDollar":10}')
        result=await client.available_balance()
        self.assertEqual(result,Money(Decimal('12.345678'),'USD'))
        self.assertIs(type(result.amount),Decimal)
        self.assertEqual(self.balance_calls,['GET'])

    async def test_missing_monetary_fields_wrong_currency_or_invalid_balance_are_unknown(self):
        for body in ('{}','{"points":100,"currency":"USD","pointsPerDollar":10}',
                '{"balance":50}','{"balance":50,"currency":"EUR"}',
                '{"balance":-1,"currency":"USD"}','{"balance":true,"currency":"USD"}',
                '{"balance":"50","currency":"USD"}','{"balance":null,"currency":"USD"}',
                '{"balance":{},"currency":"USD"}','{"balance":0.1234567,"currency":"USD"}',
                '{"balance":1000000000000,"currency":"USD"}'):
            with self.subTest(body=body):
                self.assertIsNone(await self.balance_client(body).available_balance())
        self.assertTrue(all(method=='GET' for method in self.balance_calls))

    async def test_http_timeout_invalid_json_and_duplicate_fields_never_return_funds(self):
        for body,status in (('{}',401),('{}',429),('{}',502),('{}','timeout'),('not-json',200),
                ('{"balance":NaN,"currency":"USD"}',200),
                ('{"balance":1,"balance":2,"currency":"USD"}',200),('[]',200)):
            with self.subTest(status=status,body=body),self.assertRaises(PurchaseUncertain):
                await self.balance_client(body,status).available_balance()
        self.assertTrue(all(method=='GET' for method in self.balance_calls))

    def balance_orders(self):
        return SimpleNamespace(_supplier_quote=Mock(return_value={'currency':'USD','unit_cost':'2','quantity':1}),
            _wait_supplier_topup=Mock(return_value=True),stars=None)

    async def test_coordinator_waits_for_zero_then_accepts_verified_funds_after_topup(self):
        from jv_supply.fulfillment import supplier_balance_ready
        orders=self.balance_orders()
        args=(orders,101,'a'*32)
        zero=self.balance_client('{"balance":0,"points":1000,"currency":"USD","pointsPerDollar":10}')
        self.assertIsNone(await supplier_balance_ready(*args,zero,waiting=True,admin_ids=frozenset((999,)),now=100))
        self.assertEqual(orders._wait_supplier_topup.call_args.args[2],Money(Decimal(0),'USD'))
        self.assertEqual(orders._wait_supplier_topup.call_args.args[3],'insufficient_balance')
        orders._wait_supplier_topup.reset_mock()
        funded=self.balance_client('{"balance":2,"points":0,"currency":"USD","pointsPerDollar":10}')
        result=await supplier_balance_ready(*args,funded,waiting=True,admin_ids=frozenset((999,)),now=101)
        self.assertEqual(result,Money(Decimal('2'),'USD'))
        orders._wait_supplier_topup.assert_not_called()
        self.assertEqual(self.balance_calls,['GET','GET'])

    async def test_coordinator_keeps_unknown_balance_distinct_from_verified_zero(self):
        from jv_supply.fulfillment import supplier_balance_ready
        orders=self.balance_orders()
        client=self.balance_client('{"points":100000,"currency":"USD","pointsPerDollar":10}')
        self.assertIsNone(await supplier_balance_ready(orders,101,'a'*32,client,waiting=True,admin_ids=frozenset((999,)),now=100))
        self.assertIsNone(orders._wait_supplier_topup.call_args.args[2])
        self.assertEqual(orders._wait_supplier_topup.call_args.args[3],'balance_unknown')
        self.assertEqual(self.balance_calls,['GET'])

    async def test_reading_balance_does_not_bypass_existing_disabled_adapter(self):
        client=self.balance_client('{"balance":10,"points":0,"currency":"USD","pointsPerDollar":10}')
        client.enabled=False
        with self.assertRaises(FinancialOperationsDisabled):
            await client.available_balance()
        self.assertEqual(self.balance_calls,[])
