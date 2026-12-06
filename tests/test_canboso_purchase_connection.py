"""Solo el contrato GET de Canboso verificado; ningun POST o modelo inventado."""

import copy
from contextlib import closing
from dataclasses import replace
from decimal import Decimal
import json
import sqlite3
import unittest
from unittest.mock import AsyncMock, Mock, patch

import httpx

from jv_supply.fulfillment import FulfillmentRequest
from jv_supply.money import Money
from jv_supply.providers.base import ProviderError, ProviderRateLimited
from jv_supply.providers.canboso import CanbosoProvider, CanbosoPreflightError, PRODUCTS_URL
from tests.test_canboso import FAKE_KEY, envelope, product_payload


class CanbosoPurchaseConnectionTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        for name in ('socket.getaddrinfo','socket.create_connection','socket.socket.connect',
                'socket.socket.connect_ex','sqlite3.connect'):
            guard=patch(name,side_effect=AssertionError('Network and databases forbidden'))
            mock=guard.start()
            self.addCleanup(guard.stop)
            self.addCleanup(mock.assert_not_called)
        self.payload=envelope()
        self.payload['products'][0]['purchaseRequirements']={}
        self.body=None
        self.status=200
        self.fault=None
        self.requests=[]
        self.client=httpx.AsyncClient(transport=httpx.MockTransport(self.http),trust_env=False)
        self.addAsyncCleanup(self.client.aclose)
        self.provider=CanbosoProvider(FAKE_KEY,client=self.client)

    def http(self,request):
        self.requests.append(request)
        self.assertEqual(request.method,'GET')
        self.assertEqual(str(request.url.copy_with(query=None)),PRODUCTS_URL)
        self.assertEqual(dict(request.url.params),{'key':FAKE_KEY})
        self.assertNotIn('x-api-key',request.headers)
        self.assertNotIn('authorization',request.headers)
        if self.fault=='timeout':
            raise httpx.ReadTimeout('synthetic-timeout',request=request)
        if self.fault=='connection':
            raise httpx.ConnectError('synthetic-connection',request=request)
        return httpx.Response(self.status,content=self.body if self.body is not None else json.dumps(self.payload).encode(),
            headers={'Retry-After':'180'} if self.status==429 else {})

    def request(self,**changes):
        return replace(FulfillmentRequest('canboso','original-123',1,'checkout:'+'a'*32,
            Money(Decimal('10000'),'VND'),'account'),**changes)

    async def rejected(self,code,request=None):
        with self.assertRaises(CanbosoPreflightError) as error:
            await self.provider.preflight_purchase(self.request() if request is None else request)
        self.assertEqual(error.exception.code,code)
        self.assertNotIn(FAKE_KEY,str(error.exception))

    async def test_fresh_authenticated_stock_and_cost_are_checked_without_purchase(self):
        product=await self.provider.preflight_purchase(self.request())
        self.assertEqual(product.external_id,'original-123')
        self.assertEqual(product.cost,Money(Decimal('10000'),'VND'))
        self.assertEqual(product.stock,Decimal(3))
        self.assertIs(product.market_current,True)
        self.assertEqual(len(self.requests),1)
        self.assertFalse(hasattr(self.provider,'purchase'))
        self.assertFalse(hasattr(self.provider,'fulfill'))

    async def test_each_preflight_reads_again_instead_of_trusting_cached_stock(self):
        await self.provider.preflight_purchase(self.request())
        self.payload['products'][0]['availability']['available']=0
        await self.rejected('stock_insufficient')
        self.assertEqual(len(self.requests),2)

    async def test_missing_product_is_retained_without_assuming_zero_stock(self):
        self.payload['products']=[]
        await self.rejected('product_unavailable')

    async def test_unknown_and_insufficient_stock_have_distinct_reasons(self):
        for stock,code in ((None,'stock_unverified'),(0,'stock_insufficient')):
            with self.subTest(stock=stock):
                self.payload['products'][0]['availability']['available']=stock
                await self.rejected(code)

    async def test_changed_cost_or_currency_cannot_pass_preflight(self):
        for price in ({'amount':10001,'currency':'VND'},{'amount':10000,'currency':'USD'}):
            with self.subTest(price=price):
                self.payload['products'][0]['price']=price
                await self.rejected('cost_changed')

    async def test_six_decimal_cost_is_compared_exactly_without_rounding(self):
        self.body=json.dumps(self.payload).replace('"amount": 10000','"amount": 10000.123456').encode()
        request=self.request(maximum_cost=Money(Decimal('10000.123456'),'VND'))
        product=await self.provider.preflight_purchase(request)
        self.assertEqual(product.cost.amount,Decimal('10000.123456'))
        await self.rejected('cost_changed',replace(request,maximum_cost=Money(Decimal('10000.123455'),'VND')))

    async def test_duplicate_product_id_is_ambiguous_even_when_other_copy_is_invalid(self):
        other=copy.deepcopy(self.payload['products'][0])
        other['price']['amount']='unverified'
        self.payload['products'].append(other)
        await self.rejected('catalog_ambiguous')

    async def test_preflight_does_not_change_historical_catalog_filtering(self):
        self.payload['products'].append(copy.deepcopy(self.payload['products'][0]))
        self.assertEqual(len(await self.provider.products()),1)
        await self.rejected('catalog_ambiguous')

    async def test_duplicate_json_fields_are_rejected_without_last_value_winning(self):
        self.body=json.dumps(self.payload).replace('"amount": 10000','"amount": 10001, "amount": 10000').encode()
        await self.rejected('catalog_invalid')

    async def test_unverified_customer_requirements_and_other_product_types_are_held(self):
        for product_type,requirements in (('account',{'example':'Customer data required'}),
                ('slot',{}),('upgrade_account',{})):
            with self.subTest(product_type=product_type):
                self.payload['products'][0].update(productType=product_type,purchaseRequirements=requirements)
                await self.rejected('requirements_unverified')

    async def test_invalid_context_never_reaches_http(self):
        for change in ({'provider_id':'bite_store'},{'quantity':True},{'quantity':0},
                {'external_id':'bad\nidentifier'},{'maximum_cost':Money(Decimal(0),'VND')}):
            with self.subTest(change=change):
                await self.rejected('invalid_context',self.request(**change))
        self.assertEqual(self.requests,[])

    async def test_multiple_units_do_not_assume_an_unverified_purchase_quote(self):
        await self.rejected('quantity_quote_unverified',self.request(quantity=2,
            maximum_cost=Money(Decimal('20000'),'VND')))
        self.assertEqual(self.requests,[])

    async def test_authentication_and_server_failures_are_sanitized_without_retry(self):
        for status in (401,403,500,502):
            self.status=status
            before=len(self.requests)
            with self.subTest(status=status),self.assertRaises(ProviderError) as error:
                await self.provider.preflight_purchase(self.request())
            self.assertEqual(len(self.requests),before+1)
            self.assertNotIn(FAKE_KEY,str(error.exception))

    async def test_rate_limit_preserves_retry_after_without_retrying_the_request(self):
        self.status=429
        with self.assertRaises(ProviderRateLimited) as error:
            await self.provider.preflight_purchase(self.request())
        self.assertEqual(error.exception.retry_after,180)
        self.assertEqual(len(self.requests),1)

    async def test_timeouts_and_connection_errors_never_trigger_purchase_or_retry(self):
        for fault in ('timeout','connection'):
            self.fault=fault
            before=len(self.requests)
            with self.subTest(fault=fault),self.assertRaises(ProviderError):
                await self.provider.preflight_purchase(self.request())
            self.assertEqual(len(self.requests),before+1)

    async def test_invalid_envelope_or_product_cannot_pass_preflight(self):
        for payload in ({'success':False,'error':FAKE_KEY},{'success':True,'products':None},[],
                envelope([dict(product_payload(),price={'amount':'10000','currency':'VND'})])):
            self.payload=payload
            with self.subTest(payload_type=type(payload).__name__):
                await self.rejected('catalog_invalid')

    async def test_wallet_currency_does_not_replace_the_product_currency(self):
        self.payload['walletCurrency']='USD'
        product=await self.provider.preflight_purchase(self.request())
        self.assertEqual(product.cost.currency,'VND')
        await self.rejected('cost_changed',self.request(maximum_cost=Money(Decimal('10000'),'USD')))


