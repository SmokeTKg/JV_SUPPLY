"""Integración 100% simulada: ningún socket, cuenta, saldo o proveedor comercial."""

import asyncio
from dataclasses import replace
from decimal import Decimal, localcontext
import hashlib
import hmac
import json
import sqlite3
import unittest
from unittest.mock import AsyncMock, patch

import httpx

from jv_supply.bep20 import USDT_BSC_CONTRACT
from jv_supply.fulfillment import DeliveryCoordinator
from jv_supply.money import Money
from jv_supply.nowpayments import (IpnVerifier, NowPaymentsConfig, NowPaymentsError,
    PaymentCreationClient, ReadOnlyNowPayments, canonical_json, parse_json, token_units, IPN_PATH)
from jv_supply.nowpayments_flow import DemoNowPaymentsFlow, IpnApplication
from jv_supply.nowpayments_pricing import FeeEvidence, evaluate_price, compare_product
from jv_supply.payment_verification import ChainReceipt, TokenTransfer
from jv_supply.wallet import FinancialOperationsDisabled
from tests.test_wallet_bep20 import CommerceSupport


SECRET='synthetic-ipn-secret'


class NowPaymentsProtocolTests(unittest.TestCase):
    def test_signature_matches_independent_node_official_algorithm_vector(self):
        body=b'{"payment_id":123,"order_id":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa","payment_status":"waiting","price_amount":0.77,"price_currency":"usd","pay_amount":0.77,"pay_currency":"usdtbsc","pay_address":"0x1111111111111111111111111111111111111111"}'
        signature='bbbe73f6724eec89597a1b8133ea2b7e14388044e7f08565e397a9b227f21b2aaab63394e486aec8126051e1dc2d9b43a0aa4bd4381a8722868c542e60233fe9'
        data,digest=IpnVerifier(SECRET).verify(body,signature)
        self.assertEqual(data['price_amount'],Decimal('0.77'))
        self.assertEqual(len(digest),64)
        with self.assertRaises(NowPaymentsError):
            IpnVerifier(SECRET).verify(body.replace(b'0.77',b'0.78'),signature)

    def test_nested_sort_arrays_unicode_and_decimal_canonicalization(self):
        data=parse_json('{"z":[{"b":1.0,"a":"ñ"}],"a":0.0000001}'.encode())
        self.assertEqual(canonical_json(data),'{'+'"a":1e-7,"z":[{"a":"ñ","b":1}]}')
        for body in (b'{"a":1,"a":2}',b'{"a":NaN}',b'[]'):
            with self.subTest(body=body),self.assertRaises(NowPaymentsError):
                parse_json(body)
        for number in (Decimal('0.770000000000000001'),2**60):
            with self.assertRaises(NowPaymentsError):
                canonical_json({'number':number})

    def test_real_capabilities_are_independently_disabled_and_secrets_hidden(self):
        config=NowPaymentsConfig('synthetic-api-key',SECRET)
        self.assertNotIn(SECRET,repr(config))
        for flag in ('NOWPAYMENTS_REAL_CREATE_ENABLED','NOWPAYMENTS_REAL_CREDIT_ENABLED',
                     'NOWPAYMENTS_REAL_PURCHASE_ENABLED','NOWPAYMENTS_REAL_DELIVERY_ENABLED','NOWPAYMENTS_REAL_OUTGOING_ENABLED'):
            with self.subTest(flag=flag),self.assertRaises(FinancialOperationsDisabled):
                NowPaymentsConfig.from_environment({flag:'true'})
        self.assertFalse(config.real_create or config.real_credit or config.real_purchase or config.real_delivery or config.real_outgoing)

    def test_profit_unknown_costs_and_expired_quote_block_authorization(self):
        self.assertFalse(evaluate_price(Decimal('1'),Decimal('1.30'),FeeEvidence(),now=10,
            minimum_usdt=Decimal('0.01'),quoted_usdt=Decimal('1.30')).allowed)
        evidence=FeeEvidence(*(Decimal('0') for _ in range(5)),Decimal('1'),20)
        self.assertFalse(evaluate_price(Decimal('1'),Decimal('1.30'),evidence,now=20,
            minimum_usdt=Decimal('0.01'),quoted_usdt=Decimal('1.30')).allowed)

    def test_gross_up_ceil_and_wallet_profit_are_distinct_without_changing_prices(self):
        fees=FeeEvidence(Decimal('1'),*(Decimal('0') for _ in range(4)),Decimal('1'),100)
        low=evaluate_price(Decimal('1'),Decimal('1.30'),fees,now=10,minimum_usdt=Decimal('0.01'),quoted_usdt=Decimal('1.30'))
        self.assertFalse(low.allowed)
        self.assertEqual(low.required_usd,Decimal('1.32'))
        wallet=evaluate_price(Decimal('1'),Decimal('1.30'),None,now=10,minimum_usdt=Decimal('0.01'),quoted_usdt=Decimal('1'),method='wallet')
        self.assertTrue(wallet.allowed)
        self.assertEqual(wallet.required_usd,Decimal('1.30'))


