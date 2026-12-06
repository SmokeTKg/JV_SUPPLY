"""Cliente operativo y observación persistente: HTTP falso y SQLite temporal."""

import asyncio
from dataclasses import replace
from decimal import Decimal
import json
from pathlib import Path
import sqlite3
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

import httpx

from jv_supply.catalog import Product
from jv_supply.db.database import Database
from jv_supply.money import Money
from jv_supply.nowpayments import NowPaymentsError
from jv_supply.nowpayments_live import LiveGatewayOptions, LiveNowPaymentsClient
from jv_supply.nowpayments_polling import NowPaymentsPolling
from jv_supply.nowpayments_pricing import ConfirmedFeeEvidence, FeeEvidence, evaluate_price
from jv_supply.payments import PaymentAttempts
from jv_supply.users import UserRepository
from jv_supply.wallet import FinancialOperationsDisabled, WalletRepository


class LivePollingTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        for target in ('socket.getaddrinfo','socket.create_connection','socket.socket.connect','socket.socket.connect_ex'):
            patcher = patch(target,side_effect=AssertionError('No real network in tests'))
            guard = patcher.start()
            self.addCleanup(patcher.stop)
            self.addCleanup(guard.assert_not_called)
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.db = Database(Path(directory.name)/'gateway-test.sqlite3')
        self.db.initialize()
        for user in (101,202):
            UserRepository(self.db).register(user,'Synthetic test',None)
        self.now = [1700000000]
        self.attempts = PaymentAttempts(self.db,clock=lambda:self.now[0])
        self.options = LiveGatewayOptions('synthetic-polling-test-key',True,True)
        self.calls, self.remote = [], {}
        self.override = None
        self.minimum = '0.01'
        self.quote = None
        self.client = self.new_client()
        self.worker = self.new_worker()
        self.worker.prepare()
        self.product = Product('101','Synthetic product','account',Money(Decimal('0.50'),'USD'),
                               available=True,stock=Decimal('20'),market_current=True)
        self.item = SimpleNamespace(product=self.product,sale_price=Money(Decimal('0.77'),'USD'),provider_id='canboso',key='1'*24)

    def new_client(self, options=None):
        return LiveNowPaymentsClient(options or self.options,testing=True,
            transport=httpx.MockTransport(self.http),sleep=AsyncMock())

    def new_worker(self, client=None):
        return NowPaymentsPolling(self.attempts,client or self.client,clock=lambda:self.now[0],jitter=lambda:1)

    def fees(self, **changes):
        return replace(ConfirmedFeeEvidence(percent=Decimal('0'),fixed_usd=Decimal('0'),processing_usd=Decimal('0'),
            settlement_usd=Decimal('0'),withdrawal_usd=Decimal('0'),usd_per_usdt=Decimal('1'),expires_at=self.now[0]+500,
            origin='test',account_fingerprint=self.client.account_fingerprint,evidence_id='test-cost-document'),**changes)

    def attempt(self, *, user=101, key='one', item=None, prefix='nowpayments:test:'):
        item = item or self.item
        return self.attempts.create_checkout(user,'usdt_bep20',item.sale_price,item,1,prefix+key)

    async def opened(self, **kwargs):
        attempt = self.attempt(**kwargs)
        record = await self.worker.create(attempt.user_id,attempt.id,costs=self.fees())
        return attempt,record

    def http(self, request):
        self.calls.append((request.method,request.url.path))
        if self.override:
            response = self.override(request)
            if response is not None:
                return response
        path = request.url.path
        if path=='/v1/currencies':
            return httpx.Response(200,json={'currencies':['usdtbsc']})
        if path=='/v1/merchant/coins':
            return httpx.Response(200,json={'selectedCurrencies':['USDTBSC']})
        if path=='/v1/min-amount':
            return httpx.Response(200,json={'min_amount':self.minimum})
        if path=='/v1/estimate':
            return httpx.Response(200,json={'currency_from':'usd','currency_to':'usdtbsc',
                'amount_from':request.url.params['amount'],'estimated_amount':self.quote or request.url.params['amount']})
        if path=='/v1/payment' and request.method=='POST':
            data = json.loads(request.content,parse_float=Decimal)
            self.assertIn(type(data['price_amount']),(int,Decimal))
            self.assertNotIn('ipn_callback_url',data)
            self.assertEqual(data['pay_currency'],'usdtbsc')
            self.assertIs(data['is_fixed_rate'],False)
            self.assertIs(data['is_fee_paid_by_user'],False)
            identifier = str(70000+len(self.remote))
            self.remote[identifier] = {'payment_id':identifier,'order_id':data['order_id'],'payment_status':'waiting',
                'price_amount':str(data['price_amount']),'price_currency':'usd','pay_currency':'usdtbsc',
                'pay_amount':self.quote or str(data['price_amount']),'pay_address':'0x'+format(int(identifier),'040x')}
            return httpx.Response(201,json=self.remote[identifier])
        if request.method=='GET' and path.startswith('/v1/payment/'):
            return httpx.Response(200,json=self.remote[path.rsplit('/',1)[1]])
        raise AssertionError('Unexpected endpoint')

    def state(self, record, status, **changes):
        payment = self.remote[record['payment_id']]
        payment.update(payment_status=status)
        if status=='finished':
            payment.update(actually_paid=payment['pay_amount'],outcome_amount=payment['pay_amount'],outcome_currency='usdtbsc')
        payment.update(changes)

    def no_money(self):
        with self.db.connect() as connection:
            for table in ('payment_receipts','payment_credits','wallet_movements','orders','purchase_jobs'):
                self.assertEqual(connection.execute('SELECT count(*) FROM '+table).fetchone()[0],0,table)
            self.assertEqual(connection.execute("SELECT count(*) FROM payment_attempts WHERE status='paid'").fetchone()[0],0)

    async def test_defaults_and_environment_do_not_enable_real_requests(self):
        client = LiveNowPaymentsClient()
        with self.assertRaises(FinancialOperationsDisabled):
            await client.query('70000')
        options = LiveGatewayOptions.from_environment({'NOWPAYMENTS_API_KEY':'never-read-when-disabled'})
        self.assertEqual(options.api_key,'')
        self.assertFalse(options.polling_enabled or options.creation_enabled)
        self.assertNotIn(self.options.api_key,repr(self.options))

    async def test_live_cannot_accept_a_mock_transport_and_testing_cannot_accept_real_transport(self):
        with self.assertRaises(FinancialOperationsDisabled):
            LiveNowPaymentsClient(self.options,transport=httpx.MockTransport(self.http)).authorize()
        with self.assertRaises(FinancialOperationsDisabled):
            LiveNowPaymentsClient(self.options,testing=True).authorize()
        self.assertEqual(self.calls,[])

    async def test_read_permission_does_not_enable_post_or_outgoing_endpoints(self):
        client = self.new_client(replace(self.options,creation_enabled=False))
        with self.assertRaises(FinancialOperationsDisabled):
            await client.create(self.attempt())
        for method,path in (('POST','/payout'),('POST','/auth'),('DELETE','/payment/70000')):
            with self.subTest(path=path),self.assertRaises(NowPaymentsError):
                await self.client._request(method,path,payload={})
        self.assertEqual(self.calls,[])

    async def test_scope_never_promotes_test_rows_to_live_or_changes_api_key(self):
        for client in (LiveNowPaymentsClient(self.options),self.new_client(replace(self.options,api_key='different-synthetic-key'))):
            with self.assertRaises(FinancialOperationsDisabled):
                self.new_worker(client).prepare()
        with self.db.connect() as connection:
            self.assertEqual(connection.execute('SELECT origin FROM nowpayments_poll_scope').fetchone()[0],'test')

    async def test_live_rejects_staging_marked_database(self):
        with self.db.connect() as connection:
            connection.execute('CREATE TABLE ipn_receiver_guard(id INTEGER)')
        with self.assertRaises(FinancialOperationsDisabled):
            self.new_worker(LiveNowPaymentsClient(self.options)).prepare()

    async def test_legacy_demo_reference_cannot_be_adopted(self):
        attempt = self.attempt(prefix='checkout:')
        with self.assertRaises(ValueError):
            await self.worker.create(101,attempt.id,costs=self.fees())
        self.assertEqual(self.calls,[])

    async def test_missing_unknown_expired_and_fixture_costs_do_not_create_payments(self):
        for costs in (None,FeeEvidence(),self.fees(percent=None),self.fees(expires_at=self.now[0])):
            with self.subTest(costs_type=type(costs).__name__):
                attempt = self.attempt(key='cost-'+str(len(self.calls)))
                with self.assertRaises(NowPaymentsError):
                    await self.worker.create(101,attempt.id,costs=costs)
        self.assertFalse(any(method=='POST' for method,_ in self.calls))
        self.no_money()

    async def test_create_and_query_use_actual_invoice_amount_and_no_ipn(self):
        self.quote = '0.770000000123456789'
        attempt,record = await self.opened()
        self.assertEqual(Decimal(record['pay_amount']),Decimal(self.quote))
        self.assertEqual(record['state'],'ready')
        self.assertEqual(await self.worker.tick(),1)
        self.assertEqual(self.worker.record(101,attempt.id)['provider_status'],'waiting')
        self.no_money()

    async def test_double_creation_and_restart_never_repeat_post(self):
        attempt = self.attempt()
        await asyncio.gather(*(self.worker.create(101,attempt.id,costs=self.fees()) for _ in range(2)))
        restarted = self.new_worker()
        restarted.prepare()
        await restarted.create(101,attempt.id)
        self.assertEqual(sum(method=='POST' for method,_ in self.calls),1)
        self.assertEqual(len(self.remote),1)

    async def test_post_timeout_is_uncertain_and_cannot_be_repeated(self):
        def fault(request):
            if request.method=='POST':
                raise httpx.ReadTimeout('synthetic-no-credentials',request=request)
        self.override = fault
        attempt = self.attempt()
        with self.assertRaisesRegex(NowPaymentsError,'creation_uncertain'):
            await self.worker.create(101,attempt.id,costs=self.fees())
        restarted = self.new_worker()
        restarted.prepare()
        self.assertEqual((await restarted.create(101,attempt.id))['state'],'uncertain')
        self.assertEqual(sum(method=='POST' for method,_ in self.calls),1)
        self.no_money()

    async def test_global_retry_after_survives_a_new_client_and_worker(self):
        attempt,record = await self.opened()
        self.override = lambda request: httpx.Response(429,headers={'Retry-After':'120'})
        await self.worker.tick()
        before = len(self.calls)
        restarted = self.new_worker(self.new_client())
        restarted.prepare()
        self.assertEqual(await restarted.tick(),0)
        self.assertEqual(len(self.calls),before)
        self.assertEqual(self.worker.record(101,attempt.id)['reason'],'gateway_rate_limited')
        self.assertEqual(record['state'],'ready')

    async def test_cancelled_creation_is_uncertain_after_restart_without_another_post(self):
        self.override = lambda request: (_ for _ in ()).throw(asyncio.CancelledError()) if request.method=='POST' else None
        attempt = self.attempt()
        with self.assertRaises(asyncio.CancelledError):
            await self.worker.create(101,attempt.id,costs=self.fees())
        restarted = self.new_worker()
        restarted.prepare()
        record = await restarted.create(101,attempt.id)
        self.assertEqual((record['state'],record['reason']),('uncertain','creation_interrupted'))
        self.assertEqual(sum(method=='POST' for method,_ in self.calls),1)
        self.no_money()

    async def test_reopening_expired_assignment_never_creates_another_payment(self):
        attempt,record = await self.opened()
        self.now[0] += 501
        current = await self.worker.create(101,attempt.id)
        self.assertEqual((current['state'],current['reason']),('review','expired_assignment'))
        self.assertEqual(current['payment_id'],record['payment_id'])
        self.assertEqual(sum(method=='POST' for method,_ in self.calls),1)
        self.no_money()

    async def test_observation_audit_is_persistent_without_duplicate_unchanged_reasons(self):
        attempt,record = await self.opened()
        await self.worker.tick()
        self.now[0] += 60
        await self.new_worker().tick()
        reasons = [event['reason'] for event in self.attempts.events(101,attempt.id)]
        self.assertEqual(reasons.count('nowpayments_poll_awaiting_terminal_status'),1)
        self.state(record,'finished')
        self.now[0] += 60
        await self.worker.tick()
        reasons = [event['reason'] for event in self.attempts.events(101,attempt.id)]
        self.assertEqual(reasons.count('nowpayments_poll_finished_observed_financial_authorization_requi'),1)
        self.no_money()

    async def test_creation_preflight_rate_limit_is_persistent_without_reserving_a_post(self):
        self.override = lambda request: httpx.Response(429,headers={'Retry-After':'120'})
        first = self.attempt()
        with self.assertRaises(NowPaymentsError):
            await self.worker.create(101,first.id,costs=self.fees())
        calls = len(self.calls)
        restarted = self.new_worker(self.new_client())
        restarted.prepare()
        with self.assertRaises(NowPaymentsError):
            await restarted.create(101,first.id,costs=self.fees())
        self.assertEqual(len(self.calls),calls)
        self.assertFalse(any(method=='POST' for method,_ in self.calls))

    async def test_partial_confirmed_and_finished_observations_never_credit_or_purchase(self):
        for status in ('waiting','confirming','confirmed','partially_paid','finished'):
            with self.subTest(status=status):
                attempt,record = await self.opened(key=status)
                self.state(record,status)
                await self.worker.tick(limit=20)
                self.no_money()
                current = self.worker.record(101,attempt.id)
                self.assertEqual(current['state'],'review' if status in ('partially_paid','finished') else 'ready')

    async def test_finished_requires_exact_amount_and_nonzero_observed_net(self):
        for values in ({'actually_paid':'0.76'},{'actually_paid':'0.78'},{'outcome_amount':'0'}):
            attempt,record = await self.opened(key='amount-'+str(len(self.remote)))
            self.state(record,'finished',**values)
            await self.worker.tick()
            self.assertEqual(self.worker.record(101,attempt.id)['reason'],'amount_or_net_unverified')
        self.no_money()

    async def test_wrong_order_recipient_and_currency_never_become_paid(self):
        for values in ({'order_id':'a'*32},{'pay_address':'0x'+'f'*40},{'pay_currency':'usdttrc20'}):
            attempt,record = await self.opened(key='context-'+str(len(self.remote)))
            self.state(record,'finished',**values)
            await self.worker.tick()
            current = self.worker.record(101,attempt.id)
            self.assertIn(current['state'],('ready','review'))
            self.assertNotEqual(current['reason'],'finished_observed_financial_authorization_required')
        self.no_money()

    async def test_two_equal_amount_buyers_have_separate_server_assigned_invoices(self):
        first,a = await self.opened(user=101,key='first')
        second,b = await self.opened(user=202,key='second')
        self.assertNotEqual(a['payment_id'],b['payment_id'])
        self.assertIsNone(self.worker.record(202,first.id))
        self.assertIsNone(self.worker.record(101,second.id))
        self.state(a,'finished')
        self.state(b,'finished')
        await asyncio.gather(self.worker.tick(),self.new_worker().tick())
        self.assertEqual(self.worker.record(101,first.id)['provider_status'],'finished')
        self.assertEqual(self.worker.record(202,second.id)['provider_status'],'finished')
        self.no_money()

    async def test_duplicate_payment_id_cannot_attach_to_two_attempts(self):
        first,a = await self.opened()
        second = self.attempt(user=202,key='other')
        with self.db.connect() as connection:
            connection.execute("INSERT INTO nowpayments_poll_links(attempt_id,user_id,state,price_amount,fees_json,expires_at,next_check,updated_at) "
                "VALUES(?,202,'creating','0.77','{}',?,?,?)",(second.id,self.now[0]+100,self.now[0],self.now[0]))
        with self.assertRaises(sqlite3.IntegrityError),self.db.connect() as connection:
            connection.execute("UPDATE nowpayments_poll_links SET payment_id=? WHERE attempt_id=?",(a['payment_id'],second.id))
        self.assertEqual(self.worker.record(101,first.id)['payment_id'],a['payment_id'])

    async def test_cancelled_and_late_receipts_are_preserved_for_review(self):
        attempt,a = await self.opened()
        self.attempts.cancel(101,attempt.id)
        self.state(a,'finished')
        await self.worker.tick()
        self.assertEqual(self.worker.record(101,attempt.id)['reason'],'closed_or_late')
        second,b = await self.opened(key='late')
        self.state(b,'finished')
        self.now[0] += 501
        await self.worker.tick()
        current = self.worker.record(101,second.id)
        self.assertEqual(current['reason'],'closed_or_late')
        self.assertEqual(current['observed_amount'],'0.77')
        self.no_money()

    async def test_stale_lease_cannot_overwrite_fresher_finished_observation(self):
        attempt,record = await self.opened()
        row,old_token = self.worker._claim()
        restarted = self.new_worker(self.new_client())
        restarted.prepare()
        self.assertEqual(await restarted.tick(),0)
        self.now[0] += 31
        self.state(record,'finished')
        await restarted.tick()
        self.worker._save(row,old_token,'ready','stale')
        self.assertEqual(restarted.record(101,attempt.id)['provider_status'],'finished')
        self.assertEqual(restarted.record(101,attempt.id)['state'],'review')

    async def test_backoff_and_retry_budget_stop_infinite_query_failures(self):
        attempt,record = await self.opened()
        self.override = lambda request: httpx.Response(503,json={'error':'not logged'})
        for _ in range(8):
            await self.worker.tick()
            self.now[0] += 1000
        current = self.worker.record(101,attempt.id)
        self.assertEqual((current['state'],current['reason']),('review','retry_budget_exhausted'))
        self.assertEqual(await self.worker.tick(),0)
        self.no_money()

    async def test_authentication_error_never_exposes_key_or_response_body(self):
        self.override = lambda request: httpx.Response(401,json={'error':self.options.api_key})
        with self.assertRaises(NowPaymentsError) as error:
            await self.client.query('70000')
        self.assertNotIn(self.options.api_key,str(error.exception))
        self.assertEqual(error.exception.http_status,401)

    async def test_dynamic_minimum_and_net_target_block_unprofitable_creation(self):
        self.minimum = '1.00'
        with self.assertRaises(NowPaymentsError):
            await self.worker.create(101,self.attempt().id,costs=self.fees())
        self.minimum = '0.01'
        with self.assertRaises(NowPaymentsError):
            await self.worker.create(101,self.attempt(key='fees').id,costs=self.fees(fixed_usd=Decimal('0.50')))
        self.assertFalse(any(method=='POST' for method,_ in self.calls))
        self.no_money()

    async def test_real_fee_arithmetic_preserves_decimal_and_30_percent_markup(self):
        result = evaluate_price(Decimal('0.50'),Decimal('0.77'),self.fees(fixed_usd=Decimal('0.10')),
            now=self.now[0],minimum_usdt=Decimal('0.01'),quoted_usdt=Decimal('0.77'))
        self.assertTrue(result.allowed)
        self.assertEqual(result.net_usd,Decimal('0.67'))
        self.assertEqual(result.required_usd,Decimal('0.75'))

    async def test_topup_invoice_remains_distinct_and_does_not_credit(self):
        wallet = WalletRepository(self.db)
        operation = wallet.request_topup(202,Decimal('2'),'pending-real-scope-test')
        attempt = self.attempts.create(202,'usdt_bep20',Money(Decimal('2'),'USD'),'topup',operation['id'],'nowpayments:test:topup')
        record = await self.worker.create(202,attempt.id,costs=self.fees())
        self.state(record,'finished')
        await self.worker.tick()
        self.assertEqual(wallet.available(202).amount,Decimal('0'))
        self.no_money()