class CanbosoResponseContractTests(unittest.IsolatedAsyncioTestCase):
    """Campos aportados por el propietario; sin enums ni historial supuestos."""
    def setUp(self):
        for name in ('socket.getaddrinfo','socket.create_connection','socket.socket.connect','socket.socket.connect_ex','sqlite3.connect'):
            patcher=patch(name,side_effect=AssertionError('No network or database'))
            guard=patcher.start()
            self.addCleanup(patcher.stop)
            self.addCleanup(guard.assert_not_called)

    def request(self):
        return FulfillmentRequest('canboso','original-123',1,'checkout:'+'a'*32,Money(Decimal('10000'),'VND'),'account')

    def payload(self):
        return {'success':True,'lang':'en','order':{
            'orderCode':'SYNTHETIC-ORDER-123','status':'fixture-unverified-status','productId':'original-123',
            'productName':'Synthetic','productType':'account','quantity':1,'bonusQuantity':0,'finalQuantity':1,
            'fulfillmentStatus':'fixture-unverified-fulfillment','autoCompleted':True},
            'payment':{'amount':Decimal('10000'),'amountText':'fixture VND','originalAmount':Decimal('10000'),
                'originalAmountText':'fixture VND','discountPercent':Decimal('0'),'discountAmount':Decimal('0'),
                'discountAmountText':'fixture VND','currency':'VND','balance':Decimal('0'),'balanceText':'fixture VND'},
            'delivery':{'accounts':[{'user':'SYNTHETIC-PRIVATE-USER','password':'SYNTHETIC-PRIVATE-PASSWORD',
                'verifyEmail':None,'expiryText':None,'otherInfo':'original synthetic content'}]}}

    async def test_normalization_preserves_reference_cost_currency_states_and_confidential_accounts(self):
        from jv_supply.providers.canboso import parse_purchase_response
        payload=self.payload()
        result=parse_purchase_response(payload,self.request())
        self.assertEqual(result.provider_id,'canboso')
        self.assertEqual(result.provider_order_id,payload['order']['orderCode'])
        self.assertEqual(result.provider_evidence,payload|{})
        self.assertEqual(result.provider_evidence['payment']['currency'],'VND')
        self.assertEqual(result.provider_evidence['payment']['amount'],Decimal('10000'))
        self.assertNotIn('SYNTHETIC-PRIVATE',repr(result))
        self.assertEqual(result.units,())

    async def test_success_auto_completed_and_accounts_do_not_bypass_unknown_terminal_states(self):
        from jv_supply.providers.canboso import parse_purchase_response
        result=parse_purchase_response(self.payload(),self.request())
        self.assertEqual(result.status,'processing')
        self.assertEqual(result.units,())

    async def test_no_conversion_from_vnd_to_usd_or_acceptance_of_changed_cost(self):
        from jv_supply.providers.canboso import parse_purchase_response,CanbosoPurchaseUncertain
        for cost in (Money(Decimal('10000'),'USD'),Money(Decimal('9999'),'VND')):
            with self.assertRaises(CanbosoPurchaseUncertain) as error:
                parse_purchase_response(self.payload(),replace(self.request(),maximum_cost=cost))
            self.assertEqual(error.exception.order_id,'SYNTHETIC-ORDER-123')
            self.assertNotIn('SYNTHETIC-PRIVATE',str(error.exception))

    async def test_wrong_product_provider_quantity_and_delivery_type_never_deliver(self):
        from jv_supply.providers.canboso import parse_purchase_response,CanbosoPurchaseUncertain
        for changes in ({'provider_id':'bite_store'},{'external_id':'another-product'},{'quantity':2},{'delivery_format':'slot'}):
            with self.subTest(changes=changes),self.assertRaises(CanbosoPurchaseUncertain):
                parse_purchase_response(self.payload(),replace(self.request(),**changes))

    async def test_missing_required_payment_and_order_fields_are_rejected_without_secret_errors(self):
        from jv_supply.providers.canboso import parse_purchase_response,CanbosoPurchaseUncertain
        for group,fields in (('order',('orderCode','status','productName','productType','quantity','bonusQuantity','finalQuantity')),
                ('payment',('amount','amountText','originalAmount','originalAmountText','discountPercent','discountAmount',
                    'discountAmountText','currency','balance','balanceText'))):
            for name in fields:
                payload=self.payload()
                payload[group].pop(name)
                with self.subTest(group=group,name=name),self.assertRaises(CanbosoPurchaseUncertain):
                    parse_purchase_response(payload,self.request())

    async def test_decimal_cost_is_exact_and_optional_delivery_does_not_mean_completed(self):
        from jv_supply.providers.canboso import parse_purchase_response
        payload=self.payload()
        payload['payment']['amount']=Decimal('10000.123456')
        payload.pop('delivery')
        result=parse_purchase_response(payload,replace(self.request(),maximum_cost=Money(Decimal('10000.123456'),'VND')))
        self.assertEqual(result.provider_evidence['payment']['amount'],Decimal('10000.123456'))
        self.assertIsNone(result.provider_evidence['delivery'])
        self.assertEqual(result.status,'processing')

    async def test_invalid_credentials_types_do_not_become_deliverable(self):
        from jv_supply.providers.canboso import parse_purchase_response,CanbosoPurchaseUncertain
        for name,value in (('user',None),('password',''),('verifyEmail',True),('expiryText',123),('otherInfo',{})):
            payload=self.payload()
            payload['delivery']['accounts'][0][name]=value
            with self.subTest(field=name),self.assertRaises(CanbosoPurchaseUncertain):
                parse_purchase_response(payload,self.request())

    async def test_balance_and_history_use_only_documented_gets_without_inventing_response_fields(self):
        from jv_supply.providers.canboso import BALANCE_URL,ORDERS_URL
        calls=[]
        def get(request):
            self.assertEqual(request.method,'GET')
            self.assertEqual(dict(request.url.params),{'key':FAKE_KEY})
            url=str(request.url.copy_with(query=None))
            self.assertIn(url,(BALANCE_URL,ORDERS_URL))
            calls.append(url)
            return httpx.Response(200,content=b'{"opaque_fixture":true}')
        async with httpx.AsyncClient(transport=httpx.MockTransport(get),trust_env=False) as client:
            provider=CanbosoProvider(FAKE_KEY,client=client)
            self.assertEqual(await provider.balance_document(),{'opaque_fixture':True})
            self.assertEqual(await provider.orders_document(),{'opaque_fixture':True})
            self.assertFalse(hasattr(provider,'fulfill'))
            self.assertFalse(hasattr(provider,'recover'))
        self.assertEqual(calls,[BALANCE_URL,ORDERS_URL])

    async def test_history_rate_limit_preserves_retry_after_without_retry_or_post(self):
        calls=[]
        def limited(request):
            calls.append(request.method)
            return httpx.Response(429,headers={'Retry-After':'180'})
        async with httpx.AsyncClient(transport=httpx.MockTransport(limited),trust_env=False) as client:
            provider=CanbosoProvider(FAKE_KEY,client=client)
            with self.assertRaises(ProviderRateLimited) as error:
                await provider.orders_document()
        self.assertEqual(error.exception.retry_after,180)
        self.assertEqual(calls,['GET'])

    async def test_uncertain_response_keeps_reference_in_existing_review_coordinator(self):
        from jv_supply.providers.canboso import CanbosoPurchaseUncertain
        from jv_supply.fulfillment import review_supplier_failure
        orders=Mock()
        review_supplier_failure(orders,101,'a'*32,CanbosoPurchaseUncertain('SYNTHETIC-ORDER-123'))
        orders._review_checkout_job.assert_called_once_with(101,'a'*32,reason='supplier_uncertain',provider_order_id='SYNTHETIC-ORDER-123')


