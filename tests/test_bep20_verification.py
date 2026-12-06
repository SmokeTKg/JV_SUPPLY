"""Evidencia blockchain sintetica: sin red, cuentas reales ni SQLite comercial."""

import asyncio
from copy import deepcopy
from dataclasses import replace
from decimal import Decimal
import sqlite3
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import httpx

from jv_supply.bep20 import Bep20Deposits, USDT_BSC_CONTRACT
from jv_supply.bep20_rpc import BscReadOnlyRpc, Bep20RpcError, TRANSFER_TOPIC
from jv_supply.payment_ui import method_markup
from jv_supply.payment_verification import (Bep20Config, BlockchainEvidenceUnavailable,
    EvidenceRejected, SettlementTerms, UsdtBep20Verifier)
from jv_supply.wallet import FinancialOperationsDisabled
from tests.test_wallet_bep20 import CommerceSupport
from tests.test_bep20_shared import SharedSupport


NOW=1700000000
TX='0x'+'a'*64
BLOCK='0x'+'b'*64
ADDRESS='0x'+'9'*40
UNITS=7*10**18+1


class SimulatedRpc(BscReadOnlyRpc):
    """Reutiliza el parser real; sustituye solamente el transporte por datos locales."""
    def __init__(self):
        super().__init__('https://rpc.invalid',read_enabled=True)
        self.calls=[]
        self.chain='0x38'
        self.decimals='0x'+format(18,'064x')
        self.receipt={'transactionHash':TX,'transactionIndex':'0x0','blockHash':BLOCK,
            'blockNumber':'0x64','status':'0x1','logs':[{
                'address':USDT_BSC_CONTRACT,'transactionHash':TX,'transactionIndex':'0x0',
                'blockHash':BLOCK,'blockNumber':'0x64','logIndex':'0x0','removed':False,
                'topics':[TRANSFER_TOPIC,'0x'+'0'*24+'8'*40,'0x'+'0'*24+ADDRESS[2:]],
                'data':'0x'+format(UNITS,'064x')}]}
        self.blocks={
            '0x64':{'number':'0x64','hash':BLOCK,'timestamp':hex(NOW)},
            'latest':{'number':hex(120),'hash':'0x'+'c'*64,'timestamp':hex(NOW+20)},
            'finalized':{'number':hex(115),'hash':'0x'+'d'*64,'timestamp':hex(NOW+15)}}

    async def _call(self, method, params):
        if not self.enabled:
            raise FinancialOperationsDisabled('fixture: disabled')
        self.calls.append((method,deepcopy(params)))
        if method=='eth_chainId': return self.chain
        if method=='eth_call': return self.decimals
        if method=='eth_getTransactionReceipt': return deepcopy(self.receipt)
        if method=='eth_getBlockByNumber': return deepcopy(self.blocks.get(params[0]))
        raise AssertionError('Operacion no permitida en simulacion')


class RpcEvidenceTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.rpc=SimulatedRpc()
        self.attempt=SimpleNamespace(method='usdt_bep20',created_at=NOW,expires_at=NOW+600)
        self.terms=SettlementTerms('usdt_bep20',TX,'USDT','bsc:56',ADDRESS,USDT_BSC_CONTRACT,UNITS,18)
        self.verifier=UsdtBep20Verifier(Bep20Config(USDT_BSC_CONTRACT,ADDRESS),self.rpc)

    async def test_valid_usdt_uses_contract_logs_exact_units_and_precision_at_receipt_block(self):
        receipt=await self.rpc.transaction(TX)
        self.assertEqual(receipt.transfers[0].amount_units,UNITS)
        self.assertIs(type(receipt.transfers[0].amount_units),int)
        result=await self.verifier.verify(self.attempt,self.terms)
        self.assertEqual((result.method,result.transaction_key),('usdt_bep20',TX))
        self.assertIn(('eth_call',[{'to':USDT_BSC_CONTRACT,'data':'0x313ce567'},'0x64']),self.rpc.calls)
        self.assertTrue(all(method in BscReadOnlyRpc.ALLOWED for method,_ in self.rpc.calls))

    async def test_successful_native_bnb_without_token_event_is_not_usdt(self):
        self.rpc.receipt['logs']=[]
        self.rpc.receipt['to']=ADDRESS
        self.assertEqual((await self.rpc.transaction(TX)).transfers,())
        with self.assertRaises(EvidenceRejected):
            await self.verifier.verify(self.attempt,self.terms)

    async def test_wrong_chain_token_recipient_and_insufficient_amount_never_verify(self):
        for kind in ('chain','token','recipient','amount'):
            with self.subTest(kind=kind):
                rpc=SimulatedRpc()
                if kind=='chain': rpc.chain='0x1'
                elif kind=='token': rpc.receipt['logs'][0]['address']='0x'+'7'*40
                elif kind=='recipient': rpc.receipt['logs'][0]['topics'][2]='0x'+'0'*24+'7'*40
                else: rpc.receipt['logs'][0]['data']='0x'+format(UNITS-1,'064x')
                verifier=UsdtBep20Verifier(Bep20Config(USDT_BSC_CONTRACT,ADDRESS),rpc)
                with self.assertRaises((EvidenceRejected,Bep20RpcError)):
                    await verifier.verify(self.attempt,self.terms)

    async def test_log_must_belong_to_requested_transaction_and_receipt_block(self):
        for field,value in (('transactionHash','0x'+'f'*64),('blockHash','0x'+'f'*64),
                            ('blockNumber','0x65'),('transactionIndex','0x1')):
            with self.subTest(field=field):
                rpc=SimulatedRpc()
                rpc.receipt['logs'][0][field]=value
                with self.assertRaises(Bep20RpcError): await rpc.transaction(TX)

    async def test_missing_log_fields_removed_logs_duplicate_indexes_and_bad_abi_are_unavailable(self):
        for kind in ('missing_hash','missing_index','removed','duplicate','bad_sender','float_data'):
            with self.subTest(kind=kind):
                rpc=SimulatedRpc()
                event=rpc.receipt['logs'][0]
                if kind=='missing_hash': del event['transactionHash']
                elif kind=='missing_index': del event['logIndex']
                elif kind=='removed': event['removed']=True
                elif kind=='duplicate': rpc.receipt['logs'].append(deepcopy(event))
                elif kind=='bad_sender': event['topics'][1]='0x'+'f'*64
                else: event['data']=7.0
                with self.assertRaises(Bep20RpcError): await rpc.transaction(TX)

    async def test_incomplete_receipt_finality_and_contradictory_blocks_fail_closed(self):
        for kind in ('status','hash','tx_index','reorg','future_block','future_finality','head_time','missing_head'):
            with self.subTest(kind=kind):
                rpc=SimulatedRpc()
                if kind=='status': rpc.receipt['status']='0x2'
                elif kind=='hash': rpc.receipt['blockHash']=None
                elif kind=='tx_index': del rpc.receipt['transactionIndex']
                elif kind=='reorg': rpc.blocks['0x64']['hash']='0x'+'f'*64
                elif kind=='future_block': rpc.blocks['latest']['number']='0x63'
                elif kind=='future_finality': rpc.blocks['finalized']['number']='0x79'
                elif kind=='head_time': rpc.blocks['latest']['timestamp']=hex(NOW-1)
                else: rpc.blocks['latest']=None
                with self.assertRaises(Bep20RpcError): await rpc.transaction(TX)

    async def test_failed_execution_insufficient_confirmations_and_unmined_transaction(self):
        self.rpc.receipt['status']='0x0'
        with self.assertRaises(EvidenceRejected): await self.verifier.verify(self.attempt,self.terms)
        self.rpc.receipt['status']='0x1'
        self.rpc.blocks['latest']['number']='0x68'
        self.rpc.blocks['finalized']['number']='0x63'
        self.assertIsNone(await self.verifier.verify(self.attempt,self.terms))
        self.rpc.receipt=None
        self.assertIsNone(await self.verifier.verify(self.attempt,self.terms))

    async def test_http_transport_rejects_bad_envelopes_and_connection_errors_without_private_output(self):
        for payload in ({'jsonrpc':'1.0','id':1,'result':'0x38'},
                        {'jsonrpc':'2.0','id':True,'result':'0x38'},
                        {'jsonrpc':'2.0','id':1,'result':'0x38','error':None},
                        {'jsonrpc':'2.0','id':1},[]):
            rpc=BscReadOnlyRpc('https://rpc.invalid',read_enabled=True,
                transport=httpx.MockTransport(lambda _:httpx.Response(200,json=payload)))
            with self.assertRaises(Bep20RpcError): await rpc.transaction(TX)
        def disconnect(_): raise httpx.ConnectError('SENSITIVE-FIXTURE')
        rpc=BscReadOnlyRpc('https://rpc.invalid',read_enabled=True,transport=httpx.MockTransport(disconnect))
        with self.assertRaises(Bep20RpcError) as error: await rpc.transaction(TX)
        self.assertNotIn('SENSITIVE-FIXTURE',str(error.exception))

    async def test_malformed_typed_evidence_is_unavailable_instead_of_attribute_errors_or_confirmation(self):
        original=await self.rpc.transaction(TX)
        cases=({'canonical_block_hash':None},{'transaction_hash':None},{'transfers':None},
               {'chain_id':56.0},{'successful':'yes'},
               {'transfers':(replace(original.transfers[0],amount_units=7.0),)},
               {'transfers':original.transfers*2})
        for change in cases:
            with self.subTest(field=next(iter(change))):
                with patch.object(self.rpc,'transaction',return_value=replace(original,**change)):
                    with self.assertRaises(BlockchainEvidenceUnavailable):
                        await self.verifier.verify(self.attempt,self.terms)


