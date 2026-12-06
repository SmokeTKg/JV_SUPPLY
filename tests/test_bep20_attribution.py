"""Atribucion sintetica e inmutable; sin saldo, compras, entregas ni red reales."""

import asyncio
from contextlib import contextmanager
from dataclasses import replace
from decimal import Decimal
import sqlite3
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from jv_supply.bep20 import Bep20Deposits, DepositAllocation
from jv_supply.bep20_attribution import (DemoDepositAttribution, SimulatedAssignment,
    SimulatedAttributionSource)
from jv_supply.db.database import SCHEMA_VERSION, SchemaCompatibilityError
from jv_supply.money import Money
from jv_supply.payment_verification import TokenTransfer, SettlementTerms
from jv_supply.wallet import FinancialOperationsDisabled
from tests.test_wallet_bep20 import CommerceSupport


class DepositAttributionTests(CommerceSupport,unittest.IsolatedAsyncioTestCase):
    def assignment(self, attempt, **changes):
        deposit=self.deposits.get(attempt.user_id,attempt.id)
        value=SimulatedAssignment(attempt.id,attempt.user_id,attempt.purpose,attempt.context_key,
            deposit['recipient'],int(deposit['amount_units']),'assignment:'+attempt.id,
            'quote:'+attempt.id,attempt.created_at,attempt.created_at+300)
        return replace(value,**changes)

    def service(self, *assignments):
        service=DemoDepositAttribution(self.deposits,SimulatedAttributionSource(assignments))
        service.prepare_demo()
        return service

    def tx(self, attempt, **changes):
        return self.evidence(attempt,tx='0x'+attempt.id*2,**changes)

    def assert_no_finance(self):
        for table in ('wallet_movements','wallet_payment_links','payment_receipts','payment_credits','orders','purchase_jobs'):
            self.assertEqual(self.rows(table),[],table)
        self.assertFalse(any(row['status']=='paid' for row in self.rows('payment_attempts')))

    async def test_unambiguous_topup_records_assignment_without_crediting_wallet(self):
        attempt=await self.deposit()
        service=self.service(self.assignment(attempt))
        result=await service.attribute(101,attempt.id,self.tx(attempt))
        self.assertEqual((result.outcome,result.reason),('attributed','exclusive_assignment'))
        row=service.observations(101,attempt.id)[0]
        self.assertEqual((row['user_id'],row['purpose'],row['context_key']),(101,'topup',attempt.context_key))
        self.assertEqual(row['source'],'simulation')
        self.assertEqual(row['quote_expires_at'],attempt.created_at+300)
        self.assertFalse(result.can_confirm or result.can_credit or result.can_enqueue)
        self.assert_no_finance()

    async def test_direct_checkout_attribution_preserves_product_and_never_credits_wallet(self):
        attempt=await self.deposit(topup=False)
        frozen=self.rows('checkout_items')
        service=self.service(self.assignment(attempt))
        self.assertEqual((await service.attribute(101,attempt.id,self.tx(attempt))).outcome,'attributed')
        self.assertEqual(service.observations(101,attempt.id)[0]['purpose'],'checkout')
        self.assertEqual(self.rows('checkout_items'),frozen)
        self.assertEqual(self.rows('wallet_operations'),[])
        self.assert_no_finance()

    async def test_third_party_claim_cannot_steal_another_requests_transaction_or_block_its_owner(self):
        owner=await self.deposit(key='owner')
        attacker=await self.deposit(key='other',user=202)
        service=self.service(self.assignment(owner),self.assignment(attacker))
        tx=self.tx(owner)
        self.assertEqual((await service.attribute(202,owner.id,tx)).reason,'attempt_unavailable')
        self.assertEqual(self.rows('bep20_tx_claims'),[])
        self.assertEqual((await service.attribute(202,attacker.id,tx)).outcome,'review')
        self.assertEqual(self.rows('payment_bindings'),[])
        self.assertEqual((await service.attribute(101,owner.id,tx)).outcome,'attributed')
        self.assertEqual(service.observations(202,owner.id),())
        self.assertEqual(len(self.rows('payment_bindings')),1)
        self.assert_no_finance()

    async def test_same_txid_with_two_events_keeps_indexes_but_second_assignment_requires_review(self):
        one,two=await self.deposit(key='one'),await self.deposit(key='two',user=202)
        service=self.service(self.assignment(one),self.assignment(two))
        tx=self.tx(one)
        receipt=self.transport.transaction.return_value
        deposit=self.deposits.get(202,two.id)
        other=TokenTransfer(receipt.transfers[0].contract,deposit['recipient'],int(deposit['amount_units']),1)
        self.transport.transaction.return_value=replace(receipt,transfers=receipt.transfers+(other,))
        self.assertEqual((await service.attribute(101,one.id,tx)).outcome,'attributed')
        second=await service.attribute(202,two.id,tx)
        self.assertEqual((second.outcome,second.reason),('conflict','evidence_already_reserved'))
        self.assertEqual(service.observations(101,one.id)[0]['log_index'],0)
        self.assertEqual(service.observations(202,two.id)[0]['log_index'],1)
        self.assertEqual(len(self.rows('payment_bindings')),1)
        self.assert_no_finance()

    async def test_transaction_reserved_by_another_topup_cannot_be_assigned_again(self):
        first,second=await self.deposit(key='one'),await self.deposit(key='two')
        service=self.service(self.assignment(first),self.assignment(second))
        tx=self.tx(first)
        await service.attribute(101,first.id,tx)
        self.evidence(second,tx=tx)  # Proveedor sintetico contradictorio: la reserva aun lo impide.
        self.assertEqual((await service.attribute(101,second.id,tx)).outcome,'conflict')
        self.assertEqual(len(self.rows('payment_bindings')),1)
        self.assert_no_finance()

    async def test_transaction_reserved_by_direct_checkout_cannot_also_fund_wallet(self):
        direct,topup=await self.deposit(key='direct',topup=False),await self.deposit(key='topup')
        service=self.service(self.assignment(direct),self.assignment(topup))
        tx=self.tx(direct)
        await service.attribute(101,direct.id,tx)
        self.evidence(topup,tx=tx)
        self.assertEqual((await service.attribute(101,topup.id,tx)).outcome,'conflict')
        self.assertEqual(service.observations(101,topup.id)[0]['purpose'],'topup')
        self.assert_no_finance()

    async def test_legacy_confirmed_receipt_cannot_be_reassigned_and_its_history_is_unchanged(self):
        tx='0x'+'f'*64
        old=self.store.create(101,'usdt_bep20',Money(Decimal('8.00'),'USD'),'checkout','historical','historical')
        self.engine.bind(101,old.id,SettlementTerms('usdt_bep20',tx,'USDT','bsc:56','0x'+'8'*40,'0x55d398326f99059ff775485246999027b3197955',1,18))
        # Recibo historico sintetico; no hay credito, pedido ni proveedor invocado.
        with self.flow.database.connect() as connection:
            connection.execute('BEGIN IMMEDIATE')
            connection.execute("UPDATE payment_attempts SET status='verifying' WHERE id=?",(old.id,))
            connection.execute('INSERT INTO payment_receipts VALUES(?,?,?,?,?,?,?)',
                (old.id,'usdt_bep20',tx,'e'*64,self.now[0],999,'simulation'))
            connection.execute("UPDATE payment_attempts SET status='paid' WHERE id=?",(old.id,))
        attempt=await self.deposit(user=202)
        service=self.service(self.assignment(attempt))
        history=self.store.events(101,old.id)
        snapshot={table:self.rows(table) for table in ('payment_receipts','payment_bindings','wallet_movements','orders','purchase_jobs')}
        self.evidence(attempt,tx=tx)
        result=await service.attribute(202,attempt.id,tx)
        self.assertEqual((result.outcome,result.reason),('conflict','evidence_already_reserved'))
        self.assertEqual({table:self.rows(table) for table in snapshot},snapshot)
        self.assertEqual(self.store.events(101,old.id),history)
        self.assertEqual(self.store.get(101,old.id).status,'paid')
        self.assertEqual(self.store.get(202,attempt.id).status,'pending')

    async def test_shared_address_with_same_amount_and_txid_cannot_attribute_to_either_user(self):
        address='0x'+'9'*40
        self.deposits=Bep20Deposits(self.store,self.wallet,engine=self.engine,transport=self.transport,
            shared_recipient=address,allocator=lambda _:DepositAllocation(address,Decimal('7.123456')))
        one,two=await self.deposit(key='one'),await self.deposit(key='two',user=202)
        service=self.service(self.assignment(one),self.assignment(two))
        tx=self.tx(one)
        for attempt in (one,two):
            result=await service.attribute(attempt.user_id,attempt.id,tx)
            self.assertEqual((result.outcome,result.reason),('pending','shared_receiver_unproven'))
        self.assertEqual(len(self.rows('bep20_attribution_observations')),2)
        self.assertEqual(self.rows('payment_bindings'),[])
        self.assert_no_finance()

    async def test_matching_amount_without_independent_assignment_is_pending(self):
        attempt=await self.deposit()
        service=self.service()
        result=await service.attribute(101,attempt.id,self.tx(attempt))
        self.assertEqual((result.outcome,result.reason),('pending','authority_missing'))
        self.assertEqual(self.rows('payment_bindings'),[])
        # La misma cantidad solo se atribuye al aportar el registro independiente.
        restored=self.service(self.assignment(attempt))
        self.assertEqual((await restored.attribute(101,attempt.id,'0x'+attempt.id*2)).outcome,'attributed')
        self.assertEqual([row['outcome'] for row in restored.observations(101,attempt.id)],['pending','attributed'])
        self.assert_no_finance()

    async def test_observed_sender_is_metadata_and_does_not_identify_telegram_buyer(self):
        attempt=await self.deposit()
        service=self.service()
        tx=self.tx(attempt)
        receipt=self.transport.transaction.return_value
        self.transport.transaction.return_value=replace(receipt,transfers=(replace(receipt.transfers[0],sender='0x'+'8'*40),))
        self.assertEqual((await service.attribute(101,attempt.id,tx)).outcome,'pending')
        self.assertEqual(service.observations(101,attempt.id)[0]['sender_observed'],'0x'+'8'*40)
        self.assertEqual(self.rows('payment_bindings'),[])
        self.assert_no_finance()

    async def test_partial_payment_is_preserved_for_review_without_binding(self):
        attempt=await self.deposit()
        service=self.service(self.assignment(attempt))
        tx=self.tx(attempt)
        receipt=self.transport.transaction.return_value
        self.transport.transaction.return_value=replace(receipt,transfers=(replace(receipt.transfers[0],amount_units=1),))
        result=await service.attribute(101,attempt.id,tx)
        self.assertEqual((result.outcome,result.reason),('review','partial_payment'))
        self.assertEqual(service.observations(101,attempt.id)[0]['received_units'],'1')
        self.assertEqual(self.rows('payment_bindings'),[])
        self.assert_no_finance()

    async def test_overpayment_does_not_auto_attribute_or_refund(self):
        attempt=await self.deposit()
        service=self.service(self.assignment(attempt))
        tx=self.tx(attempt)
        receipt=self.transport.transaction.return_value
        self.transport.transaction.return_value=replace(receipt,transfers=(replace(receipt.transfers[0],amount_units=receipt.transfers[0].amount_units+1),))
        self.assertEqual((await service.attribute(101,attempt.id,tx)).reason,'overpayment')
        self.assertEqual(self.rows('payment_bindings'),[])
        self.assert_no_finance()

    async def test_late_result_is_retained_without_reopening_expired_attempt(self):
        attempt=await self.deposit()
        service=self.service(self.assignment(attempt))
        tx=self.tx(attempt)
        receipt=self.transport.transaction.return_value
        async def delayed(_):
            self.now[0]=attempt.expires_at
            return receipt
        self.transport.transaction.side_effect=delayed
        result=await service.attribute(101,attempt.id,tx)
        self.assertEqual((result.outcome,result.reason),('review','attempt_closed'))
        self.assertEqual(service.observations(101,attempt.id)[0]['attempt_status'],'expired')
        self.assertEqual(self.rows('payment_bindings'),[])
        self.assert_no_finance()

    async def test_independent_quote_expiry_prevents_attribution_while_attempt_is_still_pending(self):
        attempt=await self.deposit()
        service=self.service(self.assignment(attempt))
        tx=self.tx(attempt)
        self.now[0]=attempt.created_at+301
        result=await service.attribute(101,attempt.id,tx)
        self.assertEqual((result.outcome,result.reason),('review','quote_expired_or_invalid'))
        self.assertEqual(self.store.get(101,attempt.id).status,'pending')
        self.assertEqual(service.observations(101,attempt.id)[0]['quote_expires_at'],attempt.created_at+300)
        self.assert_no_finance()

    async def test_restart_replays_original_assignment_without_new_rows_or_money(self):
        attempt=await self.deposit()
        assignment=self.assignment(attempt)
        service=self.service(assignment)
        tx=self.tx(attempt)
        first=await service.attribute(101,attempt.id,tx)
        before=self.rows('payment_events')
        restarted=self.service(assignment)
        self.assertEqual(await restarted.attribute(101,attempt.id,tx),first)
        self.assertEqual(self.rows('payment_events'),before)
        self.assertEqual(len(self.rows('bep20_attribution_observations')),1)
        receipt=self.transport.transaction.return_value
        self.transport.transaction.return_value=replace(receipt,head_number=130,finalized_number=125)
        self.assertEqual(await restarted.attribute(101,attempt.id,tx),first)
        self.assertEqual(len(self.rows('bep20_attribution_observations')),1)
        restarted.source=SimulatedAttributionSource()
        self.assertEqual((await restarted.attribute(101,attempt.id,tx)).outcome,'pending')
        restarted.source=SimulatedAttributionSource((assignment,))
        self.assertEqual(await restarted.attribute(101,attempt.id,tx),first)
        self.now[0]+=2
        self.transport.transaction.return_value=replace(receipt,block_time=receipt.block_time+1)
        self.assertEqual((await restarted.attribute(101,attempt.id,tx)).outcome,'conflict')
        self.assertEqual(len(self.rows('bep20_attribution_observations')),3)
        self.assert_no_finance()

    async def test_two_verifiers_concurrently_reserve_one_assignment(self):
        attempt=await self.deposit()
        service=self.service(self.assignment(attempt))
        tx=self.tx(attempt)
        receipt=self.transport.transaction.return_value
        entered=0
        gate=asyncio.Event()
        async def overlap(_):
            nonlocal entered
            entered+=1
            if entered==2: gate.set()
            await asyncio.wait_for(gate.wait(),5)
            return receipt
        self.transport.transaction.side_effect=overlap
        results=await asyncio.gather(*(service.attribute(101,attempt.id,tx) for _ in range(2)))
        self.assertEqual(results[0],results[1])
        self.assertEqual(results[0].outcome,'attributed')
        self.assertEqual(len(self.rows('bep20_attribution_observations')),1)
        self.assertEqual(len(self.rows('payment_bindings')),1)
        self.assert_no_finance()

    async def test_unique_indexes_and_immutable_evidence_cannot_be_bypassed_by_direct_sql(self):
        attempt=await self.deposit()
        service=self.service(self.assignment(attempt))
        await service.attribute(101,attempt.id,self.tx(attempt))
        for sql in ('DELETE FROM bep20_attribution_observations',
                    "UPDATE bep20_attribution_observations SET outcome='pending'",
                    "INSERT INTO bep20_attribution_observations SELECT NULL,attempt_id,user_id,purpose,context_key,chain_id,token_contract,recipient,sender_observed,transaction_hash,log_index,received_units,required_units,decimals,block_number,block_hash,block_time,confirmations,finalized_number,evidence_hash,proof_hash,authority_reference,quote_reference,quote_issued_at,quote_expires_at,outcome,'fixture',observed_at,source FROM bep20_attribution_observations"):
            with self.subTest(sql_kind=sql.split()[0]),self.assertRaises(sqlite3.IntegrityError):
                with self.flow.database.connect() as connection: connection.execute(sql)
        self.assertEqual(len(service.observations(101,attempt.id)),1)
        self.assert_no_finance()

    async def test_sqlite_failure_before_commit_rolls_back_binding_and_observation_together(self):
        attempt=await self.deposit()
        service=self.service(self.assignment(attempt))
        tx=self.tx(attempt)
        with self.flow.database.connect() as connection:
            connection.execute("CREATE TRIGGER attribution_fixture_abort BEFORE INSERT ON bep20_attribution_observations BEGIN SELECT RAISE(ABORT,'fixture'); END")
        with self.assertRaises(sqlite3.IntegrityError): await service.attribute(101,attempt.id,tx)
        self.assertEqual(self.rows('payment_bindings'),[])
        self.assertEqual(self.rows('bep20_attribution_observations'),[])
        self.assertFalse(any(e['reason']=='settlement_bound' for e in self.store.events(101,attempt.id)))
        with self.flow.database.connect() as connection: connection.execute('DROP TRIGGER attribution_fixture_abort')
        self.assertEqual((await service.attribute(101,attempt.id,tx)).outcome,'attributed')
        self.assert_no_finance()

    async def test_lost_response_after_commit_recovers_persisted_assignment_idempotently(self):
        attempt=await self.deposit()
        assignment=self.assignment(attempt)
        service=self.service(assignment)
        tx=self.tx(attempt)
        connect=self.flow.database.connect
        @contextmanager
        def lost_response():
            with connect() as connection:
                yield connection
                committed=connection.execute("SELECT 1 FROM bep20_attribution_observations WHERE outcome='attributed'").fetchone()
            if committed: raise sqlite3.OperationalError('fixture: respuesta perdida tras commit')
        with patch.object(self.flow.database,'connect',lost_response):
            with self.assertRaises(sqlite3.OperationalError): await service.attribute(101,attempt.id,tx)
        restarted=self.service(assignment)
        result=await restarted.attribute(101,attempt.id,tx)
        self.assertEqual(result.outcome,'attributed')
        self.assertEqual(len(restarted.observations(101,attempt.id)),1)
        self.assertEqual(len(self.rows('payment_bindings')),1)
        self.assert_no_finance()

    async def test_interrupted_verification_preserves_claim_and_recovers_without_assuming_success(self):
        attempt=await self.deposit()
        assignment=self.assignment(attempt)
        service=self.service(assignment)
        tx=self.tx(attempt)
        entered=asyncio.Event()
        async def interrupted(_):
            entered.set()
            await asyncio.Event().wait()
        self.transport.transaction.side_effect=interrupted
        task=asyncio.create_task(service.attribute(101,attempt.id,tx))
        try: await asyncio.wait_for(entered.wait(),5)
        finally:
            task.cancel()
            await asyncio.gather(task,return_exceptions=True)
        self.assertEqual(len(self.rows('bep20_tx_claims')),1)
        self.assertEqual(self.rows('bep20_attribution_observations'),[])
        self.transport.transaction.side_effect=None
        self.tx(attempt)
        self.assertEqual((await self.service(assignment).attribute(101,attempt.id,tx)).outcome,'attributed')
        self.assert_no_finance()

    async def test_existing_financial_history_is_unchanged_by_attribution(self):
        # Saldo sintetico previo en SQLite temporal; el modulo no agrega movimientos.
        self.fund('8.00')
        snapshot={table:self.rows(table) for table in ('wallet_movements','wallet_operations','wallet_audit','orders','purchase_jobs','payment_receipts')}
        attempt=await self.deposit(topup=False)
        service=self.service(self.assignment(attempt))
        await service.attribute(101,attempt.id,self.tx(attempt))
        self.assertEqual({table:self.rows(table) for table in snapshot},snapshot)
        self.assertEqual(self.wallet.available(101).amount,Decimal('8.00'))

    async def test_default_unconfigured_demo_blocks_schema_and_verification_before_database_access(self):
        safe=Bep20Deposits(self.store,self.wallet)
        service=DemoDepositAttribution(safe)
        with patch.object(self.flow.database,'connect',side_effect=AssertionError('No abrir SQLite')):
            with self.assertRaises(FinancialOperationsDisabled): service.prepare_demo()
            with self.assertRaises(FinancialOperationsDisabled): await service.attribute(101,'a'*32,'0x'+'b'*64)
            live=DemoDepositAttribution(self.deposits,SimpleNamespace(source='real'))
            with self.assertRaises(FinancialOperationsDisabled): live.prepare_demo()
        self.assert_no_finance()

    async def test_multiple_authority_assignments_are_ambiguous_and_do_not_bind(self):
        attempt=await self.deposit()
        assignment=self.assignment(attempt)
        service=self.service(assignment,replace(assignment,authority_reference='other-authority-reference'))
        result=await service.attribute(101,attempt.id,self.tx(attempt))
        self.assertEqual((result.outcome,result.reason),('review','authority_ambiguous'))
        self.assertEqual(self.rows('payment_bindings'),[])
        self.assert_no_finance()

    async def test_assignment_for_wrong_user_or_purpose_is_not_accepted(self):
        for index,change in enumerate(({'user_id':202},{'purpose':'checkout'})):
            attempt=await self.deposit(key=str(index))
            service=self.service(self.assignment(attempt,**change))
            self.assertEqual((await service.attribute(101,attempt.id,self.tx(attempt))).reason,'assignment_mismatch')
        self.assertEqual(self.rows('payment_bindings'),[])
        self.assert_no_finance()

    async def test_cancelled_attempt_never_reactivates_or_queries_the_chain(self):
        attempt=await self.deposit()
        assignment=self.assignment(attempt)
        service=self.service(assignment)
        tx=self.tx(attempt)
        self.assertEqual((await service.attribute(101,attempt.id,tx)).outcome,'attributed')
        queries=self.transport.transaction.await_count
        self.store.cancel(101,attempt.id)
        restarted=self.service(assignment)
        self.assertEqual((await restarted.attribute(101,attempt.id,tx)).reason,'attempt_closed')
        self.assertEqual(self.transport.transaction.await_count,queries)
        self.assertEqual(len(restarted.observations(101,attempt.id)),1)
        self.assertEqual(restarted.observations(101,attempt.id)[0]['attempt_status'],'cancelled')
        self.assertEqual(self.store.get(101,attempt.id).status,'cancelled')
        self.assert_no_finance()

    async def test_demo_schema_is_additive_idempotent_and_rejects_incompatible_structure(self):
        attempt=await self.deposit()
        service=self.service(self.assignment(attempt))
        snapshot={table:self.rows(table) for table in ('payment_attempts','payment_events','wallet_operations')}
        service.prepare_demo()
        self.flow.database.initialize()
        self.assertEqual({table:self.rows(table) for table in snapshot},snapshot)
        with self.flow.database.connect() as connection:
            self.assertEqual(connection.execute('PRAGMA user_version').fetchone()[0],SCHEMA_VERSION)
        # Solo se altera el esquema del fixture temporal; no se borra historial.
        with self.flow.database.connect() as connection:
            connection.execute('CREATE INDEX attribution_fixture_extra ON bep20_attribution_observations(observed_at)')
            connection.execute('DROP TRIGGER bep20_attribution_owner')
            connection.execute("CREATE TRIGGER bep20_attribution_owner BEFORE INSERT ON bep20_attribution_observations BEGIN SELECT RAISE(ABORT,'incompatible'); END")
        with self.assertRaises(SchemaCompatibilityError): service.prepare_demo()
        self.assertEqual({table:self.rows(table) for table in snapshot},snapshot)
