"""Binance organizado, evidencia Merchant y trabajos persistentes; todo simulado."""

import sqlite3
import asyncio
import unittest
from dataclasses import replace
from datetime import datetime,UTC
from email.utils import format_datetime
from types import SimpleNamespace
from decimal import Decimal,localcontext,ROUND_CEILING
from unittest.mock import AsyncMock, patch

from jv_supply.buttons import STYLE_SUPPORTED
from jv_supply.fulfillment import FulfillmentCoordinator, FulfillmentResult, DeliveryCoordinator
from jv_supply.orders import OrderRepository
from jv_supply.payment_ui import checkout_card, delivery_card, DIVIDER
from jv_supply.payment_verification import BinancePayConfig, SettlementTerms, EvidenceRejected, parse_merchant_order
from jv_supply.wallet import IdempotencyConflict, FinancialOperationsDisabled
from tests.test_checkout_flow import CheckoutSupport
from tests import test_payment_reconciliation as verifier_fixtures
from tests.ui_assertions import require_callback, visible_html
import httpx
from jv_supply.bot import BotHandlers
from jv_supply.config import Settings
from jv_supply.payments import ManualBinanceCheckout,PaymentAttempts
from jv_supply.purchase_conversation import PurchaseConversations


class ManualBinanceCheckoutTests(CheckoutSupport,unittest.IsolatedAsyncioTestCase):
    """Comprobantes/confirmacion/entrega reales de codigo con extremos falsos."""
    def setUp(self):
        super().setUp()
        for target in ('socket.getaddrinfo','socket.create_connection','socket.socket.connect','socket.socket.connect_ex'):
            guard=patch(target,side_effect=AssertionError('Sin servicios reales'))
            mocked=guard.start()
            self.addCleanup(guard.stop)
            self.addCleanup(mocked.assert_not_called)
        self.now=[1700000000]
        self.calls=[]
        self.bid='0.9997'
        self.ask='1.0001'
        self.fx_fault=None
        settings=Settings(admin_ids=frozenset((999,)),binance_pay_id='123456',binance_manual_enabled=True)
        self.handlers=BotHandlers(settings,self.flow.database,self.flow.registry,commercial_checkout=True)
        self.flow.handlers=self.handlers
        self.handlers.purchases=PurchaseConversations(clock=lambda:self.flow.now[0])
        self.handlers.payment_attempts.clock=lambda:self.now[0]
        self.handlers.users.register(999,'Administrador sintetico',None)
        self.service=self.new_service()
        self.service.install()
        self.handlers.manual_binance=self.service
        self.addAsyncCleanup(self.handlers.catalog_images.aclose)
        self.next_sent=5000
        self.next_admin_message=10000
        async def sent(**kwargs):
            self.next_sent+=1
            return SimpleNamespace(message_id=self.next_sent)
        self.flow.bot.send_message=AsyncMock(side_effect=sent)
        self.flow.bot.send_photo=AsyncMock(side_effect=sent)
        self.flow.bot.send_document=AsyncMock(side_effect=sent)

    def new_service(self):
        return ManualBinanceCheckout(self.handlers.payment_attempts,'123456',frozenset((999,)),
            enabled=True,testing=True,transport=httpx.MockTransport(self.fx),clock=lambda:self.now[0])

    def fx(self,request):
        self.calls.append(request)
        stamp=format_datetime(datetime.fromtimestamp(self.now[0],UTC),usegmt=True)
        headers={'Date':stamp}
        if self.fx_fault=='timeout':
            raise httpx.ReadTimeout('synthetic',request=request)
        if self.fx_fault=='429':
            return httpx.Response(429,headers={'Retry-After':'120'})
        if self.fx_fault=='stale':
            headers['Date']=format_datetime(datetime.fromtimestamp(self.now[0]-120,UTC),usegmt=True)
        if request.url.path=='/0/public/AssetPairs':
            return httpx.Response(200,headers=headers,json={'error':[],'result':{'USDTZUSD':{
                'base':'BTC' if self.fx_fault=='wrong_pair' else 'USDT','quote':'ZUSD','wsname':'USDT/USD','status':'online'}}})
        if request.url.path=='/0/public/Ticker':
            return httpx.Response(200,headers=headers,json={'error':[],'result':{'USDTZUSD':{'b':[self.bid,'1','1'],'a':[self.ask,'1','1']}}})
        raise AssertionError('Solo GET publicos documentados de cotizacion')

    async def seed_products(self):
        items=await self.flow.items()
        with self.flow.database.connect() as connection:
            for item in items:
                connection.execute('INSERT OR IGNORE INTO providers(id,name) VALUES(?,?)',(item.provider_id,'Synthetic'))
                connection.execute('INSERT OR IGNORE INTO products(provider_id,external_id,name,original_cost,currency) VALUES(?,?,?,?,?)',
                    (item.provider_id,item.product.external_id,item.product.name,str(item.product.cost.amount),item.product.cost.currency))
        return items

    async def opened(self,*,user=101,provider='canboso'):
        item=next(item for item in await self.seed_products() if item.provider_id==provider)
        # Cada escenario abre una ficha nueva, incluso tras un fallo de cotizacion.
        self.flow.next_message+=20
        update=await self.flow.open(item,user_id=user,message=self.flow.message(self.flow.next_message))
        self.flow.next_message+=2
        await self.flow.type_text('1',user_id=user)
        menu=self.flow.last()
        self.assertEqual([[b.text for b in row] for row in menu['reply_markup'].inline_keyboard],[['Wallet'],['Binance Pay']])
        screen=await self.flow.click(update,require_callback(menu['reply_markup'],text='Binance Pay'))
        return update,self.flow.session(user).attempt_id,screen

    def amount(self,reference,user=101):
        row=self.service.detail(user,reference)
        with localcontext() as context:
            context.prec=100
            return format(Decimal(row['usdt_units']).scaleb(-8),'f')

    async def uploaded(self,*,user=101,provider='canboso'):
        update,reference,screen=await self.opened(user=user,provider=provider)
        await self.flow.click(update,require_callback(screen['reply_markup'],text='📎 Enviar comprobante'))
        upload=next(row for row in self.rows('manual_binance_uploads') if row['attempt_id']==reference)
        image=SimpleNamespace(file_id='synthetic-photo-'+reference,file_unique_id='unique-'+reference,file_size=2048)
        self.flow.next_message+=50
        photo=self.flow.message(self.flow.next_message,photo=(image,),reply_to_message=SimpleNamespace(message_id=upload['message_id']))
        await self.handlers.manual_proof(self.flow.update(user_id=user,message=photo),self.flow.context)
        return reference,photo

    async def admin_action(self,reference,action,actor=999):
        update=self.flow.update('manual:'+action+':'+reference,user_id=actor)
        await self.handlers.callback(update,self.flow.context)
        return update

    async def admin_reply(self,reference,kind,text,actor=999):
        prompt=next(row for row in self.rows('manual_binance_prompts') if row['attempt_id']==reference and row['kind']==kind and row['admin_id']==actor)
        self.next_admin_message+=1
        message=self.flow.message(self.next_admin_message,text=text,reply_to_message=SimpleNamespace(message_id=prompt['message_id']))
        await self.handlers.purchase_message(self.flow.update(user_id=actor,message=message),self.flow.context)
        return message

    async def approve(self,reference,transaction='TRANSFER-SYNTHETIC-1',user=101):
        await self.admin_action(reference,'approve')
        await self.admin_reply(reference,'confirm','RECIBIDO '+transaction+' '+self.amount(reference,user))

    def assert_no_wallet_or_provider_purchase(self):
        self.assertEqual(self.rows('wallet_movements'),[])
        self.assertEqual(self.rows('wallet_payment_links'),[])
        self.assertEqual(self.rows('payment_credits'),[])
        self.assertTrue(all(request.method=='GET' and request.url.host=='api.kraken.com' for request in self.calls))
        self.assertTrue(all(row['provider_order_id'] is None for row in self.rows('orders')))

    async def test_public_screen_uses_verified_rate_without_changing_usd_prices(self):
        _,reference,screen=await self.opened()
        with localcontext() as context:
            context.prec=100
            expected=(Decimal('8')/Decimal(self.bid)).quantize(Decimal('0.00000001'),rounding=ROUND_CEILING)
        self.assertEqual(Decimal(self.amount(reference)),expected)
        self.assertIn('Total a pagar:',screen['text'])
        self.assertIn('Binance Pay ID: 123456',screen['text'])
        self.assertEqual(self.handlers.payment_attempts.get(101,reference).amount.amount,Decimal('8.00'))
        self.assertEqual([row[0].text for row in screen['reply_markup'].inline_keyboard],['📎 Enviar comprobante','❌ Cancelar pedido'])
        for forbidden in ('NOWPayments','BEP20','DEMO','UTC','mínimo','administrador','Consultar estado','0x'):
            self.assertNotIn(forbidden,screen['text'])
        self.assertEqual(self.rows('payment_receipts'),[])
        self.assert_no_wallet_or_provider_purchase()

    async def test_photo_is_only_evidence_and_private_admin_notification_is_unique(self):
        reference,photo=await self.uploaded()
        self.assertEqual(self.handlers.payment_attempts.get(101,reference).status,'verifying')
        self.assertEqual(self.rows('payment_receipts'),[])
        self.assertEqual(self.rows('purchase_jobs'),[])
        self.flow.bot.send_photo.assert_awaited_once()
        notice=self.flow.bot.send_photo.call_args.kwargs
        self.assertEqual(notice['chat_id'],999)
        self.assertIn(reference,notice['caption'])
        self.assertIn('101',notice['caption'])
        self.assertIn('NO verificado',notice['caption'])
        await self.handlers.manual_proof(self.flow.update(message=photo),self.flow.context)
        self.flow.bot.send_photo.assert_awaited_once()
        self.assert_no_wallet_or_provider_purchase()

    async def test_admin_confirm_then_private_credentials_once_for_each_provider(self):
        for index,provider in enumerate(('canboso','bite_store')):
            reference,_=await self.uploaded(provider=provider)
            await self.approve(reference,'TRANSFER-'+str(index))
            self.assertEqual(self.handlers.payment_attempts.get(101,reference).status,'paid')
            self.assertEqual(next(row for row in self.rows('purchase_jobs') if row['attempt_id']==reference)['state'],'review')
            await self.admin_action(reference,'deliver')
            await self.admin_reply(reference,'credentials','SYNTHETIC-CREDENTIALS-'+str(index))
            self.assertEqual(next(row for row in self.rows('purchase_jobs') if row['attempt_id']==reference)['delivery_state'],'sent')
            buyer=[call.kwargs for call in self.flow.bot.send_message.await_args_list if call.kwargs['chat_id']==101]
            self.assertEqual(len(buyer),index+1)
            self.assertIn('SYNTHETIC-CREDENTIALS-'+str(index),buyer[-1]['text'])
            calls=self.flow.bot.send_message.await_count
            await self.admin_action(reference,'deliver')
            await self.admin_reply(reference,'credentials','SYNTHETIC-CREDENTIALS-AGAIN')
            self.assertEqual(self.flow.bot.send_message.await_count,calls)
        self.assertEqual(len(self.rows('payment_receipts')),2)
        self.assert_no_wallet_or_provider_purchase()

    async def test_duplicate_admin_confirmation_and_concurrent_reviews_never_pay_twice(self):
        reference,_=await self.uploaded()
        result=await asyncio.gather(*(asyncio.to_thread(self.service.review,999,reference,
            transaction='TRANSFER-ONE',received=self.amount(reference)) for _ in range(2)))
        self.assertEqual(sorted(result),[False,True])
        self.assertEqual(len(self.rows('payment_receipts')),1)
        self.assertEqual(len(self.rows('orders')),1)
        self.assertEqual(self.rows('purchase_jobs')[0]['state'],'review')

    async def test_same_transfer_cannot_pay_two_buyers(self):
        first,_=await self.uploaded()
        second,_=await self.uploaded(user=202)
        self.assertTrue(self.service.review(999,first,transaction='SHARED-TRANSFER',received=self.amount(first)))
        with self.assertRaises((ValueError,sqlite3.IntegrityError)):
            self.service.review(999,second,transaction='SHARED-TRANSFER',received=self.amount(second,202))
        self.assertEqual(self.handlers.payment_attempts.get(202,second).status,'verifying')
        self.assertEqual(len(self.rows('payment_receipts')),1)
        self.assert_no_wallet_or_provider_purchase()

    async def test_wrong_amount_and_unprivileged_actor_cannot_confirm(self):
        reference,_=await self.uploaded()
        with self.assertRaises(PermissionError):
            self.service.review(202,reference,transaction='FAKE',received=self.amount(reference))
        with self.assertRaises(ValueError):
            self.service.review(999,reference,transaction='TRANSFER',received='0.01')
        self.assertEqual(self.rows('payment_receipts'),[])
        await self.admin_action(reference,'approve',actor=202)
        self.assertEqual(self.rows('manual_binance_prompts'),[])
        self.assertIsNone(self.service.detail(202,reference))

    async def test_rejection_and_cancellation_preserve_history_without_delivery(self):
        reference,_=await self.uploaded()
        await self.admin_action(reference,'reject')
        self.assertEqual(self.handlers.payment_attempts.get(101,reference).status,'cancelled')
        self.assertEqual(self.service.detail(101,reference)['state'],'rejected')
        self.assertIsNotNone(self.service.detail(101,reference)['photo_id'])
        self.assertFalse(self.service.review(999,reference,transaction='LATE',received=self.amount(reference)))
        self.assertEqual(self.rows('payment_receipts'),[])
        update,other,screen=await self.opened()
        await self.flow.click(update,require_callback(screen['reply_markup'],text='❌ Cancelar pedido'))
        self.assertEqual(self.handlers.payment_attempts.get(101,other).status,'cancelled')

    async def test_expired_quote_and_inconsistent_quote_do_not_create_attempts(self):
        item=(await self.seed_products())[0]
        quote=await self.service.quote(item.sale_price)
        with self.assertRaises(ValueError):
            self.service.open(101,item.sale_price,item,1,'wrong-quote',replace(quote,usdt=Decimal('1')))
        self.now[0]+=61
        with self.assertRaises(ValueError):
            self.service.open(101,item.sale_price,item,1,'expired-quote',quote)
        self.assertEqual(self.rows('payment_attempts'),[])

    async def test_missing_id_or_unverified_market_never_exposes_payment_instructions(self):
        for fault in ('missing_id','wrong_pair','stale','timeout','429'):
            self.service.receiver='' if fault=='missing_id' else '123456'
            self.service._fx_paused=0
            self.fx_fault=None if fault=='missing_id' else fault
            with self.subTest(fault=fault):
                _,reference,screen=await self.opened()
                self.assertIsNone(reference)
                self.assertIn('No envíes fondos',screen['text'])
                self.assertNotIn('Binance Pay ID:',screen['text'])
        self.assertEqual(self.rows('payment_attempts'),[])

    async def test_restart_recovers_prompt_and_staged_delivery_without_second_send(self):
        reference,_=await self.uploaded()
        await self.admin_action(reference,'approve')
        self.service=self.new_service()
        self.handlers.manual_binance=self.service
        await self.admin_reply(reference,'confirm','RECIBIDO RESTART-TRANSFER '+self.amount(reference))
        self.assertEqual(self.handlers.payment_attempts.get(101,reference).status,'paid')
        self.assertEqual(self.service.stage_delivery(999,reference,'SYNTHETIC-RECOVERED'),101)
        self.service=self.new_service()
        self.handlers.manual_binance=self.service
        await self.admin_action(reference,'deliver')
        await self.admin_action(reference,'deliver')
        delivered=[call.kwargs for call in self.flow.bot.send_message.await_args_list if call.kwargs['chat_id']==101]
        self.assertEqual(len(delivered),1)
        self.assertIn('SYNTHETIC-RECOVERED',delivered[0]['text'])

    async def test_uncertain_delivery_after_telegram_acceptance_is_not_resent(self):
        reference,_=await self.uploaded()
        self.service.review(999,reference,transaction='TRANSFER-TIMEOUT',received=self.amount(reference))
        self.service.stage_delivery(999,reference,'SYNTHETIC-CONTENT')
        sender=AsyncMock(side_effect=TimeoutError('synthetic uncertain send'))
        self.assertFalse(await self.service.deliver(101,reference,sender))
        self.assertEqual(self.rows('purchase_jobs')[0]['delivery_state'],'review')
        restarted=self.new_service()
        self.assertFalse(await restarted.deliver(101,reference,sender))
        sender.assert_awaited_once()

    async def test_database_error_after_send_holds_sending_without_resend(self):
        reference,_=await self.uploaded()
        self.service.review(999,reference,transaction='TRANSFER-COMMIT',received=self.amount(reference))
        self.service.stage_delivery(999,reference,'SYNTHETIC-CONTENT')
        sender=AsyncMock(return_value=8000)
        with patch.object(self.service.orders,'_finish_private_delivery',side_effect=sqlite3.OperationalError('synthetic')):
            with self.assertRaises(sqlite3.OperationalError):
                await self.service.deliver(101,reference,sender)
        self.assertEqual(self.rows('purchase_jobs')[0]['delivery_state'],'sending')
        self.assertFalse(await self.new_service().deliver(101,reference,sender))
        sender.assert_awaited_once()

    async def test_failed_commit_rolls_back_payment_and_keeps_proof_pending(self):
        reference,_=await self.uploaded()
        with patch.object(self.service.orders,'_prepare_paid_checkout',side_effect=sqlite3.OperationalError('synthetic')):
            with self.assertRaises(sqlite3.OperationalError):
                self.service.review(999,reference,transaction='TRANSFER-ROLLBACK',received=self.amount(reference))
        self.assertEqual(self.service.detail(101,reference)['state'],'submitted')
        self.assertEqual(self.handlers.payment_attempts.get(101,reference).status,'verifying')
        self.assertEqual(self.rows('payment_receipts'),[])
        self.assertEqual(self.rows('purchase_jobs'),[])

    async def test_migration_reinitializes_and_missing_guard_is_not_silently_repaired(self):
        reference,_=await self.uploaded()
        before=self.rows('payment_attempts'),self.rows('manual_binance_orders')
        self.service.install()
        self.flow.database.initialize()
        self.assertEqual((self.rows('payment_attempts'),self.rows('manual_binance_orders')),before)
        from jv_supply.db.database import SchemaCompatibilityError
        with self.flow.database.connect() as connection:
            connection.execute('DROP TRIGGER manual_binance_receipt_proof')
        with self.assertRaises(SchemaCompatibilityError):
            self.flow.database.initialize()

    async def test_database_guard_rejects_a_receipt_based_only_on_a_photo(self):
        reference,_=await self.uploaded()
        with self.assertRaises(sqlite3.IntegrityError),self.flow.database.connect() as connection:
            connection.execute('INSERT INTO payment_receipts VALUES(?,?,?,?,?,?,?)',
                (reference,'binance_pay','UNVERIFIED','a'*64,self.now[0],999,'binance_manual_test'))
        self.assertEqual(self.rows('payment_receipts'),[])
        self.assertEqual(self.rows('purchase_jobs'),[])

    async def test_expired_paid_claim_retains_image_without_late_auto_confirmation(self):
        reference,_=await self.uploaded()
        self.now[0]+=601
        with self.assertRaises(ValueError):
            self.service.review(999,reference,transaction='LATE-TRANSFER',received=self.amount(reference))
        self.assertEqual(self.handlers.payment_attempts.get(101,reference).status,'expired')
        self.assertIsNotNone(self.service.detail(101,reference)['photo_id'])
        self.assertEqual(self.rows('payment_receipts'),[])

    async def test_disabled_scope_never_obtains_quotes_or_confirms_payments(self):
        item=(await self.seed_products())[0]
        self.service.enabled=False
        with self.assertRaises(FinancialOperationsDisabled):
            await self.service.quote(item.sale_price)
        self.assertEqual(self.calls,[])
        self.assertEqual(self.rows('payment_attempts'),[])

    async def test_two_pending_uploads_require_unambiguous_reply_and_cannot_reuse_one_image(self):
        first_update,first,screen=await self.opened()
        await self.flow.click(first_update,require_callback(screen['reply_markup'],text='📎 Enviar comprobante'))
        second_update,second,screen=await self.opened()
        await self.flow.click(second_update,require_callback(screen['reply_markup'],text='📎 Enviar comprobante'))
        self.assertIsNone(self.service.upload(101))
        upload=next(row for row in self.rows('manual_binance_uploads') if row['attempt_id']==first)
        self.assertEqual(self.service.upload(101,upload['message_id']),first)
        self.assertTrue(self.service.submit(101,first,'FAKE-PHOTO','ONE-IMAGE',500))
        with self.assertRaises(sqlite3.IntegrityError):
            self.service.submit(101,second,'FAKE-PHOTO','ONE-IMAGE',501)
        self.assertEqual(self.service.detail(101,second)['state'],'awaiting_proof')


