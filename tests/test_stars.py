"""Regresion del codigo Stars operativo: SQLite temporal y transportes falsos."""

import asyncio
from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
import sqlite3
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

import httpx
from telegram import SuccessfulPayment, RefundedPayment, StarTransaction, StarTransactions, TransactionPartnerUser, User
from telegram.request import HTTPXRequest

from jv_supply.bot import BotHandlers, build_application
from jv_supply.catalog import Product
from jv_supply.catalog_service import CatalogItem, product_key
from jv_supply.config import Settings
from jv_supply.db.database import Database, SchemaCompatibilityError
from jv_supply.fulfillment import FulfillmentRequest
from jv_supply.money import Money
from jv_supply.orders import OrderRepository
from jv_supply.payments import PaymentAttempts
from jv_supply.providers.base import ProviderRegistry
from jv_supply.providers.base import ProviderRateLimited
from jv_supply.providers.bite_purchase import BitePurchase, PurchaseUncertain
from jv_supply.stars import StarsCheckout, StarsOptions, StarsEconomics
from jv_supply.stars_orders import StarsOrderWorker
from jv_supply.stars_schema import install_stars
from jv_supply.stars_telegram import StarsTelegram, stars_screen
from jv_supply.users import UserRepository
from jv_supply.wallet import FinancialOperationsDisabled


class StarsTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        for target in ('socket.getaddrinfo','socket.create_connection','socket.socket.connect','socket.socket.connect_ex'):
            patcher=patch(target,side_effect=AssertionError('No real network'))
            guard=patcher.start()
            self.addCleanup(patcher.stop)
            self.addCleanup(guard.assert_not_called)
        directory=tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.db=Database(Path(directory.name)/'stars.sqlite3')
        self.db.initialize()
        for user in (101,202,999):
            UserRepository(self.db).register(user,'Test',None)
        with self.db.connect() as c:
            c.execute("INSERT INTO providers(id,name,enabled) VALUES('bite_store','Synthetic',1)")
            c.execute("INSERT INTO products(provider_id,external_id,name,original_cost,currency,active) VALUES('bite_store','87','Synthetic','0.50','USD',1)")
        install_stars(self.db,origin='test',bot_id=777,actor_id=999)
        self.now=[1700000000]
        self.attempts=PaymentAttempts(self.db,clock=lambda:self.now[0])
        self.bot=SimpleNamespace(id=777,send_invoice=AsyncMock(return_value=SimpleNamespace(message_id=99)),
            send_message=AsyncMock(return_value=SimpleNamespace(message_id=100)),
            send_document=AsyncMock(return_value=SimpleNamespace(message_id=101)),refund_star_payment=AsyncMock(return_value=True),
            get_star_transactions=AsyncMock(return_value=StarTransactions(())))
        self.options=StarsOptions(True,True,True,True,True)
        self.economics=StarsEconomics(Decimal('0.01'),Decimal('0.10'),self.now[0]+600,'synthetic-cost-review')
        product=Product('87','Synthetic','account',Money(Decimal('0.50'),'USD'),stock=Decimal('20'),available=True,
            market_current=True,product_type='automatic',quoted_quantity=Decimal(1))
        self.item=CatalogItem(product_key('bite_store','87'),'bite_store',product,Money(Decimal('0.77'),'USD'))
        self.service=self.gateway()
        self.calls=[]
        self.response='delivered'
        self.purchase=BitePurchase('synthetic-bite-key',enabled=True,contract_approved=True,testing=True,transport=httpx.MockTransport(self.http))
        # Fondos sinteticos explicitos; no se deducen de campos API inventados.
        self.purchase.available_balance=AsyncMock(return_value=Money(Decimal('1000'),'USD'))
        self.preflight=AsyncMock(return_value=self.item)
        self.worker=StarsOrderWorker(self.service,adapters={'bite_store':self.purchase},preflight=self.preflight)

    def gateway(self,**changes):
        return StarsCheckout(self.attempts,self.bot,options=changes.get('options',self.options),
            economics=changes.get('economics',self.economics),testing=changes.get('testing',True),
            clock=lambda:self.now[0],providers=('bite_store',),admin_ids=frozenset((999,)))

    def http(self,request):
        self.calls.append(request)
        self.assertEqual(request.url.host,'reseller.bite-store.com')
        if self.response=='timeout':
            raise httpx.ReadTimeout('synthetic',request=request)
        if self.response=='error':
            return httpx.Response(503)
        return httpx.Response(200,json={'ok':True,'orderId':'42','amount':'0.50' if self.response=='bad_amount' else 0.5,
            'status':self.response,'deliveredKeys':['SYNTHETIC-UNIT'] if self.response=='delivered' else []})

    async def invoice(self,key='one',user=101):
        return await self.service.invoice(user,self.item,1,self.item.sale_price,key)

    def payment(self,attempt,*,charge='synthetic-charge-one',**changes):
        record=self.service.read(attempt.user_id,attempt.id)
        data=dict(currency='XTR',total_amount=record['stars'],invoice_payload=record['payload'],
            telegram_payment_charge_id=charge,provider_payment_charge_id='')
        data.update(changes)
        return SuccessfulPayment(**data)

    def approve(self,attempt,query='synthetic-query'):
        row=self.service.read(attempt.user_id,attempt.id)
        return self.service.precheckout(attempt.user_id,row['payload'],'XTR',row['stars'],query)

    async def paid(self,key='one',user=101):
        attempt=await self.invoice(key,user)
        self.assertTrue(self.approve(attempt,'q-'+key))
        self.assertEqual(self.service.receive(user,self.payment(attempt,charge='c-'+key),self.now[0]),(attempt.id,True))
        return attempt

    def count(self,table):
        with self.db.connect() as c:
            return c.execute('SELECT count(*) FROM '+table).fetchone()[0]

    def job(self,attempt):
        with self.db.connect() as c:
            row=c.execute('SELECT * FROM purchase_jobs WHERE attempt_id=?',(attempt.id,)).fetchone()
            return dict(row) if row else None

    def no_wallet(self):
        self.assertEqual(self.count('wallet_movements'),0)
        self.assertEqual(self.count('payment_credits'),0)

    async def test_defaults_disable_every_action_and_fake_bot_cannot_authorize_live(self):
        disabled=self.gateway(options=StarsOptions())
        with self.assertRaises(FinancialOperationsDisabled):
            await disabled.invoice(101,self.item,1,self.item.sale_price,'one')
        with self.assertRaises(FinancialOperationsDisabled):
            self.gateway(testing=False).authorize()
        self.bot.send_invoice.assert_not_awaited()
        self.assertEqual(StarsOptions.from_environment({}),StarsOptions())

    async def test_invoice_has_integer_xtr_one_price_empty_provider_and_order_reference(self):
        attempt=await self.invoice()
        args=self.bot.send_invoice.call_args.kwargs
        row=self.service.read(101,attempt.id)
        self.assertEqual(args['currency'],'XTR')
        self.assertEqual(args['provider_token'],'')
        self.assertEqual(len(args['prices']),1)
        self.assertIs(type(args['prices'][0].amount),int)
        self.assertEqual(args['prices'][0].amount,87)
        self.assertEqual(args['payload'],row['payload'])
        self.assertIn(attempt.id,args['description'])
        self.assertTrue(args['start_parameter'])
        self.assertEqual(self.count('purchase_jobs'),0)

    async def test_economics_are_explicit_expiring_and_rounded_up_without_fixed_exchange(self):
        self.assertEqual(self.economics.quote(Decimal('.5'),Decimal('.77'),self.now[0]),87)
        self.assertEqual(replace(self.economics,net_usd_per_star=Decimal('.009')).quote(Decimal('.5'),Decimal('.77'),self.now[0]),97)
        for value in (None,replace(self.economics,expires_at=self.now[0]),replace(self.economics,net_usd_per_star=Decimal('0'))):
            with self.subTest(value=value),self.assertRaises(ValueError):
                await self.gateway(economics=value).invoice(101,self.item,1,self.item.sale_price,'invalid')
        self.bot.send_invoice.assert_not_awaited()

    async def test_unknown_canboso_purchase_contract_and_unquoted_quantity_never_collect(self):
        canboso=replace(self.item,provider_id='canboso',key=product_key('canboso','87'))
        with self.assertRaises(ValueError):
            await self.service.invoice(101,canboso,1,canboso.sale_price,'no-contract')
        item=replace(self.item,product=replace(self.item.product,quoted_quantity=Decimal(1)))
        with self.assertRaises(ValueError):
            await self.service.invoice(101,item,2,Money(Decimal('1.54'),'USD'),'no-quantity-quote')
        self.bot.send_invoice.assert_not_awaited()

    async def test_invoice_double_click_and_restart_do_not_repeat_sendinvoice(self):
        results=await asyncio.gather(self.invoice(),self.invoice())
        self.assertEqual(results[0].id,results[1].id)
        await self.gateway().invoice(101,self.item,1,self.item.sale_price,'one')
        self.bot.send_invoice.assert_awaited_once()

    async def test_invoice_timeout_is_persistent_and_not_resent(self):
        self.bot.send_invoice.side_effect=TimeoutError('possible invoice sent')
        with self.assertRaises(TimeoutError):
            await self.invoice()
        self.bot.send_invoice.side_effect=None
        attempt=await self.gateway().invoice(101,self.item,1,self.item.sale_price,'one')
        self.assertEqual(self.service.read(101,attempt.id)['invoice_state'],'uncertain')
        self.bot.send_invoice.assert_awaited_once()

    async def test_precheckout_validates_buyer_currency_amount_and_does_not_authorize_purchase(self):
        attempt=await self.invoice()
        row=self.service.read(101,attempt.id)
        for user,currency,amount in ((202,'XTR',87),(101,'USD',87),(101,'XTR',86),(101,'XTR',True)):
            self.assertFalse(self.service.precheckout(user,row['payload'],currency,amount,'q'))
        self.assertTrue(self.approve(attempt))
        await self.worker.tick()
        self.assertEqual(self.calls,[])
        self.assertEqual(self.count('payment_receipts'),0)

    async def test_precheckout_repeat_is_idempotent_and_second_query_is_rejected(self):
        attempt=await self.invoice()
        self.assertTrue(self.approve(attempt))
        self.assertTrue(self.approve(attempt))
        self.assertFalse(self.approve(attempt,'other-query'))

    async def test_precheckout_cancelled_expired_or_collection_switched_off_is_rejected(self):
        attempt=await self.invoice()
        self.attempts.cancel(101,attempt.id)
        self.assertFalse(self.approve(attempt))
        attempt=await self.invoice('expired')
        self.now[0]+=601
        self.assertFalse(self.approve(attempt))
        with self.assertRaises(FinancialOperationsDisabled):
            self.gateway(options=replace(self.options,invoices=False)).precheckout(101,'x','XTR',87,'q')

    async def test_successful_payment_is_atomic_and_duplicate_does_not_queue_twice(self):
        attempt=await self.paid()
        result=self.gateway().receive(101,self.payment(attempt,charge='c-one'),self.now[0])
        self.assertEqual(result,(attempt.id,True))
        self.assertEqual(self.count('stars_charges'),1)
        self.assertEqual(self.count('payment_receipts'),1)
        self.assertEqual(self.count('purchase_jobs'),1)
        self.assertEqual(self.attempts.get(101,attempt.id).status,'paid')
        with self.db.connect() as c:
            self.assertEqual(c.execute('SELECT verified_by FROM payment_receipts WHERE attempt_id=?',(attempt.id,)).fetchone()[0],999)
        self.no_wallet()

    async def test_successful_payment_wrong_buyer_amount_currency_or_recurring_never_pays(self):
        attempt=await self.invoice()
        self.assertTrue(self.approve(attempt))
        for user,changes in ((202,{}),(101,{'total_amount':86}),(101,{'currency':'USD'}),(101,{'is_recurring':True})):
            with self.subTest(user=user,changes=changes),self.assertRaises(ValueError):
                self.service.receive(user,self.payment(attempt,**changes),self.now[0])
        self.assertEqual(self.count('payment_receipts'),0)

    async def test_payment_without_precheckout_is_preserved_for_review_not_purchase(self):
        attempt=await self.invoice()
        self.assertEqual(self.service.receive(101,self.payment(attempt),self.now[0]),(attempt.id,False))
        self.assertEqual(self.count('stars_charges'),1)
        self.assertEqual(self.count('purchase_jobs'),0)

    async def test_late_or_cancelled_success_is_preserved_without_automatic_purchase(self):
        for key in ('late','cancelled'):
            attempt=await self.invoice(key)
            self.assertTrue(self.approve(attempt,'q-'+key))
            if key=='late':
                self.now[0]+=601
            else:
                self.attempts.cancel(101,attempt.id)
            self.assertFalse(self.service.receive(101,self.payment(attempt,charge=key),self.now[0])[1])
            # Renovacion de evidencia solo para preparar el siguiente escenario.
            self.economics=replace(self.economics,expires_at=self.now[0]+600)
            self.service=self.gateway()
        self.assertEqual(self.count('stars_charges'),2)
        self.assertEqual(self.count('purchase_jobs'),0)

    async def test_payment_sent_in_time_can_be_ingested_after_restart(self):
        attempt=await self.invoice()
        self.assertTrue(self.approve(attempt))
        paid_at=self.now[0]
        self.now[0]+=601
        self.assertTrue(self.gateway().receive(101,self.payment(attempt),paid_at)[1])
        self.assertEqual(self.count('purchase_jobs'),1)

    async def test_charge_cannot_be_assigned_to_another_buyer_or_attempt(self):
        first=await self.paid()
        other=await self.invoice('other',202)
        self.assertTrue(self.approve(other,'q-other'))
        with self.assertRaises(ValueError):
            self.service.receive(202,self.payment(other,charge='c-one'),self.now[0])
        self.assertEqual(self.count('payment_receipts'),1)

    async def test_second_distinct_charge_is_recorded_for_review_without_second_job(self):
        attempt=await self.paid()
        self.assertFalse(self.service.receive(101,self.payment(attempt,charge='other-charge'),self.now[0])[1])
        self.assertEqual(self.count('stars_charges'),2)
        self.assertEqual(self.count('purchase_jobs'),1)

    async def test_sql_failure_rolls_back_receipt_charge_and_paid_then_retry_is_safe(self):
        attempt=await self.invoice()
        self.assertTrue(self.approve(attempt))
        with self.db.connect() as c:
            c.execute("CREATE TRIGGER test_abort_job BEFORE INSERT ON purchase_jobs BEGIN SELECT RAISE(ABORT,'synthetic'); END")
        with self.assertRaises(sqlite3.IntegrityError):
            self.service.receive(101,self.payment(attempt),self.now[0])
        self.assertEqual(self.count('stars_charges'),0)
        self.assertEqual(self.count('payment_receipts'),0)
        self.assertEqual(self.attempts.get(101,attempt.id).status,'pending')
        with self.db.connect() as c:
            c.execute('DROP TRIGGER test_abort_job')
        self.assertTrue(self.service.receive(101,self.payment(attempt),self.now[0])[1])

    async def test_bite_purchase_and_private_delivery_use_existing_jobs_once(self):
        attempt=await self.paid()
        await self.worker.tick()
        await self.worker.tick()
        self.assertEqual(len(self.calls),1)
        self.assertEqual(self.calls[0].method,'POST')
        self.assertEqual(self.calls[0].url.path,'/v1/orders')
        self.assertEqual(self.calls[0].headers['Idempotency-Key'],'checkout:'+attempt.id)
        self.assertEqual((self.job(attempt)['state'],self.job(attempt)['delivery_state']),('completed','sent'))
        self.bot.send_message.assert_awaited_once()
        self.assertEqual(self.bot.send_message.call_args.kwargs['chat_id'],101)
        order=self.worker.orders.detail(101,self.bot_order_id(attempt))
        self.assertEqual((order['currency'],order['sale_price']),('XTR','87'))
        self.assertIsNone(self.worker.orders.detail(202,order['id']))
        self.no_wallet()

    def bot_order_id(self,attempt):
        with self.db.connect() as c:
            return c.execute('SELECT order_id FROM checkout_fulfillments WHERE attempt_id=?',(attempt.id,)).fetchone()[0]

    async def test_two_workers_racing_never_buy_or_deliver_twice(self):
        attempt=await self.paid()
        other=StarsOrderWorker(self.gateway(),adapters={'bite_store':self.purchase},preflight=self.preflight)
        await asyncio.gather(self.worker.tick(),other.tick())
        self.assertEqual(len(self.calls),1)
        self.bot.send_message.assert_awaited_once()

    async def test_insufficient_stock_price_or_expired_economics_holds_without_purchase(self):
        limited=await self.paid('quota')
        self.preflight.side_effect=ProviderRateLimited(60)
        await self.worker.tick()
        self.assertEqual(self.job(limited)['state'],'queued')
        self.assertIsNone(self.service.read(101,limited.id)['hold_reason'])
        self.preflight.side_effect=None
        self.assertEqual(await self.worker.tick(),0)
        self.now[0]+=61
        await self.worker.tick()
        self.assertEqual(len(self.calls),1)
        attempt=await self.paid()
        self.preflight.return_value=replace(self.item,product=replace(self.item.product,stock=Decimal(0)))
        await self.worker.tick()
        self.preflight.return_value=self.item
        await self.worker.tick()
        self.assertEqual(len(self.calls),1)
        self.assertEqual(self.job(attempt)['state'],'queued')
        self.assertEqual(self.service.read(101,attempt.id)['hold_reason'],'preflight_requires_review')

    async def test_purchase_timeout_is_held_across_restart_without_post_retry(self):
        attempt=await self.paid()
        self.response='timeout'
        await self.worker.tick()
        await StarsOrderWorker(self.gateway(),adapters={'bite_store':self.purchase},preflight=self.preflight).tick()
        self.assertEqual(len(self.calls),1)
        self.assertEqual(self.job(attempt)['state'],'review')
        self.bot.send_message.assert_not_awaited()

    async def test_supplier_failed_or_invalid_delivery_never_completes_order(self):
        for response in ('error','bad_amount'):
            with self.subTest(response=response):
                attempt=await self.paid(response)
                self.response=response
                self.purchase.pause=0
                await self.worker.tick()
                self.assertEqual(self.job(attempt)['state'],'review')
        self.bot.send_message.assert_not_awaited()

    async def test_known_supplier_reference_recovers_by_get_without_repurchase(self):
        attempt=await self.paid()
        self.response='processing'
        await self.worker.tick()
        self.assertEqual(self.job(attempt)['state'],'review')
        self.purchase.pause=0
        self.response='delivered'
        await self.worker.recover(101,attempt.id)
        await self.worker.tick()
        self.assertEqual([r.method for r in self.calls],['POST','GET'])
        self.assertEqual(self.job(attempt)['delivery_state'],'sent')

    async def test_failed_or_uncertain_telegram_delivery_never_rebuys_or_resends(self):
        attempt=await self.paid()
        self.bot.send_message.side_effect=TimeoutError('may have sent')
        await self.worker.tick()
        await StarsOrderWorker(self.gateway(),adapters={'bite_store':self.purchase},preflight=self.preflight).tick()
        self.assertEqual(len(self.calls),1)
        self.bot.send_message.assert_awaited_once()
        self.assertEqual(self.job(attempt)['delivery_state'],'review')

    async def test_independent_purchase_and_delivery_flags_remain_enforced(self):
        attempt=await self.paid()
        disabled=self.gateway(options=replace(self.options,purchase=False,delivery=False))
        await StarsOrderWorker(disabled,adapters={'bite_store':self.purchase},preflight=self.preflight).tick()
        self.assertEqual(self.calls,[])
        self.bot.send_message.assert_not_awaited()
        self.assertEqual(self.job(attempt)['state'],'queued')

    async def test_admin_refund_is_persistent_unique_and_blocks_purchase(self):
        attempt=await self.paid()
        with self.assertRaises(PermissionError):
            await self.service.refund(202,frozenset((999,)),101,attempt.id)
        self.assertTrue(await self.service.refund(999,frozenset((999,)),101,attempt.id))
        self.assertFalse(await self.gateway().refund(999,frozenset((999,)),101,attempt.id))
        await self.worker.tick()
        self.bot.refund_star_payment.assert_awaited_once_with(user_id=101,telegram_payment_charge_id='c-one')
        self.assertEqual(self.calls,[])
        self.no_wallet()
        other=await self.paid('already-dispatched')
        await self.worker.tick()
        with self.assertRaises(ValueError):
            await self.service.refund(999,frozenset((999,)),101,other.id)
        self.bot.refund_star_payment.assert_awaited_once()
        self.assertTrue(await self.service.refund(999,frozenset((999,)),101,other.id,reviewed_after_dispatch=True))
        self.assertIsNone(self.worker.orders.delivery(101,self.bot_order_id(other)))
        with self.db.connect() as c:
            self.assertEqual(c.execute('SELECT actor_id FROM stars_refunds WHERE charge_id=?',('c-already-dispatched',)).fetchone()[0],999)

    async def test_refund_timeout_stays_uncertain_after_restart_without_retry(self):
        attempt=await self.paid()
        self.bot.refund_star_payment.side_effect=TimeoutError('may have refunded')
        with self.assertRaises(TimeoutError):
            await self.service.refund(999,frozenset((999,)),101,attempt.id)
        self.assertFalse(await self.gateway().refund(999,frozenset((999,)),101,attempt.id))
        self.assertEqual(self.service.read(101,attempt.id)['refund_state'],'uncertain')
        self.bot.refund_star_payment.assert_awaited_once()

    async def test_schema_reinitializes_preserves_rows_and_never_promotes_test_to_live(self):
        attempt=await self.paid()
        self.db.initialize()
        install_stars(self.db,origin='test',bot_id=777,actor_id=999)
        self.assertEqual(self.count('payment_receipts'),1)
        with self.assertRaises(ValueError):
            install_stars(self.db,origin='live',bot_id=777,actor_id=999)
        self.assertEqual(self.attempts.get(101,attempt.id).status,'paid')
        with self.db.connect() as c:
            self.assertEqual(c.execute('PRAGMA foreign_key_check').fetchall(),[])

    async def test_removed_stars_guard_is_detected_not_silently_repaired(self):
        with self.db.connect() as c:
            c.execute('DROP TRIGGER stars_receipt_guard')
        with self.assertRaises(SchemaCompatibilityError):
            self.db.initialize()

    async def test_public_selector_contains_only_stars_and_cancel_no_wallet_or_usdt(self):
        screen=stars_screen(self.item,1,self.item.sale_price,'a'*16)
        callbacks=[b.callback_data for row in screen.markup.inline_keyboard for b in row]
        self.assertEqual(callbacks,['demo:stars:'+'a'*16,'demo:cancel:'+'a'*16])
        self.assertNotIn('Wallet',screen.text)
        self.assertNotIn('USDT',screen.text)

    async def test_actual_application_uses_wallet_bep20_preview_without_stars_invoices_or_network(self):
        def deny_request(request):
            raise AssertionError('Application construction must not contact Telegram')

        def isolated_request(*args,**kwargs):
            request=HTTPXRequest(*args,**kwargs,httpx_kwargs={
                'transport':httpx.MockTransport(deny_request),'trust_env':False})
            self.addAsyncCleanup(request.shutdown)
            return request

        disabled={'STARS_'+name+'_ENABLED':'false' for name in (
            'INVOICES','SETTLEMENT','PURCHASE','DELIVERY','REFUNDS')}
        # No borrar variables Windows/OpenSSL. Construir los dos clientes del
        # SDK con transporte local; interceptar send() seria demasiado tarde
        # porque el transporte real ya habria inicializado SSL en __init__.
        disabled['STARS_INVOICES_ENABLED']='true'  # Ni una bandera antigua reactiva facturas en este recorrido.
        with patch.dict('os.environ',disabled), \
                patch('telegram.ext._applicationbuilder.HTTPXRequest',side_effect=isolated_request) as requests, \
                patch('httpx._client.AsyncHTTPTransport',side_effect=AssertionError('No real HTTP transport')) as real_transport:
            app=build_application(Settings(token='123456:'+'A'*35),self.db,ProviderRegistry(()))
        self.assertEqual(requests.call_count,2)
        real_transport.assert_not_called()
        self.addAsyncCleanup(app.post_shutdown,app)
        handlers=next(h.callback.__self__ for h in app.handlers[0] if getattr(h.callback,'__name__','')=='start')
        self.assertTrue(handlers.commercial_checkout)
        self.assertIsNone(app.bot_data['stars'].service)
        self.assertFalse(app.bot_data['stars'].options.invoices)
        self.assertIsNone(handlers.wallet_payments)
        self.assertIsNone(handlers.checkout_fees)

    async def test_old_stars_and_binance_callbacks_cannot_create_attempts_or_invoices(self):
        handlers=BotHandlers(Settings(),self.db,ProviderRegistry(()),commercial_checkout=True)
        anchor=SimpleNamespace(message_id=42)
        session=handlers.purchases.open((101,101),self.item,'catalog:show:'+self.item.key,anchor)
        session=handlers.purchases.update(session,stage='payment',quantity=1,quoted_total=self.item.sale_price,quoted_item=self.item,anchor=anchor)
        query=SimpleNamespace(message=anchor,answer=AsyncMock())
        update=SimpleNamespace(callback_query=query,effective_user=SimpleNamespace(id=101),effective_chat=SimpleNamespace(id=101,type='private'))
        for action in ('stars','binance','paymentid'):
            await handlers._purchase_callback(update,'demo:'+action+':'+session.token,'es')
        self.assertEqual(self.count('payment_attempts'),0)
        self.assertEqual(query.answer.await_count,3)
        self.assertIn('DEMO',query.answer.await_args_list[0].args[0])
        self.assertTrue(all('disponible' in call.args[0] for call in query.answer.await_args_list[1:]))
        self.bot.send_invoice.assert_not_awaited()

    async def test_telegram_precheckout_and_success_handlers_share_the_same_coordinator(self):
        attempt=await self.invoice()
        bridge=StarsTelegram(Settings(),SimpleNamespace(),self.bot,{})
        bridge.service=self.service
        row=self.service.read(101,attempt.id)
        query=SimpleNamespace(from_user=SimpleNamespace(id=101),invoice_payload=row['payload'],currency='XTR',
            total_amount=row['stars'],id='bridge-query',answer=AsyncMock())
        await bridge.precheckout(SimpleNamespace(pre_checkout_query=query),None)
        query.answer.assert_awaited_once_with(ok=True)
        message=SimpleNamespace(chat=SimpleNamespace(id=101,type='private'),forward_origin=None,
            successful_payment=self.payment(attempt),date=datetime.fromtimestamp(self.now[0],UTC),reply_text=AsyncMock())
        update=SimpleNamespace(effective_message=message,effective_user=SimpleNamespace(id=101,is_bot=False))
        message.reply_text.side_effect=TimeoutError('acknowledgement failed after commit')
        with self.assertRaises(TimeoutError):
            await bridge.successful(update,None)
        message.reply_text.side_effect=None
        await bridge.successful(update,None)
        await self.worker.tick()
        self.assertEqual(self.count('payment_receipts'),1)
        self.assertEqual(self.count('purchase_jobs'),1)
        self.assertEqual(self.job(attempt)['delivery_state'],'sent')
        self.assertEqual(self.bot.send_message.call_args.kwargs['chat_id'],101)

    async def test_support_is_available_without_enabling_payments(self):
        bridge=StarsTelegram(Settings(support_contact='Contactar al propietario'),SimpleNamespace(),self.bot,{})
        message=SimpleNamespace(reply_text=AsyncMock())
        await bridge.support(SimpleNamespace(effective_message=message),None)
        self.assertIn('Contactar al propietario',message.reply_text.call_args.args[0])
        self.assertIsNone(bridge.service)
        self.bot.refund_star_payment.assert_not_awaited()

    async def test_bite_real_transport_is_disabled_by_default_and_mock_cannot_claim_live(self):
        request=FulfillmentRequest('bite_store','87',1,'checkout:'+'a'*32,Money(Decimal('.5'),'USD'))
        for adapter in (BitePurchase('synthetic-key'),BitePurchase('synthetic-key',enabled=True,contract_approved=True,transport=httpx.MockTransport(self.http))):
            with self.assertRaises(FinancialOperationsDisabled):
                await adapter.fulfill(request)
        self.assertEqual(self.calls,[])

    async def test_official_transaction_history_recovers_lost_update_without_duplicate_payment(self):
        attempt=await self.invoice()
        self.assertTrue(self.approve(attempt))
        payload=self.service.read(101,attempt.id)['payload']
        partner=TransactionPartnerUser('invoice_payment',User(101,'Test',False),invoice_payload=payload)
        transaction=StarTransaction('recovered-charge',87,datetime.fromtimestamp(self.now[0],UTC),source=partner)
        self.bot.get_star_transactions.return_value=StarTransactions((transaction,))
        await self.service.recover_payments()
        self.now[0]+=61
        await self.gateway().recover_payments()
        self.assertEqual(self.count('payment_receipts'),1)
        self.assertEqual(self.count('purchase_jobs'),1)
        self.no_wallet()

    async def test_history_without_invoice_attribution_never_authorizes_by_amount(self):
        attempt=await self.invoice()
        self.assertTrue(self.approve(attempt))
        partner=TransactionPartnerUser('invoice_payment',User(101,'Test',False))
        transaction=StarTransaction('unattributed',87,datetime.fromtimestamp(self.now[0],UTC),source=partner)
        self.bot.get_star_transactions.return_value=StarTransactions((transaction,))
        await self.service.recover_payments()
        self.assertEqual(self.count('payment_receipts'),0)

    async def test_authenticated_refund_event_resolves_uncertain_refund_without_another_refund(self):
        attempt=await self.paid()
        self.bot.refund_star_payment.side_effect=TimeoutError('uncertain')
        with self.assertRaises(TimeoutError):
            await self.service.refund(999,frozenset((999,)),101,attempt.id)
        row=self.service.read(101,attempt.id)
        evidence=RefundedPayment('XTR',87,row['payload'],'c-one')
        self.service.record_refund(101,evidence)
        self.service.record_refund(101,evidence)
        self.assertEqual(self.service.read(101,attempt.id)['refund_state'],'refunded')
        self.assertEqual(self.count('stars_refunds'),1)
        self.bot.refund_star_payment.assert_awaited_once()

    async def test_sale_gate_blocks_manual_files_unknown_modes_and_missing_quote_before_invoice(self):
        for index,mode in enumerate(('manual','file',None,'unknown','email_password')):
            item=replace(self.item,product=replace(self.item.product,product_type=mode))
            with self.subTest(mode=mode),self.assertRaises(ValueError):
                await self.service.invoice(101,item,1,item.sale_price,'unsupported-'+str(index))
            screen=stars_screen(item,1,item.sale_price,'a'*16)
            self.assertEqual([b.callback_data for row in screen.markup.inline_keyboard for b in row],['demo:cancel:'+'a'*16])
        missing=replace(self.item,product=replace(self.item.product,quoted_quantity=None))
        with self.assertRaises(ValueError):
            await self.service.invoice(101,missing,1,missing.sale_price,'unknown-quote')
        zero=replace(self.item,product=replace(self.item.product,cost=Money(Decimal(0),'USD')))
        with self.assertRaises(ValueError):
            await self.service.invoice(101,zero,1,zero.sale_price,'unsupported-zero-supplier-cost')
        self.bot.send_invoice.assert_not_awaited()
        self.assertEqual(self.count('payment_attempts'),0)

    async def test_catalog_automatic_and_text_are_modes_not_content_format_identifiers(self):
        attempt=await self.paid()
        await self.worker.tick()
        self.assertEqual((self.job(attempt)['state'],self.job(attempt)['delivery_state']),('completed','sent'))
        original='unaltered|value:cookie;token=synthetic'
        request=FulfillmentRequest('bite_store','87',1,'checkout:'+'a'*32,Money(Decimal('.5'),'USD'),'text')
        result=self.purchase._parse({'ok':True,'orderId':'43','status':'delivered','amount':Decimal('.5'),
            'deliveredKeys':[original]},request)
        self.assertEqual(result.units,(original,))
        self.assertIsNone(result.format_label)
        self.assertEqual(len(self.calls),1)
        self.no_wallet()

    async def test_sale_gate_rechecks_changed_delivery_mode_before_supplier_purchase(self):
        attempt=await self.paid()
        self.preflight.return_value=replace(self.item,product=replace(self.item.product,product_type='file'))
        await self.worker.tick()
        self.assertEqual(self.calls,[])
        self.bot.send_message.assert_not_awaited()
        self.assertEqual(self.service.read(101,attempt.id)['hold_reason'],'preflight_requires_review')
        self.assertEqual(self.count('payment_receipts'),1)
        self.no_wallet()

    async def test_stars_startup_rejects_invalid_economic_evidence_before_activation(self):
        settings=Settings(support_contact='Synthetic support',admin_ids=frozenset((999,)),bite_store_api_key='synthetic-bite-key')
        handlers=SimpleNamespace(payment_attempts=self.attempts,stars_fresh_item=self.preflight)
        environment={'STARS_'+name+'_ENABLED':'true' for name in ('INVOICES','SETTLEMENT','PURCHASE','DELIVERY','REFUNDS')}
        environment.update(STARS_BITE_CONTRACT_APPROVED='true',STARS_NET_USD_PER_STAR='0.01',STARS_FIXED_COST_USD='0.10',
            STARS_ECONOMICS_EXPIRES_AT=str(self.now[0]+600),STARS_ECONOMICS_REFERENCE='synthetic-review',
            SUPPLIER_TOPUP_WAIT_ENABLED='true')
        with patch('jv_supply.stars_telegram.time.time',return_value=self.now[0]):
            for change in ({'STARS_ECONOMICS_EXPIRES_AT':str(self.now[0])},{'STARS_NET_USD_PER_STAR':'NaN'},
                    {'STARS_FIXED_COST_USD':'-1'},{'STARS_ECONOMICS_REFERENCE':' '}):
                with self.subTest(change=change),self.assertRaises(ValueError):
                    StarsTelegram(settings,handlers,self.bot,dict(environment,**change))
            valid=StarsTelegram(settings,handlers,self.bot,environment)
            self.assertIsNotNone(valid.service)
            # Construccion no publica facturas, compra ni inicia el worker.
            self.assertIsNone(valid.task)
        self.bot.send_invoice.assert_not_awaited()
        self.assertEqual(self.count('payment_attempts'),0)

    async def test_bite_factory_uses_existing_settings_without_enabling_purchase(self):
        settings=Settings(bite_store_api_key='synthetic-configured-bite-key')
        request=FulfillmentRequest('bite_store','87',1,'checkout:'+'a'*32,Money(Decimal('0.50'),'USD'),'automatic')
        disabled=BitePurchase.from_settings(settings)
        with self.assertRaises(FinancialOperationsDisabled):
            await disabled.fulfill(request)
        self.assertEqual(self.calls,[])
        self.assertNotIn(settings.bite_store_api_key,repr(settings))
        def response(http_request):
            self.assertEqual(http_request.headers['x-api-key'],settings.bite_store_api_key)
            return self.http(http_request)
        configured=BitePurchase.from_settings(settings,enabled=True,contract_approved=True,testing=True,
            transport=httpx.MockTransport(response))
        self.assertEqual((await configured.fulfill(request)).status,'completed')
        self.assertEqual(len(self.calls),1)

    async def test_supplier_recovery_requires_a_paid_checkout_before_get(self):
        attempt=await self.invoice()
        with self.assertRaises(ValueError):
            await self.worker.recover(101,attempt.id)
        self.assertEqual(self.calls,[])
        self.assertEqual(self.count('payment_receipts'),0)
        self.bot.send_message.assert_not_awaited()

    async def test_supplier_recovery_rejects_uncertain_refund_before_get(self):
        attempt=await self.paid()
        self.response='processing'
        await self.worker.tick()
        self.assertEqual(self.job(attempt)['state'],'review')
        self.bot.refund_star_payment.side_effect=TimeoutError('synthetic-refund-uncertain')
        with self.assertRaises(TimeoutError):
            await self.service.refund(999,frozenset((999,)),101,attempt.id,reviewed_after_dispatch=True)
        self.assertEqual(self.service.read(101,attempt.id)['refund_state'],'uncertain')
        with self.assertRaises(ValueError):
            await self.worker.recover(101,attempt.id)
        self.assertEqual([r.method for r in self.calls],['POST'])
        self.assertEqual(self.job(attempt)['state'],'review')
        self.bot.send_message.assert_not_awaited()

    async def test_hold_during_supplier_get_prevents_committing_credentials_or_delivery(self):
        attempt=await self.paid()
        self.response='processing'
        await self.worker.tick()
        self.response='delivered'
        self.purchase.pause=0
        original=self.purchase.recover
        async def held(request,reference):
            result=await original(request,reference)
            with self.db.connect() as c:
                c.execute("UPDATE stars_checkouts SET hold_reason='synthetic_support_review' WHERE attempt_id=?",(attempt.id,))
            return result
        with patch.object(self.purchase,'recover',side_effect=held):
            with self.assertRaises(ValueError):
                await self.worker.recover(101,attempt.id)
        self.assertEqual([r.method for r in self.calls],['POST','GET'])
        self.assertEqual(self.job(attempt)['state'],'review')
        self.assertIsNone(self.worker.orders.delivery(101,self.bot_order_id(attempt)))
        with self.db.connect() as c:
            self.assertIsNone(c.execute('SELECT delivery_content FROM order_details WHERE order_id=?',
                (self.bot_order_id(attempt),)).fetchone()[0])
        self.bot.send_message.assert_not_awaited()

    async def test_uncertain_refund_hides_previous_delivery_in_common_order_reader(self):
        attempt=await self.paid()
        await self.worker.tick()
        order_id=self.bot_order_id(attempt)
        self.assertIsNotNone(self.worker.orders.delivery(101,order_id))
        self.bot.refund_star_payment.side_effect=TimeoutError('synthetic-refund-uncertain')
        with self.assertRaises(TimeoutError):
            await self.service.refund(999,frozenset((999,)),101,attempt.id,reviewed_after_dispatch=True)
        self.assertIsNone(self.worker.orders.delivery(101,order_id))
        self.assertIsNone(OrderRepository(self.db).delivery(101,order_id))
        self.assertEqual(self.job(attempt)['delivery_state'],'sent')
        self.assertEqual(len(self.calls),1)

    async def test_private_admin_recovery_delivers_to_original_buyer_once_without_rebuying(self):
        attempt=await self.paid()
        self.response='processing'
        await self.worker.tick()
        bridge=StarsTelegram(Settings(admin_ids=frozenset((999,))),SimpleNamespace(),self.bot,{})
        bridge.service,bridge.worker=self.service,self.worker
        message=SimpleNamespace(chat=SimpleNamespace(id=999,type='private'),forward_origin=None,reply_text=AsyncMock())
        update=SimpleNamespace(effective_user=SimpleNamespace(id=999,is_bot=False),effective_message=message)
        context=SimpleNamespace(args=[attempt.id])
        self.response='delivered'
        self.purchase.pause=0
        await bridge.recover_command(update,context)
        self.assertEqual([r.method for r in self.calls],['POST','GET'])
        self.bot.send_message.assert_awaited_once()
        self.assertEqual(self.bot.send_message.await_args.kwargs['chat_id'],101)
        self.assertEqual(self.job(attempt)['delivery_state'],'sent')
        await bridge.recover_command(update,context)
        self.assertEqual([r.method for r in self.calls],['POST','GET'])
        self.bot.send_message.assert_awaited_once()
        self.assertTrue(all('SYNTHETIC-UNIT' not in call.args[0] for call in message.reply_text.await_args_list))
        self.no_wallet()

    async def test_admin_recovery_rejects_unprivileged_group_and_disabled_service(self):
        with patch.object(self.worker,'recover',new=AsyncMock()) as recovery:
            for actor,chat_type,enabled in ((202,'private',True),(999,'group',True),(999,'private',False)):
                bridge=StarsTelegram(Settings(admin_ids=frozenset((999,))),SimpleNamespace(),self.bot,{})
                if enabled:
                    bridge.service,bridge.worker=self.service,self.worker
                message=SimpleNamespace(chat=SimpleNamespace(id=actor,type=chat_type),forward_origin=None,reply_text=AsyncMock())
                update=SimpleNamespace(effective_user=SimpleNamespace(id=actor,is_bot=False),effective_message=message)
                await bridge.recover_command(update,SimpleNamespace(args=['a'*32]))
                self.assertIsNone(bridge.task)
            recovery.assert_not_awaited()
        self.assertEqual(self.calls,[])
        self.bot.send_message.assert_not_awaited()

    async def test_existing_registration_exposes_only_private_admin_recovery_without_activation(self):
        bridge=StarsTelegram(Settings(admin_ids=frozenset((999,))),SimpleNamespace(),self.bot,{})
        handlers=[]
        bridge.register(SimpleNamespace(add_handler=handlers.append))
        recovery=[h for h in handlers if 'recoverpurchase' in getattr(h,'commands',())]
        self.assertEqual(len(recovery),1)
        self.assertEqual(recovery[0].callback,bridge.recover_command)
        self.assertIsNone(bridge.service)
        self.assertIsNone(bridge.worker)
        self.assertIsNone(bridge.task)
        self.assertEqual(self.calls,[])

    def supplier_wait_worker(self):
        from jv_supply.stars_schema import install_supplier_topups
        install_supplier_topups(self.db)
        self.worker=StarsOrderWorker(self.service,adapters={'bite_store':self.purchase},preflight=self.preflight,
            manual_supplier_topup=True)
        return self.worker

    def supplier_rows(self,table):
        if table not in ('supplier_topup_waits','supplier_topup_notices'):
            raise ValueError('Test table not allowed')
        with self.db.connect() as c:
            return [dict(r) for r in c.execute('SELECT * FROM '+table+' ORDER BY rowid')]

    async def waiting_supplier_order(self):
        self.supplier_wait_worker()
        self.purchase.available_balance.return_value=Money(Decimal(0),'USD')
        attempt=await self.paid()
        await self.worker.tick()
        return attempt

    async def test_supplier_topup_paid_without_funds_waits_before_creating_supplier_order(self):
        attempt=await self.waiting_supplier_order()
        self.assertEqual(self.supplier_rows('supplier_topup_waits')[0]['state'],'awaiting_supplier_topup')
        self.assertEqual(self.supplier_rows('supplier_topup_waits')[0]['reason'],'insufficient_balance')
        self.assertEqual(self.job(attempt)['state'],'queued')
        self.assertEqual(self.count('orders'),0)
        self.assertEqual(self.calls,[])
        self.assertEqual(self.count('payment_receipts'),1)
        self.no_wallet()

    async def test_supplier_topup_private_admin_notice_and_customer_wait_are_deduplicated(self):
        attempt=await self.waiting_supplier_order()
        admin=[c.kwargs['text'] for c in self.bot.send_message.await_args_list if c.kwargs['chat_id']==999]
        customer=[c.kwargs['text'] for c in self.bot.send_message.await_args_list if c.kwargs['chat_id']==101]
        self.assertEqual(len(admin),1)
        for value in ('Bite Store','Synthetic','Cantidad: 1','0.50 USD','Saldo disponible: 0 USD',attempt.id,'/resumeorder '):
            self.assertIn(value,admin[0])
        self.assertNotIn('SYNTHETIC-UNIT',admin[0])
        self.assertNotIn('synthetic-bite-key',admin[0])
        self.assertEqual(len(customer),1)
        self.assertIn('No vuelvas a pagar',customer[0])
        await self.worker.tick()
        self.assertEqual(self.bot.send_message.await_count,2)
        self.assertTrue(all(n['state']=='sent' for n in self.supplier_rows('supplier_topup_notices')))

    async def test_supplier_topup_resume_after_verified_funds_buys_and_delivers_once(self):
        attempt=await self.waiting_supplier_order()
        self.purchase.available_balance.return_value=Money(Decimal('5'),'USD')
        self.assertTrue(self.worker.orders.request_supplier_resume(999,frozenset((999,)),attempt.id))
        await self.worker.tick()
        await self.worker.tick()
        self.assertEqual([c.method for c in self.calls],['POST'])
        self.assertEqual(self.job(attempt)['delivery_state'],'sent')
        self.assertEqual(self.supplier_rows('supplier_topup_waits')[0]['state'],'closed')
        deliveries=[c for c in self.bot.send_message.await_args_list if 'SYNTHETIC-UNIT' in c.kwargs['text']]
        self.assertEqual([c.kwargs['chat_id'] for c in deliveries],[101])
        self.assertEqual(self.count('payment_receipts'),1)
        self.assertEqual(self.count('stars_charges'),1)
        self.no_wallet()

    async def test_supplier_topup_unknown_balance_is_not_zero_or_sufficient(self):
        self.supplier_wait_worker()
        self.purchase.available_balance.return_value=None
        attempt=await self.paid()
        await self.worker.tick()
        wait=self.supplier_rows('supplier_topup_waits')[0]
        self.assertIsNone(wait['balance_amount'])
        self.assertEqual(wait['reason'],'balance_unknown')
        admin=next(c.kwargs['text'] for c in self.bot.send_message.await_args_list if c.kwargs['chat_id']==999)
        self.assertIn('Saldo disponible: NO VERIFICADO',admin)
        self.assertIn('Faltante: NO CALCULABLE',admin)
        self.worker.orders.request_supplier_resume(999,frozenset((999,)),attempt.id)
        await self.worker.tick()
        self.assertEqual(self.calls,[])
        self.assertEqual(self.supplier_rows('supplier_topup_waits')[0]['state'],'awaiting_supplier_topup')

    async def test_supplier_topup_http_200_untyped_balance_still_never_purchases(self):
        self.supplier_wait_worker()
        del self.purchase.available_balance  # Metodo real: GET, sin modelo de saldo inventado.
        attempt=await self.paid()
        await self.worker.tick()
        self.assertEqual([c.method for c in self.calls],['GET'])
        self.assertEqual(self.calls[0].url.path,'/v1/balance')
        self.assertEqual(self.supplier_rows('supplier_topup_waits')[0]['reason'],'balance_unknown')
        self.assertEqual(self.job(attempt)['state'],'queued')

    async def test_supplier_topup_stock_exhausted_while_waiting_requires_review(self):
        attempt=await self.waiting_supplier_order()
        self.preflight.return_value=replace(self.item,product=replace(self.item.product,stock=Decimal(0),available=False))
        self.purchase.available_balance.return_value=Money(Decimal('5'),'USD')
        self.worker.orders.request_supplier_resume(999,frozenset((999,)),attempt.id)
        await self.worker.tick()
        self.assertEqual(self.calls,[])
        self.assertEqual(self.service.read(101,attempt.id)['hold_reason'],'preflight_requires_review')

    async def test_supplier_topup_unprofitable_price_change_preserves_original_charge(self):
        attempt=await self.waiting_supplier_order()
        self.preflight.return_value=replace(self.item,product=replace(self.item.product,cost=Money(Decimal('5'),'USD')))
        self.purchase.available_balance.return_value=Money(Decimal('50'),'USD')
        self.worker.orders.request_supplier_resume(999,frozenset((999,)),attempt.id)
        await self.worker.tick()
        self.assertEqual(self.calls,[])
        self.assertEqual(self.count('stars_charges'),1)
        self.assertEqual(self.count('payment_receipts'),1)
        self.assertEqual(self.service.read(101,attempt.id)['hold_reason'],'preflight_requires_review')

    async def test_supplier_topup_double_resume_and_concurrent_workers_only_claim_once(self):
        attempt=await self.waiting_supplier_order()
        self.purchase.available_balance.return_value=Money(Decimal('5'),'USD')
        self.assertTrue(self.worker.orders.request_supplier_resume(999,frozenset((999,)),attempt.id))
        self.assertFalse(self.worker.orders.request_supplier_resume(999,frozenset((999,)),attempt.id))
        await asyncio.gather(self.worker.tick(),self.worker.tick())
        self.assertEqual(len(self.calls),1)
        self.assertEqual(self.job(attempt)['delivery_state'],'sent')
        self.assertEqual(sum('SYNTHETIC-UNIT' in c.kwargs['text'] for c in self.bot.send_message.await_args_list),1)

    async def test_supplier_topup_restart_preserves_wait_until_admin_requests_recheck(self):
        attempt=await self.waiting_supplier_order()
        self.purchase.available_balance.return_value=Money(Decimal('5'),'USD')
        restarted=StarsOrderWorker(self.gateway(),adapters={'bite_store':self.purchase},preflight=self.preflight,manual_supplier_topup=True)
        await restarted.tick()
        self.assertEqual(self.calls,[])
        restarted.orders.request_supplier_resume(999,frozenset((999,)),attempt.id)
        await restarted.tick()
        self.assertEqual(len(self.calls),1)
        self.assertEqual(self.job(attempt)['delivery_state'],'sent')

    async def test_supplier_topup_uncertain_purchase_cannot_be_requeued(self):
        attempt=await self.waiting_supplier_order()
        self.purchase.available_balance.return_value=Money(Decimal('5'),'USD')
        self.worker.orders.request_supplier_resume(999,frozenset((999,)),attempt.id)
        self.response='timeout'
        await self.worker.tick()
        self.assertEqual(self.job(attempt)['state'],'review')
        with self.assertRaises(ValueError):
            self.worker.orders.request_supplier_resume(999,frozenset((999,)),attempt.id)
        await self.worker.tick()
        self.assertEqual(len(self.calls),1)

    async def test_supplier_topup_private_resume_command_only_enqueues_for_authorized_admin(self):
        attempt=await self.waiting_supplier_order()
        bridge=StarsTelegram(Settings(admin_ids=frozenset((999,))),SimpleNamespace(),self.bot,{})
        bridge.service,bridge.worker=self.service,self.worker
        for actor in (202,999,999):
            message=SimpleNamespace(chat=SimpleNamespace(id=actor,type='private'),forward_origin=None,reply_text=AsyncMock())
            update=SimpleNamespace(effective_user=SimpleNamespace(id=actor,is_bot=False),effective_message=message)
            await bridge.resume_command(update,SimpleNamespace(args=[attempt.id]))
            if actor==202:
                self.assertEqual(self.supplier_rows('supplier_topup_waits')[0]['state'],'awaiting_supplier_topup')
        self.assertEqual(self.supplier_rows('supplier_topup_waits')[0]['state'],'recheck_requested')
        self.assertEqual(self.calls,[])  # El comando no ejecuta GET/POST ni otro cobro.

    async def test_supplier_topup_canboso_missing_contract_never_uses_bite_adapter(self):
        from tests.complete_demo_support import CompleteDemo
        from jv_supply.stars_schema import install_supplier_topups
        runtime=CompleteDemo(enabled=True)
        self.addCleanup(runtime.close)
        install_supplier_topups(runtime.database)
        update=await runtime.select('canboso')
        await runtime.quantity('1')
        await runtime.choose(update,'USDT (BEP20)')
        reference=runtime.fixture.session(101).attempt_id
        runtime.state(reference,'finished',ipn=True)
        self.assertEqual((await runtime.check(101,reference)).status,'paid')
        runtime.purchase.manual_supplier_topup=True
        runtime.purchase.adapters.pop('canboso')
        await runtime.purchase.fulfill(101,reference)
        sender=AsyncMock(return_value=99)
        runtime.output.sender=SimpleNamespace(send_private=sender)
        await runtime.output.notify_supplier_waits()
        with runtime.database.connect() as c:
            wait=c.execute('SELECT * FROM supplier_topup_waits').fetchone()
        self.assertEqual(wait['reason'],'contract_unverified')
        self.assertTrue(any('Canboso' in c.args[1].text for c in sender.await_args_list))
        runtime.handlers.orders.request_supplier_resume(999,frozenset((999,)),reference)
        await runtime.purchase.fulfill(101,reference)
        self.assertEqual(runtime.supplier_calls,[])

    async def test_supplier_topup_uncertain_notice_is_not_resent(self):
        self.supplier_wait_worker()
        self.purchase.available_balance.return_value=Money(Decimal(0),'USD')
        async def uncertain(**values):
            if values['chat_id']==999:
                raise TimeoutError('synthetic-notice-may-have-been-received')
            return SimpleNamespace(message_id=100)
        self.bot.send_message.side_effect=uncertain
        await self.paid()
        await self.worker.tick()
        await self.worker.tick()
        self.assertEqual(self.bot.send_message.await_count,2)
        self.assertEqual(next(n for n in self.supplier_rows('supplier_topup_notices') if n['role']=='admin')['state'],'uncertain')

    async def test_supplier_topup_notice_crash_expires_to_uncertain_without_resend(self):
        self.supplier_wait_worker()
        attempt=await self.paid()
        self.worker.orders._wait_supplier_topup(101,attempt.id,Money(Decimal(0),'USD'),'insufficient_balance',frozenset((999,)),self.now[0])
        notice=self.worker.orders._claim_supplier_notice(frozenset((999,)),self.now[0])
        self.assertEqual(notice['role'],'admin')
        await self.worker.tick()
        self.now[0]+=61
        await self.worker.tick()
        admin=next(n for n in self.supplier_rows('supplier_topup_notices') if n['role']=='admin')
        self.assertEqual(admin['state'],'uncertain')
        self.assertTrue(all(c.kwargs['chat_id']!=999 for c in self.bot.send_message.await_args_list))

    async def test_supplier_topup_migration_is_additive_idempotent_and_rejects_unknown_schema(self):
        from jv_supply.stars_schema import install_supplier_topups
        attempt=await self.waiting_supplier_order()
        before=self.supplier_rows('supplier_topup_waits')
        install_supplier_topups(self.db)
        self.assertEqual(self.supplier_rows('supplier_topup_waits'),before)
        with self.db.connect() as c:
            c.execute('ALTER TABLE supplier_topup_waits ADD COLUMN unexpected TEXT')
        with self.assertRaises(SchemaCompatibilityError):
            install_supplier_topups(self.db)
        self.assertEqual(self.supplier_rows('supplier_topup_waits')[0]['attempt_id'],attempt.id)

    async def test_supplier_topup_unknown_funds_cannot_use_prepaid_legacy_path(self):
        self.purchase.available_balance.return_value=None
        attempt=await self.paid()
        await self.worker.tick()
        self.assertEqual(self.calls,[])
        self.assertEqual(self.service.read(101,attempt.id)['hold_reason'],'supplier_funds_unverified')

    async def test_supplier_topup_unpaid_attempt_cannot_wait_or_request_purchase(self):
        self.supplier_wait_worker()
        attempt=await self.invoice()
        self.assertFalse(self.worker.orders._wait_supplier_topup(101,attempt.id,None,'balance_unknown',frozenset((999,)),self.now[0]))
        with self.assertRaises(ValueError):
            self.worker.orders.request_supplier_resume(999,frozenset((999,)),attempt.id)
        self.assertEqual(self.supplier_rows('supplier_topup_waits'),[])
        self.assertEqual(self.supplier_rows('supplier_topup_notices'),[])
        self.assertEqual(self.calls,[])
        self.bot.send_message.assert_not_awaited()

    async def test_supplier_topup_notices_share_persistent_three_second_recipient_limit(self):
        self.supplier_wait_worker()
        self.purchase.available_balance.return_value=Money(Decimal(0),'USD')
        await self.paid('first',101)
        await self.paid('second',202)
        await self.worker.tick()
        def admin_count():
            return sum(c.kwargs['chat_id']==999 for c in self.bot.send_message.await_args_list)
        self.assertEqual(admin_count(),1)
        self.now[0]+=2
        await self.worker.tick()
        self.assertEqual(admin_count(),1)
        self.now[0]+=1
        restarted=StarsOrderWorker(self.gateway(),adapters={'bite_store':self.purchase},preflight=self.preflight,manual_supplier_topup=True)
        await restarted.tick()
        self.assertEqual(admin_count(),2)
        self.assertTrue(all(n['state']=='sent' for n in self.supplier_rows('supplier_topup_notices')))
        self.assertEqual(self.calls,[])
