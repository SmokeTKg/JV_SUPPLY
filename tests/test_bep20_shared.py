"""Dirección compartida: evidencia sintética no autoriza créditos ni entregas."""

import asyncio
import sqlite3
import tempfile
import unittest
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

from jv_supply.bep20 import Bep20Deposits, DepositAllocation, USDT_BSC_CONTRACT
from jv_supply.bot import BotHandlers
from jv_supply.config import Settings
from jv_supply.db.database import Database, SCHEMA_VERSION, execute_migration, extend_wallet_methods
from jv_supply.payment_verification import SettlementTerms
from jv_supply.purchase_conversation import PurchaseConversations
from tests import test_wallet_bep20 as fixtures
from tests import test_wallet_ui as wallet_fixtures
from tests.ui_assertions import require_callback


ADDRESS='0x'+'9'*40  # Solo sintético, nunca configuración de recepción real.


class SharedSupport(fixtures.CommerceSupport):
    def setUp(self):
        super().setUp()
        self.deposits=Bep20Deposits(self.store,self.wallet,engine=self.engine,transport=self.transport,
            allocator=lambda _:DepositAllocation(ADDRESS,Decimal('7.123456')),shared_recipient=ADDRESS)


class SharedBep20Tests(SharedSupport,unittest.IsolatedAsyncioTestCase):
    def assert_no_finance(self):
        for table in ('payment_receipts','payment_credits','wallet_movements','purchase_jobs','orders'):
            self.assertEqual(self.rows(table),[],table)

    async def test_many_buyers_use_same_public_address_without_an_automatic_assignment(self):
        for owner in range(301,321):
            self.flow.handlers.users.register(owner,'Sintético',None)
            attempt=await self.deposit(key=str(owner),user=owner)
            saved=self.deposits.get(owner,attempt.id)
            self.assertEqual((saved['recipient'],saved['address_mode']),(ADDRESS,'shared'))
            self.assertEqual(attempt.status,'pending')
        self.assertEqual(len(self.rows('bep20_shared_deposits')),20)
        self.assert_no_finance()

    async def test_two_simultaneous_requests_same_amount_remain_ambiguous(self):
        one,two=await asyncio.gather(self.deposit(key='one'),self.deposit(key='two',user=202))
        tx=self.evidence(one)
        result=await asyncio.gather(self.deposits.reconcile(101,one.id,tx),self.deposits.reconcile(202,two.id,tx))
        self.assertEqual([row.status for row in result],['pending','pending'])
        self.assertEqual(len(self.rows('bep20_shared_observations')),2)
        for owner,attempt in ((101,one),(202,two)):
            self.assertIn('shared_claims_ambiguous',[row['reason'] for row in self.store.events(owner,attempt.id)])
            self.assertIsNone(self.store.settlement_terms(owner,attempt.id))
        self.assert_no_finance()

    async def test_valid_receipt_and_unique_amount_do_not_prove_payer(self):
        first=await self.deposit(key='first')
        self.deposits.allocator=lambda _:DepositAllocation(ADDRESS,Decimal('8.987654'))
        await self.deposit(key='different',user=202)
        tx=self.evidence(first)
        self.assertEqual((await self.deposits.reconcile(101,first.id,tx)).status,'pending')
        self.assertEqual(len(self.rows('bep20_shared_observations')),1)
        self.assert_no_finance()

    async def test_third_party_cannot_own_receipt_by_claiming_first(self):
        owner=await self.deposit(key='owner')
        stranger=await self.deposit(key='stranger',user=202)
        tx=self.evidence(owner)
        await self.deposits.reconcile(202,stranger.id,tx)
        await self.deposits.reconcile(101,owner.id,tx)
        self.assertIsNone(self.deposits.get(202,owner.id))
        self.assertIsNone(await self.deposits.reconcile(202,owner.id,tx))
        self.assertEqual(len(self.rows('bep20_shared_observations')),2)
        self.assert_no_finance()

    async def test_repeated_txid_is_idempotent_without_repeated_events_or_credit(self):
        attempt=await self.deposit()
        tx=self.evidence(attempt)
        for _ in range(3):
            await self.deposits.reconcile(101,attempt.id,tx)
        self.assertEqual(len(self.rows('bep20_tx_claims')),1)
        self.assertEqual(len(self.rows('bep20_shared_observations')),1)
        self.assertEqual([row['reason'] for row in self.store.events(101,attempt.id)].count('shared_attribution_pending'),1)
        self.assert_no_finance()

    async def test_wrong_amount_network_status_recipient_or_token_never_records_valid_evidence(self):
        changes=({'chain_id':1},{'successful':False},{'head_number':103},{'finalized_number':99},
                 {'block_time':self.now[0]-1},{'block_time':self.now[0]+600})
        for index,change in enumerate(changes):
            attempt=await self.deposit(key='receipt'+str(index))
            tx=self.evidence(attempt,**change)
            self.assertEqual((await self.deposits.reconcile(101,attempt.id,tx)).status,'pending')
        for index,change in enumerate(({'amount_units':1},{'recipient':'0x'+'8'*40},{'contract':'0x'+'7'*40})):
            attempt=await self.deposit(key='transfer'+str(index))
            tx=self.evidence(attempt)
            receipt=self.transport.transaction.return_value
            self.transport.transaction.return_value=replace(receipt,transfers=(replace(receipt.transfers[0],**change),))
            self.assertEqual((await self.deposits.reconcile(101,attempt.id,tx)).status,'pending')
        self.assertEqual(self.rows('bep20_shared_observations'),[])
        self.assert_no_finance()

    async def test_restart_recovers_reference_without_assuming_attribution(self):
        attempt=await self.deposit()
        tx=self.evidence(attempt,head_number=103)
        await self.deposits.reconcile(101,attempt.id,tx)
        restarted=Bep20Deposits(self.store,self.wallet,engine=self.engine,transport=self.transport)
        self.evidence(attempt)
        await restarted.recover_pending()
        await restarted.recover_pending()
        self.assertEqual(restarted.get(101,attempt.id)['recipient'],ADDRESS)
        self.assertEqual(len(self.rows('bep20_shared_observations')),1)
        self.assertEqual(self.store.get(101,attempt.id).status,'pending')
        self.assert_no_finance()

    async def test_late_or_cancelled_payment_does_not_credit_and_address_remains_reusable(self):
        first=await self.deposit(key='first')
        self.store.cancel(101,first.id)
        second=await self.deposit(key='second',user=202)
        self.now[0]+=601
        self.assertEqual((await self.deposits.reconcile(202,second.id,self.evidence(second))).status,'expired')
        self.transport.transaction.assert_not_awaited()
        self.assertEqual(self.deposits.get(101,first.id)['recipient'],self.deposits.get(202,second.id)['recipient'])
        self.assert_no_finance()

    async def test_direct_payment_and_topup_keep_separate_purposes_even_with_same_txid(self):
        topup=await self.deposit(key='topup')
        direct=await self.deposit(key='direct',topup=False)
        self.assertEqual((topup.purpose,direct.purpose),('topup','checkout'))
        self.assertNotEqual(topup.context_key,direct.context_key)
        tx=self.evidence(topup)
        await self.deposits.reconcile(101,topup.id,tx)
        await self.deposits.reconcile(101,direct.id,tx)
        self.assert_no_finance()

    async def test_no_quote_no_association_and_connection_errors_stay_pending(self):
        no_quote=Bep20Deposits(self.store,self.wallet,engine=self.engine,transport=self.transport,shared_recipient=ADDRESS)
        _,attempt=no_quote.request_topup(101,Decimal('8.00'),'unquoted')
        self.assertIsNone(no_quote.get(101,attempt.id)['amount_units'])
        self.assertEqual((await no_quote.reconcile(101,attempt.id,'0x'+'c'*64)).status,'pending')
        self.transport.transaction.assert_not_awaited()
        self.deposits=Bep20Deposits(self.store,self.wallet,engine=self.engine,transport=self.transport,
            allocator=lambda _:DepositAllocation(ADDRESS,Decimal('7.123456')),shared_recipient=ADDRESS)
        other=await self.deposit(key='connection')
        self.transport.transaction.side_effect=OSError('synthetic connection error')
        self.assertEqual((await self.deposits.reconcile(101,other.id,'0x'+'c'*64)).status,'pending')
        unknown=self.store.create(101,'usdt_bep20',other.amount,'checkout','unassociated','unassociated')
        self.assertEqual((await self.deposits.reconcile(101,unknown.id,'0x'+'c'*64)).status,'pending')
        self.assert_no_finance()

    async def test_existing_engine_cannot_treat_shared_receipt_as_authorization(self):
        attempt=await self.deposit()
        tx=self.evidence(attempt)
        saved=self.deposits.get(101,attempt.id)
        terms=SettlementTerms('usdt_bep20',tx,'USDT','bsc:56',ADDRESS,USDT_BSC_CONTRACT,int(saved['amount_units']),18)
        self.engine.bind(101,attempt.id,terms)
        self.assertEqual((await self.engine.reconcile(101,attempt.id)).status,'pending')
        with self.flow.database.connect() as connection:
            connection.execute("UPDATE payment_attempts SET status='verifying' WHERE id=?",(attempt.id,))
        with self.assertRaises(sqlite3.IntegrityError):
            with self.flow.database.connect() as connection:
                connection.execute('INSERT INTO payment_receipts VALUES(?,?,?,?,?,?,?)',
                    (attempt.id,'usdt_bep20',tx,'f'*64,self.now[0],999,'simulation'))
                connection.execute("UPDATE payment_attempts SET status='paid' WHERE id=?",(attempt.id,))
        self.assert_no_finance()

    async def test_historical_exclusive_assignment_still_works_and_cannot_be_shared(self):
        exclusive=Bep20Deposits(self.store,self.wallet,engine=self.engine,transport=self.transport,
            allocator=lambda _:DepositAllocation('0x'+'8'*40,Decimal('7.123456')))
        _,attempt=exclusive.request_topup(101,Decimal('8.00'),'exclusive')
        incompatible=Bep20Deposits(self.store,self.wallet,engine=self.engine,transport=self.transport,
            shared_recipient='0x'+'8'*40)
        with self.assertRaises(sqlite3.IntegrityError):
            incompatible.request_topup(101,Decimal('8.00'),'cannot-share')
        # Un reinicio con modo compartido sigue usando la asignación exclusiva histórica.
        self.deposits=exclusive
        tx=self.evidence(attempt)
        self.assertEqual((await exclusive.reconcile(101,attempt.id,tx)).status,'paid')
        self.assertEqual(self.wallet.available(101).amount,Decimal('8.00'))

    async def test_config_change_does_not_rewrite_existing_request_recipient(self):
        first=await self.deposit()
        self.deposits.shared_recipient='0x'+'8'*40
        self.deposits.allocator=lambda _:DepositAllocation('0x'+'8'*40,Decimal('7.123456'))
        second=await self.deposit(key='second')
        self.assertEqual(self.deposits.get(101,first.id)['recipient'],ADDRESS)
        self.assertEqual(self.deposits.get(101,second.id)['recipient'],'0x'+'8'*40)
        with self.flow.database.connect() as connection, self.assertRaises(sqlite3.IntegrityError):
            connection.execute('UPDATE bep20_shared_deposits SET recipient=? WHERE attempt_id=?',('0x'+'7'*40,first.id))

    async def test_receipt_already_used_for_an_exclusive_topup_cannot_be_reused(self):
        exclusive=Bep20Deposits(self.store,self.wallet,engine=self.engine,transport=self.transport,
            allocator=lambda _:DepositAllocation('0x'+'8'*40,Decimal('7.123456')))
        _,old=exclusive.request_topup(101,Decimal('8.00'),'old')
        self.deposits=exclusive
        tx=self.evidence(old)
        await exclusive.reconcile(101,old.id,tx)
        shared=Bep20Deposits(self.store,self.wallet,engine=self.engine,transport=self.transport,
            allocator=lambda _:DepositAllocation(ADDRESS,Decimal('7.123456')),shared_recipient=ADDRESS)
        _,new=shared.request_topup(202,Decimal('8.00'),'new')
        self.deposits=shared
        self.evidence(new,tx=tx)
        self.assertEqual((await shared.reconcile(202,new.id,tx)).status,'pending')
        self.assertEqual(len(self.rows('payment_receipts')),1)
        self.assertEqual(self.rows('bep20_shared_observations'),[])
        self.assertEqual(self.wallet.available(101).amount,Decimal('8.00'))
        self.assertEqual(self.wallet.available(202).amount,Decimal('0.00'))
        self.assertIn('reused_deposit',[row['reason'] for row in self.store.events(202,new.id)])


