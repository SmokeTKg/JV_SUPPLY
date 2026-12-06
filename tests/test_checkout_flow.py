"""Checkout/entrega con proveedores simulados y SQLite temporal. Nunca dinero real."""

import asyncio
import sqlite3
import tempfile
import unittest
from dataclasses import replace
from contextlib import closing
from decimal import Decimal
from pathlib import Path
from unittest.mock import AsyncMock, patch

from jv_supply.db.database import Database, SCHEMA_VERSION, SchemaCompatibilityError
from jv_supply.fulfillment import (BITE_DELIVERY_FORMATS, FulfillmentCoordinator, FulfillmentRequest,
                                  FulfillmentResult, parse_bite_delivery, canboso_delivery)
from jv_supply.money import Money
from jv_supply.orders import OrderRepository
from jv_supply.payment_ui import checkout_card, delivery_card
from jv_supply.payments import PaymentReconciliation
from jv_supply.payment_verification import (SettlementTerms, BinancePayVerifier, BinancePayConfig, BinanceOrder,
                                           UsdtBep20Verifier, Bep20Config, ChainReceipt, TokenTransfer)
from jv_supply.wallet import WalletRepository, FinancialOperationsDisabled
from jv_supply.bot import BotHandlers
from jv_supply.config import Settings
from tests import test_purchase_conversation as fixtures
from tests.ui_assertions import require_callback, visible_html