class BinanceLayoutTests(CheckoutSupport, unittest.IsolatedAsyncioTestCase):
    async def test_exact_demo_layout_order_preserves_product_quantity_amount_without_payment_directions(self):
        update, confirmation, screen = await self.begin()
        expected = ('💳 Binance Pay — Checkout\n━━━━━━━━━━━━━━━━━━━━\nChatGPT MiXeD™ 0\nAmount: 8.00 USD'
                    '\n\n⚠️ DEMO — No envíes dinero')
        self.assertEqual(screen['text'], expected)
        self.assertEqual(confirmation['text'], self.flow.expected_payment('8.00', 1))
        self.assertNotIn('Binance Pay ID:', screen['text'])
        self.assertNotIn('Titular:', screen['text'])
        self.assertNotIn('Envía el importe', screen['text'])
        self.assertNotIn('Descripción:', screen['text'])
        update.effective_message.reply_text.assert_awaited_once()

    async def test_green_red_official_styles_have_same_functional_fallback(self):
        _, _, screen = await self.begin()
        rows = screen['reply_markup'].inline_keyboard
        self.assertEqual([len(row) for row in rows], [1,1])
        self.assertEqual([row[0].style for row in rows], ['success','danger'] if STYLE_SUPPORTED else [None,None])
        attempt = self.flow.handlers.payment_attempts.get(101, self.flow.session().attempt_id)
        with patch('jv_supply.buttons.STYLE_SUPPORTED', False):
            fallback = checkout_card(self.flow.session(), attempt, 'es')
        self.assertEqual([row[0].callback_data for row in fallback.markup.inline_keyboard], [row[0].callback_data for row in rows])
        self.assertTrue(all(row[0].style is None for row in fallback.markup.inline_keyboard))

    async def test_id_requests_verification_but_shows_real_verification_blocked(self):
        update, _, screen = await self.begin()
        await self.flow.click(update, require_callback(screen['reply_markup'], text='Pay ID'))
        incoming = await self.flow.type_text('UNVERIFIED-ID')
        incoming.reply_text.assert_not_awaited()
        text = visible_html(self.flow.bot.edit_message_text.call_args.kwargs['text'])
        self.assertIn('Estado: Verificando pago', text)
        self.assertIn('Verificación real no habilitada.', text)
        self.assertNotIn('UNVERIFIED-ID', text)
        self.assertEqual(self.rows('payment_attempts')[0]['status'], 'verifying')
        for table in ('payment_receipts','purchase_jobs','orders','wallet_movements'):
            self.assertEqual(self.rows(table), [])

    async def test_invalid_duplicate_foreign_ids_do_not_change_payment_or_audit_twice(self):
        _, _, _ = await self.begin()
        store, reference = self.flow.handlers.payment_attempts, self.flow.session().attempt_id
        with self.assertRaises(ValueError):
            store.submit_client_reference(101, reference, 'secret\ninvalid')
        self.assertIsNone(store.submit_client_reference(202, reference, 'OTHER-USER'))
        first = store.submit_client_reference(101, reference, 'SAME-ID')
        before = store.events(101, reference)
        self.assertEqual(store.submit_client_reference(101, reference, 'SAME-ID'), first)
        self.assertEqual(store.events(101, reference), before)
        with self.assertRaises(IdempotencyConflict):
            store.submit_client_reference(101, reference, 'DIFFERENT-ID')
        self.assertEqual(self.rows('payment_receipts'), [])

    async def test_stale_id_button_does_not_prevent_cancelling_verifying_payment(self):
        update, _, screen = await self.begin()
        id_route = require_callback(screen['reply_markup'], text='Pay ID')
        cancel = require_callback(screen['reply_markup'], text='Cancel Payment')
        await self.flow.click(update, id_route)
        await self.flow.type_text('CLIENT-ID')
        await self.flow.click(update, id_route)
        self.assertEqual(self.flow.session().stage, 'checkout')
        result = await self.flow.click(update, cancel)
        self.assertIn('Estado: Pago cancelado', result['text'])
        self.assertEqual(self.rows('payment_attempts')[0]['status'], 'cancelled')

    async def test_usdt_checkout_and_confirmation_are_unchanged(self):
        _, confirmation, screen = await self.begin('USDT (BEP20)')
        self.assertEqual(confirmation['text'], self.flow.expected_payment('8.00', 1))
        self.assertEqual(screen['text'], 'USDT (BEP20) | CHECKOUT\n\nProducto: ChatGPT MiXeD™ 0\nCantidad: 1'
                         '\nMonto exacto: pendiente de cotización USDT\nRed: BNB Smart Chain (BEP20)'
                         '\nTotal: $8.00 USD\nEstado: Esperando pago\n\nModo demostración. No envíes dinero.')
        self.assertIsNone(screen['reply_markup'].inline_keyboard[0][0].style)

    def test_delivery_layout_uses_actual_format_and_preserves_private_content(self):
        order = {'id':77,'product_name':'Original','quantity':2,'delivery_format':'Email + Password'}
        content = 'original|private\r\n  '
        screen = delivery_card(order, content)
        self.assertEqual(screen.text, 'JV SUPPLY | ENTREGA\n'+DIVIDER+'\n\nProducto: Original\nPedido: #77'
                         '\nUnidades entregadas: 2\nFormato: Email + Password\n\n'+DIVIDER+'\n\n'+content+'\n\n'+DIVIDER)
        self.assertEqual([button.text for row in screen.markup.inline_keyboard for button in row], ['Mis pedidos','Seguir comprando'])


class MerchantVerificationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.flow = verifier_fixtures.ReconciliationTests()
        self.flow.addCleanup = self.addCleanup
        self.flow.setUp()
        self.flow.binance.config = BinancePayConfig('123456')

    def prepared(self, key='fixture', **changes):
        attempt = self.flow.attempt(key=key)
        self.flow.engine.bind(101, attempt.id, SettlementTerms('binance_pay', attempt.id, 'USD', 'binance_pay', '123456', '', 1300, 2))
        data = {'merchantId':123456,'prepayId':'123456789123456789','merchantTradeNo':attempt.id,
                'transactionId':'M_R_123456','currency':'USD','totalFee':'13.00','status':'PAID'}
        data.update(changes)
        self.flow.transport.query_order.return_value = {'status':'SUCCESS','code':'000000','data':data}
        return attempt

    async def test_order_not_found_keeps_payment_unconfirmed(self):
        attempt = self.prepared()
        self.flow.transport.query_order.return_value = {'status':'FAIL','code':'400202'}
        result = await self.flow.engine.reconcile(101, attempt.id)
        self.assertEqual(result.status, 'pending')
        self.assertEqual(self.flow.count('payment_receipts'), 0)
        self.assertEqual(self.flow.count('orders'), 0)

    async def test_official_pending_states_do_not_confirm(self):
        for status in ('INITIAL','PENDING'):
            attempt = self.prepared(key=status, status=status, transactionId='')
            self.assertEqual((await self.flow.engine.reconcile(101, attempt.id)).status, 'pending')
        self.assertEqual(self.flow.count('payment_receipts'), 0)

    async def test_official_wrong_amount_currency_receiver_or_order_is_rejected(self):
        for field, value in (('totalFee','12.99'),('currency','USDT'),('merchantId',999),('merchantTradeNo','other')):
            attempt = self.prepared(key=field, **{field:value})
            self.assertEqual((await self.flow.engine.reconcile(101, attempt.id)).status, 'failed')
        self.assertEqual(self.flow.count('payment_receipts'), 0)

    async def test_official_paid_response_is_idempotent_and_accepts_provider_transaction_id(self):
        attempt = self.prepared()
        first = await self.flow.engine.reconcile(101, attempt.id)
        second = await self.flow.engine.reconcile(101, attempt.id)
        self.assertEqual(first.status, 'paid')
        self.assertEqual(second, first)
        self.flow.transport.query_order.assert_awaited_once_with(attempt.id)
        self.assertEqual(self.flow.count('payment_receipts'), 1)

    async def test_false_webhook_never_queries_or_confirms_order(self):
        attempt = self.prepared()
        headers = {'binancepay-timestamp':str(self.flow.now[0]*1000),'binancepay-nonce':'nonce',
                   'binancepay-certificate-sn':'certificate','binancepay-signature':'false'}
        self.flow.transport.verify_signature.return_value = False
        self.assertEqual((await self.flow.engine.reconcile(101, attempt.id, notification=(b'{}',headers))).status, 'pending')
        self.flow.transport.query_order.assert_not_awaited()
        self.assertEqual(self.flow.count('payment_receipts'), 0)

    async def test_manual_transfer_id_is_never_used_as_merchant_order_reference(self):
        attempt = self.prepared()
        self.flow.store.submit_client_reference(101, attempt.id, 'P2P-CLIENT-REFERENCE')
        self.flow.transport.query_order.return_value = {'status':'FAIL','code':'400202'}
        self.assertEqual((await self.flow.engine.reconcile(101, attempt.id)).status, 'pending')
        self.flow.transport.query_order.assert_awaited_once_with(attempt.id)
        self.flow.transport.create_order.assert_not_called()
        self.assertEqual(self.flow.count('payment_receipts'), 0)

    def test_malformed_or_float_query_response_is_not_payment_evidence(self):
        attempt = self.prepared(totalFee=13.0)
        with self.assertRaises(EvidenceRejected):
            parse_merchant_order(self.flow.transport.query_order.return_value)
        with self.assertRaises(EvidenceRejected):
            parse_merchant_order({'status':'SUCCESS','code':'000000','data':{'transactionId':attempt.id}})


