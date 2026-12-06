"""Atribucion DEMO sobre intentos/bindings existentes. No confirma ni mueve dinero.

Sin handlers, transporte externo, generacion de direcciones o migracion comercial.
prepare_demo instala solo metadatos de evidencia, explicitamente en SQLite temporal.
"""

from dataclasses import asdict, dataclass
from contextlib import closing
import hashlib
import json
from pathlib import Path
import re
import sqlite3
from typing import Protocol

from .bep20 import BSC_CHAIN_ID, USDT_BSC_CONTRACT, USDT_BSC_DECIMALS, receive_address
from .db.database import execute_migration, SchemaCompatibilityError
from .payment_verification import (Bep20Config, ChainReceipt, TokenTransfer, EvidenceRejected,
    SettlementTerms, UsdtBep20Verifier)
from .payments import _attempt
from .wallet import FinancialOperationsDisabled, user_id_value


@dataclass(frozen=True)
class SimulatedAssignment:
    attempt_id: str
    user_id: int
    purpose: str
    context_key: str
    recipient: str
    amount_units: int
    authority_reference: str
    quote_reference: str
    quote_issued_at: int
    quote_expires_at: int
    chain_id: int = BSC_CHAIN_ID
    token_contract: str = USDT_BSC_CONTRACT
    decimals: int = USDT_BSC_DECIMALS
    source: str = 'simulation'

    def __post_init__(self):
        user_id_value(self.user_id)
        if (not isinstance(self.attempt_id,str) or not re.fullmatch(r'[a-f0-9]{32}',self.attempt_id) or self.purpose not in ('topup','checkout')
                or any(not isinstance(value,str) or not re.fullmatch(r'[A-Za-z0-9:_-]{1,128}',value)
                       for value in (self.context_key,self.authority_reference,self.quote_reference))
                or self.recipient!=receive_address(self.recipient)
                or type(self.amount_units) is not int or not 0<self.amount_units<2**256
                or type(self.chain_id) is not int or self.chain_id!=BSC_CHAIN_ID
                or self.token_contract!=USDT_BSC_CONTRACT or type(self.decimals) is not int or self.decimals!=USDT_BSC_DECIMALS
                or any(type(value) is not int or not 0<=value<2**63 for value in (self.quote_issued_at,self.quote_expires_at))
                or self.quote_expires_at<=self.quote_issued_at or self.source!='simulation'):
            raise ValueError('Asignacion sintetica invalida.')


class AttributionSource(Protocol):
    source: str
    async def assignments_for(self, attempt_id: str) -> tuple[SimulatedAssignment, ...]: ...


class SimulatedAttributionSource:
    """Registro de fixtures del servidor, independiente de lo que escriba el cliente.

    No crea direcciones ni demuestra autenticidad de ningun proveedor real.
    """
    source='simulation'

    def __init__(self, assignments=()):
        values=tuple(assignments)
        if any(not isinstance(value,SimulatedAssignment) for value in values):
            raise ValueError('Se requieren fixtures de asignacion.')
        self._assignments=values

    async def assignments_for(self, attempt_id):
        return tuple(value for value in self._assignments if value.attempt_id==attempt_id)


@dataclass(frozen=True)
class AttributionResult:
    outcome: str
    reason: str
    observation_id: int | None = None

    @property
    def can_confirm(self):
        return False

    @property
    def can_credit(self):
        return False

    @property
    def can_enqueue(self):
        return False


class _FetchedReceipt:
    """Validar con el adaptador existente sin repetir una consulta a la cadena."""
    def __init__(self, receipt):
        self.receipt=receipt

    async def transaction(self, txid):
        return self.receipt