class SharedUiAndConfigTests(fixtures.CommerceSupport,unittest.IsolatedAsyncioTestCase):
    def test_public_address_configuration_validates_format_without_claiming_control(self):
        with tempfile.TemporaryDirectory() as directory,patch.dict('os.environ',{'BEP20_RECEIVE_ADDRESS':ADDRESS},clear=True):
            settings=Settings.load(Path(directory)/'missing.env')
        self.assertEqual(settings.bep20_receive_address,ADDRESS)
        self.assertEqual(settings.payment_verification_mode,'disabled')
        self.assertFalse(settings.bep20_rpc_read_enabled)
        for address in ('not-an-address','0x'+'0'*40,USDT_BSC_CONTRACT,'0x'+'1'*39,'0x'+'z'*40):
            with self.subTest(address_kind=len(address)),self.assertRaises(ValueError):
                replace(Settings(),bep20_receive_address=address).validate_bep20()

    async def test_checkout_shows_snapshot_address_demo_with_wallet_and_bep20_methods(self):
        self.flow.handlers=BotHandlers(replace(Settings(topup_requests_enabled=True),bep20_receive_address=ADDRESS),self.flow.database,self.flow.registry)
        self.flow.handlers.purchases=PurchaseConversations(clock=lambda:self.flow.now[0])
        for language in ('es','en'):
            self.flow.handlers.preferences.set_language(101,language)
            update=await self.flow.open()
            await self.flow.type_text('1')
            methods=self.flow.last()['reply_markup']
            self.assertEqual([[b.text for b in row] for row in methods.inline_keyboard],[['Wallet'],['USDT (BEP20)']])
            screen=await self.flow.click(update,require_callback(methods,text='USDT (BEP20)'))
            self.assertEqual(self.flow.session().selected_method,'usdt_bep20')
            self.assertEqual([[b.text for b in row] for row in screen['reply_markup'].inline_keyboard],
                [['Consultar pedido'],['Cancelar pago']] if language=='es' else [['Check order'],['Cancel payment']])
            self.assertIn(ADDRESS,screen['text'])
            self.assertIn('DEMO',screen['text'])
            self.assertIn('No envíes dinero' if language=='es' else 'Do not send money',screen['text'])
            self.assertNotIn('Binance Pay',screen['text'])
        self.assertEqual(self.rows('wallet_movements'),[])
        self.assertEqual(self.rows('payment_receipts'),[])

    async def test_topup_shows_same_address_without_credit_or_real_payment_instructions(self):
        flow=wallet_fixtures.WalletUiTests()
        flow.addCleanup=self.addCleanup
        flow.setUp()
        flow.handlers.bep20=Bep20Deposits(flow.handlers.payment_attempts,flow.handlers.wallet,shared_recipient=ADDRESS)
        flow.handlers.wallet_view.deposits=flow.handlers.bep20
        update,call=await flow.draft()
        route=require_callback(call.kwargs['reply_markup'],text='USDT (BEP20)')
        _,screen=await flow.click(route,message=update.effective_message.reply_text.return_value)
        self.assertIn(ADDRESS,screen['text'])
        self.assertIn('No envíes dinero',screen['text'])
        self.assertEqual(flow.handlers.wallet.available(101).amount,Decimal('0.00'))
        self.assertEqual(flow.operations(),(1,0,0))