class TelegramCheckoutNavigationTests(unittest.IsolatedAsyncioTestCase):
    """Handlers reales; coordinadores existentes y extremos falsos en SQLite propia."""

    def setUp(self):
        for target in ('socket.getaddrinfo','socket.create_connection','socket.socket.connect','socket.socket.connect_ex'):
            guard=patch(target,side_effect=AssertionError('La navegación no permite red real'))
            mocked=guard.start()
            self.addCleanup(guard.stop)
            self.addCleanup(mocked.assert_not_called)
        from tests.complete_demo_support import CompleteDemo
        self.runtime=CompleteDemo(enabled=True)
        self.addCleanup(self.runtime.close)
        self.flow=self.runtime.fixture
        self.handlers=BotHandlers(Settings(),self.runtime.database,self.flow.registry,commercial_checkout=True)
        self.handlers.purchases=self.runtime.handlers.purchases
        self.handlers.wallet=self.runtime.wallet
        self.handlers.payment_attempts=self.runtime.attempts
        self.handlers.bep20.attempts=self.runtime.attempts
        self.flow.handlers=self.handlers  # Sin las sobreescrituras _DemoHandlers del arnés.
        self.addAsyncCleanup(self.handlers.catalog_images.aclose)

    def isolated_finance(self):
        self.handlers.wallet_payments=self.runtime.checkout
        self.handlers.checkout_fees=self.runtime.fees

    async def begin(self,method='Wallet',*,provider='bite_store',quantity='1'):
        update=await self.runtime.select(provider)
        await self.flow.type_text(quantity)
        menu=self.flow.last()
        self.assertEqual([[b.text for b in row] for row in menu['reply_markup'].inline_keyboard],
            [['Wallet'],['USDT (BEP20)']])
        screen=await self.flow.click(update,require_callback(menu['reply_markup'],text=method))
        return update,screen,self.flow.session()

    async def status(self,update):
        return await self.flow.click(update,'demo:status:'+self.flow.session().token)

    def assert_no_purchase(self):
        self.assertEqual(self.runtime.supplier_calls,[])
        self.assertEqual(self.runtime.sent,[])
        self.assertEqual(self.runtime.rows('purchase_jobs'),[])

    def evidence_counts(self,attempt_id):
        with closing(sqlite3.connect(self.runtime.database.path.resolve().as_uri()+'?mode=ro',uri=True)) as connection:
            return (connection.execute('SELECT COUNT(*) FROM wallet_payment_links WHERE attempt_id=?',(attempt_id,)).fetchone()[0],
                connection.execute('SELECT COUNT(*) FROM payment_claims WHERE attempt_id=?',(attempt_id,)).fetchone()[0])

    async def test_public_selector_product_quantity_and_totals_keep_both_providers(self):
        for provider in ('canboso','bite_store'):
            with self.subTest(provider=provider):
                _,screen,session=await self.begin(provider=provider,quantity='2')
                self.assertEqual(session.provider_id,provider)
                self.assertEqual(session.quantity,2)
                self.assertEqual(session.quoted_total,Money(session.quoted_item.sale_price.amount*2,'USD'))
                self.assertIn(session.quoted_item.product.name,screen['text'])
                self.assertIn(str(session.quoted_total),screen['text'])
                self.assertIn('Pendiente de pago',screen['text'])
                self.assertIn(session.attempt_id,screen['text'])
                self.assertNotIn('Stars',screen['text'])
                self.assertNotIn('Binance',screen['text'])
        self.assertEqual(len(self.runtime.rows('payment_attempts')),2)
        self.assert_no_purchase()

    async def test_public_wallet_reads_actual_recorded_funds_but_confirmation_never_debits(self):
        self.runtime.seed_wallet(101,Decimal('20'))
        update,screen,session=await self.begin()
        self.assertIn('20.00 USD',screen['text'])
        route=require_callback(screen['reply_markup'],text='Pagar con Wallet')
        for _ in range(2):
            result=await self.flow.click(update,route)
            self.assertIn('Pendiente de pago',result['text'])
        self.assertEqual(self.runtime.wallet.available(101).amount,Decimal('20'))
        self.assertEqual(len(self.runtime.rows('payment_attempts')),1)
        self.assertEqual(self.runtime.rows('payment_receipts'),[])
        self.assert_no_purchase()

    async def test_existing_language_selection_applies_to_checkout_status_and_back_navigation(self):
        self.handlers.preferences.set_language(101,'en')
        _,screen,session=await self.begin()
        self.assertIn('Awaiting payment',screen['text'])
        detail=await self.handlers.account.render('orders:checkout:'+session.attempt_id,101,'en')
        self.assertIn('Awaiting payment',detail.text)
        self.assertEqual(require_callback(detail.markup,callback_prefix='menu:orders'),'menu:orders')

    async def test_insufficient_wallet_keeps_topup_separate_and_hides_pay(self):
        _,screen,session=await self.begin()
        self.assertIn('Saldo insuficiente',screen['text'])
        self.assertEqual(require_callback(screen['reply_markup'],text='Recargar saldo'),'menu:topup')
        self.assertNotIn('demo:walletpay:'+session.token,
            [button.callback_data for row in screen['reply_markup'].inline_keyboard for button in row])
        self.assertEqual(self.runtime.attempts.get(101,session.attempt_id).purpose,'checkout')
        self.assert_no_purchase()

    async def test_public_bep20_without_verified_quote_cannot_request_money_or_accept_txid(self):
        update,screen,session=await self.begin('USDT (BEP20)')
        self.assertIn('pendiente de cotización',screen['text'])
        self.assertIn('BNB Smart Chain (BEP20)',screen['text'])
        self.assertIn('No envíes dinero',screen['text'])
        self.assertIn('Pendiente de pago',screen['text'])
        self.assertNotIn('Submit TXID / Check',[b.text for row in screen['reply_markup'].inline_keyboard for b in row])
        await self.flow.click(update,'demo:txid:'+session.token)
        await self.flow.type_text('0x'+'a'*64)
        await self.status(update)
        self.assertEqual(self.runtime.attempts.get(101,session.attempt_id).status,'pending')
        self.assertEqual(self.runtime.rows('payment_receipts'),[])
        self.assertEqual(self.runtime.http_calls,[])
        self.assert_no_purchase()

    async def test_cancel_and_late_click_do_not_reopen_or_buy(self):
        update,_,session=await self.begin('USDT (BEP20)')
        screen=await self.flow.click(update,'demo:cancel:'+session.token)
        self.assertIn('Pago cancelado',screen['text'])
        screen=await self.status(update)
        self.assertIn('Pago cancelado',screen['text'])
        await self.flow.click(update,'demo:usdt:'+session.token)
        self.assertEqual(len(self.runtime.rows('payment_attempts')),1)
        self.assertEqual(self.runtime.attempts.get(101,session.attempt_id).status,'cancelled')
        self.assert_no_purchase()

    async def test_base_wallet_handler_uses_same_attempt_dispatches_once_and_delivers_to_buyer(self):
        self.isolated_finance()
        self.runtime.seed_wallet(101,Decimal('20'))
        update,screen,session=await self.begin()
        route=require_callback(screen['reply_markup'],text='Pagar con Wallet')
        async def before_purchase(request):
            self.assertEqual(self.runtime.attempts.get(101,session.attempt_id).status,'paid')
            self.assertEqual(request.provider_id,session.provider_id)
        self.runtime.before_supplier=before_purchase
        screen=await self.flow.click(update,route)
        self.assertIn('Entregado (DEMO)',screen['text'])
        await self.flow.click(update,route)
        await self.status(update)
        self.assertEqual(len(self.runtime.rows('payment_attempts')),1)
        self.assertEqual(self.evidence_counts(session.attempt_id),(1,0))
        self.assertEqual(len(self.runtime.supplier_calls),1)
        self.assertEqual([(row[0],row[2]) for row in self.runtime.sent],[(101,session.attempt_id)])
        self.assertEqual(self.runtime.wallet.available(101).amount,Decimal('20')-session.quoted_total.amount)

    async def test_base_bep20_controls_use_persisted_invoice_then_authorize_once(self):
        self.isolated_finance()
        update,screen,session=await self.begin('USDT (BEP20)')
        request=self.runtime.nowpayments.request(101,session.attempt_id)
        self.assertIn(request['recipient'],screen['text'])
        self.assertEqual(require_callback(screen['reply_markup'],text='Submit TXID / Check'),'demo:txid:'+session.token)
        copies=[b.copy_text.text for row in screen['reply_markup'].inline_keyboard for b in row if b.copy_text]
        self.assertIn(request['recipient'],copies)
        self.assertIn(str(session.quoted_total.amount.normalize()),copies)
        async def before_purchase(request):
            self.assertEqual(self.runtime.attempts.get(101,session.attempt_id).status,'paid')
            self.assertEqual(request.provider_id,session.provider_id)
        self.runtime.before_supplier=before_purchase
        self.runtime.state(session.attempt_id,'finished')
        screen=await self.status(update)
        self.assertIn('Entregado (DEMO)',screen['text'])
        await self.status(update)
        self.assertEqual(len(self.runtime.rows('payment_receipts')),1)
        self.assertEqual(self.evidence_counts(session.attempt_id),(0,0))
        self.assertEqual(len(self.runtime.supplier_calls),1)
        self.assertEqual([row[0] for row in self.runtime.sent],[101])

    async def test_txid_text_never_becomes_evidence_or_echoes_and_updates_same_message(self):
        self.isolated_finance()
        update,_,session=await self.begin('USDT (BEP20)')
        await self.flow.click(update,'demo:txid:'+session.token)
        incoming=await self.flow.type_text('invalid private input')
        self.assertEqual(self.flow.session().stage,'awaiting_id')
        incoming.reply_text.assert_not_awaited()
        incoming=await self.flow.type_text('0x'+'a'*64)
        incoming.reply_text.assert_not_awaited()
        edit=self.flow.bot.edit_message_text.call_args.kwargs
        self.assertEqual(edit['message_id'],self.flow.session().anchor.message_id)
        self.assertNotIn('0x'+'a'*64,edit['text'])
        self.assertEqual(self.runtime.attempts.get(101,session.attempt_id).status,'pending')
        self.assertEqual(self.runtime.rows('payment_receipts'),[])
        self.assertEqual(self.evidence_counts(session.attempt_id),(0,0))
        self.assert_no_purchase()

    async def test_partial_or_confirming_payment_shows_review_and_never_dispatches(self):
        self.isolated_finance()
        for state in ('partially_paid','confirming'):
            update,_,session=await self.begin('USDT (BEP20)')
            self.runtime.state(session.attempt_id,state)
            screen=await self.status(update)
            self.assertIn('Pago en revisión',screen['text'])
        self.assertEqual(self.runtime.rows('payment_receipts'),[])
        self.assert_no_purchase()

    async def test_supplier_uncertainty_or_private_delivery_uncertainty_stays_review_without_retry(self):
        self.isolated_finance()
        self.runtime.seed_wallet(101,Decimal('40'))
        for fault in ('supplier','telegram'):
            self.runtime.provider_fault='timeout_after_accept' if fault=='supplier' else None
            self.runtime.telegram_fault='timeout_after_accept' if fault=='telegram' else None
            update,screen,session=await self.begin()
            screen=await self.flow.click(update,require_callback(screen['reply_markup'],text='Pagar con Wallet'))
            self.assertIn('Revisión manual',screen['text'])
            listing=await self.handlers.account.render('menu:orders',101)
            self.assertIn('Revisión manual (DEMO)',listing.text)
            before=len(self.runtime.supplier_calls),len(self.runtime.sent),self.runtime.wallet.available(101)
            await self.status(update)
            self.assertEqual((len(self.runtime.supplier_calls),len(self.runtime.sent),self.runtime.wallet.available(101)),before)

    async def test_persisted_reference_in_existing_orders_survives_session_loss_and_rejects_other_buyer(self):
        _,_,session=await self.begin()
        self.handlers.purchases.clear(session.owner)
        fresh=BotHandlers(Settings(),self.runtime.database,self.flow.registry,commercial_checkout=True)
        self.addAsyncCleanup(fresh.catalog_images.aclose)
        listing=await fresh.account.render('menu:orders',101)
        route='orders:checkout:'+session.attempt_id
        self.assertEqual(require_callback(listing.markup,callback_prefix=route),route)
        snapshot=self.runtime.rows('payment_attempts')
        detail=await fresh.account.render(route,101)
        self.assertIn('Pendiente de pago',detail.text)
        self.assertIn(session.attempt_id,detail.text)
        other=await fresh.account.render(route,202)
        self.assertIn('no está disponible',other.text)
        self.assertNotIn(session.attempt_id,other.text)
        self.assertEqual(self.runtime.rows('payment_attempts'),snapshot)

    async def test_foreign_buyer_cannot_confirm_or_query_original_checkout_callback(self):
        self.isolated_finance()
        self.runtime.seed_wallet(101,Decimal('20'))
        update,_,session=await self.begin()
        other=self.flow.update('demo:walletpay:'+session.token,user_id=202,message=session.anchor)
        await self.handlers.callback(other,self.flow.context)
        self.assertEqual(self.runtime.wallet.available(101).amount,Decimal('20'))
        self.assertIsNone(self.handlers.orders.checkout_status(202,session.attempt_id))
        self.assertEqual(self.runtime.rows('payment_receipts'),[])
        self.assert_no_purchase()

    async def test_supplier_wait_status_is_read_only_and_does_not_purchase(self):
        self.isolated_finance()
        self.runtime.seed_wallet(101,Decimal('20'))
        _,_,session=await self.begin()
        port=self.runtime.checkout
        attempt=port.open(101,session.quoted_total,session.quoted_item,session.quantity,'checkout:wallet:'+session.token)
        self.assertEqual(attempt.id,session.attempt_id)
        self.assertEqual((await port.pay(101,attempt.id)).status,'paid')
        from jv_supply.stars_schema import install_supplier_topups
        install_supplier_topups(self.runtime.database)
        self.assertTrue(self.handlers.orders._wait_supplier_topup(101,attempt.id,Money(Decimal(0),'USD'),
            'insufficient_balance',frozenset((999,)),1700000000))
        screen=await self.handlers._checkout_screen(session,self.runtime.attempts.get(101,attempt.id),'es')
        self.assertIn('Esperando recarga del proveedor (DEMO)',screen.text)
        self.assertEqual(self.runtime.supplier_calls,[])
        self.assertEqual(self.runtime.sent,[])


