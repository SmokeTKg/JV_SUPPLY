"""Solicitudes BEP20 sobre los intentos existentes. Sin custodia ni cobros reales."""

import re
from dataclasses import dataclass
from decimal import Decimal, localcontext

from .payment_verification import Bep20Config, UsdtBep20Verifier, SettlementTerms, EvidenceRejected
from .wallet import FinancialOperationsDisabled, user_id_value


BSC_CHAIN_ID = 56
USDT_BSC_CONTRACT = '0x55d398326f99059ff775485246999027b3197955'
USDT_BSC_DECIMALS = 18  # Binance-Peg BSC-USD; no asumir los 6 decimales de otras redes.


def receive_address(value):
    """Validar 20 bytes EVM. El formato NO demuestra control de las claves."""
    if (not isinstance(value,str) or not re.fullmatch(r'0x[a-fA-F0-9]{40}',value)
            or int(value,16)==0 or value.lower()==USDT_BSC_CONTRACT):
        raise ValueError('BEP20_RECEIVE_ADDRESS requiere una direccion EVM de recepcion valida.')
    return value.lower()


def deposit_record(database, user_id, attempt_id):
    with database.connect() as connection:
        row = connection.execute('SELECT * FROM bep20_deposits WHERE attempt_id=? AND user_id=?',(attempt_id,user_id)).fetchone()
        if row is None:
            return None
        result = dict(row)
        shared = connection.execute('SELECT recipient,amount_units,source FROM bep20_shared_deposits WHERE attempt_id=?',(attempt_id,)).fetchone()
        result['address_mode'] = 'shared' if shared else 'exclusive'
        if shared:
            result.update(dict(shared))
        return result


@dataclass(frozen=True)
class DepositAllocation:
    recipient: str
    usdt_amount: Decimal


def allocation_units(allocation):
    if (not isinstance(allocation, DepositAllocation) or not re.fullmatch(r'0x[a-fA-F0-9]{40}', allocation.recipient)
            or int(allocation.recipient,16) == 0 or allocation.recipient.lower() == USDT_BSC_CONTRACT
            or not isinstance(allocation.usdt_amount, Decimal) or not allocation.usdt_amount.is_finite()
            or not Decimal('0') < allocation.usdt_amount <= Decimal('999999999999')
            or allocation.usdt_amount.as_tuple().exponent < -18):
        raise ValueError('Asignación de depósito inválida.')
    with localcontext() as context:
        context.prec = 100
        return int(allocation.usdt_amount.scaleb(18))


class AllocatedBep20Verifier:
    """La dirección exclusiva del servidor vincula el depósito, no el TXID del cliente."""
    def __init__(self, database, transport, confirmations=15):
        self.database, self.transport, self.confirmations = database, transport, confirmations

    async def verify(self, attempt, terms, *, notification=None):
        receipt = await self.inspect(attempt,terms,notification=notification)
        row = deposit_record(self.database,attempt.user_id,attempt.id)
        # Un ingreso a una direccion compartida no prueba a que cliente pertenece.
        return None if row['address_mode']=='shared' else receipt

    async def inspect(self, attempt, terms, *, notification=None):
        row = deposit_record(self.database,attempt.user_id,attempt.id)
        if row is None or row['source']!='simulation' or terms.recipient != row['recipient'] or str(terms.amount_units) != row['amount_units']:
            raise EvidenceRejected('unassigned_deposit')
        adapter = UsdtBep20Verifier(Bep20Config(USDT_BSC_CONTRACT,row['recipient'],18,self.confirmations,56), self.transport)
        return await adapter.verify(attempt,terms,notification=notification)


