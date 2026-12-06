"""Conciliador operativo con HTTP simulado y SQLite temporal; nunca bot ni fondos."""

import asyncio
from dataclasses import replace
from decimal import Decimal
import sqlite3
from types import SimpleNamespace
from unittest.mock import patch
import unittest

from tests import test_nowpayments_live_polling as fixtures
from jv_supply.nowpayments_live import LiveGatewayOptions
from jv_supply.nowpayments_polling import NowPaymentsPolling
from jv_supply.payments import PaymentReconciliation
from jv_supply.users import UserRepository
from jv_supply.wallet import FinancialOperationsDisabled


class SettlementTests(unittest.IsolatedAsyncioTestCase):
    # Solo helpers del cliente ya probado, sin heredar/repetir sus 27 tests.
    new_client=fixtures.LivePollingTests.new_client
    fees=fixtures.LivePollingTests.fees
    attempt=fixtures.LivePollingTests.attempt
    opened=fixtures.LivePollingTests.opened
    http=fixtures.LivePollingTests.http
    state=fixtures.LivePollingTests.state

    def new_worker(self,client=None):
        return NowPaymentsPolling(self.attempts,client or self.client,clock=lambda:self.now[0],jitter=lambda:1,
            actor_id=999,admin_ids=frozenset((999,)))

    async def asyncSetUp(self):
        await fixtures.LivePollingTests.asyncSetUp(self)
        UserRepository(self.db).register(999,'Synthetic admin',None)
        self.options=replace(self.options,settlement_enabled=True,channel_approved=True)
        self.client=self.new_client()
        self.worker=self.new_worker()
        self.worker.install_settlement()

    def finished(self,record,**changes):
        self.state(record,'finished',payin_hash='0x'+format(int(record['payment_id']),'064x'),**changes)

    def rows(self,table):
        allowed=('payment_receipts','purchase_jobs','payment_credits','wallet_movements','orders','nowpayments_settlements')
        if table not in allowed:
            raise ValueError('Invalid test table')
        with self.db.connect() as c:
            return [dict(r) for r in c.execute('SELECT * FROM '+table)]

    def no_commercial_effects(self):
        for table in ('payment_credits','wallet_movements','orders'):
            self.assertEqual(self.rows(table),[])
        self.assertFalse(any(method=='POST' and path not in ('/v1/payment',) for method,path in self.calls))

    async def test_exact_authenticated_finished_creates_one_receipt_and_existing_purchase_job(self):
        attempt,record=await self.opened()
        self.finished(record)
        await self.worker.tick()
        self.assertEqual(self.attempts.get(101,attempt.id).status,'paid')
        self.assertEqual(self.worker.record(101,attempt.id)['state'],'settled')
        self.assertEqual(self.rows('payment_receipts')[0]['source'],'nowpayments_test')
        self.assertEqual(self.rows('purchase_jobs')[0]['state'],'queued')
        self.assertEqual(self.rows('purchase_jobs')[0]['user_id'],101)
        self.assertEqual(len(self.rows('nowpayments_settlements')),1)
        self.no_commercial_effects()

    async def test_duplicate_finished_and_restart_cannot_create_another_receipt_or_job(self):
        attempt,record=await self.opened()
        self.finished(record)
        await self.worker.tick()
        restarted=self.new_worker(self.new_client())
        restarted.prepare()
        restarted.install_settlement()
        self.now[0]+=61
        self.assertEqual(await restarted.tick(),0)
        self.assertEqual(len(self.rows('payment_receipts')),1)
        self.assertEqual(len(self.rows('purchase_jobs')),1)
        self.assertEqual(self.attempts.get(101,attempt.id).status,'paid')
        self.no_commercial_effects()

    async def test_same_chain_transaction_cannot_authorize_two_users_or_providers(self):
        first,a=await self.opened()
        other=SimpleNamespace(**(vars(self.item)|{'provider_id':'bite_store','key':'2'*24}))
        second,b=await self.opened(user=202,key='second',item=other)
        self.finished(a)
        self.finished(b)
        self.remote[b['payment_id']]['payin_hash']=self.remote[a['payment_id']]['payin_hash'].upper().replace('0X','0x')
        await asyncio.gather(self.worker.tick(),self.new_worker().tick())
        self.assertEqual(len(self.rows('payment_receipts')),1)
        self.assertEqual(len(self.rows('purchase_jobs')),1)
        self.assertEqual(len(self.rows('nowpayments_settlements')),1)
        self.assertEqual(sorted(self.attempts.get(a.user_id,a.id).status for a in (first,second)),['failed','paid'])
        self.no_commercial_effects()

    async def test_partial_and_overpaid_never_authorize(self):
        for index,amount in enumerate(('0.76','0.78')):
            attempt,record=await self.opened(key='amount-'+str(index))
            self.finished(record,actually_paid=amount)
            await self.worker.tick()
            expected='insufficient_payment' if index==0 else 'overpayment_requires_review'
            self.assertEqual(self.worker.record(101,attempt.id)['reason'],expected)
        self.assertEqual(self.rows('payment_receipts'),[])
        self.assertEqual(self.rows('purchase_jobs'),[])

    async def test_confirmed_is_not_terminal_and_partial_status_stays_unpaid(self):
        for index,status in enumerate(('confirmed','partially_paid','failed','expired')):
            attempt,record=await self.opened(key='state-'+str(index))
            self.state(record,status)
            await self.worker.tick()
            self.assertNotEqual(self.attempts.get(101,attempt.id).status,'paid')
        self.assertEqual(self.rows('payment_receipts'),[])

    async def test_missing_transaction_identifier_stays_blocked_without_fabricating_hash(self):
        attempt,record=await self.opened()
        self.state(record,'finished')
        await self.worker.tick()
        self.assertEqual(self.worker.record(101,attempt.id)['reason'],'transaction_identifier_unavailable')
        self.assertEqual(self.rows('payment_receipts'),[])

    async def test_wrong_order_destination_currency_or_network_cannot_authorize(self):
        changes=({'order_id':'f'*32},{'pay_address':'0x'+'e'*40},{'pay_currency':'usdttrc20'},
            {'network':'tron'},{'outcome_currency':'btc'},{'price_amount':'1.23'})
        for index,values in enumerate(changes):
            attempt,record=await self.opened(key='wrong-'+str(index))
            self.finished(record,**values)
            await self.worker.tick()
            self.assertNotEqual(self.attempts.get(101,attempt.id).status,'paid')
        self.assertEqual(self.rows('payment_receipts'),[])

    async def test_cancelled_and_late_payments_keep_evidence_without_authorizing(self):
        first,a=await self.opened()
        self.finished(a)
        self.attempts.cancel(101,first.id)
        await self.worker.tick()
        second,b=await self.opened(key='late')
        self.finished(b)
        self.now[0]+=501
        await self.worker.tick()
        self.assertEqual(self.worker.record(101,first.id)['reason'],'closed_or_late')
        self.assertEqual(self.worker.record(101,second.id)['reason'],'closed_or_late')
        self.assertEqual(self.worker.record(101,second.id)['observed_amount'],'0.77')
        self.assertEqual(self.rows('payment_receipts'),[])

    async def test_observed_net_below_target_and_contradictory_net_are_blocked(self):
        for index,net in enumerate(('0.64','0.90')):
            attempt,record=await self.opened(key='net-'+str(index))
            self.finished(record,outcome_amount=net)
            await self.worker.tick()
            self.assertEqual(self.worker.record(101,attempt.id)['reason'],
                'settled_net_below_target' if index==0 else 'contradictory_net')
        self.assertEqual(self.rows('payment_receipts'),[])

    async def test_parent_or_multiple_payment_events_require_review(self):
        for index,values in enumerate(({'parent_payment_id':123},{'payment_extra_ids':[1,2]})):
            attempt,record=await self.opened(key='multiple-'+str(index))
            self.finished(record,**values)
            await self.worker.tick()
            self.assertEqual(self.worker.record(101,attempt.id)['reason'],'multiple_deposits_require_review')
        self.assertEqual(self.rows('payment_receipts'),[])

    async def test_concurrent_verifiers_and_lease_recovery_only_commit_once(self):
        attempt,record=await self.opened()
        self.finished(record)
        self.worker._claim()  # Interrupcion antes del GET: solo expira la reserva.
        self.assertEqual(await self.new_worker().tick(),0)
        self.now[0]+=31
        await asyncio.gather(self.worker.tick(),self.new_worker().tick())
        self.assertEqual(len(self.rows('payment_receipts')),1)
        self.assertEqual(len(self.rows('purchase_jobs')),1)
        self.no_commercial_effects()

    async def test_sqlite_failure_before_commit_rolls_back_receipt_payment_job_and_claim(self):
        attempt,record=await self.opened()
        self.finished(record)
        with self.db.connect() as c:
            c.execute("CREATE TRIGGER synthetic_fail_job BEFORE INSERT ON purchase_jobs BEGIN SELECT RAISE(ABORT,'synthetic job failure'); END")
        with self.assertRaises(sqlite3.IntegrityError):
            await self.worker.tick()
        for table in ('payment_receipts','purchase_jobs','nowpayments_settlements'):
            self.assertEqual(self.rows(table),[])
        self.assertNotEqual(self.attempts.get(101,attempt.id).status,'paid')
        with self.db.connect() as c:
            c.execute('DROP TRIGGER synthetic_fail_job')
        self.now[0]+=31
        await self.new_worker().tick()
        self.assertEqual(len(self.rows('payment_receipts')),1)

    async def test_restart_after_financial_commit_before_poll_ack_keeps_exactly_one_job(self):
        attempt,record=await self.opened()
        self.finished(record)
        with patch.object(self.worker,'_save',side_effect=RuntimeError('synthetic crash after commit')):
            with self.assertRaises(RuntimeError):
                await self.worker.tick()
        self.assertEqual(self.attempts.get(101,attempt.id).status,'paid')
        self.now[0]+=31
        await self.new_worker().tick()
        self.assertEqual(self.worker.record(101,attempt.id)['state'],'settled')
        self.assertEqual(len(self.rows('payment_receipts')),1)
        self.assertEqual(len(self.rows('purchase_jobs')),1)

    async def test_test_origin_cannot_be_reused_as_live_or_with_another_account(self):
        other=self.new_client(replace(self.options,api_key='another-synthetic-key'))
        with self.assertRaises(FinancialOperationsDisabled):
            self.new_worker(other).authorize_settlement()
        with self.db.connect() as c:
            with self.assertRaises(sqlite3.IntegrityError):
                c.execute("UPDATE nowpayments_finance_scope SET origin='live'")
        with self.assertRaises(FinancialOperationsDisabled):
            PaymentReconciliation(self.attempts,None,actor_id=999)._authorize()

    async def test_permission_is_independent_and_disabled_by_default(self):
        self.assertFalse(LiveGatewayOptions().settlement_enabled)
        with self.assertRaises(ValueError):
            LiveGatewayOptions('synthetic-key',True,True,60,True,False)
        off=self.new_worker(self.new_client(replace(self.options,settlement_enabled=False)))
        with self.assertRaises(FinancialOperationsDisabled):
            off.authorize_settlement()
        self.assertEqual(self.rows('payment_receipts'),[])

    async def test_optional_migration_is_idempotent_and_reinitialization_keeps_receipt(self):
        attempt,record=await self.opened()
        self.finished(record)
        await self.worker.tick()
        before=self.rows('payment_receipts')
        self.worker.install_settlement()
        self.db.initialize()
        self.assertEqual(self.rows('payment_receipts'),before)
        self.assertEqual(self.attempts.get(101,attempt.id).status,'paid')

    async def test_optional_stars_migration_preserves_gateway_sources_and_constraints(self):
        from jv_supply.stars_schema import install_stars
        attempt,record=await self.opened()
        self.finished(record)
        await self.worker.tick()
        before=self.rows('payment_receipts')
        install_stars(self.db,origin='test',bot_id=777,actor_id=999)
        self.worker.install_settlement()
        self.db.initialize()
        self.assertEqual(self.rows('payment_receipts'),before)
        self.assertEqual(self.attempts.get(101,attempt.id).status,'paid')

    async def test_forged_gateway_receipt_without_persisted_proof_is_rejected(self):
        attempt,record=await self.opened()
        from jv_supply.nowpayments import token_units
        from jv_supply.payment_verification import SettlementTerms
        from jv_supply.bep20 import USDT_BSC_CONTRACT
        engine=PaymentReconciliation(self.attempts,None,actor_id=999,gateway=self.worker)
        engine.bind(101,attempt.id,SettlementTerms('usdt_bep20','np:'+record['payment_id'],'USDT','bsc:56',record['recipient'],USDT_BSC_CONTRACT,token_units(Decimal(record['pay_amount'])),18))
        with self.db.connect() as c:
            c.execute("UPDATE payment_attempts SET status='verifying' WHERE id=?",(attempt.id,))
            with self.assertRaises(sqlite3.IntegrityError):
                c.execute('INSERT INTO payment_receipts VALUES(?,?,?,?,?,?,?)',
                    (attempt.id,'usdt_bep20','0x'+'a'*64,'b'*64,self.now[0],999,'nowpayments_test'))
        self.assertEqual(self.rows('payment_receipts'),[])