class DepositEvidenceTests(CommerceSupport,unittest.IsolatedAsyncioTestCase):
    def assert_unpaid(self):
        for table in ('payment_receipts','payment_credits','wallet_movements','orders','purchase_jobs'):
            self.assertEqual(self.rows(table),[],table)

    def reasons(self, attempt):
        return [row['reason'] for row in self.store.events(attempt.user_id,attempt.id)]

    async def test_verified_simulation_replay_credits_once_with_simulation_source_and_no_purchase(self):
        attempt=await self.deposit()
        tx=self.evidence(attempt)
        for _ in range(3): self.assertEqual((await self.deposits.reconcile(101,attempt.id,tx)).status,'paid')
        self.assertEqual(self.wallet.available(101).amount,Decimal('8.00'))
        self.assertEqual(len(self.rows('payment_credits')),1)
        self.assertEqual(self.rows('payment_receipts')[0]['source'],'simulation')
        self.assertEqual(self.rows('orders'),[])
        self.assertEqual(self.rows('purchase_jobs'),[])

    async def test_transaction_used_for_topup_cannot_pay_another_users_product(self):
        first=await self.deposit()
        tx=self.evidence(first)
        await self.deposits.reconcile(101,first.id,tx)
        second=await self.deposit(key='direct',user=202,topup=False)
        self.evidence(second,tx=tx)  # Incluso un proveedor sintetico contradictorio.
        self.assertEqual((await self.deposits.reconcile(202,second.id,tx)).status,'pending')
        self.assertEqual(len(self.rows('payment_receipts')),1)
        self.assertEqual(self.wallet.available(202).amount,Decimal('0.00'))
        self.assertEqual(self.rows('purchase_jobs'),[])

    async def test_invalid_amount_or_token_is_audited_without_binding_or_credit(self):
        for field,value in (('amount_units',1),('recipient','0x'+'8'*40),('contract','0x'+'7'*40)):
            attempt=await self.deposit(key=field)
            tx=self.evidence(attempt,tx='0x'+attempt.id*2)
            evidence=self.transport.transaction.return_value
            self.transport.transaction.return_value=replace(evidence,transfers=(replace(evidence.transfers[0],**{field:value}),))
            self.assertEqual((await self.deposits.reconcile(101,attempt.id,tx)).status,'pending')
            expected={'amount_units':'bep20_insufficient_amount','recipient':'bep20_wrong_recipient','contract':'bep20_wrong_token'}
            self.assertIn(expected[field],self.reasons(attempt))
            self.assertIsNone(self.store.settlement_terms(101,attempt.id))
        self.assert_unpaid()

    async def test_insufficient_confirmations_and_rpc_failure_have_distinct_persistent_reasons(self):
        attempt=await self.deposit()
        # Cabecera 103 y finalizado 100 son coherentes; solo hay 4 confirmaciones.
        # El valor predeterminado del helper (115) seria posterior a la cabecera.
        tx=self.evidence(attempt,head_number=103,finalized_number=100)
        evidence=self.transport.transaction.return_value
        self.assertLessEqual(evidence.block_number,evidence.finalized_number)
        self.assertLessEqual(evidence.finalized_number,evidence.head_number)
        self.assertLess(evidence.head_number-evidence.block_number+1,self.deposits.confirmations)
        for _ in range(2):
            self.assertEqual((await self.deposits.reconcile(101,attempt.id,tx)).status,'pending')
        self.assertEqual(self.reasons(attempt).count('bep20_confirmation_pending'),1)
        self.assertNotIn('bep20_verification_unavailable',self.reasons(attempt))
        self.assert_unpaid()

        restarted=Bep20Deposits(self.store,self.wallet,engine=self.engine,transport=self.transport)
        self.assertEqual((await restarted.reconcile(101,attempt.id,tx)).status,'pending')
        self.assertEqual(self.reasons(attempt).count('bep20_confirmation_pending'),1)
        self.assert_unpaid()

        self.transport.transaction.side_effect=OSError('PRIVATE-FIXTURE')
        for _ in range(2):
            self.assertEqual((await restarted.reconcile(101,attempt.id,tx)).status,'pending')
        self.assertEqual(self.reasons(attempt).count('bep20_verification_unavailable'),1)
        self.assertEqual(self.reasons(attempt).count('bep20_confirmation_pending'),1)
        self.assertNotIn('PRIVATE-FIXTURE',repr(self.store.events(101,attempt.id)))
        self.assert_unpaid()

        # Recuperacion solo del arnes autorizado y SQLite temporal; ningun RPC real.
        self.transport.transaction.side_effect=None
        self.evidence(attempt,tx=tx)
        await restarted.recover_pending()
        await restarted.recover_pending()
        self.assertEqual((await restarted.reconcile(101,attempt.id,tx)).status,'paid')
        self.assertEqual(self.wallet.available(101).amount,Decimal('8.00'))
        for table in ('bep20_tx_claims','payment_bindings','payment_receipts','payment_credits','wallet_movements'):
            self.assertEqual(len(self.rows(table)),1,table)
        self.assertEqual(self.rows('payment_receipts')[0]['source'],'simulation')
        self.assertEqual(self.rows('payment_receipts')[0]['transaction_key'],tx)
        self.assertEqual(self.reasons(attempt).count('bep20_confirmation_pending'),1)
        self.assertEqual(self.reasons(attempt).count('bep20_verification_unavailable'),1)
        self.assertEqual(self.rows('orders'),[])
        self.assertEqual(self.rows('purchase_jobs'),[])

    async def test_expired_quote_window_keeps_known_txid_without_accepting_later_confirmations(self):
        attempt=await self.deposit()
        tx=self.evidence(attempt,head_number=103)
        await self.deposits.reconcile(101,attempt.id,tx)
        queries=self.transport.transaction.await_count
        self.now[0]=attempt.expires_at
        self.evidence(attempt,block_time=attempt.created_at)  # Confirmaciones posteriores, inclusion anterior.
        for _ in range(2):
            self.assertEqual((await self.deposits.reconcile(101,attempt.id,tx)).status,'expired')
        self.assertEqual(self.transport.transaction.await_count,queries)
        self.assertEqual(len(self.rows('bep20_tx_claims')),1)
        self.assertEqual(self.reasons(attempt).count('bep20_closed_reference_review'),1)
        self.assert_unpaid()

    async def test_expiration_during_exclusive_query_returns_expired_and_preserves_reference_for_review(self):
        attempt=await self.deposit()
        tx=self.evidence(attempt)
        evidence=self.transport.transaction.return_value
        async def delayed(_):
            self.now[0]=attempt.expires_at
            return evidence
        self.transport.transaction.side_effect=delayed
        self.assertEqual((await self.deposits.reconcile(101,attempt.id,tx)).status,'expired')
        self.assertIn('bep20_late_requires_review',self.reasons(attempt))
        self.assertEqual(len(self.rows('bep20_tx_claims')),1)
        self.assertIsNone(self.store.settlement_terms(101,attempt.id))
        self.assert_unpaid()

    async def test_cancellation_during_query_ignores_late_receipt_and_never_credits(self):
        attempt=await self.deposit()
        tx=self.evidence(attempt)
        evidence=self.transport.transaction.return_value
        async def cancel(_):
            self.wallet.cancel_topup(101,attempt.context_key)
            return evidence
        self.transport.transaction.side_effect=cancel
        self.assertEqual((await self.deposits.reconcile(101,attempt.id,tx)).status,'cancelled')
        self.assertIn('bep20_late_requires_review',self.reasons(attempt))
        self.assert_unpaid()

    async def test_restart_recovers_claim_after_interruption_without_assuming_receipt(self):
        attempt=await self.deposit()
        tx=self.evidence(attempt)
        entered=asyncio.Event()
        async def interrupted(_):
            entered.set()
            await asyncio.Event().wait()
        self.transport.transaction.side_effect=interrupted
        task=asyncio.create_task(self.deposits.reconcile(101,attempt.id,tx))
        try: await asyncio.wait_for(entered.wait(),5)
        finally:
            task.cancel()
            await asyncio.gather(task,return_exceptions=True)
        self.assertEqual(len(self.rows('bep20_tx_claims')),1)
        self.assert_unpaid()
        self.transport.transaction.side_effect=None
        self.evidence(attempt)
        restarted=Bep20Deposits(self.store,self.wallet,engine=self.engine,transport=self.transport)
        await restarted.recover_pending()
        await restarted.recover_pending()
        self.assertEqual(len(self.rows('payment_credits')),1)

    async def test_two_verifiers_overlap_but_credit_and_receipt_remain_unique(self):
        attempt=await self.deposit()
        tx=self.evidence(attempt)
        evidence=self.transport.transaction.return_value
        entered=0
        release=asyncio.Event()
        async def overlap(_):
            nonlocal entered
            entered+=1
            if entered>=2: release.set()
            await asyncio.wait_for(release.wait(),5)
            return evidence
        self.transport.transaction.side_effect=overlap
        results=await asyncio.gather(*(self.deposits.reconcile(101,attempt.id,tx) for _ in range(2)))
        self.assertEqual([result.status for result in results],['paid','paid'])
        self.assertEqual(self.wallet.available(101).amount,Decimal('8.00'))
        for table in ('payment_receipts','payment_credits','wallet_movements'):
            self.assertEqual(len(self.rows(table)),1,table)
        self.assertEqual(self.rows('orders'),[])

    async def test_sqlite_failure_rolls_back_finance_and_retry_after_restart_is_idempotent(self):
        attempt=await self.deposit()
        tx=self.evidence(attempt)
        with self.flow.database.connect() as connection:
            connection.execute("CREATE TRIGGER bep20_fixture_abort BEFORE INSERT ON payment_credits "
                "BEGIN SELECT RAISE(ABORT,'fixture'); END")
        with self.assertRaises(sqlite3.IntegrityError): await self.deposits.reconcile(101,attempt.id,tx)
        self.assert_unpaid()
        self.assertEqual(len(self.rows('bep20_tx_claims')),1)
        with self.flow.database.connect() as connection: connection.execute('DROP TRIGGER bep20_fixture_abort')
        restarted=Bep20Deposits(self.store,self.wallet,engine=self.engine,transport=self.transport)
        await restarted.recover_pending()
        await restarted.recover_pending()
        self.assertEqual(len(self.rows('payment_credits')),1)


