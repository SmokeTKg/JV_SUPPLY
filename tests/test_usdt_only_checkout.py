"""Regresiones del antiguo modo unico: ahora Wallet + BEP20, todo simulado."""

import asyncio
import sqlite3
import unittest
from decimal import Decimal
from pathlib import Path
from unittest.mock import AsyncMock, patch

from telegram.error import TimedOut

from jv_supply.bep20_qr import QrCheck
from jv_supply.bot import BotHandlers
from jv_supply.config import Settings
from jv_supply.money import Money
from jv_supply.payment_ui import method_markup
from jv_supply.purchase_conversation import PurchaseConversations
from tests.test_wallet_bep20 import CommerceSupport
from tests.ui_assertions import require_callback


class WalletAndBep20CheckoutTests(CommerceSupport, unittest.IsolatedAsyncioTestCase):
    def assert_no_settlement(self):
        for table in ('payment_receipts','payment_credits','wallet_movements',
                      'wallet_payment_links','orders','purchase_jobs'):
            self.assertEqual(self.rows(table),[],table)

    async def test_quantity_offers_wallet_and_bep20_for_both_providers_and_languages(self):
        self.assertEqual([[b.text for b in row] for row in method_markup(lambda m:m).inline_keyboard],
                         [['Wallet'],['USDT (BEP20)']])
        for language in ('es','en'):
            self.flow.handlers.preferences.set_language(101,language)
            for provider in ('canboso','bite_store'):
                for method in ('Wallet','USDT (BEP20)'):
                    with self.subTest(language=language,provider=provider,method=method):
                        item=await self.item(provider)
                        update=await self.flow.open(item)
                        await self.flow.type_text('2')
                        menu=self.flow.last()
                        session=self.flow.session()
                        self.assertEqual((session.stage,session.selected_method,session.quantity),('payment',None,2))
                        self.assertEqual(session.quoted_total,Money(item.sale_price.amount*2,item.sale_price.currency))
                        self.assertIn(item.product.name,menu['text'])
                        self.assertIn(str(session.quoted_total),menu['text'])
                        self.assertEqual([[b.text for b in row] for row in menu['reply_markup'].inline_keyboard],
                                         [['Wallet'],['USDT (BEP20)']])
                        self.flow.last_input.reply_photo.assert_not_awaited()
                        view=await self.flow.click(update,require_callback(menu['reply_markup'],text=method))
                        selected='wallet' if method=='Wallet' else 'usdt_bep20'
                        self.assertEqual((self.flow.session().stage,self.flow.session().selected_method),('checkout',selected))
                        self.assertIn(item.product.name,view['text'])
                        self.assertIn(str(session.quoted_total),view['text'])
                        if method=='USDT (BEP20)':
                            self.assertIn('BNB Smart Chain (BEP20)',view['text'])
                        else:
                            self.assertIn('0.00 USD',view['text'])
                        self.assertIn('demo',view['text'].lower())
                        for forbidden in ('Binance Pay','Pago confirmado','Payment confirmed'):
                            self.assertNotIn(forbidden,view['text'])
        attempts=self.rows('payment_attempts')
        self.assertEqual(len(attempts),8)
        self.assertEqual({method:sum(row['method']==method for row in attempts) for method in ('wallet','usdt_bep20')},
                         {'wallet':4,'usdt_bep20':4})
        self.assertTrue(all(row['status']=='pending' and row['user_id']==101 for row in attempts))
        self.assertEqual(len(self.rows('checkout_items')),8)
        self.assert_no_settlement()

    async def test_obsolete_callbacks_and_id_text_preserve_historical_binance_records(self):
        old=self.store.create(101,'binance_pay',Money(Decimal('8.00'),'USD'),'checkout','historical','historical')
        old_events=self.store.events(101,old.id)
        for quantity_entered in (False,True):
            update=await self.flow.open()
            if quantity_entered:
                await self.flow.type_text('1')
            before=self.rows('payment_attempts'),self.rows('payment_events')
            session=self.flow.session()
            for action in ('binance','paymentid','copyamount'):
                await self.flow.click(update,'demo:'+action+':'+session.token)
            self.assertEqual((self.rows('payment_attempts'),self.rows('payment_events')),before)
        current=self.flow.session()
        self.flow.handlers.purchases.update(current,stage='awaiting_id',selected_method='binance_pay',attempt_id=old.id)
        ignored=await self.flow.type_text('FICTITIOUS-RECEIPT-ID')
        ignored.reply_text.assert_not_awaited()
        ignored.reply_photo.assert_not_awaited()
        self.assertEqual(self.store.get(101,old.id),old)
        self.assertEqual(self.store.events(101,old.id),old_events)
        self.assertEqual(self.rows('payment_claims'),[])
        self.assert_no_settlement()

    async def test_creation_error_leaves_no_partial_request_and_bep20_selection_can_be_retried(self):
        update=await self.flow.open()
        await self.flow.type_text('1')
        route=require_callback(self.flow.last()['reply_markup'],text='USDT (BEP20)')
        with patch.object(self.flow.handlers.bep20,'open_checkout',side_effect=sqlite3.OperationalError('fixture')):
            with self.assertRaises(sqlite3.OperationalError):
                await self.flow.click(update,route)
        self.assertEqual(self.flow.session().stage,'payment')
        for table in ('payment_attempts','checkout_items','bep20_deposits'):
            self.assertEqual(self.rows(table),[])
        await self.flow.click(update,route)
        self.assertEqual(self.flow.session().stage,'checkout')
        self.assertEqual(len(self.rows('payment_attempts')),1)
        self.assert_no_settlement()

    async def test_concurrent_quantities_and_repeated_usdt_click_do_not_duplicate_attempts(self):
        update=await self.flow.open()
        await asyncio.gather(self.flow.type_text('1'),self.flow.type_text('1'))
        session=self.flow.session()
        self.assertEqual(session.stage,'payment')
        self.assertEqual(self.rows('payment_attempts'),[])
        await asyncio.gather(*(self.flow.click(update,'demo:usdt:'+session.token) for _ in range(2)))
        await self.flow.click(update,'demo:usdt:'+session.token)
        self.assertEqual(len(self.rows('payment_attempts')),1)
        self.assertEqual(len(self.rows('bep20_deposits')),1)
        self.assert_no_settlement()

    async def test_uncertain_selected_bep20_photo_send_is_not_retried_or_replaced_with_text(self):
        address='0x'+'9'*40
        self.flow.handlers=BotHandlers(Settings(bep20_receive_address=address,bep20_qr_image_path=Path('synthetic-qr.png')),
            self.flow.database,self.flow.registry)
        self.flow.handlers.purchases=PurchaseConversations(clock=lambda:self.flow.now[0])
        update=await self.flow.open()
        await self.flow.type_text('1')
        route=require_callback(self.flow.last()['reply_markup'],text='USDT (BEP20)')
        anchor=self.flow.session().anchor
        anchor.reply_photo=AsyncMock()
        update.callback_query.edit_message_media.side_effect=TimedOut()
        with patch.object(self.flow.handlers.bep20_qr,'check',return_value=QrCheck(b'synthetic-validated-qr','')):
            with self.assertRaises(TimedOut):
                await self.flow.click(update,route)
        update.callback_query.edit_message_media.assert_awaited_once()
        update.callback_query.edit_message_text.assert_not_awaited()
        anchor.reply_photo.assert_not_awaited()
        self.assertEqual(self.flow.session().stage,'checkout')
        self.assertEqual(self.rows('payment_attempts')[0]['status'],'pending')
        self.assert_no_settlement()

    async def test_shared_address_two_users_and_submitted_txid_never_authorize_payment(self):
        address='0x'+'9'*40
        self.flow.handlers=BotHandlers(Settings(bep20_receive_address=address),self.flow.database,self.flow.registry)
        self.flow.handlers.purchases=PurchaseConversations(clock=lambda:self.flow.now[0])
        for user in (101,202):
            update=await self.flow.open(user_id=user)
            await self.flow.type_text('1',user_id=user)
            await self.flow.click(update,require_callback(self.flow.last()['reply_markup'],text='USDT (BEP20)'))
            session=self.flow.session(user)
            self.assertEqual(session.owner,(user,user))
            saved=self.flow.handlers.bep20.get(user,session.attempt_id)
            self.assertEqual(saved['recipient'],address)
            self.assertIsNone(saved['amount_units'])
            message=await self.flow.type_text('0x'+'c'*64,user_id=user)
            message.reply_text.assert_not_awaited()
            self.assertEqual(self.flow.handlers.payment_attempts.get(user,session.attempt_id).status,'pending')
        self.assertEqual(len(self.rows('payment_attempts')),2)
        operation,topup=self.flow.handlers.bep20.request_topup(101,Decimal('8.00'),'separate-topup')
        self.assertEqual(topup.purpose,'topup')
        self.assertEqual(topup.context_key,operation['id'])
        self.assertEqual(operation['status'],'pending')
        self.assertEqual(sorted(row['purpose'] for row in self.rows('payment_attempts')),['checkout','checkout','topup'])
        self.assertEqual(len(self.rows('checkout_items')),2)
        self.assertEqual(self.rows('bep20_tx_claims'),[])
        self.transport.transaction.assert_not_awaited()
        self.assert_no_settlement()