class NowPaymentsCurrencyReadTests(unittest.IsolatedAsyncioTestCase):
    """Solo el cliente GET existente, sin SQLite, pagos ni proveedores."""

    async def test_large_full_currency_fallback_is_bounded_and_metadata_only(self):
        calls=[]
        values=[{'code':'asset'+str(index),'enable':True,'logo_url':'private-unused-'+'x'*500} for index in range(350)]
        values.append({'code':'USDTBSC','enable':True,'network':'bsc','unused':'private-unused'})
        def reply(request):
            calls.append(request)
            if request.url.path=='/v1/currencies':
                return httpx.Response(404)
            if request.url.path=='/v1/full-currencies':
                return httpx.Response(200,json={'currencies':values,'unused':'private-unused'})
            return httpx.Response(200,json={'selectedCurrencies':['USDTBSC']})
        client=ReadOnlyNowPayments(NowPaymentsConfig('synthetic-api-key'),simulation=True,
            transport=httpx.MockTransport(reply),sleep=AsyncMock())
        self.assertTrue(await client.available())
        payload=await client._request('GET','/full-currencies')
        self.assertNotIn('private-unused',repr(payload))
        self.assertTrue(all(set(value)<= {'code','enable','network'} for value in payload['currencies']))
        self.assertTrue(all(request.method=='GET' and not request.content for request in calls))

    async def test_larger_catalog_budget_does_not_relax_payment_or_ipn_body_limit(self):
        from jv_supply.nowpayments import MAX_BODY,MAX_CURRENCY_BODY
        client=ReadOnlyNowPayments(NowPaymentsConfig('synthetic-api-key'),simulation=True,
            transport=httpx.MockTransport(lambda request:httpx.Response(200,content=b'x'*(MAX_BODY+1))),sleep=AsyncMock())
        with self.assertRaises(NowPaymentsError) as caught:
            await client.estimate(Decimal('0.77'))
        self.assertEqual(caught.exception.code,'response_too_large')
        with self.assertRaises(NowPaymentsError) as caught:
            parse_json(b'x'*(MAX_BODY+1))
        self.assertEqual(caught.exception.code,'invalid_body')
        with self.assertRaises(NowPaymentsError) as caught:
            oversized=ReadOnlyNowPayments(NowPaymentsConfig('synthetic-api-key'),simulation=True,
                transport=httpx.MockTransport(lambda request:httpx.Response(200,content=b'x'*(MAX_CURRENCY_BODY+1))),sleep=AsyncMock())
            await oversized._request('GET','/full-currencies')
        self.assertEqual(caught.exception.code,'response_too_large')

    async def test_detailed_list_validates_whole_document_network_and_enable(self):
        for body in (b'{"currencies":[{"code":"usdtbsc","enable":true}]',
                     b'{"currencies":[],"currencies":[{"code":"usdtbsc","enable":true}]}',
                     b'{"currencies":[{"code":"usdtbsc","enable":true,"network":"eth"}]}',
                     b'{"currencies":[{"code":"usdtbsc","enable":"true"}]}',
                     b'{"currencies":[{"code":"usdtbsc","enable":true}],"has_more":true}'):
            def reply(request):
                return httpx.Response(404) if request.url.path=='/v1/currencies' else httpx.Response(200,content=body)
            client=ReadOnlyNowPayments(NowPaymentsConfig('synthetic-api-key'),simulation=True,
                transport=httpx.MockTransport(reply),sleep=AsyncMock())
            with self.subTest(body=body),self.assertRaises(NowPaymentsError):
                await client.available()

    async def test_detailed_catalog_root_array_and_other_usdt_networks_remain_distinct(self):
        for code,expected in (('usdtbsc',True),('usdttrc20',False)):
            def reply(request):
                if request.url.path=='/v1/currencies':
                    return httpx.Response(404)
                if request.url.path=='/v1/full-currencies':
                    return httpx.Response(200,json=[{'code':code,'enable':True}])
                return httpx.Response(200,json={'selectedCurrencies':['usdtbsc']})
            client=ReadOnlyNowPayments(NowPaymentsConfig('synthetic-api-key'),simulation=True,
                transport=httpx.MockTransport(reply),sleep=AsyncMock())
            with self.subTest(code=code):
                self.assertIs(await client.available(),expected)