class Bep20Deposits:
    def __init__(self, attempts, wallet, *, engine=None, allocator=None, transport=None, confirmations=15, shared_recipient=''):
        self.attempts, self.wallet, self.database = attempts, wallet, attempts.database
        self.engine, self.allocator, self.transport = engine, allocator, transport
        self.confirmations = confirmations
        self.shared_recipient = receive_address(shared_recipient) if shared_recipient else ''
        if type(confirmations) is not int or confirmations < 1:
            raise ValueError('Confirmaciones mínimas inválidas.')
        if engine is not None:
            engine.adapters['usdt_bep20'] = AllocatedBep20Verifier(self.database,transport,confirmations)

    def _authorize(self):
        if self.engine is None or self.transport is None:
            raise FinancialOperationsDisabled('Depósitos reales no habilitados.')
        self.engine._authorize()
        if self.engine.attempts.database.path.resolve() != self.database.path.resolve():
            raise ValueError('El depósito debe utilizar la misma base.')

    def _record(self, connection, attempt):
        existing = connection.execute('SELECT * FROM bep20_deposits WHERE attempt_id=?', (attempt.id,)).fetchone()
        if existing:
            return
        allocation = self.allocator(attempt) if self.allocator is not None else None
        if self.shared_recipient:
            units,source = None,'unconfigured'
            if allocation is not None:
                self._authorize()
                units = allocation_units(allocation)
                if allocation.recipient.lower()!=self.shared_recipient:
                    raise ValueError('El asignador no coincide con la direccion compartida configurada.')
                source = 'simulation'
            connection.execute("INSERT INTO bep20_deposits VALUES(?,?,NULL,NULL,'unconfigured')",(attempt.id,attempt.user_id))
            connection.execute('INSERT INTO bep20_shared_deposits VALUES(?,?,?,?)',
                               (attempt.id,self.shared_recipient,str(units) if units is not None else None,source))
            connection.execute("INSERT INTO payment_events(attempt_id,previous_status,status,reason) VALUES(?,'pending','pending','shared_attribution_pending')",(attempt.id,))
            return
        if allocation is not None:
            self._authorize()
            units = allocation_units(allocation)
            connection.execute("INSERT INTO bep20_deposits VALUES(?,?,?,?,'simulation')",
                (attempt.id,attempt.user_id,allocation.recipient.lower(),str(units)))
        else:
            connection.execute("INSERT INTO bep20_deposits VALUES(?,?,NULL,NULL,'unconfigured')", (attempt.id,attempt.user_id))
        connection.execute("INSERT INTO payment_events(attempt_id,previous_status,status,reason) VALUES(?,'pending','pending','bep20_request_recorded')",(attempt.id,))

    def open_checkout(self, user_id, total, item, quantity, key, *, ttl=600):
        with self.database.connect() as connection:
            connection.execute('BEGIN IMMEDIATE')
            attempt = self.attempts.create_checkout(user_id,'usdt_bep20',total,item,quantity,key,ttl=ttl,_connection=connection)
            self._record(connection,attempt)
            return attempt

    def request_topup(self, user_id, amount, key, **limits):
        with self.database.connect() as connection:
            connection.execute('BEGIN IMMEDIATE')
            operation = self.wallet.request_topup(user_id,amount,'topup:'+key,_connection=connection,**limits)
            from .money import Money
            attempt = self.attempts.create(user_id,'usdt_bep20',Money(amount,'USD'),'topup',operation['id'],
                'topup-method:'+operation['id']+':usdt_bep20',_connection=connection)
            self._record(connection,attempt)
            return operation,attempt

    def get(self, user_id, attempt_id):
        user_id_value(user_id)
        return deposit_record(self.database,user_id,attempt_id)

    def _note(self, attempt, reason):
        """Motivos internos fijos; una sola nota por intento/motivo, sin datos RPC."""
        with self.database.connect() as connection:
            connection.execute('BEGIN IMMEDIATE')
            connection.execute('INSERT INTO payment_events(attempt_id,previous_status,status,reason) '
                'SELECT id,status,status,? FROM payment_attempts WHERE id=? AND user_id=? '
                'AND NOT EXISTS(SELECT 1 FROM payment_events WHERE attempt_id=? AND reason=?)',
                (reason,attempt.id,attempt.user_id,attempt.id,reason))

    def select_topup(self, user_id, operation_id, *, ttl=600):
        """Compatibilidad con solicitudes pendientes creadas antes de este cambio."""
        user_id_value(user_id)
        with self.database.connect() as connection:
            connection.execute('BEGIN IMMEDIATE')
            operation = connection.execute("SELECT * FROM wallet_operations WHERE id=? AND user_id=? AND kind='topup' AND status='pending'",
                                           (operation_id,user_id)).fetchone()
            if operation is None:
                raise ValueError('Solicitud no disponible.')
            from .wallet import cents_money
            attempt = self.attempts.create(user_id,'usdt_bep20',cents_money(operation['amount_cents']),'topup',operation_id,
                'topup-method:'+operation_id+':usdt_bep20',ttl=ttl,_connection=connection)
            self._record(connection,attempt)
            return attempt

    async def reconcile(self, user_id, attempt_id, transaction_hash):
        self._authorize()
        if not isinstance(transaction_hash,str) or not re.fullmatch(r'0x[a-fA-F0-9]{64}',transaction_hash):
            raise ValueError('TXID inválido.')
        txid = transaction_hash.lower()
        attempt = self.attempts.get(user_id,attempt_id)
        deposit = self.get(user_id,attempt_id)
        if attempt is None or deposit is None or deposit['recipient'] is None:
            return attempt
        if attempt.status not in ('pending','verifying'):
            if attempt.status in ('expired','cancelled'):
                with self.database.connect() as connection:
                    known=connection.execute('SELECT 1 FROM bep20_tx_claims WHERE attempt_id=? AND transaction_hash=?',
                                             (attempt.id,txid)).fetchone()
                if known:
                    self._note(attempt,'bep20_closed_reference_review')
            return attempt
        with self.database.connect() as connection:
            connection.execute('BEGIN IMMEDIATE')
            count = connection.execute('SELECT COUNT(*) FROM bep20_tx_claims WHERE attempt_id=?', (attempt_id,)).fetchone()[0]
            if count >= 10 and not connection.execute('SELECT 1 FROM bep20_tx_claims WHERE attempt_id=? AND transaction_hash=?',(attempt_id,txid)).fetchone():
                raise ValueError('Demasiadas referencias: requiere revisión.')
            inserted = connection.execute('INSERT OR IGNORE INTO bep20_tx_claims VALUES(?,?)',(attempt_id,txid))
            if inserted.rowcount:
                self.engine._event(connection,attempt,'bep20_reference_received')
        if deposit['amount_units'] is None:
            self._note(attempt,'bep20_quote_unavailable')
            return self.attempts.get(user_id,attempt_id)
        terms = SettlementTerms('usdt_bep20',txid,'USDT','bsc:56',deposit['recipient'],USDT_BSC_CONTRACT,int(deposit['amount_units']),18)
        # No congelar una referencia ajena antes de verificar su destinatario.
        adapter = self.engine.adapters['usdt_bep20']
        try:
            receipt = await (adapter.inspect(attempt,terms) if deposit['address_mode']=='shared' else adapter.verify(attempt,terms))
        except EvidenceRejected as error:
            reasons={'wrong_network':'bep20_wrong_network','reverted_transaction':'bep20_execution_failed',
                'wrong_token':'bep20_wrong_token','wrong_recipient':'bep20_wrong_recipient',
                'insufficient_amount':'bep20_insufficient_amount','amount_mismatch':'bep20_amount_mismatch',
                'noncanonical_or_old_transaction':'bep20_outside_payment_window'}
            self._note(attempt,reasons.get(str(error),'bep20_evidence_rejected'))
            return self.attempts.get(user_id,attempt_id)
        except (OSError,TimeoutError):
            self._note(attempt,'bep20_verification_unavailable')
            return self.attempts.get(user_id,attempt_id)
        if receipt is None:
            self._note(attempt,'bep20_confirmation_pending')
            return self.attempts.get(user_id,attempt_id)
        if deposit['address_mode']=='shared':
            self._observe_shared(attempt,terms,receipt)
            return self.attempts.get(user_id,attempt_id)
        with self.database.connect() as connection:
            connection.execute('BEGIN IMMEDIATE')
            self.attempts._expire(connection,user_id,attempt_id,int(self.attempts.clock()))
            current = connection.execute('SELECT status FROM payment_attempts WHERE id=? AND user_id=?',(attempt_id,user_id)).fetchone()
            active = current is not None and current['status'] in ('pending','verifying')
            duplicate = connection.execute("SELECT attempt_id FROM payment_receipts WHERE method='usdt_bep20' AND transaction_key=? AND attempt_id!=?",
                                            (txid,attempt_id)).fetchone()
            previous = connection.execute('SELECT reference FROM payment_bindings WHERE attempt_id=?',(attempt_id,)).fetchone()
            if active and (duplicate or (previous and previous['reference']!=txid)):
                self.engine._event(connection,attempt,'duplicate_or_conflicting_deposit')
                # No bloquear la transacción ajena ni confirmar esta solicitud.
            elif active and previous is None and current['status']=='pending':
                self.engine.bind(user_id,attempt_id,terms,_connection=connection)
            else:
                duplicate = False
        if not active or duplicate or (previous and previous['reference']!=txid):
            if not active:
                closed=self.attempts.get(user_id,attempt_id)
                if closed.status in ('expired','cancelled'):
                    self._note(closed,'bep20_late_requires_review')
            return self.attempts.get(user_id,attempt_id)
        return await self.engine.reconcile(user_id,attempt_id)

    def _observe_shared(self, attempt, terms, receipt):
        """Persistir evidencia de ingreso sin adjudicarla ni generar recibo de pago."""
        with self.database.connect() as connection:
            connection.execute('BEGIN IMMEDIATE')
            self.attempts._expire(connection,attempt.user_id,attempt.id,int(self.attempts.clock()))
            active = connection.execute('SELECT status FROM payment_attempts WHERE id=?',(attempt.id,)).fetchone()
            if active is None or active[0] not in ('pending','verifying','expired','cancelled'):
                return
            used = connection.execute("SELECT 1 FROM payment_receipts WHERE method='usdt_bep20' AND transaction_key=?",(terms.reference,)).fetchone()
            if used:
                if not connection.execute("SELECT 1 FROM payment_events WHERE attempt_id=? AND reason='reused_deposit'",(attempt.id,)).fetchone():
                    self.engine._event(connection,attempt,'reused_deposit')
                return
            connection.execute('INSERT OR IGNORE INTO bep20_shared_observations VALUES(?,?,?,?)',
                (attempt.id,terms.reference,receipt.evidence_hash,int(self.attempts.clock())))
            if active[0] in ('expired','cancelled'):
                if not connection.execute("SELECT 1 FROM payment_events WHERE attempt_id=? AND reason='shared_late_requires_review'",(attempt.id,)).fetchone():
                    self.engine._event(connection,attempt,'shared_late_requires_review')
                return
            rows = connection.execute('SELECT attempt_id FROM bep20_shared_observations WHERE transaction_hash=?',(terms.reference,)).fetchall()
            similar = connection.execute("SELECT s.attempt_id FROM bep20_shared_deposits s JOIN payment_attempts p ON p.id=s.attempt_id "
                "WHERE s.recipient=? AND s.amount_units=? AND p.status IN ('pending','verifying') AND p.created_at<? AND p.expires_at>?",
                (terms.recipient,str(terms.amount_units),attempt.expires_at,attempt.created_at)).fetchall()
            references = connection.execute('SELECT COUNT(*) FROM bep20_shared_observations WHERE attempt_id=?',(attempt.id,)).fetchone()[0]
            ambiguous = len(rows)>1 or len(similar)>1 or references>1
            reason = 'shared_claims_ambiguous' if ambiguous else 'shared_attribution_pending'
            affected = {row[0] for row in rows} | ({row[0] for row in similar} if ambiguous else set())
            for reference in affected:
                if not connection.execute('SELECT 1 FROM payment_events WHERE attempt_id=? AND reason=?',(reference,reason)).fetchone():
                    status = connection.execute('SELECT status FROM payment_attempts WHERE id=?',(reference,)).fetchone()[0]
                    connection.execute('INSERT INTO payment_events(attempt_id,previous_status,status,reason) VALUES(?,?,?,?)',
                                       (reference,status,status,reason))

    async def recover_pending(self):
        self._authorize()
        with self.database.connect() as connection:
            rows = [tuple(row) for row in connection.execute("SELECT p.user_id,p.id,c.transaction_hash FROM payment_attempts p "
                "JOIN bep20_tx_claims c ON c.attempt_id=p.id WHERE p.status IN ('pending','verifying') AND p.method='usdt_bep20'")]
        for owner,attempt_id,txid in rows:
            await self.reconcile(owner,attempt_id,txid)