class SharedEvidenceTests(SharedSupport,unittest.IsolatedAsyncioTestCase):
    def assert_unpaid(self):
        for table in ('payment_receipts','payment_credits','wallet_movements','orders','purchase_jobs'):
            self.assertEqual(self.rows(table),[],table)

    async def test_shared_txid_and_same_amount_do_not_identify_either_buyer(self):
        one,two=await self.deposit(key='one'),await self.deposit(key='two',user=202)
        tx=self.evidence(one)
        for attempt in (two,one):
            self.assertEqual((await self.deposits.reconcile(attempt.user_id,attempt.id,tx)).status,'pending')
        self.assertEqual(len(self.rows('bep20_shared_observations')),2)
        self.assertIsNone(self.store.settlement_terms(202,two.id))
        self.assert_unpaid()

    async def test_shared_evidence_arriving_after_expiry_is_saved_for_review_not_credit(self):
        attempt=await self.deposit()
        tx=self.evidence(attempt)
        evidence=self.transport.transaction.return_value
        async def delayed(_):
            self.now[0]=attempt.expires_at
            return evidence
        self.transport.transaction.side_effect=delayed
        self.assertEqual((await self.deposits.reconcile(101,attempt.id,tx)).status,'expired')
        self.assertEqual(len(self.rows('bep20_shared_observations')),1)
        reasons=[row['reason'] for row in self.store.events(101,attempt.id)]
        self.assertIn('shared_late_requires_review',reasons)
        queries=self.transport.transaction.await_count
        restarted=Bep20Deposits(self.store,self.wallet,engine=self.engine,transport=self.transport)
        await restarted.reconcile(101,attempt.id,tx)
        self.assertEqual(self.transport.transaction.await_count,queries)
        self.assertEqual(len(self.rows('bep20_shared_observations')),1)
        self.assert_unpaid()

    async def test_missing_quote_stays_pending_without_rpc_and_reopen_preserves_deadline(self):
        safe=Bep20Deposits(self.store,self.wallet,engine=self.engine,transport=self.transport,shared_recipient=ADDRESS)
        operation,attempt=safe.request_topup(101,Decimal('8.00'),'unquoted')
        for _ in range(2): await safe.reconcile(101,attempt.id,TX)
        self.now[0]+=120
        _,reopened=safe.request_topup(101,Decimal('8.00'),'unquoted')
        self.assertEqual((reopened.id,reopened.created_at,reopened.expires_at),
                         (attempt.id,attempt.created_at,attempt.expires_at))
        self.assertEqual(attempt.expires_at-attempt.created_at,600)
        self.assertEqual(reopened.context_key,operation['id'])
        self.transport.transaction.assert_not_awaited()
        self.assertEqual([e['reason'] for e in self.store.events(101,attempt.id)].count('bep20_quote_unavailable'),1)
        self.assert_unpaid()

    async def test_default_demo_has_two_methods_and_no_authorized_verifier_or_money_side_effect(self):
        safe=Bep20Deposits(self.store,self.wallet,shared_recipient=ADDRESS,transport=self.transport)
        _,attempt=safe.request_topup(101,Decimal('8.00'),'disabled')
        with self.assertRaises(FinancialOperationsDisabled): await safe.reconcile(101,attempt.id,TX)
        self.assertEqual([[b.text for b in row] for row in method_markup(lambda m:m).inline_keyboard],
                         [['Wallet'],['USDT (BEP20)']])
        self.assertEqual([[b.text for b in row] for row in method_markup(lambda m:m,topup=True).inline_keyboard],
                         [['USDT (BEP20)']])
        self.transport.transaction.assert_not_awaited()
        self.assert_unpaid()