class NowPaymentsQuoteReadTests(unittest.IsolatedAsyncioTestCase):
    async def test_quote_profile_only_reads_variable_minimum_and_exact_decimal_estimate(self):
        calls=[]
        def reply(request):
            calls.append(request)
            if request.url.path=='/v1/min-amount':
                return httpx.Response(200,json={'currency_from':'usdtbsc','currency_to':'usdtbsc','min_amount':'0.0841597'})
            return httpx.Response(200,json={'currency_from':'usd','currency_to':'usdtbsc',
                'amount_from':'0.77','estimated_amount':'0.768460000000000001'})
        client=ReadOnlyNowPayments(NowPaymentsConfig('synthetic-quotes-key'),quotes_only=True,simulation=True,
            transport=httpx.MockTransport(reply),sleep=AsyncMock())
        self.assertEqual(await client.minimum(),Decimal('0.0841597'))
        self.assertEqual(await client.estimate(Decimal('0.77')),Decimal('0.768460000000000001'))
        self.assertEqual(calls[0].url.params['is_fixed_rate'],'false')
        self.assertEqual(calls[1].url.params['currency_to'],'usdtbsc')
        self.assertTrue(all(request.method=='GET' and not request.content for request in calls))

    async def test_real_quote_profile_cannot_create_payments_or_read_financial_status(self):
        from types import SimpleNamespace
        client=ReadOnlyNowPayments(NowPaymentsConfig('synthetic-quotes-key'),quotes_only=True)
        with patch('jv_supply.nowpayments.httpx.AsyncClient',side_effect=AssertionError('No HTTP permitido')) as http:
            for method,path in (('POST','/payment'),('POST','/invoice'),('GET','/payment/123'),
                                ('GET','/currencies'),('GET','/merchant/coins')):
                with self.subTest(method=method,path=path),self.assertRaises(NowPaymentsError) as caught:
                    await client._request(method,path)
                self.assertEqual(caught.exception.code,'endpoint_not_allowed')
            # Ni siquiera usar accidentalmente la subclase de creacion abre POST.
            creator=PaymentCreationClient(NowPaymentsConfig('synthetic-quotes-key'),quotes_only=True)
            attempt=SimpleNamespace(id='a'*32,method='usdt_bep20',status='pending',amount=Money(Decimal('0.77'),'USD'))
            with self.assertRaises(NowPaymentsError) as caught:
                await creator.create(attempt)
            self.assertEqual(caught.exception.code,'endpoint_not_allowed')
            http.assert_not_called()

    async def test_legacy_client_remains_disabled_and_mock_transport_requires_simulation(self):
        client=ReadOnlyNowPayments(NowPaymentsConfig('synthetic-quotes-key'))
        with self.assertRaises(FinancialOperationsDisabled):
            await client.estimate(Decimal('0.77'))
        client=ReadOnlyNowPayments(NowPaymentsConfig('synthetic-quotes-key'),quotes_only=True,
            transport=httpx.MockTransport(lambda request:httpx.Response(200)))
        with self.assertRaises(FinancialOperationsDisabled):
            await client.minimum()