class PersistentPurchaseTests(CheckoutSupport, unittest.IsolatedAsyncioTestCase):
    async def completed(self, method='Binance Pay'):
        _, paid, item = await self.verified(method=method)
        adapter = AsyncMock()
        adapter.fulfill.return_value = FulfillmentResult('canboso', item.product.external_id, 'PROVIDER-FIXTURE', 1,
                                                        'completed', ('private|original  ',), 'Account')
        worker = FulfillmentCoordinator(OrderRepository(self.flow.database), {'canboso':adapter}, simulation=True,
                                        actor_id=999, admin_ids=frozenset((999,)))
        order = await worker.fulfill(101, paid.id)
        return paid, order, adapter

    async def test_verified_checkout_creates_one_persistent_purchase_job(self):
        _, paid, _ = await self.verified()
        self.assertEqual(len(self.rows('purchase_jobs')), 1)
        self.assertEqual(self.rows('purchase_jobs')[0]['state'], 'queued')
        self.assertEqual(self.rows('purchase_jobs')[0]['attempt_id'], paid.id)
        self.assertEqual(self.rows('orders'), [])

    async def test_queue_failure_rolls_back_paid_state_and_receipt_together(self):
        with self.flow.database.connect() as connection:
            connection.execute("CREATE TRIGGER fixture_job_failure BEFORE INSERT ON purchase_jobs BEGIN SELECT RAISE(ABORT,'fixture'); END")
        with self.assertRaises(sqlite3.IntegrityError):
            await self.verified()
        self.assertEqual(self.rows('payment_receipts'), [])
        self.assertEqual(self.rows('purchase_jobs'), [])
        self.assertEqual(self.rows('payment_attempts')[0]['status'], 'verifying')

    async def test_restart_after_payment_consumes_job_once_and_delivers_privately_once(self):
        paid, order, provider = await self.completed()
        sender = AsyncMock()
        sender.send_private.return_value = 321
        worker = DeliveryCoordinator(OrderRepository(self.flow.database), sender, simulation=True,
                                     actor_id=999, admin_ids=frozenset((999,)))
        self.assertTrue(await worker.deliver(101, paid.id))
        restarted = DeliveryCoordinator(OrderRepository(self.flow.database), sender, simulation=True,
                                        actor_id=999, admin_ids=frozenset((999,)))
        self.assertFalse(await restarted.deliver(101, paid.id))
        self.assertFalse(await restarted.deliver(202, paid.id))
        sender.send_private.assert_awaited_once()
        self.assertEqual(sender.send_private.call_args.args[0], 101)
        self.assertIn('Formato: Account', sender.send_private.call_args.args[1].text)
        self.assertEqual(self.rows('purchase_jobs')[0]['delivery_state'], 'sent')
        self.assertEqual(self.rows('purchase_jobs')[0]['telegram_message_id'], 321)
        provider.fulfill.assert_awaited_once()
        self.assertEqual(self.flow.handlers.orders.detail(101, order['id'])['status'], 'completed')

    async def test_restart_with_unknown_purchase_does_not_buy_or_deliver_twice(self):
        _, paid, _ = await self.verified()
        provider = AsyncMock()
        provider.fulfill.side_effect = TimeoutError('private provider response')
        for _ in range(2):
            worker = FulfillmentCoordinator(OrderRepository(self.flow.database), {'canboso':provider}, simulation=True,
                                            actor_id=999, admin_ids=frozenset((999,)))
            self.assertEqual((await worker.fulfill(101, paid.id))['status'], 'processing')
        provider.fulfill.assert_awaited_once()
        self.assertEqual(self.rows('purchase_jobs')[0]['state'], 'review')
        sender = AsyncMock()
        output = DeliveryCoordinator(self.flow.handlers.orders, sender, simulation=True, actor_id=999, admin_ids=frozenset((999,)))
        self.assertFalse(await output.deliver(101, paid.id))
        sender.send_private.assert_not_awaited()

    async def test_unknown_delivery_result_requires_review_and_is_not_resent_on_restart(self):
        paid, _, _ = await self.completed()
        sender = AsyncMock()
        sender.send_private.side_effect = TimeoutError('private content must not be logged')
        for _ in range(2):
            worker = DeliveryCoordinator(OrderRepository(self.flow.database), sender, simulation=True,
                                         actor_id=999, admin_ids=frozenset((999,)))
            self.assertFalse(await worker.deliver(101, paid.id))
        sender.send_private.assert_awaited_once()
        self.assertEqual(self.rows('purchase_jobs')[0]['delivery_state'], 'review')

    async def test_no_purchase_or_delivery_from_unverified_id_and_defaults_are_disabled(self):
        await self.begin()
        attempt_id = self.flow.session().attempt_id
        self.flow.handlers.payment_attempts.submit_client_reference(101, attempt_id, 'CLIENT-ID')
        self.flow.handlers.users.register(999, 'Fixture admin', None)
        provider, sender = AsyncMock(), AsyncMock()
        purchase = FulfillmentCoordinator(self.flow.handlers.orders, {'canboso':provider}, simulation=True,
                                          actor_id=999, admin_ids=frozenset((999,)))
        with self.assertRaises(ValueError):
            await purchase.fulfill(101, attempt_id)
        with self.assertRaises(FinancialOperationsDisabled):
            await DeliveryCoordinator(self.flow.handlers.orders, sender).deliver(101, attempt_id)
        provider.fulfill.assert_not_awaited()
        sender.send_private.assert_not_awaited()
        self.assertEqual(self.rows('purchase_jobs'), [])

    async def test_usdt_uses_same_persistent_delivery_without_merchant_id_verification(self):
        paid, _, provider = await self.completed('USDT (BEP20)')
        self.assertEqual(paid.method, 'usdt_bep20')
        sender = AsyncMock()
        sender.send_private.return_value = 123
        worker = DeliveryCoordinator(self.flow.handlers.orders, sender, simulation=True, actor_id=999, admin_ids=frozenset((999,)))
        self.assertTrue(await worker.deliver(101, paid.id))
        sender.send_private.assert_awaited_once()
        provider.fulfill.assert_awaited_once()