class SharedMigrationTests(unittest.TestCase):
    def test_v16_upgrade_is_additive_and_preserves_all_existing_rows(self):
        helper=fixtures.WalletBep20MigrationTests()
        helper.addCleanup=self.addCleanup
        database,_=helper.legacy()
        ddl=Path(__file__).resolve().parents[1]/'jv_supply'/'db'
        read=lambda name:(ddl/(name+'.sql')).read_text(encoding='utf-8')
        payment=read('payment_attempts')
        reference='\n'.join(read(name) for name in ('payment_attempts','checkout','purchase_jobs','personal_pay_reviews','personal_pay_amounts','personal_pay_state'))
        with database.connect() as connection:
            connection.execute('PRAGMA foreign_keys=OFF')
            connection.execute('BEGIN IMMEDIATE')
            extend_wallet_methods(connection,payment,reference)
            execute_migration(connection,read('wallet_bep20'))
            connection.execute('PRAGMA user_version=16')
        before=helper.snapshot(database)
        database.initialize()
        database.initialize()
        after=helper.snapshot(database)
        self.assertEqual({name:after[name] for name in before},before)
        with database.connect() as connection:
            self.assertEqual(connection.execute('PRAGMA user_version').fetchone()[0],SCHEMA_VERSION)
            self.assertEqual(connection.execute('PRAGMA foreign_key_check').fetchall(),[])
