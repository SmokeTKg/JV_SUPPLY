"""Comercio actual: mocks y SQLite temporal, sin credenciales ni servicios reales."""

import asyncio
import json
import sqlite3
import tempfile
import unittest
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx

from jv_supply.bot import BotHandlers
from jv_supply.bep20 import Bep20Deposits, DepositAllocation, USDT_BSC_CONTRACT, allocation_units
from jv_supply.bep20_rpc import BscReadOnlyRpc, Bep20RpcError, TRANSFER_TOPIC
from jv_supply.config import Settings
from jv_supply.db.database import Database, SCHEMA_VERSION, SchemaCompatibilityError
from jv_supply.fulfillment import FulfillmentCoordinator, DeliveryCoordinator, canboso_delivery, parse_bite_delivery
from jv_supply.money import Money
from jv_supply.payments import PaymentAttempts, PaymentReconciliation
from jv_supply.payment_verification import ChainReceipt, TokenTransfer
from jv_supply.purchase_conversation import PurchaseConversations
from jv_supply.wallet import WalletRepository, FinancialOperationsDisabled
from jv_supply.wallet_payments import WalletPayments
from tests import test_purchase_conversation as fixtures
from tests.ui_assertions import require_callback


class CommerceSupport:
    def setUp(self):
        self.flow = fixtures.PurchaseConversationTests()
        self.flow.addCleanup = self.addCleanup
        self.flow.setUp()
        self.flow.handlers = BotHandlers(Settings(topup_requests_enabled=True), self.flow.database, self.flow.registry)
        self.flow.handlers.purchases = PurchaseConversations(clock=lambda:self.flow.now[0])
        self.store = self.flow.handlers.payment_attempts
        self.now = [1700000000]
        self.store.clock = lambda:self.now[0]
        self.flow.handlers.users.register(999,'Administrador sintético',None)
        self.wallet = WalletRepository(self.flow.database,frozenset((999,)))
        self.engine = PaymentReconciliation(self.store,self.wallet,actor_id=999,simulation=True)
        self.wallet_payments = WalletPayments(self.engine)
        self.transport = AsyncMock()
        self.addresses = 0
        def allocate(attempt):
            self.addresses += 1
            return DepositAllocation('0x'+format(self.addresses,'040x'),Decimal('7.123456'))
        self.deposits = Bep20Deposits(self.store,self.wallet,engine=self.engine,allocator=allocate,transport=self.transport)

    def rows(self, table):
        with self.flow.database.connect() as connection:
            return [dict(row) for row in connection.execute('SELECT * FROM '+table)]

    async def item(self, provider='canboso'):
        return next(item for item in await self.flow.items() if item.provider_id==provider)

    async def wallet_attempt(self, key='purchase', user=101, provider='canboso'):
        item = await self.item(provider)
        return self.wallet_payments.open(user,item.sale_price,item,1,key)

    def fund(self, amount='8.00', user=101):
        return self.wallet.admin_adjustment(999,user,Decimal(amount),'credit','seed:'+str(user),reason='simulation')

    async def deposit(self, *, key='deposit', user=101, topup=True):
        if topup:
            _,attempt = self.deposits.request_topup(user,Decimal('8.00'),key)
            return attempt
        item = await self.item()
        return self.deposits.open_checkout(user,item.sale_price,item,1,key)

    async def legacy_bep20_menu(self):
        """Representar un menu USDT anterior para probar sus callbacks compatibles.

        Las pruebas del flujo actual envian cantidad y reciben el checkout directo.
        Este fixture conserva las comprobaciones de edicion/rechazo de fotos antiguas.
        """
        update = await self.flow.open()
        session = self.flow.session()
        item = next(item for item in await self.flow.items() if item.key == session.product_key)
        self.flow.handlers.purchases.update(session, stage='payment', quantity=1,
            quoted_item=item, quoted_total=item.sale_price)
        update.callback_query.data = 'demo:usdt:'+session.token
        return update

    def evidence(self, attempt, *, tx='0x'+'c'*64, **changes):
        row = self.deposits.get(attempt.user_id,attempt.id)
        receipt = ChainReceipt(tx,56,True,100,'0x'+'d'*64,'0x'+'d'*64,120,115,self.now[0],
            (TokenTransfer(USDT_BSC_CONTRACT,row['recipient'],int(row['amount_units']),0),))
        self.transport.transaction.return_value = replace(receipt,**changes)
        return tx

    async def fulfillment(self, attempt, *, provider='canboso', fail=False):
        item = await self.item(provider)
        with self.flow.database.connect() as connection:
            connection.execute('INSERT OR IGNORE INTO providers(id,name) VALUES(?,?)',(provider,'Simulado'))
            connection.execute('INSERT OR IGNORE INTO products(provider_id,external_id,name,original_cost,currency) VALUES(?,?,?,?,?)',
                (provider,item.product.external_id,item.product.name,str(item.product.cost.amount),item.product.cost.currency))
        adapter = AsyncMock()
        async def deliver(request):
            if fail:
                raise TimeoutError('no registrar datos del proveedor')
            if provider=='bite_store':
                return parse_bite_delivery({'ok':True,'orderId':'SIM-BITE','amount':request.maximum_cost.amount,
                    'status':'delivered','deliveredKeys':['SINTÉTICO | SIN VALOR']},request)
            return canboso_delivery(request,'SIM-CANBOSO',('SINTÉTICO | SIN VALOR',))
        adapter.fulfill.side_effect = deliver
        coordinator = FulfillmentCoordinator(self.flow.handlers.orders,{provider:adapter},simulation=True,actor_id=999,admin_ids=frozenset((999,)))
        result = await coordinator.fulfill(attempt.user_id,attempt.id)
        return result,coordinator,adapter