class CheckoutSupport:
    def setUp(self):
        self.flow = fixtures.PurchaseConversationTests()
        self.flow.addCleanup = self.addCleanup
        self.flow.setUp()
        self.flow.handlers.payment_attempts.clock = lambda: 1700000000

    def rows(self, table):
        with self.flow.database.connect() as connection:
            return [dict(row) for row in connection.execute('SELECT * FROM '+table)]

    async def begin(self, method='Binance Pay', *, item=None, quantity='1'):
        update = await self.flow.open(item)
        await self.flow.type_text(quantity)
        confirmation = self.flow.last()
        checkout = await self.flow.click(update, require_callback(confirmation['reply_markup'], text=method))
        return update, confirmation, checkout

    async def verified(self, *, method='Binance Pay', provider='canboso'):
        items = await self.flow.items()
        item = next(item for item in items if item.provider_id == provider)
        update, _, _ = await self.begin(method, item=item)
        session = self.flow.session()
        attempt = self.flow.handlers.payment_attempts.get(101, session.attempt_id)
        self.flow.handlers.users.register(999, 'Fixture admin', None)
        transport = AsyncMock()
        if method == 'Binance Pay':
            adapter = BinancePayVerifier(BinancePayConfig('fixture-merchant'), transport)
            terms = SettlementTerms('binance_pay', attempt.id, 'USD', 'binance_pay', 'fixture-merchant', '',
                                    int(attempt.amount.amount*100), 2)
            transport.query_order.return_value = BinanceOrder('fixture-merchant', attempt.id, 'FIXTURETX', 'USD', attempt.amount.amount, 'PAID')
        else:
            contract, receiver, tx = '0x'+'a'*40, '0x'+'b'*40, '0x'+'c'*64
            units = 7*10**18  # Cotizacion explicita del fixture; no conversion en produccion.
            adapter = UsdtBep20Verifier(Bep20Config(contract, receiver), transport)
            terms = SettlementTerms('usdt_bep20', tx, 'USDT', 'bsc:56', receiver, contract, units, 18)
            transport.transaction.return_value = ChainReceipt(tx, 56, True, 100, '0x'+'d'*64, '0x'+'d'*64,
                120, 115, attempt.created_at, (TokenTransfer(contract, receiver, units, 0),))
        engine = PaymentReconciliation(self.flow.handlers.payment_attempts,
            WalletRepository(self.flow.database, frozenset((999,))), {attempt.method: adapter}, actor_id=999, simulation=True)
        engine.bind(101, attempt.id, terms)
        paid = await engine.reconcile(101, attempt.id)
        self.assertEqual(paid.status, 'paid')
        with self.flow.database.connect() as connection:
            connection.execute('INSERT OR IGNORE INTO providers(id,name) VALUES(?,?)', (provider, 'Fixture'))
            connection.execute('INSERT OR IGNORE INTO products(provider_id,external_id,name,original_cost,currency) VALUES(?,?,?,?,?)',
                (provider, item.product.external_id, item.product.name, str(item.product.cost.amount), item.product.cost.currency))
        return update, paid, item