class NowPaymentsFlowTests(CommerceSupport,unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        super().setUp()
        self.flow.handlers.users.register(202,'Otro usuario sintético',None)
        self.http_calls=[]
        self.api_payments={}
        self.override=None
        self.config=NowPaymentsConfig('synthetic-api-key',SECRET)
        self.client=PaymentCreationClient(self.config,simulation=True,transport=httpx.MockTransport(self.http),sleep=AsyncMock())
        self.chain=AsyncMock()
        self.chain.transaction.side_effect=self.chain_receipt
        self.service=DemoNowPaymentsFlow(self.engine,self.client,self.chain,simulation_finance=True)
        self.service.prepare_demo()

    def fees(self,**changes):
        return replace(FeeEvidence(Decimal('0'),Decimal('0'),Decimal('0'),Decimal('0'),Decimal('0'),Decimal('1'),self.now[0]+250),**changes)

    def http(self,request):
        self.http_calls.append(request)
        if self.override:
            result=self.override(request)
            if result is not None:
                return result
        path=request.url.path
        if path=='/v1/currencies':
            return httpx.Response(200,json={'currencies':['usdtbsc']})
        if path=='/v1/merchant/coins':
            return httpx.Response(200,json={'selectedCurrencies':['USDTBSC']})
        if path=='/v1/min-amount':
            return httpx.Response(200,json={'currency_from':'usdtbsc','currency_to':'usdtbsc','min_amount':'0.01'})
        if path=='/v1/estimate':
            return httpx.Response(200,json={'currency_from':'usd','currency_to':'usdtbsc',
                'amount_from':request.url.params['amount'],'estimated_amount':request.url.params['amount']})
        if request.method=='POST' and path=='/v1/payment':
            data=json.loads(request.content)
            pid=str(1000+len(self.api_payments))
            self.api_payments[pid]={'payment_id':pid,'order_id':data['order_id'],'payment_status':'waiting',
                'price_amount':data['price_amount'],'price_currency':'usd','pay_amount':data['price_amount'],
                'pay_currency':'usdtbsc','pay_address':'0x'+format(int(pid),'040x')}
            return httpx.Response(201,json=self.api_payments[pid])
        if path.startswith('/v1/payment/'):
            return httpx.Response(200,json=self.api_payments[path.rsplit('/',1)[1]])
        self.fail('Endpoint no esperado')

    async def attempt(self, *, topup=False, user=101, key='np',provider='canboso'):
        if topup:
            operation=self.wallet.request_topup(user,Decimal('8'),key)
            return self.store.create(user,'usdt_bep20',Money(Decimal('8'),'USD'),'topup',operation['id'],key)
        item=await self.item(provider)
        return self.store.create_checkout(user,'usdt_bep20',item.sale_price,item,1,key)

    async def opened(self, **options):
        attempt=await self.attempt(**options)
        request=await self.service.create_request(attempt.user_id,attempt.id,self.fees())
        self.assertEqual(request['state'],'created')
        return attempt,request

    def finish(self,request,**changes):
        value=self.api_payments[request['payment_id']]
        value.update(payment_status='finished',actually_paid=value['pay_amount'],outcome_amount=value['pay_amount'],
                     outcome_currency='usdtbsc',payin_hash='0x'+format(int(request['payment_id']),'064x'))
        value.update(changes)
        return value

    async def chain_receipt(self,txid):
        value=next(data for data in self.api_payments.values() if data.get('payin_hash')==txid)
        return ChainReceipt(txid,56,True,100,'0x'+'d'*64,'0x'+'d'*64,120,115,1700000001,
            (TokenTransfer(USDT_BSC_CONTRACT,value['pay_address'],token_units(value['pay_amount']),0),))

    def signed(self,data):
        body=json.dumps(data,separators=(',',':')).encode()
        # Estos fixtures llevan cantidades como cadenas. El vector independiente
        # del otro test cubre la serialización numérica del algoritmo oficial.
        signature=hmac.new(SECRET.encode(),json.dumps(data,sort_keys=True,separators=(',',':')).encode(),hashlib.sha512).hexdigest()
        return body,signature

    def assert_no_effects(self):
        for table in ('payment_receipts','payment_credits','wallet_movements','orders','purchase_jobs'):
            self.assertEqual(self.rows(table),[],table)

    async def test_small_010_and_077_api_estimates_keep_decimal_and_do_not_create_payments(self):
        for value in (Decimal('0.10'),Decimal('0.77')):
            self.assertEqual(await self.client.estimate(value),value)
        self.assertTrue(all(request.method=='GET' for request in self.http_calls))
        self.assertEqual(self.rows('nowpayments_requests'),[])
        self.assert_no_effects()

    async def test_small_product_payments_reconcile_using_only_synthetic_prices(self):
        for index,value in enumerate((Decimal('0.10'),Decimal('0.77'))):
            original=await self.item()
            synthetic=replace(original,product=replace(original.product,cost=Money(Decimal('0.05'),'USD')),
                              sale_price=Money(value,'USD'))
            attempt=self.store.create_checkout(101,'usdt_bep20',synthetic.sale_price,synthetic,1,'small'+str(index))
            request=await self.service.create_request(101,attempt.id,self.fees())
            self.finish(request)
            self.assertEqual((await self.service.check(101,attempt.id)).status,'paid')
        self.assertEqual(len(self.rows('purchase_jobs')),2)
        self.assertEqual(self.rows('wallet_movements'),[])

    async def test_missing_costs_and_unprofitable_price_never_issue_post(self):
        attempt=await self.attempt()
        item=await self.item()
        original_price=item.sale_price
        comparison=compare_product(item,FeeEvidence(),now=self.now[0],minimum_usdt=Decimal('0.01'),quoted_usdt=Decimal('8'))
        self.assertEqual(set(comparison),{'wallet','usdt_bep20'})
        self.assertFalse(comparison['usdt_bep20'].allowed)
        self.assertEqual(item.sale_price,original_price)
        for fees in (FeeEvidence(),self.fees(percent=Decimal('99'))):
            with self.subTest(fees=fees),self.assertRaises(NowPaymentsError):
                await self.service.create_request(101,attempt.id,fees)
        self.assertTrue(all(request.method=='GET' for request in self.http_calls))
        self.assert_no_effects()

    async def test_dynamic_minimum_is_fetched_and_not_hardcoded(self):
        attempt=await self.attempt()
        self.override=lambda request:httpx.Response(200,json={'min_amount':'999'}) if request.url.path.endswith('/min-amount') else None
        with self.assertRaises(NowPaymentsError):
            await self.service.create_request(101,attempt.id,self.fees())
        self.override=None
        self.assertEqual((await self.service.create_request(101,attempt.id,self.fees()))['state'],'created')

    async def test_simulated_creation_is_exclusive_idempotent_and_freezes_context(self):
        attempt,request=await self.opened()
        again=await self.service.create_request(101,attempt.id,self.fees())
        self.assertEqual(request,again)
        self.assertEqual(sum(r.method=='POST' for r in self.http_calls),1)
        self.assertEqual(request['source'],'simulation')
        self.assertEqual(self.rows('payment_attempts')[0]['purpose'],'checkout')
        self.assert_no_effects()

    async def test_creation_response_lost_is_not_posted_again_after_restart(self):
        attempt=await self.attempt()
        def fail(request):
            if request.method=='POST':
                raise httpx.ReadTimeout('secret-must-not-escape',request=request)
        self.override=fail
        self.assertEqual((await self.service.create_request(101,attempt.id,self.fees()))['state'],'uncertain')
        restarted=DemoNowPaymentsFlow(self.engine,self.client,self.chain)
        restarted.prepare_demo()
        self.assertEqual((await restarted.create_request(101,attempt.id,self.fees()))['state'],'uncertain')
        self.assertEqual(sum(r.method=='POST' for r in self.http_calls),1)
        self.assert_no_effects()

    async def test_authentic_ipn_only_queues_and_duplicate_is_idempotent(self):
        attempt,request=await self.opened()
        body,signature=self.signed(self.finish(request))
        calls=len(self.http_calls)
        self.assertEqual(self.service.ingest(body,signature),'accepted')
        self.assertEqual(self.service.ingest(body,signature),'duplicate')
        self.assertEqual(len(self.rows('nowpayments_inbox')),1)
        self.assertEqual(len(self.http_calls),calls)
        self.assert_no_effects()

    async def test_false_or_altered_ipn_never_queues(self):
        attempt,request=await self.opened()
        body,signature=self.signed(self.finish(request))
        for bad_body,bad_signature in ((body,'0'*128),(body.replace(b'finished',b'waiting'),signature)):
            with self.assertRaises(NowPaymentsError):
                self.service.ingest(bad_body,bad_signature)
        self.assertEqual(self.rows('nowpayments_inbox'),[])
        self.assert_no_effects()

    async def test_confirmed_is_not_finished_and_never_authorizes(self):
        attempt,request=await self.opened()
        self.finish(request,payment_status='confirmed')
        self.assertEqual((await self.service.check(101,attempt.id)).status,'pending')
        self.assert_no_effects()

    async def test_finished_api_and_blockchain_authorize_one_existing_purchase_job(self):
        attempt,request=await self.opened()
        self.finish(request)
        paid=await self.service.check(101,attempt.id)
        self.assertEqual(paid.status,'paid')
        self.assertEqual(len(self.rows('purchase_jobs')),1)
        self.assertEqual(len(self.rows('payment_receipts')),1)
        self.assertEqual(self.rows('wallet_movements'),[])
        await self.service.check(101,attempt.id)
        self.assertEqual(len(self.rows('purchase_jobs')),1)

    async def test_wallet_topup_credits_once_without_authorizing_product(self):
        attempt,request=await self.opened(topup=True)
        self.finish(request)
        await self.service.check(101,attempt.id)
        await self.service.check(101,attempt.id)
        self.assertEqual(self.wallet.available(101).amount,Decimal('8.00'))
        self.assertEqual(len(self.rows('payment_credits')),1)
        self.assertEqual(len(self.rows('wallet_movements')),1)
        self.assertEqual(self.rows('purchase_jobs'),[])

    async def test_default_finance_gate_blocks_even_a_valid_simulated_payment(self):
        attempt,request=await self.opened()
        self.finish(request)
        self.service.simulation_finance=False
        await self.service.check(101,attempt.id)
        self.assert_no_effects()
        self.assertEqual(self.rows('nowpayments_queue')[0]['state'],'review')

    async def test_partial_overpaid_failed_expired_or_unknown_status_never_authorizes(self):
        for index,status in enumerate(('partially_paid','failed','expired','refunded','wrong_asset')):
            attempt,request=await self.opened(key='status'+str(index))
            self.finish(request,payment_status=status)
            await self.service.check(101,attempt.id)
        self.assert_no_effects()
        self.assertTrue(all(row['state']=='review' for row in self.rows('nowpayments_queue')))

    async def test_underpayment_and_overpayment_are_reviewed_without_credits(self):
        for index,amount in enumerate(('0.01','999')):
            attempt,request=await self.opened(key='amount'+str(index))
            self.finish(request,actually_paid=amount)
            await self.service.check(101,attempt.id)
        self.assert_no_effects()

    async def test_foreign_order_address_or_currency_is_not_reconciled(self):
        for index,changes in enumerate(({'order_id':'f'*32},{'pay_address':'0x'+'f'*40},
                                       {'pay_currency':'usdttrc20'},{'network':'SOL'})):
            attempt,request=await self.opened(key='context'+str(index))
            self.finish(request,**changes)
            await self.service.check(101,attempt.id)
        self.assert_no_effects()

    async def test_missing_txid_net_or_inconsistent_rpc_remains_unpaid(self):
        for index,changes in enumerate(({'payin_hash':None},{'outcome_amount':None},{'outcome_amount':'0.01'},{'outcome_currency':None})):
            attempt,request=await self.opened(key='incomplete'+str(index))
            self.finish(request,**changes)
            await self.service.check(101,attempt.id)
        self.assert_no_effects()

    async def test_chain_wrong_token_network_destination_revert_and_confirmations(self):
        for index,kind in enumerate(('token','network','destination','revert','confirmations','ambiguous')):
            attempt,request=await self.opened(key='chain'+str(index))
            self.finish(request)
            original=await self.chain_receipt(self.api_payments[request['payment_id']]['payin_hash'])
            transfer=original.transfers[0]
            invalid={'token':replace(original,transfers=(replace(transfer,contract='0x'+'f'*40),)),
                     'network':replace(original,chain_id=1),
                     'destination':replace(original,transfers=(replace(transfer,recipient='0x'+'f'*40),)),
                     'revert':replace(original,successful=False),
                     'confirmations':replace(original,head_number=101,finalized_number=100),
                     'ambiguous':replace(original,canonical_block_hash='0x'+'e'*64)}[kind]
            self.chain.transaction.side_effect=None
            self.chain.transaction.return_value=invalid
            await self.service.check(101,attempt.id)
        self.assert_no_effects()

    async def test_two_users_cannot_reuse_the_same_transaction(self):
        one,r1=await self.opened(key='first')
        two,r2=await self.opened(key='second',user=202,topup=True)
        value=self.finish(r1)
        self.finish(r2,payin_hash=value['payin_hash'])
        await self.service.check(101,one.id)
        # Incluso un RPC simulado contradictorio que parezca apoyar al segundo
        # destinatario no puede saltarse la reserva UNIQUE del TXID completo.
        self.chain.transaction.side_effect=None
        self.chain.transaction.return_value=ChainReceipt(value['payin_hash'],56,True,100,'0x'+'d'*64,
            '0x'+'d'*64,120,115,1700000001,
            (TokenTransfer(USDT_BSC_CONTRACT,r2['recipient'],int(r2['amount_units']),0),))
        await self.service.check(202,two.id)
        self.assertEqual(len(self.rows('payment_receipts')),1)
        self.assertEqual(self.wallet.available(202).amount,Decimal('0.00'))
        self.assertNotEqual(self.store.get(202,two.id).status,'paid')

    async def test_owner_mismatch_does_not_query_provider_or_reveal_request(self):
        attempt,request=await self.opened()
        calls=len(self.http_calls)
        self.assertIsNone(self.service.request(202,attempt.id))
        with self.assertRaises(NowPaymentsError):
            await self.service.check(202,attempt.id)
        self.assertEqual(len(self.http_calls),calls)

    async def test_two_workers_authorize_and_credit_only_once(self):
        attempt,request=await self.opened(topup=True)
        self.finish(request)
        other=DemoNowPaymentsFlow(self.engine,self.client,self.chain,simulation_finance=True)
        await asyncio.gather(self.service.check(101,attempt.id),other.check(101,attempt.id))
        self.assertEqual(len(self.rows('payment_receipts')),1)
        self.assertEqual(len(self.rows('payment_credits')),1)

    async def test_cancelled_or_expired_attempt_preserves_authenticated_event_without_payment(self):
        for index,cancel in enumerate((True,False)):
            attempt,request=await self.opened(key='closed'+str(index),topup=True)
            data=self.finish(request)
            if cancel:
                self.store.cancel(101,attempt.id)
            else:
                self.now[0]+=601
            self.service.ingest(*self.signed(data))
            await self.service.check(101,attempt.id)
        self.assertEqual(len(self.rows('nowpayments_inbox')),2)
        self.assert_no_effects()

    async def test_quote_expiry_is_separate_and_does_not_reset_on_reopening(self):
        attempt,request=await self.opened()
        expiry=request['quote_expires_at']
        self.now[0]+=251
        self.assertEqual((await self.service.create_request(101,attempt.id,self.fees()))['quote_expires_at'],expiry)
        self.finish(request)
        await self.service.check(101,attempt.id)
        self.assert_no_effects()

    async def test_old_callbacks_cannot_downgrade_a_paid_attempt_or_repeat_credit(self):
        attempt,request=await self.opened(topup=True)
        old=dict(self.api_payments[request['payment_id']])
        self.finish(request)
        await self.service.check(101,attempt.id)
        self.service.ingest(*self.signed(old))
        await self.service.process_pending()
        self.assertEqual(self.store.get(101,attempt.id).status,'paid')
        self.assertEqual(len(self.rows('wallet_movements')),1)

    async def test_signed_finished_callback_cannot_override_api_still_waiting(self):
        attempt,request=await self.opened()
        waiting=dict(self.api_payments[request['payment_id']])
        self.service.ingest(*self.signed(self.finish(request)))
        self.api_payments[request['payment_id']]=waiting
        await self.service.check(101,attempt.id)
        self.assert_no_effects()

    async def test_restart_recovers_expired_read_lease_without_recreating_payment(self):
        attempt,request=await self.opened()
        self.assertIsNotNone(self.service._claim(101,attempt.id))
        self.finish(request)
        restarted=DemoNowPaymentsFlow(self.engine,self.client,self.chain,simulation_finance=True)
        self.assertIsNone(await restarted.check(101,attempt.id))
        self.now[0]+=31
        await restarted.process_pending()
        self.assertEqual(len(self.rows('payment_receipts')),1)
        self.assertEqual(sum(r.method=='POST' for r in self.http_calls),1)

    async def test_rate_limit_pause_is_persisted_across_restarts_and_shared_between_jobs(self):
        one,r1=await self.opened(key='limit1')
        two,r2=await self.opened(key='limit2',user=202)
        self.override=lambda request:httpx.Response(429,headers={'Retry-After':'120'})
        await self.service.check(101,one.id)
        calls=len(self.http_calls)
        other=DemoNowPaymentsFlow(self.engine,self.client,self.chain,simulation_finance=True)
        await other.check(202,two.id)
        self.assertEqual(len(self.http_calls),calls)
        self.assertEqual(self.rows('nowpayments_runtime')[0]['paused_until'],self.now[0]+120)
        self.assert_no_effects()

    async def test_connection_interruption_preserves_pending_and_retry_without_post(self):
        attempt,request=await self.opened()
        def timeout(request):
            raise httpx.ReadTimeout('private-provider-text',request=request)
        self.override=timeout
        await self.service.check(101,attempt.id)
        self.assertEqual(self.rows('nowpayments_queue')[0]['state'],'pending')
        self.assertNotIn('private-provider-text',repr(self.rows('nowpayments_audit')))
        self.override=None
        self.finish(request)
        self.now[0]+=61
        await self.service.process_pending()
        self.assertEqual(self.store.get(101,attempt.id).status,'paid')

    async def test_lease_expiring_during_rpc_prevents_stale_financial_commit(self):
        attempt,request=await self.opened(topup=True)
        self.finish(request)
        async def slow(txid):
            receipt=await self.chain_receipt(txid)
            self.now[0]+=31
            return receipt
        self.chain.transaction.side_effect=slow
        await self.service.check(101,attempt.id)
        self.assert_no_effects()

    async def test_sqlite_error_before_creation_commit_rolls_back_and_does_not_post(self):
        attempt=await self.attempt()
        with patch.object(self.service,'_audit',side_effect=sqlite3.OperationalError('synthetic')):
            with self.assertRaises(sqlite3.OperationalError):
                await self.service.create_request(101,attempt.id,self.fees())
        self.assertEqual(self.rows('nowpayments_requests'),[])
        self.assertTrue(all(r.method=='GET' for r in self.http_calls))

    async def test_paid_commit_before_queue_ack_is_recovered_without_second_effect(self):
        attempt,request=await self.opened(topup=True)
        self.finish(request)
        original=self.service._finish
        def crash(attempt_id,token,state,reason,**kw):
            if state=='done':
                raise RuntimeError('simulated process exit after financial commit')
            return original(attempt_id,token,state,reason,**kw)
        with patch.object(self.service,'_finish',side_effect=crash),self.assertRaises(RuntimeError):
            await self.service.check(101,attempt.id)
        self.now[0]+=31
        other=DemoNowPaymentsFlow(self.engine,self.client,self.chain,simulation_finance=True)
        await other.process_pending()
        self.assertEqual(len(self.rows('wallet_movements')),1)
        self.assertEqual(self.rows('nowpayments_queue')[0]['state'],'done')

    async def test_unique_receiver_and_invoice_collision_remain_uncertain_without_financial_effect(self):
        one,r1=await self.opened(key='unique1')
        two=await self.attempt(key='unique2')
        first=dict(self.api_payments[r1['payment_id']])
        def duplicate(request):
            if request.method=='POST':
                return httpx.Response(201,json={**first,'order_id':two.id})
        self.override=duplicate
        self.assertEqual((await self.service.create_request(101,two.id,self.fees()))['state'],'uncertain')
        self.assert_no_effects()

    async def test_existing_wallet_method_and_no_automatic_financial_enablement(self):
        self.fund()
        attempt=await self.wallet_attempt()
        await self.wallet_payments.pay(101,attempt.id)
        self.assertEqual(len(self.rows('purchase_jobs')),1)
        self.assertIsNone(self.flow.handlers.wallet_payments)
        self.assertEqual(self.rows('nowpayments_requests'),[])

    async def test_simulated_payment_purchase_private_delivery_and_no_double_purchase(self):
        for provider in ('canboso','bite_store'):
            attempt,request=await self.opened(provider=provider,key='e2e'+provider)
            self.finish(request)
            await self.service.check(101,attempt.id)
            result,worker,adapter=await self.fulfillment(attempt,provider=provider)
            self.assertEqual(result['status'],'completed')
            await worker.fulfill(101,attempt.id)
            self.assertEqual(adapter.fulfill.await_count,1)
            sender=AsyncMock()
            sender.send_private.return_value=777
            output=DeliveryCoordinator(self.flow.handlers.orders,sender,simulation=True,actor_id=999,admin_ids=frozenset((999,)))
            self.assertTrue(await output.deliver(101,attempt.id))
            self.assertFalse(await output.deliver(101,attempt.id))
            self.assertEqual(sender.send_private.await_args.args[0],101)

    async def test_supplier_timeout_and_uncertain_telegram_are_never_repeated(self):
        attempt,request=await self.opened()
        self.finish(request)
        await self.service.check(101,attempt.id)
        order,worker,adapter=await self.fulfillment(attempt,fail=True)
        await worker.fulfill(101,attempt.id)
        self.assertEqual(adapter.fulfill.await_count,1)
        self.assertEqual(self.rows('purchase_jobs')[0]['state'],'review')
        other,r2=await self.opened(key='output')
        self.finish(r2)
        await self.service.check(101,other.id)
        await self.fulfillment(other)
        sender=AsyncMock()
        sender.send_private.side_effect=TimeoutError('could have been delivered')
        output=DeliveryCoordinator(self.flow.handlers.orders,sender,simulation=True,actor_id=999,admin_ids=frozenset((999,)))
        self.assertFalse(await output.deliver(101,other.id))
        self.assertFalse(await output.deliver(101,other.id))
        self.assertEqual(sender.send_private.await_count,1)

    async def test_http_ipn_endpoint_ack_after_commit_and_rejects_wrong_methods(self):
        attempt,request=await self.opened()
        body,signature=self.signed(self.finish(request))
        app=IpnApplication(self.service)
        async def invoke(method='POST',sign=signature,path=IPN_PATH,content_type=b'application/json'):
            messages=[]
            receive=AsyncMock(return_value={'type':'http.request','body':body,'more_body':False})
            async def send(message):
                messages.append(message)
            await app({'type':'http','method':method,'path':path,'headers':[
                (b'content-type',content_type),(b'x-nowpayments-sig',sign.encode())]},receive,send)
            return messages[0]['status']
        self.assertEqual(await invoke(),200)
        self.assertEqual(await invoke(sign='0'*128),400)
        self.assertEqual(await invoke(method='GET'),405)
        self.assertEqual(await invoke(path='/wrong'),404)
        self.assertEqual(await invoke(content_type=b'text/plain'),415)
        with patch.object(self.service,'ingest',side_effect=sqlite3.OperationalError('synthetic unavailable')):
            self.assertEqual(await invoke(),503)
        self.assertEqual(len(self.rows('nowpayments_inbox')),1)
        self.assert_no_effects()

    async def test_migration_is_explicit_temporary_and_idempotent(self):
        self.service.prepare_demo()
        self.flow.database.initialize()
        self.assertEqual(self.rows('nowpayments_requests'),[])
        with self.flow.database.connect() as connection:
            version=connection.execute('PRAGMA user_version').fetchone()[0]
        self.assertEqual(version,17)
        blocked=DemoNowPaymentsFlow(self.engine,PaymentCreationClient(self.config),self.chain)
        with self.assertRaises(FinancialOperationsDisabled):
            blocked.prepare_demo()
        readonly=ReadOnlyNowPayments(self.config,simulation=True,transport=httpx.MockTransport(self.http))
        with self.assertRaises(NowPaymentsError):
            await readonly._request('POST','/payment',payload={})

    async def test_inbox_context_conflict_is_persistent_and_blocks_financial_commit(self):
        attempt,request=await self.opened()
        data=self.finish(request)
        bad={**data,'order_id':'a'*32}
        self.assertEqual(self.service.ingest(*self.signed(bad)),'review')
        await self.service.check(101,attempt.id)
        self.assertEqual(self.service.request(101,attempt.id)['state'],'review')
        self.assert_no_effects()

    async def test_read_client_fallback_never_uses_merchant_selection_as_global_availability(self):
        def reply(request):
            if request.url.path=='/v1/currencies':
                return httpx.Response(404)
            if request.url.path=='/v1/full-currencies':
                return httpx.Response(200,json={'currencies':[{'code':'usdtbsc','enable':False}]})
        self.override=reply
        self.assertFalse(await self.client.available())
        self.assertTrue(all(r.method=='GET' for r in self.http_calls))

    async def test_retries_exhausted_during_restart_move_to_review_without_new_http(self):
        attempt,request=await self.opened()
        with self.flow.database.connect() as connection:
            connection.execute("UPDATE nowpayments_queue SET state='checking',attempts=20,lease_until=? WHERE attempt_id=?",
                               (self.now[0]-1,attempt.id))
        calls=len(self.http_calls)
        await self.service.process_pending()
        self.assertEqual(self.rows('nowpayments_queue')[0]['state'],'review')
        self.assertEqual(len(self.http_calls),calls)
        self.assert_no_effects()

    async def test_ipn_arriving_during_old_api_query_wakes_next_check_without_backoff_delay(self):
        attempt,request=await self.opened()
        waiting=dict(self.api_payments[request['payment_id']])
        def callback_during_query(http_request):
            if http_request.url.path.startswith('/v1/payment/'):
                self.service.ingest(*self.signed(self.finish(request)))
                return httpx.Response(200,json=waiting)
        self.override=callback_during_query
        await self.service.check(101,attempt.id)
        self.assertEqual(self.rows('nowpayments_queue')[0]['next_check'],self.now[0])
        self.assert_no_effects()
        self.override=None
        await self.service.process_pending()
        self.assertEqual(self.store.get(101,attempt.id).status,'paid')


if __name__=='__main__':
    unittest.main()