class CanbosoNormalizedCoordinatorTests(unittest.IsolatedAsyncioTestCase):
    def _checkout_item(self,runtime,reference):
        # Solo el intento del comprador de ESTE arnes temporal. No ampliar rows().
        runtime.guard()
        with closing(sqlite3.connect(runtime.database.path.resolve().as_uri()+'?mode=ro',
                uri=True,timeout=2)) as connection:
            connection.row_factory=sqlite3.Row
            row=connection.execute('SELECT i.external_id,i.delivery_format,i.unit_cost,i.currency '
                'FROM checkout_items i JOIN payment_attempts a ON a.id=i.attempt_id '
                "WHERE i.attempt_id=? AND a.user_id=101 AND a.purpose='checkout' AND a.status='paid'",
                (reference,)).fetchone()
            self.assertIsNotNone(row)
            return dict(row)

    async def test_normalized_response_preserves_order_code_without_delivery_or_repeat_after_restart(self):
        from types import SimpleNamespace
        from tests.complete_demo_support import CompleteDemo
        from jv_supply.providers.canboso import parse_purchase_response
        runtime=CompleteDemo(enabled=True)
        self.addCleanup(runtime.close)
        from jv_supply.orders import install_canboso_evidence
        install_canboso_evidence(runtime.database)
        calls=[]
        async def supplier(request):
            calls.append(request.idempotency_key)
            payload=CanbosoResponseContractTests.payload(self)
            payload['order'].update(productId=request.external_id,productType=request.delivery_format or 'account',quantity=request.quantity)
            # Moneda del fixture aislado; no es conversion ni cotizacion Canboso.
            payload['payment'].update(amount=request.maximum_cost.amount,originalAmount=request.maximum_cost.amount,
                currency=request.maximum_cost.currency)
            return parse_purchase_response(payload,request)
        runtime.purchase.adapters['canboso']=SimpleNamespace(fulfill=supplier)
        update=await runtime.select('canboso')
        await runtime.quantity('1')
        await runtime.choose(update,'USDT (BEP20)')
        reference=runtime.fixture.session(101).attempt_id
        runtime.state(reference,'finished',ipn=True)
        self.assertEqual((await runtime.check(101,reference)).status,'paid')
        await runtime.drain()
        self.assertEqual(runtime.rows('orders')[0]['provider_order_id'],'SYNTHETIC-ORDER-123')
        self.assertEqual(runtime.rows('purchase_jobs')[0]['state'],'review')
        self.assertEqual(runtime.sent,[])
        runtime.restart()
        await runtime.drain()
        self.assertEqual(calls,['checkout:'+reference])
        self.assertEqual(runtime.supplier_calls,[])
        self.assertEqual(runtime.sent,[])


    async def buyer_runtime(self,*,install=True,fault=False,manual=False,balance='10'):
        from tests.complete_demo_support import CompleteDemo
        from jv_supply.orders import install_canboso_evidence
        from jv_supply.providers.canboso import CanbosoPurchase,ORDERS_URL,PURCHASE_URL
        runtime=CompleteDemo(enabled=True)
        self.addCleanup(runtime.close)
        if install:
            install_canboso_evidence(runtime.database)
        if manual:
            from jv_supply.stars_schema import install_supplier_topups
            install_supplier_topups(runtime.database)
        update=await runtime.select('canboso')
        await runtime.quantity('1')
        await runtime.choose(update,'USDT (BEP20)')
        reference=runtime.fixture.session(101).attempt_id
        runtime.state(reference,'finished',ipn=True)
        self.assertEqual((await runtime.check(101,reference)).status,'paid')
        frozen=self._checkout_item(runtime,reference)
        raw=product_payload()
        raw.update(productId=frozen['external_id'],productType=frozen['delivery_format'] or 'account',purchaseRequirements={})
        raw['price'].update(amount=0,currency=frozen['currency'])
        catalogue=json.dumps(envelope([raw])).replace('"amount": 0','"amount": '+frozen['unit_cost'])
        response=CanbosoResponseContractTests.payload(self)
        response['order'].update(productId=frozen['external_id'],productType=frozen['delivery_format'] or 'account')
        response['payment'].update(amount=0,originalAmount=0,currency=frozen['currency'])
        for name,value in list(response['payment'].items()):
            if isinstance(value,Decimal):
                response['payment'][name]=int(value)
        purchase=json.dumps(response).replace('"amount": 0','"amount": '+frozen['unit_cost']).replace('"originalAmount": 0','"originalAmount": '+frozen['unit_cost'])
        amount_field={'USD':'amountUsd','VND':'amountVnd'}[frozen['currency']]
        history={'success':True,'orders':[{'orderCode':'SYNTHETIC-ORDER-123','productName':'Synthetic','status':None,
            'quantity':1,'payment':{'amountUsd':None,'amountVnd':None},'createdAt':None,'paidAt':None,'deliveredAt':None}]}
        history['orders'][0]['payment'][amount_field]=0
        history=json.dumps(history).replace('"'+amount_field+'": 0','"'+amount_field+'": '+frozen['unit_cost'])
        calls=[]
        def http(request):
            calls.append(request)
            url=str(request.url.copy_with(query=None))
            if request.method=='GET' and url==PRODUCTS_URL:
                return httpx.Response(200,content=catalogue.encode())
            if request.method=='GET' and url==ORDERS_URL:
                return httpx.Response(200,content=history.encode())
            self.assertEqual((request.method,url),('POST',PURCHASE_URL))
            if fault:
                raise httpx.ReadTimeout('synthetic may have purchased',request=request)
            return httpx.Response(200,content=purchase.encode())
        client=CanbosoPurchase(FAKE_KEY,enabled=True,contract_approved=True,testing=True,transport=httpx.MockTransport(http))
        self.addAsyncCleanup(client.aclose)
        client.available_balance=AsyncMock(return_value=Money(Decimal(balance),frozen['currency']))
        runtime.purchase.adapters['canboso']=client
        runtime.purchase.manual_supplier_topup=manual
        return runtime,client,calls,reference

    async def test_canboso_post_and_recovery_use_existing_job_and_preserve_private_evidence(self):
        runtime,client,calls,reference=await self.buyer_runtime()
        await runtime.drain()
        self.assertEqual(runtime.rows('purchase_jobs')[0]['state'],'review')
        self.assertEqual(runtime.rows('orders')[0]['provider_order_id'],'SYNTHETIC-ORDER-123')
        evidence=runtime.rows('order_details')[0]['supplier_evidence']
        self.assertIn('SYNTHETIC-PRIVATE-PASSWORD',evidence)
        self.assertIsNone(runtime.rows('order_details')[0]['delivery_content'])
        self.assertEqual(runtime.sent,[])
        runtime.restart()
        client._submitted.clear()  # Perder memoria NO debe perder la reserva SQLite.
        runtime.purchase.adapters['canboso']=client
        await runtime.drain()
        before=len(calls)
        with self.assertRaises(ValueError):
            await runtime.purchase.recover(202,reference)
        self.assertEqual(len(calls),before)
        await runtime.purchase.recover(101,reference)
        self.assertEqual(runtime.rows('order_details')[0]['supplier_evidence'],evidence)
        self.assertFalse(await runtime.output.deliver(101,reference))
        self.assertEqual(sum(r.method=='POST' for r in calls),1)
        self.assertEqual(runtime.sent,[])

    async def test_timeout_preserves_review_after_restart_without_another_purchase(self):
        runtime,client,calls,reference=await self.buyer_runtime(fault=True)
        await runtime.drain()
        self.assertEqual(runtime.rows('purchase_jobs')[0]['state'],'review')
        runtime.restart()
        client._submitted.clear()
        runtime.purchase.adapters['canboso']=client
        await runtime.drain()
        await runtime.purchase.fulfill(101,reference)
        self.assertEqual(sum(r.method=='POST' for r in calls),1)
        self.assertEqual(runtime.sent,[])

    async def test_zero_funds_waits_and_manual_recheck_can_dispatch_only_once(self):
        runtime,client,calls,reference=await self.buyer_runtime(manual=True,balance='0')
        await runtime.drain()
        with runtime.database.connect() as c:
            row=c.execute('SELECT * FROM supplier_topup_waits').fetchone()
        self.assertEqual(row['reason'],'insufficient_balance')
        self.assertEqual(runtime.rows('purchase_jobs')[0]['state'],'queued')
        self.assertEqual(calls,[])
        client.available_balance.return_value=Money(Decimal('10'),self._checkout_item(runtime,reference)['currency'])
        runtime.handlers.orders.request_supplier_resume(999,frozenset((999,)),reference)
        await runtime.drain()
        await runtime.drain()
        self.assertEqual(sum(r.method=='POST' for r in calls),1)
        self.assertEqual(len(runtime.rows('payment_receipts')),1)
        self.assertEqual(runtime.rows('purchase_jobs')[0]['state'],'review')
        self.assertEqual(runtime.sent,[])

    async def test_missing_evidence_migration_blocks_before_http_or_job_claim(self):
        from jv_supply.db.database import SchemaCompatibilityError
        runtime,client,calls,reference=await self.buyer_runtime(install=False)
        with self.assertRaises(SchemaCompatibilityError):
            await runtime.drain()
        self.assertEqual(runtime.rows('purchase_jobs')[0]['state'],'queued')
        self.assertEqual(runtime.rows('orders'),[])
        self.assertEqual(calls,[])


class CanbosoBuyerAdapterTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        for name in ('socket.getaddrinfo','socket.create_connection','socket.socket.connect','socket.socket.connect_ex','sqlite3.connect'):
            patcher=patch(name,side_effect=AssertionError('No real network/database'))
            guard=patcher.start()
            self.addCleanup(patcher.stop)
            self.addCleanup(guard.assert_not_called)
        self.catalog=envelope()
        self.catalog['products'][0]['purchaseRequirements']={}
        self.response=CanbosoResponseContractTests.payload(self)
        for name,value in list(self.response['payment'].items()):
            if isinstance(value,Decimal):
                self.response['payment'][name]=int(value)
        self.history={'success':True,'orders':[{'orderCode':'SYNTHETIC-ORDER-123','productName':'Synthetic',
            'status':None,'quantity':1,'payment':{'amountVnd':10000,'amountUsd':None},
            'createdAt':None,'paidAt':None,'deliveredAt':'2026-11-06T12:00:00Z'}]}
        self.calls=[]
        self.post_status=200
        self.get_status=200
        self.post_fault=False

    def request(self,**changes):
        return replace(CanbosoResponseContractTests.request(self),**changes)

    def http(self,request):
        from jv_supply.providers.canboso import BALANCE_URL,ORDERS_URL,PURCHASE_URL
        self.calls.append(request)
        url=str(request.url.copy_with(query=None))
        if request.method=='GET':
            self.assertEqual(dict(request.url.params),{'key':FAKE_KEY})
            self.assertIn(url,(PRODUCTS_URL,BALANCE_URL,ORDERS_URL))
            data={PRODUCTS_URL:self.catalog,BALANCE_URL:{'opaque_balance_fixture':True},ORDERS_URL:self.history}[url]
            return httpx.Response(self.get_status,json=data,headers={'Retry-After':'180'} if self.get_status==429 else {})
        self.assertEqual((request.method,url),('POST',PURCHASE_URL))
        self.assertEqual(dict(request.url.params),{})
        self.assertEqual(json.loads(request.content),{'key':FAKE_KEY,'product_id':'original-123','quantity':1})
        if self.post_fault:
            raise httpx.ReadTimeout('synthetic may have purchased',request=request)
        return httpx.Response(self.post_status,json=self.response,headers={'Retry-After':'180'} if self.post_status==429 else {})

    def client(self,funded=True):
        from jv_supply.providers.canboso import CanbosoPurchase
        client=CanbosoPurchase(FAKE_KEY,enabled=True,contract_approved=True,testing=True,transport=httpx.MockTransport(self.http))
        if funded:
            client.available_balance=AsyncMock(return_value=Money(Decimal('20000'),'VND'))
        self.addAsyncCleanup(client.aclose)
        return client

    async def test_purchase_uses_official_post_once_and_preserves_private_processing_response(self):
        from jv_supply.providers.canboso import CanbosoPurchaseUncertain
        client=self.client()
        result=await client.fulfill(self.request())
        self.assertEqual([r.method for r in self.calls],['GET','POST'])
        self.assertEqual(result.provider_order_id,'SYNTHETIC-ORDER-123')
        self.assertEqual(result.status,'processing')
        self.assertEqual(result.units,())
        self.assertEqual(result.provider_evidence['payment']['currency'],'VND')
        self.assertNotIn('SYNTHETIC-PRIVATE',repr(result))
        with self.assertRaises(CanbosoPurchaseUncertain):
            await client.fulfill(self.request())
        self.assertEqual([r.method for r in self.calls],['GET','POST'])

    async def test_default_disable_and_source_mismatch_prevent_all_http(self):
        from jv_supply.providers.canboso import CanbosoPurchase
        from jv_supply.wallet import FinancialOperationsDisabled
        for client in (CanbosoPurchase(FAKE_KEY),CanbosoPurchase(FAKE_KEY,enabled=True,contract_approved=True,transport=httpx.MockTransport(self.http))):
            with self.assertRaises(FinancialOperationsDisabled):
                await client.fulfill(self.request())
        self.assertEqual(self.calls,[])

    async def test_configuration_reuses_existing_key_and_timeout_without_enabling_purchase(self):
        from types import SimpleNamespace
        from jv_supply.providers.canboso import CanbosoPurchase
        client=CanbosoPurchase.from_settings(SimpleNamespace(canboso_api_key=FAKE_KEY,canboso_timeout=9))
        self.assertEqual(client._timeout,9)
        self.assertFalse(client.enabled)
        self.assertIsNone(client._client)
        self.assertNotIn(FAKE_KEY,repr(client))

    async def test_timeout_429_and_server_failure_never_retry_post(self):
        from jv_supply.providers.canboso import CanbosoPurchaseUncertain
        for status,timeout in ((200,True),(429,False),(503,False)):
            self.post_status,self.post_fault=status,timeout
            client=self.client()
            before=len(self.calls)
            with self.assertRaises(CanbosoPurchaseUncertain):
                await client.fulfill(self.request())
            with self.assertRaises(CanbosoPurchaseUncertain):
                await client.fulfill(self.request())
            self.assertEqual([r.method for r in self.calls[before:]],['GET','POST'])

    async def test_rate_limit_pauses_gets_and_does_not_repeat_read_or_post(self):
        client=self.client()
        self.get_status=429
        with self.assertRaises(ProviderRateLimited):
            await client.orders()
        with self.assertRaises(ProviderRateLimited):
            await client.orders()
        self.assertEqual(len(self.calls),1)

    async def test_unknown_balance_is_not_derived_from_purchase_response_or_catalog(self):
        from jv_supply.wallet import FinancialOperationsDisabled
        with self.assertRaises(FinancialOperationsDisabled):
            await self.client(funded=False).fulfill(self.request())
        self.assertEqual([r.method for r in self.calls],['GET','GET'])
        self.assertTrue(self.calls[-1].url.path.endswith('/balance'))

    async def test_zero_verified_funds_and_changed_stock_or_cost_block_post(self):
        from jv_supply.wallet import FinancialOperationsDisabled
        client=self.client()
        client.available_balance.return_value=Money(Decimal(0),'VND')
        with self.assertRaises(FinancialOperationsDisabled):
            await client.fulfill(self.request())
        for field,value in (('available',0),('amount',10001)):
            catalog=envelope()
            catalog['products'][0]['purchaseRequirements']={}
            catalog['products'][0]['availability' if field=='available' else 'price'][field]=value
            self.catalog=catalog
            with self.assertRaises(CanbosoPreflightError):
                await self.client().fulfill(self.request())
        self.assertTrue(all(r.method=='GET' for r in self.calls))

    async def test_upgrade_request_requires_unique_nonempty_identifiers_matching_quantity(self):
        from jv_supply.providers.canboso import build_purchase_request,parse_product
        product=replace(parse_product(self.catalog['products'][0]),product_type='upgrade_account')
        request=self.request(quantity=2,delivery_format='upgrade_account',customer_data={'customer_accounts':['first','second']})
        body=build_purchase_request(FAKE_KEY,request,product)
        self.assertEqual(body['customer_accounts'],['first','second'])
        self.assertNotIn('customer_email',body)
        self.assertNotIn('slot_months',body)
        for accounts in (['first'],['first','first'],['','second'],[None,'second']):
            with self.assertRaises(CanbosoPreflightError):
                build_purchase_request(FAKE_KEY,replace(request,customer_data={'customer_accounts':accounts}),product)
        self.assertEqual(self.calls,[])

    async def test_business_slot_requires_email_one_unit_and_allowed_months(self):
        from jv_supply.providers.canboso import build_purchase_request,parse_product
        product=replace(parse_product(self.catalog['products'][0]),external_id='slot_chatgpt_business',
            product_type='slot',purchase_requirements={'allowedMonths':[1,3]})
        request=self.request(external_id=product.external_id,delivery_format='slot',
            customer_data={'customer_email':'synthetic@example.test','slot_months':3})
        self.assertEqual(build_purchase_request(FAKE_KEY,request,product)['slot_months'],3)
        for changes in ({'quantity':2},{'customer_data':{'customer_email':'bad','slot_months':3}},
                {'customer_data':{'customer_email':'synthetic@example.test','slot_months':2}}):
            with self.assertRaises(CanbosoPreflightError):
                build_purchase_request(FAKE_KEY,replace(request,**changes),product)
        other=replace(product,external_id='another-slot',purchase_requirements={})
        body=build_purchase_request(FAKE_KEY,replace(request,external_id=other.external_id,
            customer_data={'customer_email':'synthetic@example.test'}),other)
        self.assertNotIn('slot_months',body)
        with self.assertRaises(CanbosoPreflightError):
            build_purchase_request(FAKE_KEY,replace(request,external_id=other.external_id),other)

    async def test_history_nullable_fields_do_not_invent_money_or_credentials(self):
        from jv_supply.providers.canboso import parse_order_history
        row={'orderCode':None,'productName':None,'status':None,'quantity':None,'payment':{'amountVnd':None,'amountUsd':None},
            'createdAt':None,'paidAt':None,'deliveredAt':None}
        result=parse_order_history({'success':True,'orders':[row]})
        self.assertEqual(result,(row,))
        with self.assertRaises(ProviderError):
            parse_order_history({'success':True,'orders':[row]*11})

    async def test_history_recovery_uses_only_known_unique_code_and_never_returns_credentials(self):
        client=self.client()
        result=await client.recover(self.request(),'SYNTHETIC-ORDER-123')
        self.assertEqual(result.status,'processing')
        self.assertEqual(result.units,())
        self.assertFalse(result.provider_evidence['credentials_available'])
        self.assertEqual([r.method for r in self.calls],['GET'])

    async def test_missing_duplicate_or_incomplete_history_is_uncertain_not_permission_to_buy(self):
        from jv_supply.providers.canboso import CanbosoPurchaseUncertain
        for rows in ([],self.history['orders']*2,[dict(self.history['orders'][0],quantity=None)],
                [dict(self.history['orders'][0],payment={'amountVnd':None,'amountUsd':None})]):
            self.history={'success':True,'orders':rows}
            with self.assertRaises(CanbosoPurchaseUncertain):
                await self.client().recover(self.request(),'SYNTHETIC-ORDER-123')
        self.assertTrue(all(r.method=='GET' for r in self.calls))

    async def test_nullable_informational_values_remain_null_and_missing_cost_remains_uncertain(self):
        from jv_supply.providers.canboso import CanbosoPurchaseUncertain
        self.response['lang']=None
        self.response['order'].update(status=None,productName=None,productType=None,quantity=None,bonusQuantity=None,
            finalQuantity=None,autoCompleted=None)
        self.response['payment'].update(originalAmount=None,balance=None,discountPercent=None,discountAmount=None,
            amountText=None,originalAmountText=None,discountAmountText=None,balanceText=None)
        result=await self.client().fulfill(self.request())
        self.assertEqual(result.status,'processing')
        self.assertIsNone(result.provider_evidence['order']['quantity'])
        self.assertIsNone(result.provider_evidence['payment']['balance'])
        self.response['payment']['amount']=None
        with self.assertRaises(CanbosoPurchaseUncertain) as error:
            await self.client().fulfill(self.request())
        self.assertEqual(error.exception.order_id,'SYNTHETIC-ORDER-123')