class CheckoutFlowTests(CheckoutSupport, unittest.IsolatedAsyncioTestCase):
    async def test_product_quantity_confirmation_binance_id_stays_pending_without_new_card(self):
        update, confirmation, checkout = await self.begin()
        self.assertEqual(confirmation['text'], self.flow.expected_payment('8.00', 1))
        self.flow.assert_checkout(checkout, 'Binance Pay')
        await self.flow.click(update, require_callback(checkout['reply_markup'], text='Pay ID'))
        incoming = await self.flow.type_text('CLIENT-ID-123')
        incoming.reply_text.assert_not_awaited()
        self.flow.bot.edit_message_text.assert_awaited_once()
        pending = self.flow.bot.edit_message_text.call_args.kwargs
        self.assertIn('Estado: Verificando pago', visible_html(pending['text']))
        self.assertNotIn('CLIENT-ID-123', pending['text'])
        self.assertEqual(self.rows('payment_claims')[0]['client_reference'], 'CLIENT-ID-123')
        self.assertEqual(self.rows('payment_attempts')[0]['status'], 'verifying')
        self.assertIsNone(self.rows('payment_attempts')[0]['external_reference'])
        for table in ('payment_receipts','orders','wallet_movements'):
            self.assertEqual(self.rows(table), [])
        update.effective_message.reply_text.assert_awaited_once()

    async def test_usdt_checkout_has_no_invented_rate_address_qr_or_id_entry(self):
        _, confirmation, checkout = await self.begin('USDT (BEP20)')
        self.flow.assert_checkout(checkout, 'USDT (BEP20)')
        self.assertIn('Monto exacto: pendiente de cotización USDT', checkout['text'])
        self.assertIn('Red: BNB Smart Chain (BEP20)', checkout['text'])
        self.assertNotIn('0x', checkout['text'])
        self.assertNotIn('8.00 USDT', checkout['text'])
        self.assertEqual(self.rows('payment_attempts')[0]['status'], 'pending')
        self.assertEqual(len(self.rows('checkout_items')), 1)
        self.assertEqual(self.rows('wallet_movements'), [])

    async def test_explicit_usdt_quote_is_displayed_without_changing_usd_total(self):
        _, paid, _ = await self.verified(method='USDT (BEP20)')
        terms = self.flow.handlers.payment_attempts.settlement_terms(101, paid.id)
        screen = checkout_card(self.flow.session(), paid, 'es', terms=terms)
        self.assertIn('Monto exacto: 7.', screen.text)
        self.assertIn('Total: $8.00 USD', screen.text)
        self.assertNotIn(terms.recipient, screen.text)

    async def test_invalid_id_can_retry_but_never_confirms_or_echoes_private_input(self):
        update, _, checkout = await self.begin()
        await self.flow.click(update, require_callback(checkout['reply_markup'], text='Pay ID'))
        await self.flow.type_text('secret\ninvalid')
        self.assertIn('ID de pago inválido', self.flow.bot.edit_message_text.call_args.kwargs['text'])
        self.assertNotIn('secret', self.flow.bot.edit_message_text.call_args.kwargs['text'])
        self.assertEqual(self.rows('payment_claims'), [])
        await self.flow.type_text('VALID-ID')
        self.assertEqual(len(self.rows('payment_claims')), 1)
        self.assertEqual(self.rows('payment_receipts'), [])

    async def test_repeated_id_message_and_clicks_create_one_claim_and_one_attempt(self):
        update, _, checkout = await self.begin()
        route = require_callback(checkout['reply_markup'], text='Pay ID')
        await self.flow.click(update, route)
        edits = update.callback_query.edit_message_text.await_count
        await self.flow.click(update, route)
        self.assertEqual(update.callback_query.edit_message_text.await_count, edits)
        incoming = await self.flow.type_text('SAME-ID')
        await self.flow.handlers.purchase_message(self.flow.update(message=incoming), self.flow.context)
        self.flow.bot.edit_message_text.assert_awaited_once()
        self.assertEqual(len(self.rows('payment_attempts')), 1)
        self.assertEqual(len(self.rows('payment_claims')), 1)
        self.assertEqual(sum(row['reason']=='client_reference_received' for row in self.rows('payment_events')), 1)

    async def test_other_users_forwarded_edited_and_wrong_reply_messages_cannot_submit_id(self):
        update, _, checkout = await self.begin()
        await self.flow.click(update, require_callback(checkout['reply_markup'], text='Pay ID'))
        await self.flow.type_text('FOREIGN', user_id=202)
        for fields in ({'forward_origin': object()}, {'via_bot': object()}, {'reply_to_message': self.flow.message(999)}):
            await self.flow.type_text('IGNORED', **fields)
        edited = self.flow.update(message=self.flow.message(900, text='EDITED-ID'))
        edited.edited_message = edited.effective_message
        await self.flow.handlers.purchase_message(edited, self.flow.context)
        self.assertEqual(self.rows('payment_claims'), [])
        self.assertEqual(self.rows('payment_receipts'), [])

    async def test_reference_storage_failure_allows_retry_without_logging_customer_id(self):
        update, _, checkout = await self.begin()
        await self.flow.click(update, require_callback(checkout['reply_markup'], text='Pay ID'))
        with patch.object(self.flow.handlers.payment_attempts, 'submit_client_reference', side_effect=RuntimeError('fixture')):
            with self.assertLogs('jv_supply.bot', level='ERROR') as logs, self.assertRaises(RuntimeError):
                await self.flow.type_text('PRIVATE-ID')
        self.assertNotIn('PRIVATE-ID', ' '.join(logs.output))
        self.assertEqual(self.flow.session().stage, 'awaiting_id')
        await self.flow.type_text('PRIVATE-ID')
        self.assertEqual(len(self.rows('payment_claims')), 1)
        self.assertEqual(self.rows('payment_receipts'), [])

    async def test_cancellation_is_idempotent_and_late_id_cannot_revive_payment(self):
        update, _, checkout = await self.begin()
        route = require_callback(checkout['reply_markup'], text='Cancel Payment')
        cancelled = await self.flow.click(update, route)
        self.assertIn('Estado: Pago cancelado', cancelled['text'])
        edits = update.callback_query.edit_message_text.await_count
        await self.flow.click(update, route)
        self.assertEqual(update.callback_query.edit_message_text.await_count, edits)
        await self.flow.type_text('LATE-ID')
        self.assertEqual(self.rows('payment_attempts')[0]['status'], 'cancelled')
        self.assertEqual(self.rows('payment_claims'), [])

    async def test_expired_attempt_shows_expired_state_without_collecting_id(self):
        update, _, checkout = await self.begin()
        self.flow.handlers.payment_attempts.clock = lambda: 1700000601
        expired = await self.flow.click(update, require_callback(checkout['reply_markup'], text='Pay ID'))
        self.assertIn('Estado: Pago vencido', expired['text'])
        self.assertEqual(expired['reply_markup'].inline_keyboard, ())
        self.assertEqual(self.rows('payment_receipts'), [])

    async def test_english_confirmation_checkout_and_all_states_keep_clean_method_names(self):
        self.flow.handlers.preferences.set_language(101, 'en')
        _, confirmation, checkout = await self.begin()
        self.assertEqual(confirmation['text'], self.flow.expected_payment('8.00', 1, language='en'))
        self.flow.assert_checkout(checkout, 'Binance Pay', 'en')
        attempt = self.flow.handlers.payment_attempts.get(101, self.flow.session().attempt_id)
        for status, label in (('verifying','Verifying payment'), ('paid','Payment confirmed'), ('expired','Payment expired'),
                              ('cancelled','Payment cancelled'), ('failed','Error or review required')):
            self.assertIn(label, checkout_card(self.flow.session(), replace(attempt, status=status), 'en').text)

    async def test_invalid_quantity_and_stock_do_not_reach_confirmation_or_create_attempts(self):
        await self.flow.open()
        for value in ('0', '-1', '1.5', '6'):
            await self.flow.type_text(value)
            self.assertNotIn('CONFIRMAR COMPRA', self.flow.last()['text'])
        self.flow.change(stock=Decimal(0))
        await self.flow.type_text('1')
        self.assertEqual(self.rows('payment_attempts'), [])