class WalletPurchaseTests(CommerceSupport, unittest.IsolatedAsyncioTestCase):
    async def test_sufficient_balance_debits_and_queues_once(self):
        self.fund()
        attempt = await self.wallet_attempt()
        results = await asyncio.gather(*(self.wallet_payments.pay(101,attempt.id) for _ in range(3)))
        self.assertTrue(all(result.status=='paid' for result in results))
        self.assertEqual(self.wallet.available(101).amount,Decimal('0.00'))
        self.assertEqual(len(self.rows('wallet_payment_links')),1)
        self.assertEqual(len(self.rows('purchase_jobs')),1)
        self.assertEqual(len(self.rows('wallet_movements')),2)
        self.assertIn('purchase',[row['kind'] for row in self.wallet.history(101)['items']])

    async def test_insufficient_balance_does_not_debit_or_authorize(self):
        self.fund('7.99')
        attempt = await self.wallet_attempt()
        self.assertEqual((await self.wallet_payments.pay(101,attempt.id)).status,'pending')
        self.assertEqual(self.wallet.available(101).amount,Decimal('7.99'))
        self.assertEqual(self.rows('payment_receipts'),[])
        self.assertEqual(self.rows('purchase_jobs'),[])

    async def test_concurrent_purchases_cannot_spend_the_same_balance(self):
        self.fund()
        first,second = await self.wallet_attempt('one'),await self.wallet_attempt('two')
        result = await asyncio.gather(self.wallet_payments.pay(101,first.id),self.wallet_payments.pay(101,second.id))
        self.assertEqual(sorted(row.status for row in result),['paid','pending'])
        self.assertEqual(self.wallet.available(101).amount,Decimal('0.00'))

    async def test_foreign_user_cannot_pay_or_refund(self):
        self.fund()
        attempt = await self.wallet_attempt()
        self.assertIsNone(await self.wallet_payments.pay(202,attempt.id))
        self.assertIsNone(self.wallet_payments.refund_before_dispatch(202,attempt.id))
        self.assertEqual(self.wallet.available(101).amount,Decimal('8.00'))

    async def test_refund_before_dispatch_is_exact_idempotent_and_stops_job(self):
        self.fund()
        attempt = await self.wallet_attempt()
        await self.wallet_payments.pay(101,attempt.id)
        first = self.wallet_payments.refund_before_dispatch(101,attempt.id)
        self.assertEqual(first,self.wallet_payments.refund_before_dispatch(101,attempt.id))
        self.assertEqual(self.wallet.available(101).amount,Decimal('8.00'))
        self.assertEqual(self.rows('purchase_jobs')[0]['state'],'review')
        self.assertEqual(len(self.rows('wallet_purchase_refunds')),1)

    async def test_uncertain_supplier_result_is_not_bought_or_refunded_again(self):
        self.fund()
        attempt = await self.wallet_attempt()
        await self.wallet_payments.pay(101,attempt.id)
        order,coordinator,adapter = await self.fulfillment(attempt,fail=True)
        self.assertEqual(order['status'],'processing')
        await coordinator.fulfill(101,attempt.id)
        adapter.fulfill.assert_awaited_once()
        with self.assertRaises(ValueError):
            self.wallet_payments.refund_before_dispatch(101,attempt.id)
        self.assertEqual(self.wallet.available(101).amount,Decimal('0.00'))
        self.assertIsNone(self.flow.handlers.orders.delivery(101,order['id']))

    async def test_wallet_payment_recovery_after_restart_does_not_debit_twice(self):
        self.fund()
        attempt = await self.wallet_attempt()
        await self.wallet_payments.pay(101,attempt.id)
        restarted = WalletPayments(PaymentReconciliation(PaymentAttempts(self.flow.database,clock=lambda:self.now[0]),
            self.wallet,actor_id=999,simulation=True))
        self.assertEqual((await restarted.pay(101,attempt.id)).status,'paid')
        self.assertEqual(len(self.rows('wallet_payment_links')),1)
        self.assertEqual(self.wallet.available(101).amount,Decimal('0.00'))

    async def test_real_wallet_engine_is_blocked_before_debit_or_attempt(self):
        self.fund()
        blocked=WalletPayments(PaymentReconciliation(self.store,self.wallet,actor_id=999))
        item=await self.item()
        with self.assertRaises(FinancialOperationsDisabled):
            blocked.open(101,item.sale_price,item,1,'blocked')
        self.assertEqual(self.rows('payment_attempts'),[])
        self.assertEqual(self.wallet.available(101).amount,Decimal('8.00'))

    async def test_both_methods_share_simulated_order_and_private_delivery(self):
        self.fund('20.00')
        wallet_attempt = await self.wallet_attempt(provider='bite_store')
        await self.wallet_payments.pay(101,wallet_attempt.id)
        chain_attempt = await self.deposit(topup=False)
        await self.deposits.reconcile(101,chain_attempt.id,self.evidence(chain_attempt))
        for attempt,provider in ((wallet_attempt,'bite_store'),(chain_attempt,'canboso')):
            order,_,adapter = await self.fulfillment(attempt,provider=provider)
            self.assertEqual((order['status'],order['quantity']),('completed',1))
            sender = AsyncMock()
            sender.send_private.return_value = 123
            delivery = DeliveryCoordinator(self.flow.handlers.orders,sender,simulation=True,actor_id=999,admin_ids=frozenset((999,)))
            self.assertTrue(await delivery.deliver(101,attempt.id))
            self.assertFalse(await delivery.deliver(101,attempt.id))
            sender.send_private.assert_awaited_once()
            adapter.fulfill.assert_awaited_once()