class DemoDepositAttribution:
    def __init__(self, deposits, source: AttributionSource | None = None):
        self.deposits,self.source=deposits,source
        self.database,self.attempts=deposits.database,deposits.attempts

    def _authorize(self):
        self.deposits._authorize()  # Simulacion explicita, administrador, misma base temporal.
        if self.source is not None and getattr(self.source,'source',None)!='simulation':
            raise FinancialOperationsDisabled('No existe fuente real de atribucion habilitada.')

    def prepare_demo(self):
        self._authorize()
        script=Path(__file__).with_name('db').joinpath('bep20_attribution_demo.sql').read_text(encoding='utf-8')
        def objects(connection):
            return {(row[0],row[1]):' '.join(row[2].split()) for row in connection.execute(
                "SELECT type,name,sql FROM sqlite_master WHERE tbl_name='bep20_attribution_observations' AND sql IS NOT NULL")}
        with closing(sqlite3.connect(':memory:')) as reference:
            execute_migration(reference,script)
            expected=objects(reference)
        with self.database.connect() as connection:
            connection.execute('BEGIN IMMEDIATE')
            execute_migration(connection,script)
            actual=objects(connection)
            if any(actual.get(key)!=value for key,value in expected.items()):
                raise SchemaCompatibilityError('Esquema DEMO de atribucion incompatible; no se repara automaticamente.')

    def observations(self, user_id, attempt_id):
        self._authorize()
        user_id_value(user_id)
        with self.database.connect() as connection:
            return tuple(dict(row) for row in connection.execute(
                'SELECT o.*,p.status AS attempt_status FROM bep20_attribution_observations o '
                'JOIN payment_attempts p ON p.id=o.attempt_id WHERE p.user_id=? AND o.attempt_id=? ORDER BY o.id',
                (user_id,attempt_id)))

    def _result(self, attempt, outcome, reason):
        self.deposits._note(attempt,'attribution_'+reason)
        return AttributionResult(outcome,reason)

    @staticmethod
    def _proof_hash(proof):
        return hashlib.sha256(json.dumps(asdict(proof),sort_keys=True,separators=(',',':')).encode()).hexdigest() if proof else ''

    async def attribute(self, user_id, attempt_id, txid):
        self._authorize()
        user_id_value(user_id)
        if not isinstance(txid,str) or not re.fullmatch(r'0x[0-9a-fA-F]{64}',txid):
            raise ValueError('TXID invalido.')
        txid=txid.lower()
        attempt=self.attempts.get(user_id,attempt_id)
        deposit=self.deposits.get(user_id,attempt_id)
        if attempt is None or deposit is None:
            return AttributionResult('review','attempt_unavailable')
        with self.database.connect() as connection:
            connection.execute('BEGIN IMMEDIATE')
            if connection.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='bep20_attribution_observations'").fetchone() is None:
                raise FinancialOperationsDisabled('Prepare el arnes temporal de atribucion explicitamente.')
            claims=connection.execute('SELECT COUNT(*) FROM bep20_tx_claims WHERE attempt_id=?',(attempt_id,)).fetchone()[0]
            known=connection.execute('SELECT 1 FROM bep20_tx_claims WHERE attempt_id=? AND transaction_hash=?',(attempt_id,txid)).fetchone()
            if claims>=10 and not known:
                raise ValueError('Demasiadas referencias: requiere revision.')
            connection.execute('INSERT OR IGNORE INTO bep20_tx_claims VALUES(?,?)',(attempt_id,txid))
        if attempt.status not in ('pending','verifying'):
            return self._result(attempt,'review','attempt_closed')
        if not deposit.get('recipient'):
            return self._result(attempt,'pending','recipient_unassigned')
        try:
            receipt=await self.deposits.transport.transaction(txid)
            if receipt is None:
                return self._result(attempt,'pending','chain_pending')
            if not isinstance(receipt,ChainReceipt) or not isinstance(receipt.transfers,tuple):
                return self._result(attempt,'pending','chain_unavailable')
            candidates=[value for value in receipt.transfers if isinstance(value,TokenTransfer)
                and value.contract==USDT_BSC_CONTRACT and value.recipient==deposit['recipient']]
            if len(candidates)!=1:
                return self._result(attempt,'review','token_events_ambiguous')
            transfer=candidates[0]
            if type(transfer.amount_units) is not int or not 0<transfer.amount_units<2**256:
                return self._result(attempt,'review','amount_invalid')
            terms=SettlementTerms('usdt_bep20',txid,'USDT','bsc:56',deposit['recipient'],USDT_BSC_CONTRACT,transfer.amount_units,18)
            verifier=UsdtBep20Verifier(Bep20Config(USDT_BSC_CONTRACT,deposit['recipient'],18,self.deposits.confirmations),_FetchedReceipt(receipt))
            evidence=await verifier.verify(attempt,terms)
            if evidence is None:
                return self._result(attempt,'pending','confirmations_pending')
        except EvidenceRejected:
            return self._result(attempt,'review','chain_rejected')
        except OSError:
            return self._result(attempt,'pending','chain_unavailable')
        if any(not 0<=value<2**63 for value in (transfer.log_index,receipt.block_number,receipt.block_time,receipt.head_number)):
            return self._result(attempt,'pending','chain_unavailable')

        assignments=()
        source_failed=False
        if self.source is not None:
            try:
                assignments=await self.source.assignments_for(attempt_id)
            except OSError:
                source_failed=True
        if not isinstance(assignments,tuple) or any(not isinstance(value,SimulatedAssignment) for value in assignments):
            assignments=()
            source_failed=True
        proof=assignments[0] if len(assignments)==1 else None
        proof_hash=self._proof_hash(proof)
        now=int(self.attempts.clock())
        with self.database.connect() as connection:
            connection.execute('BEGIN IMMEDIATE')
            self.attempts._expire(connection,user_id,attempt_id,now)
            current=_attempt(connection.execute('SELECT * FROM payment_attempts WHERE id=? AND user_id=?',(attempt_id,user_id)).fetchone())
            required=deposit.get('amount_units')
            outcome,reason='pending','authority_missing'
            if current.status!='pending': outcome,reason='review','attempt_closed'
            elif required is None: outcome,reason='pending','quote_missing'
            elif transfer.amount_units<int(required): outcome,reason='review','partial_payment'
            elif transfer.amount_units>int(required): outcome,reason='review','overpayment'
            elif source_failed: outcome,reason='pending','authority_unavailable'
            elif len(assignments)>1: outcome,reason='review','authority_ambiguous'
            elif deposit['address_mode']=='shared': outcome,reason='pending','shared_receiver_unproven'
            elif proof is not None:
                if (proof.attempt_id,proof.user_id,proof.purpose,proof.context_key,proof.recipient,proof.amount_units)!=(
                        current.id,current.user_id,current.purpose,current.context_key,deposit['recipient'],int(required)):
                    outcome,reason='review','assignment_mismatch'
                elif not (current.created_at<=proof.quote_issued_at<=receipt.block_time<proof.quote_expires_at<=current.expires_at
                          and proof.quote_issued_at<=now<proof.quote_expires_at):
                    outcome,reason='review','quote_expired_or_invalid'
                else:
                    outcome,reason='attributed','exclusive_assignment'
            previous=connection.execute("SELECT * FROM bep20_attribution_observations WHERE attempt_id=? AND outcome='attributed'",(attempt_id,)).fetchone()
            if previous is not None:
                stable=(previous['transaction_hash'],previous['log_index'],previous['block_number'],previous['block_hash'],
                        previous['block_time'],previous['received_units'],previous['sender_observed'])
                same_event=stable==(txid,transfer.log_index,receipt.block_number,receipt.block_hash.lower(),
                        receipt.block_time,str(transfer.amount_units),transfer.sender.lower() if transfer.sender else None)
                same_proof=previous['proof_hash']==proof_hash
                if outcome=='attributed' and same_event and same_proof:
                    return AttributionResult('attributed',previous['reason'],previous['id'])
                if not same_event or (proof is not None and not same_proof):
                    outcome,reason='conflict','attempt_already_attributed'
            if outcome=='attributed':
                used=connection.execute("SELECT 1 FROM payment_receipts WHERE method='usdt_bep20' AND transaction_key=?",(txid,)).fetchone()
                bound=connection.execute("SELECT attempt_id FROM payment_bindings WHERE method='usdt_bep20' AND network='bsc:56' AND reference=?",(txid,)).fetchone()
                authority_used=connection.execute("SELECT 1 FROM bep20_attribution_observations WHERE authority_reference=? AND outcome='attributed'",(proof.authority_reference,)).fetchone()
                if used or (bound is not None and bound[0]!=attempt_id) or authority_used:
                    outcome,reason='conflict','evidence_already_reserved'
                else:
                    authorized=SettlementTerms('usdt_bep20',txid,'USDT','bsc:56',deposit['recipient'],USDT_BSC_CONTRACT,int(required),18)
                    existing=connection.execute('SELECT * FROM payment_bindings WHERE attempt_id=?',(attempt_id,)).fetchone()
                    if existing is not None and tuple(existing)!=(attempt_id,authorized.method,authorized.reference,authorized.asset,
                            authorized.network,authorized.recipient,authorized.token_contract,str(authorized.amount_units),authorized.decimals):
                        outcome,reason='conflict','binding_conflict'
                    else:
                        self.deposits.engine.bind(user_id,attempt_id,authorized,_connection=connection)
            values=(attempt_id,user_id,current.purpose,current.context_key,56,USDT_BSC_CONTRACT,deposit['recipient'],
                transfer.sender.lower() if transfer.sender else None,txid,transfer.log_index,str(transfer.amount_units),required,18,
                receipt.block_number,receipt.block_hash.lower(),receipt.block_time,receipt.head_number-receipt.block_number+1,receipt.finalized_number,
                evidence.evidence_hash,proof_hash,proof.authority_reference if proof else '',proof.quote_reference if proof else '',
                proof.quote_issued_at if proof else None,proof.quote_expires_at if proof else None,outcome,reason,now,'simulation')
            connection.execute('INSERT INTO bep20_attribution_observations('
                'attempt_id,user_id,purpose,context_key,chain_id,token_contract,recipient,sender_observed,transaction_hash,log_index,'
                'received_units,required_units,decimals,block_number,block_hash,block_time,confirmations,finalized_number,evidence_hash,proof_hash,'
                'authority_reference,quote_reference,quote_issued_at,quote_expires_at,outcome,reason,observed_at,source) '
                'VALUES('+','.join('?' for _ in values)+') '
                'ON CONFLICT(attempt_id,transaction_hash,log_index,evidence_hash,proof_hash,outcome,reason) DO NOTHING',values)
            row=connection.execute('SELECT id FROM bep20_attribution_observations WHERE attempt_id=? AND transaction_hash=? '
                'AND log_index=? AND evidence_hash=? AND proof_hash=? AND outcome=? AND reason=?',
                (attempt_id,txid,transfer.log_index,evidence.evidence_hash,proof_hash,outcome,reason)).fetchone()
            event_reason='attribution_'+reason
            if not connection.execute('SELECT 1 FROM payment_events WHERE attempt_id=? AND reason=?',(attempt_id,event_reason)).fetchone():
                self.deposits.engine._event(connection,current,event_reason)
            return AttributionResult(outcome,reason,row['id'])