class FulfillmentFlowTests(CheckoutSupport, unittest.IsolatedAsyncioTestCase):
    async def test_both_methods_use_same_orders_and_private_delivery_pipeline(self):
        for method, provider in (('Binance Pay','canboso'), ('USDT (BEP20)','bite_store')):
            # Separar transacciones de pruebas y conservar los registros de pedido.
            _, paid, item = await self.verified(method=method, provider=provider)
            adapter = AsyncMock()
            async def fulfill(request):
                if request.provider_id == 'canboso':
                    return canboso_delivery(request, 'CANBOSO-FIXTURE', ('original:private|data\r\n  ',))
                return parse_bite_delivery({'ok': True, 'orderId': 'BITE-FIXTURE', 'amount': request.maximum_cost.amount,
                                           'status':'delivered', 'deliveredKeys':['original|private|data  ']}, request)
            adapter.fulfill.side_effect = fulfill
            coordinator = FulfillmentCoordinator(self.flow.handlers.orders, {provider:adapter}, simulation=True,
                                                actor_id=999, admin_ids=frozenset((999,)))
            order = await coordinator.fulfill(101, paid.id)
            self.assertEqual((order['status'], order['quantity']), ('completed', 1))
            content = self.flow.handlers.orders.delivery(101, order['id'])
            self.assertIn('original', content)
            screen = delivery_card(order, content)
            self.assertTrue(screen.text.startswith('JV SUPPLY | ENTREGA'))
            self.assertIn('Unidades entregadas: 1', screen.text)
            self.assertEqual([b.text for row in screen.markup.inline_keyboard for b in row], ['Mis pedidos','Seguir comprando'])
            self.assertIsNone(self.flow.handlers.orders.delivery(202, order['id']))
            self.assertIsNone(self.flow.handlers.orders.detail(202, order['id']))
            adapter.fulfill.assert_awaited_once()
        self.assertEqual(len(self.rows('orders')), 2)
        self.assertEqual(self.rows('wallet_movements'), [])

    async def test_pending_client_id_cannot_create_order_or_trigger_provider_purchase(self):
        await self.begin()
        adapter = AsyncMock()
        coordinator = FulfillmentCoordinator(self.flow.handlers.orders, {'canboso':adapter}, simulation=True,
                                            actor_id=999, admin_ids=frozenset((999,)))
        with self.assertRaises(ValueError):
            await coordinator.fulfill(101, self.flow.session().attempt_id)
        adapter.fulfill.assert_not_awaited()
        self.assertEqual(self.rows('orders'), [])

    async def test_concurrent_retries_make_exactly_one_provider_call_and_one_order(self):
        _, paid, item = await self.verified()
        adapter = AsyncMock()
        adapter.fulfill.return_value = FulfillmentResult('canboso', item.product.external_id, 'FIXTURE', 1, 'completed', ('private',))
        coordinator = FulfillmentCoordinator(self.flow.handlers.orders, {'canboso':adapter}, simulation=True,
                                            actor_id=999, admin_ids=frozenset((999,)))
        await asyncio.gather(*(coordinator.fulfill(101, paid.id) for _ in range(3)))
        await coordinator.fulfill(101, paid.id)
        adapter.fulfill.assert_awaited_once()
        self.assertEqual(len(self.rows('orders')), 1)
        self.assertEqual(len(self.rows('checkout_fulfillments')), 1)

    async def test_unknown_provider_outcome_is_not_retried_and_does_not_expose_exception(self):
        _, paid, _ = await self.verified()
        adapter = AsyncMock()
        adapter.fulfill.side_effect = TimeoutError('SECRET-MUST-NOT-LOG')
        coordinator = FulfillmentCoordinator(self.flow.handlers.orders, {'canboso':adapter}, simulation=True,
                                            actor_id=999, admin_ids=frozenset((999,)))
        order = await coordinator.fulfill(101, paid.id)
        self.assertEqual(order['status'], 'processing')
        await coordinator.fulfill(101, paid.id)
        adapter.fulfill.assert_awaited_once()
        self.assertIsNone(self.flow.handlers.orders.delivery(101, order['id']))

    async def test_wrong_owner_provider_quantity_or_unapproved_execution_never_delivers(self):
        _, paid, item = await self.verified()
        adapter = AsyncMock()
        blocked = FulfillmentCoordinator(self.flow.handlers.orders, {'canboso':adapter})
        with self.assertRaises(FinancialOperationsDisabled):
            await blocked.fulfill(101, paid.id)
        coordinator = FulfillmentCoordinator(self.flow.handlers.orders, {'canboso':adapter}, simulation=True,
                                            actor_id=999, admin_ids=frozenset((999,)))
        with self.assertRaises(ValueError):
            await coordinator.fulfill(202, paid.id)
        adapter.fulfill.assert_not_awaited()
        adapter.fulfill.return_value = FulfillmentResult('bite_store', item.product.external_id, 'BAD', 2, 'completed', ('private',))
        with self.assertRaises(ValueError):
            await coordinator.fulfill(101, paid.id)
        self.assertTrue(all(order['status']=='processing' for order in self.rows('orders')))
        self.assertTrue(all(row['delivery_content'] is None for row in self.rows('order_details')))

    def test_all_thirteen_bite_formats_preserve_original_bytes(self):
        self.assertEqual(len(BITE_DELIVERY_FORMATS), 13)
        original = 'MiXeD|Password:with|separators\r\nhttps://example.test/?a=1&b=2  '
        request = FulfillmentRequest('bite_store','product',1,'fixture',Money(Decimal('6.15'),'USD'))
        for format_id in BITE_DELIVERY_FORMATS:
            result = parse_bite_delivery({'ok':True,'orderId':'FIXTURE','amount':Decimal('6.15'),
                                         'status':'delivered','deliveredKeys':[original]}, request, format_id=format_id)
            self.assertEqual(result.units, (original,))
            self.assertNotIn(original, repr(result))

    def test_partial_file_manual_or_wrong_cost_bite_results_never_claim_full_delivery(self):
        request = FulfillmentRequest('bite_store','product',2,'fixture',Money(Decimal('12.30'),'USD'))
        payload = {'ok':True,'orderId':'FIXTURE','amount':Decimal('12.30'),'status':'delivered','deliveredKeys':['one']}
        with self.assertRaises(ValueError):
            parse_bite_delivery(payload, request)
        with self.assertRaises(ValueError):
            parse_bite_delivery({**payload,'amount':Decimal('13.00')}, request)
        for changes in ({'status':'pending'}, {'deliveredFileRef':'private-file-ref'}):
            self.assertEqual(parse_bite_delivery({**payload,**changes}, request).status, 'processing')

    def test_large_private_delivery_is_complete_in_one_attachment(self):
        content = 'private<&>\r\n'*1000
        order = {'id':1,'product_name':'Original','quantity':1}
        screen = delivery_card(order, content)
        self.assertEqual(screen.document_text, content)
        self.assertLessEqual(len(screen.text.encode('utf-16-le'))//2, 1024)


class CheckoutMigrationTests(unittest.TestCase):
    def test_phase_three_database_upgrades_without_rewriting_payments_or_commercial_rows(self):
        with tempfile.TemporaryDirectory() as directory:
            database = Database(Path(directory)/'phase-three.sqlite3')
            root = Path(__file__).parents[1]/'jv_supply/db'
            names = ('schema','restock','notifications','operational_chats','legacy_recipients','catalog_cache','storefront','wallet','payment_attempts')
            with database.connect() as connection:
                connection.executescript('\n'.join((root/(name+'.sql')).read_text(encoding='utf-8') for name in names))
                connection.execute('PRAGMA user_version=10')
                connection.execute("INSERT INTO users(telegram_id,first_name) VALUES(101,'Fixture')")
                connection.execute("INSERT INTO payment_attempts(id,user_id,method,purpose,context_key,amount_minor,scale,currency,idempotency_key,created_at,expires_at) VALUES(?,101,'binance_pay','checkout','product',800,2,'USD','fixture',1000,1600)", ('a'*32,))
                tables = [row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")]
                before = {table:[tuple(row) for row in connection.execute('SELECT * FROM '+table)] for table in tables}
            database.initialize()
            database.initialize()
            with database.connect() as connection:
                self.assertEqual(connection.execute('PRAGMA user_version').fetchone()[0], SCHEMA_VERSION)
                for table in tables:
                    self.assertEqual([tuple(row) for row in connection.execute('SELECT * FROM '+table)], before[table])
                for table in ('payment_claims','checkout_items','checkout_fulfillments'):
                    self.assertEqual(connection.execute('SELECT COUNT(*) FROM '+table).fetchone()[0], 0)

    def test_missing_checkout_guard_blocks_current_schema_without_repairing_it_silently(self):
        with tempfile.TemporaryDirectory() as directory:
            database = Database(Path(directory)/'guards.sqlite3')
            database.initialize()
            with database.connect() as connection:
                connection.execute('DROP TRIGGER payment_claim_owner')
            with self.assertRaises(SchemaCompatibilityError):
                database.initialize()
            with database.connect() as connection:
                self.assertEqual(connection.execute('PRAGMA user_version').fetchone()[0], SCHEMA_VERSION)