class Bep20DepositTests(CommerceSupport, unittest.IsolatedAsyncioTestCase):
    async def test_pending_topup_is_persistent_without_credit_or_destination_by_default(self):
        safe = Bep20Deposits(self.store,self.wallet)
        _,attempt = safe.request_topup(101,Decimal('8.00'),'safe')
        self.assertEqual(safe.get(101,attempt.id)['source'],'unconfigured')
        self.assertIsNone(safe.get(101,attempt.id)['recipient'])
        self.assertEqual(self.wallet.available(101).amount,Decimal('0.00'))
        self.assertEqual(self.wallet.history(101)['items'][0]['status'],'pending')
        with self.assertRaises(FinancialOperationsDisabled):
            await safe.reconcile(101,attempt.id,'0x'+'c'*64)

    async def test_valid_topup_is_credited_exactly_once_in_existing_ledger(self):
        attempt = await self.deposit()
        tx = self.evidence(attempt)
        self.assertEqual((await self.deposits.reconcile(101,attempt.id,tx)).status,'paid')
        self.assertEqual((await self.deposits.reconcile(101,attempt.id,tx)).status,'paid')
        self.assertEqual(self.wallet.available(101).amount,Decimal('8.00'))
        self.assertEqual(len(self.rows('payment_credits')),1)
        self.assertEqual(self.rows('purchase_jobs'),[])

    async def test_direct_payment_queues_order_without_wallet_credit(self):
        attempt = await self.deposit(topup=False)
        self.assertEqual((await self.deposits.reconcile(101,attempt.id,self.evidence(attempt))).status,'paid')
        self.assertEqual(self.wallet.available(101).amount,Decimal('0.00'))
        self.assertEqual(len(self.rows('purchase_jobs')),1)
        self.assertEqual(self.rows('payment_credits'),[])

    async def test_two_equal_requests_have_distinct_exclusive_recipients(self):
        first,second = await self.deposit(key='one'),await self.deposit(key='two',user=202)
        self.assertNotEqual(self.deposits.get(101,first.id)['recipient'],self.deposits.get(202,second.id)['recipient'])
        tx1 = self.evidence(first)
        receipt1 = self.transport.transaction.return_value
        tx2 = self.evidence(second,tx='0x'+'f'*64)
        receipt2 = self.transport.transaction.return_value
        self.transport.transaction.side_effect = lambda tx: receipt1 if tx==tx1 else receipt2
        result = await asyncio.gather(self.deposits.reconcile(101,first.id,tx1),self.deposits.reconcile(202,second.id,tx2))
        self.assertEqual([row.status for row in result],['paid','paid'])
        self.assertEqual(self.wallet.available(101).amount,self.wallet.available(202).amount)

    async def test_foreign_txid_and_foreign_owner_never_receive_credit(self):
        first,second = await self.deposit(key='one'),await self.deposit(key='two',user=202)
        tx = self.evidence(first)
        self.assertIsNone(await self.deposits.reconcile(202,first.id,tx))
        self.assertEqual((await self.deposits.reconcile(202,second.id,tx)).status,'pending')
        self.assertEqual(self.rows('payment_receipts'),[])
        self.assertIsNone(self.store.settlement_terms(202,second.id))

    async def test_wrong_network_failed_old_late_and_insufficiently_confirmed_receipts_do_not_credit(self):
        for index,change in enumerate(({'chain_id':1},{'successful':False},{'block_time':self.now[0]-1},
                {'block_time':self.now[0]+600},{'head_number':103},{'finalized_number':99},
                {'canonical_block_hash':'0x'+'e'*64})):
            with self.subTest(change=change):
                attempt = await self.deposit(key=str(index))
                tx = self.evidence(attempt,**change)
                self.assertEqual((await self.deposits.reconcile(101,attempt.id,tx)).status,'pending')
        self.assertEqual(self.rows('payment_credits'),[])

    async def test_wrong_token_address_amount_and_ambiguous_logs_do_not_bind(self):
        for index,change in enumerate(({'contract':'0x'+'e'*40},{'recipient':'0x'+'e'*40},{'amount_units':1},None)):
            attempt = await self.deposit(key=str(index))
            tx = self.evidence(attempt)
            receipt = self.transport.transaction.return_value
            transfer = receipt.transfers[0]
            transfers = (replace(transfer,**change),) if change else (transfer,transfer)
            self.transport.transaction.return_value = replace(receipt,transfers=transfers)
            self.assertEqual((await self.deposits.reconcile(101,attempt.id,tx)).status,'pending')
            self.assertIsNone(self.store.settlement_terms(101,attempt.id))

    async def test_transaction_cannot_pay_topup_and_direct_order(self):
        first = await self.deposit()
        tx = self.evidence(first)
        await self.deposits.reconcile(101,first.id,tx)
        second = await self.deposit(key='direct',topup=False)
        # Incluso una fuente sintética contradictoria no elude UNIQUE(method,transaction_key).
        self.evidence(second,tx=tx)
        self.assertEqual((await self.deposits.reconcile(101,second.id,tx)).status,'pending')
        self.assertEqual(len(self.rows('payment_receipts')),1)
        self.assertEqual(self.rows('purchase_jobs'),[])

    async def test_restart_recovers_pending_reference_without_a_second_topup(self):
        attempt = await self.deposit()
        tx = self.evidence(attempt,head_number=103)
        await self.deposits.reconcile(101,attempt.id,tx)
        self.assertEqual(self.wallet.available(101).amount,Decimal('0.00'))
        restarted = Bep20Deposits(self.store,self.wallet,engine=self.engine,transport=self.transport)
        self.evidence(attempt)
        await restarted.recover_pending()
        await restarted.recover_pending()
        self.assertEqual(self.wallet.available(101).amount,Decimal('8.00'))
        self.assertEqual(len(self.rows('payment_credits')),1)

    async def test_cancelled_address_never_recycles(self):
        attempt = await self.deposit()
        allocation = self.deposits.get(101,attempt.id)
        self.store.cancel(101,attempt.id)
        self.deposits.allocator = lambda _:DepositAllocation(allocation['recipient'],Decimal('7.123456'))
        with self.assertRaises(sqlite3.IntegrityError):
            await self.deposit(key='reuse')
        self.assertEqual(len(self.rows('payment_attempts')),1)
        self.now[0] += 601
        self.assertEqual((await self.deposits.reconcile(101,attempt.id,self.evidence(attempt))).status,'cancelled')

    async def test_expiration_survives_restart_and_late_payment_never_credits(self):
        attempt=await self.deposit()
        tx=self.evidence(attempt)
        self.now[0]+=601
        restarted=Bep20Deposits(self.store,self.wallet,engine=self.engine,transport=self.transport)
        self.assertEqual((await restarted.reconcile(101,attempt.id,tx)).status,'expired')
        self.transport.transaction.assert_not_awaited()
        self.assertEqual(self.rows('payment_credits'),[])
        self.assertIsNotNone(restarted.get(101,attempt.id)['recipient'])

    async def test_rpc_disconnect_and_invalid_txid_leave_balance_unchanged(self):
        attempt = await self.deposit()
        self.transport.transaction.side_effect = OSError('unavailable')
        self.assertEqual((await self.deposits.reconcile(101,attempt.id,'0x'+'c'*64)).status,'pending')
        with self.assertRaises(ValueError):
            await self.deposits.reconcile(101,attempt.id,'capture-or-text')
        self.assertEqual(self.rows('payment_credits'),[])

    def test_quote_uses_exact_eighteen_decimal_units_without_float(self):
        self.assertEqual(allocation_units(DepositAllocation('0x'+'1'*40,Decimal('1.000000000000000001'))),10**18+1)
        for amount in (1.0,Decimal('1e-19'),Decimal('NaN'),Decimal('-1')):
            with self.assertRaises(ValueError):
                allocation_units(DepositAllocation('0x'+'1'*40,amount))


class CurrentCommerceUiTests(CommerceSupport, unittest.IsolatedAsyncioTestCase):
    async def selection(self, method):
        update = await self.flow.open()
        await self.flow.type_text('1')
        confirmation = self.flow.last()
        self.assertEqual([[b.text for b in row] for row in confirmation['reply_markup'].inline_keyboard],[['Wallet'],['USDT (BEP20)']])
        screen = await self.flow.click(update,require_callback(confirmation['reply_markup'],text=method))
        return update,screen

    async def test_active_flow_has_wallet_and_bep20_and_no_personal_monitor(self):
        for language in ('es','en'):
            self.flow.handlers.preferences.set_language(101,language)
            _,screen = await self.selection('USDT (BEP20)')
            self.assertNotIn('Binance',screen['text'])
            self.assertIn('BEP20',screen['text'])
            self.assertIn('UTC',screen['text'])
            self.assertNotIn('0x',screen['text'])
        self.assertIsNone(self.flow.handlers.personal_pay)
        self.assertIsNone(self.flow.handlers.personal_amount_monitor)
        self.assertEqual(len(self.rows('bep20_deposits')),2)

    async def test_public_wallet_button_never_debits_even_with_sufficient_balance(self):
        self.fund()
        update,screen = await self.selection('Wallet')
        self.assertIn('Saldo disponible: 8.00 USD',screen['text'])
        route = require_callback(screen['reply_markup'],text='Pagar con Wallet')
        await self.flow.click(update,route)
        await self.flow.click(update,route)
        self.assertEqual(self.wallet.available(101).amount,Decimal('8.00'))
        self.assertEqual(self.rows('payment_receipts'),[])
        self.assertEqual(self.rows('purchase_jobs'),[])

    async def test_public_wallet_insufficient_hides_pay_button(self):
        _,screen = await self.selection('Wallet')
        self.assertEqual(self.wallet.available(101).amount,Decimal('0.00'))
        self.assertIn('Saldo insuficiente. Recarga mediante USDT (BEP20).',screen['text'])
        self.assertEqual(require_callback(screen['reply_markup'],text='Recargar saldo'),'menu:topup')
        self.assertNotIn('Pagar con Wallet',[b.text for row in screen['reply_markup'].inline_keyboard for b in row])

    async def test_retired_binance_callbacks_cannot_open_checkout(self):
        update = await self.flow.open()
        await self.flow.type_text('1')
        session = self.flow.session()
        before = self.rows('payment_attempts')
        for action in ('binance','paymentid','copyamount'):
            await self.flow.click(update,'demo:'+action+':'+session.token)
        self.assertEqual(self.rows('payment_attempts'),before)
        self.assertEqual(self.flow.session().stage,'payment')

    async def test_injected_temporary_wallet_simulation_pays_once_without_real_operations(self):
        self.fund()
        self.flow.handlers.wallet_payments = self.wallet_payments
        update,screen = await self.selection('Wallet')
        route = require_callback(screen['reply_markup'],text='Pagar con Wallet')
        await self.flow.click(update,route)
        await self.flow.click(update,route)
        self.assertEqual(len(self.rows('wallet_payment_links')),1)
        self.assertEqual(self.wallet.available(101).amount,Decimal('0.00'))
        self.assertEqual(self.rows('orders'),[])
        self.assertEqual(self.rows('payment_receipts')[0]['source'],'simulation')

    async def test_deprecated_environment_switches_cannot_reactivate_binance(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict('os.environ',{
                'BINANCE_CHECKOUT_PREVIEW':'true','BINANCE_PERSONAL_READ_ENABLED':'true',
                'BINANCE_UNIQUE_AMOUNT_ENABLED':'true','BINANCE_UNIQUE_REMINDERS_ENABLED':'true'},clear=True):
            settings = Settings.load(Path(directory)/'missing.env')
        self.assertFalse(settings.binance_checkout_preview)
        self.assertFalse(settings.binance_personal_read_enabled)
        self.assertFalse(settings.binance_unique_amount_enabled)
        self.assertFalse(settings.binance_unique_reminders_enabled)
        handlers = BotHandlers(settings,self.flow.database,self.flow.registry)
        self.assertIsNone(handlers.personal_amount_monitor)

    async def test_changed_stock_before_simulated_wallet_payment_cannot_debit(self):
        self.fund()
        self.flow.handlers.wallet_payments=self.wallet_payments
        update,screen=await self.selection('Wallet')
        pending=self.rows('payment_attempts')
        self.assertEqual(len(pending),1)
        self.assertEqual(pending[0]['status'],'pending')
        route=require_callback(screen['reply_markup'],text='Pagar con Wallet')
        self.flow.change(stock=Decimal(0))
        with self.assertRaises(ValueError):
            await self.flow.click(update,route)
        self.assertEqual(self.wallet.available(101).amount,Decimal('8.00'))
        self.assertEqual(self.rows('wallet_payment_links'),[])
        self.assertEqual(self.rows('payment_attempts'),pending)
        self.assertEqual(self.rows('payment_receipts'),[])


class WalletBep20MigrationTests(unittest.TestCase):
    def legacy(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        database = Database(Path(temp.name)/'v15.sqlite3')
        ddl = Path(__file__).resolve().parents[1]/'jv_supply'/'db'
        with database.connect() as connection:
            for name in ('schema','restock','notifications','operational_chats','legacy_recipients','catalog_cache',
                    'storefront','wallet','payment_attempts','checkout','purchase_jobs','personal_pay_reviews','personal_pay_amounts','personal_pay_state'):
                script=(ddl/(name+'.sql')).read_text(encoding='utf-8')
                if name=='payment_attempts':
                    script=script.replace("('binance_pay','usdt_bep20','wallet')","('binance_pay','usdt_bep20')")
                connection.executescript(script)
            connection.executescript("INSERT INTO users(telegram_id,first_name) VALUES(101,'Sintético'),(999,'Simulación'); PRAGMA user_version=15;")
        wallet = WalletRepository(database,frozenset((999,)))
        wallet.admin_adjustment(999,101,Decimal('8.00'),'credit','legacy-credit',reason='simulation')
        attempt='a'*32
        with database.connect() as connection:
            connection.execute("INSERT INTO payment_attempts(id,user_id,method,purpose,context_key,amount_minor,scale,currency,idempotency_key,created_at,expires_at) "
                "VALUES(?,101,'binance_pay','checkout',?,800,2,'USD','legacy',1000,1600)",(attempt,'a'*24))
            connection.execute("INSERT INTO checkout_items VALUES(?,?,'canboso','original','Original',1,'8.00','6.00','USD',NULL)",(attempt,'a'*24))
            connection.execute("INSERT INTO payment_bindings VALUES(?,'binance_pay',?,'USD','binance_pay','demo','','800',2)",(attempt,attempt))
            connection.execute("UPDATE payment_attempts SET status='verifying' WHERE id=?",(attempt,))
            connection.execute("INSERT INTO payment_receipts VALUES(?,'binance_pay','SYNTHETIC',?,1001,999,'simulation')",(attempt,'b'*64))
            connection.execute("UPDATE payment_attempts SET status='paid' WHERE id=?",(attempt,))
        return database,wallet

    @staticmethod
    def snapshot(database):
        with database.connect() as connection:
            names=[row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")]
            return {name:[tuple(row) for row in connection.execute('SELECT * FROM '+name)] for name in names}

    def test_v15_upgrade_preserves_history_ledger_jobs_and_all_original_rows(self):
        database,wallet=self.legacy()
        before=self.snapshot(database)
        database.initialize()
        database.initialize()
        after=self.snapshot(database)
        self.assertEqual({name:after[name] for name in before},before)
        self.assertEqual(wallet.available(101).amount,Decimal('8.00'))
        with database.connect() as connection:
            self.assertEqual(connection.execute('PRAGMA user_version').fetchone()[0],SCHEMA_VERSION)
            self.assertEqual(connection.execute('PRAGMA foreign_keys').fetchone()[0],1)
            self.assertEqual(connection.execute('PRAGMA foreign_key_check').fetchall(),[])

    def test_incompatible_v15_guard_aborts_without_changing_data_or_version(self):
        database,_=self.legacy()
        with database.connect() as connection:
            connection.execute('DROP TRIGGER payment_paid_requires_receipt')
        before=self.snapshot(database)
        with self.assertRaises(SchemaCompatibilityError):
            database.initialize()
        self.assertEqual(self.snapshot(database),before)
        with database.connect() as connection:
            self.assertEqual(connection.execute('PRAGMA user_version').fetchone()[0],15)


class BscRpcTests(unittest.IsolatedAsyncioTestCase):
    async def test_read_transport_decodes_canonical_transfer_and_finality(self):
        tx,block,recipient = '0x'+'a'*64,'0x'+'b'*64,'0x'+'c'*40
        calls=[]
        def respond(request):
            body=json.loads(request.content)
            method,params=body['method'],body['params']
            calls.append(method)
            if method=='eth_chainId': result='0x38'
            elif method=='eth_call': result='0x12'
            elif method=='eth_getTransactionReceipt':
                result={'transactionHash':tx,'transactionIndex':'0x0','status':'0x1','blockNumber':'0x64','blockHash':block,'logs':[
                    {'address':USDT_BSC_CONTRACT,'topics':[TRANSFER_TOPIC,'0x'+'0'*64,'0x'+'0'*24+recipient[2:]],
                     'transactionHash':tx,'transactionIndex':'0x0','blockNumber':'0x64','blockHash':block,
                     'data':'0x'+format(10**18+1,'064x'),'logIndex':'0x0'}]}
            else:
                number={'latest':120,'finalized':115}.get(params[0],100)
                result={'number':hex(number),'hash':block,'timestamp':hex(1700000000)}
            return httpx.Response(200,json={'jsonrpc':'2.0','id':1,'result':result})
        rpc = BscReadOnlyRpc('https://rpc.invalid',read_enabled=True,transport=httpx.MockTransport(respond))
        receipt = await rpc.transaction(tx)
        self.assertEqual(receipt.transfers[0].amount_units,10**18+1)
        self.assertEqual(receipt.transfers[0].recipient,recipient)
        self.assertEqual(receipt.transfers[0].sender,'0x'+'0'*40)
        self.assertEqual((receipt.chain_id,receipt.finalized_number),(56,115))
        self.assertTrue(set(calls)<=BscReadOnlyRpc.ALLOWED)

    async def test_disabled_transport_and_write_methods_never_make_requests(self):
        def forbidden(_): raise AssertionError('No debe conectar')
        rpc = BscReadOnlyRpc('https://rpc.invalid',transport=httpx.MockTransport(forbidden))
        with self.assertRaises(FinancialOperationsDisabled): await rpc.transaction('0x'+'a'*64)
        rpc.enabled=True
        with self.assertRaises(Bep20RpcError): await rpc._call('eth_sendRawTransaction',[])

    async def test_wrong_chain_api_errors_and_malformed_payloads_fail_closed(self):
        for response in ({'id':1,'result':'0x1'},{'id':1,'error':{'code':-32000}},[]):
            rpc=BscReadOnlyRpc('https://rpc.invalid',read_enabled=True,
                transport=httpx.MockTransport(lambda _:httpx.Response(200,json=response)))
            with self.assertRaises(Bep20RpcError): await rpc.transaction('0x'+'a'*64)
