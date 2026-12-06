"""Polling autenticado y conciliacion opcional del recibo/job existentes.

No se registra en el bot ni habilita compras. La conciliacion exige migracion,
scope y permisos independientes; Wallet y simulaciones permanecen separados.
"""

import asyncio
from contextlib import closing
from dataclasses import asdict
from decimal import Decimal, localcontext
import hashlib
import json
import logging
from pathlib import Path
import random
import sqlite3
import tempfile
import time
import uuid

from .db.database import execute_migration, SchemaCompatibilityError
from .nowpayments import NowPaymentsError
from .nowpayments_live import LiveNowPaymentsClient
from .nowpayments_pricing import ConfirmedFeeEvidence, evaluate_price
from .wallet import FinancialOperationsDisabled, usd_cents


logger = logging.getLogger(__name__)


def gateway_reference(script):
    """Solo ampliar fuentes explicitas, conservando CHECK/UNIQUE anteriores."""
    return script.replace("CHECK(source='simulation')", "CHECK(source IN ('simulation','nowpayments_live','nowpayments_test'))").replace(
        "CHECK(source IN ('simulation','telegram_stars','stars_test'))",
        "CHECK(source IN ('simulation','telegram_stars','stars_test','nowpayments_live','nowpayments_test'))").replace(
        "('creating','ready','checking','uncertain','review')", "('creating','ready','checking','uncertain','review','settled')").replace(
        "OLD.state IN ('review','uncertain')", "OLD.state IN ('review','uncertain','settled')")


class _GatewayProof:
    """Evidencia interna de GET autenticado, con revalidacion transaccional."""
    def __init__(self,gateway,row,token,payment,terms):
        from .payment_verification import VerifiedReceipt
        self.gateway,self.row,self.token,self.payment,self.terms=gateway,row,token,payment,terms
        self.digest=hashlib.sha256(json.dumps(asdict(payment),default=str,sort_keys=True,separators=(',',':')).encode()).hexdigest()
        self.receipt=VerifiedReceipt('usdt_bep20',payment.txid,self.digest)

    async def verify(self,attempt,terms,*,notification=None):
        from .payment_verification import EvidenceRejected
        self.gateway.authorize_settlement()
        if notification is not None or terms!=self.terms or attempt.id!=self.row['attempt_id']:
            raise EvidenceRejected('gateway_proof_mismatch')
        return self.receipt

    def validate_commit(self,connection,attempt,terms,receipt):
        self.gateway.authorize_settlement()
        current=connection.execute('SELECT * FROM nowpayments_poll_links WHERE attempt_id=?',(attempt.id,)).fetchone()
        return bool(current and current['state']=='checking' and current['lease_token']==self.token
            and current['lease_until']>self.gateway.now() and terms==self.terms and receipt==self.receipt
            and self.gateway.settlement_reason(attempt,current,self.payment) is None)

    def commit(self,connection,attempt,receipt,*,verified_at):
        if not self.validate_commit(connection,attempt,self.terms,receipt):
            raise FinancialOperationsDisabled('Gateway proof stale')
        connection.execute('INSERT INTO nowpayments_settlements VALUES(?,?,?,?,?,?,?,?,?)',
            (attempt.id,self.payment.payment_id,self.payment.txid,self.digest,str(self.payment.actually_paid),
             str(self.payment.net_amount),verified_at,self.gateway.actor_id,self.gateway.receipt_source))


class NowPaymentsPolling:
    def __init__(self, attempts, client, *, clock=time.time, jitter=None,actor_id=None,admin_ids=frozenset()):
        self.attempts, self.database, self.client = attempts, attempts.database, client
        self.clock = clock
        self.jitter = jitter or (lambda: random.randint(1, 5))
        self.actor_id,self.admin_ids=actor_id,frozenset(admin_ids)

    @property
    def receipt_source(self):
        return 'nowpayments_'+self.client.origin

    def authorize_settlement(self):
        from .security import require_admin
        from .wallet import user_id_value
        self._authorize()
        if not self.client.options.settlement_enabled or not self.client.options.channel_approved:
            raise FinancialOperationsDisabled('Conciliacion comercial desactivada.')
        user_id_value(self.actor_id)
        require_admin(self.actor_id,self.admin_ids)
        with self.database.connect() as connection:
            scope=connection.execute('SELECT origin,account_fingerprint,actor_id FROM nowpayments_finance_scope WHERE id=1').fetchone()
            self._validate_settlement_schema(connection)
        if not scope or tuple(scope)!=(self.client.origin,self.client.account_fingerprint,self.actor_id):
            raise FinancialOperationsDisabled('Finance scope mismatch')
        if abs(self.now()-int(self.attempts.clock()))>1:
            raise FinancialOperationsDisabled('Gateway clock mismatch')

    def install_settlement(self):
        """Migracion EXPLICITA para revision/respaldo; nunca aplicada al arrancar."""
        from .db.database import validate_payment_schema
        from .security import require_admin
        self._authorize()
        require_admin(self.actor_id,self.admin_ids)
        if not self.client.options.settlement_enabled or not self.client.options.channel_approved:
            raise FinancialOperationsDisabled('Conciliacion desactivada.')
        names=('payment_attempts.sql','checkout.sql','purchase_jobs.sql','personal_pay_reviews.sql',
            'personal_pay_amounts.sql','personal_pay_state.sql','wallet_bep20.sql','bep20_shared.sql')
        reference='\n'.join(Path(__file__).with_name('db').joinpath(n).read_text(encoding='utf-8') for n in names)
        with self.database.connect() as connection:
            connection.execute('PRAGMA foreign_keys=OFF')
            connection.execute('BEGIN IMMEDIATE')
            validate_payment_schema(connection,reference)
            installed=connection.execute("SELECT 1 FROM sqlite_master WHERE name='nowpayments_finance_scope'").fetchone()
            if not installed:
                # No DROP de historiales: copia transaccional de las mismas filas,
                # preservando indices, triggers, FK y todas las restricciones UNIQUE.
                for table in ('payment_receipts','checkout_fulfillments','nowpayments_poll_links'):
                    ddl=connection.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name=?",(table,)).fetchone()[0]
                    objects=[r[0] for r in connection.execute("SELECT sql FROM sqlite_master WHERE tbl_name=? AND type IN ('index','trigger') AND sql IS NOT NULL",(table,))]
                    connection.execute('CREATE TEMP TABLE np_migrate_rows AS SELECT * FROM '+table)
                    connection.execute('DROP TABLE '+table)
                    connection.execute(gateway_reference(ddl))
                    connection.execute('INSERT INTO '+table+' SELECT * FROM temp.np_migrate_rows')
                    connection.execute('DROP TABLE temp.np_migrate_rows')
                    for sql in objects:
                        execute_migration(connection,gateway_reference(sql))
                execute_migration(connection,Path(__file__).with_name('db').joinpath('nowpayments_settlement.sql').read_text(encoding='utf-8'))
                connection.execute('INSERT INTO nowpayments_finance_scope VALUES(1,?,?,?)',
                    (self.client.origin,self.client.account_fingerprint,self.actor_id))
            scope=connection.execute('SELECT origin,account_fingerprint,actor_id FROM nowpayments_finance_scope WHERE id=1').fetchone()
            if tuple(scope)!=(self.client.origin,self.client.account_fingerprint,self.actor_id):
                raise FinancialOperationsDisabled('Finance scope mismatch')
            validate_payment_schema(connection,reference)
            self._validate_settlement_schema(connection)
            if connection.execute('PRAGMA foreign_key_check').fetchall():
                raise SchemaCompatibilityError('Gateway migration foreign key mismatch')

    @staticmethod
    def _validate_settlement_schema(connection):
        # Referencia minima en memoria: el trigger de recibos necesita su tabla.
        with closing(sqlite3.connect(':memory:')) as reference:
            reference.execute('CREATE TABLE payment_receipts(source TEXT,method TEXT,attempt_id TEXT,transaction_key TEXT,evidence_hash TEXT,verified_by INTEGER,verified_at INTEGER)')
            execute_migration(reference,Path(__file__).with_name('db').joinpath('nowpayments_settlement.sql').read_text(encoding='utf-8'))
            for kind,name,sql in reference.execute("SELECT type,name,sql FROM sqlite_master WHERE name LIKE 'nowpayments_finance_%' OR name LIKE 'nowpayments_settlement%' OR name='nowpayments_receipt_proof'"):
                if sql is None:
                    continue
                actual=connection.execute('SELECT sql FROM sqlite_master WHERE type=? AND name=?',(kind,name)).fetchone()
                if not actual or ' '.join(actual[0].split())!=' '.join(sql.split()):
                    raise SchemaCompatibilityError('Gateway financial schema incompatible')

    def now(self):
        return int(self.clock())

    def _authorize(self):
        if not isinstance(self.client, LiveNowPaymentsClient):
            raise FinancialOperationsDisabled('Se requiere el cliente operativo explícito.')
        self.client.authorize()
        if self.client.testing and not self.database.path.resolve().is_relative_to(Path(tempfile.gettempdir()).resolve()):
            raise FinancialOperationsDisabled('Pruebas solo en SQLite temporal.')
        with self.database.connect() as connection:
            scope = connection.execute('SELECT * FROM nowpayments_poll_scope WHERE id=1').fetchone()
        if not scope or (scope['origin'], scope['account_fingerprint']) != (self.client.origin, self.client.account_fingerprint):
            raise FinancialOperationsDisabled('Scope o credencial del gateway no coincide.')

    def prepare(self):
        """Instalación aditiva explícita. Nunca llamada al importar/arrancar el bot."""
        self.client.authorize()
        if self.client.testing and not self.database.path.resolve().is_relative_to(Path(tempfile.gettempdir()).resolve()):
            raise FinancialOperationsDisabled('Pruebas solo en SQLite temporal.')
        script = Path(__file__).with_name('db').joinpath('nowpayments_polling.sql').read_text(encoding='utf-8')
        with self.database.connect() as connection:
            connection.execute('BEGIN IMMEDIATE')
            if connection.execute("SELECT 1 FROM sqlite_master WHERE name='nowpayments_finance_scope'").fetchone():
                script=gateway_reference(script)
            if self.client.origin == 'live':
                if connection.execute("SELECT 1 FROM sqlite_master WHERE name='ipn_receiver_guard'").fetchone():
                    raise FinancialOperationsDisabled('Base de staging rechazada en modo live.')
                if connection.execute("SELECT 1 FROM payment_receipts WHERE source IN ('simulation','stars_test','nowpayments_test') LIMIT 1").fetchone():
                    raise FinancialOperationsDisabled('Separar historial de simulación antes del gateway live.')
                if connection.execute("SELECT 1 FROM sqlite_master WHERE name='nowpayments_requests'").fetchone():
                    if connection.execute('SELECT 1 FROM nowpayments_requests LIMIT 1').fetchone():
                        raise FinancialOperationsDisabled('Solicitudes DEMO no admitidas en el gateway live.')
            execute_migration(connection, script)
            with closing(sqlite3.connect(':memory:')) as reference:
                execute_migration(reference, script)
                expected = {(row[0],row[1]): ' '.join(row[2].split()) for row in reference.execute(
                    "SELECT type,name,sql FROM sqlite_master WHERE name LIKE 'nowpayments_poll_%' AND sql IS NOT NULL")}
            actual = {(row[0],row[1]): ' '.join(row[2].split()) for row in connection.execute(
                "SELECT type,name,sql FROM sqlite_master WHERE name LIKE 'nowpayments_poll_%' AND sql IS NOT NULL")}
            if any(actual.get(key)!=value for key,value in expected.items()):
                raise FinancialOperationsDisabled('Esquema de gateway incompatible; no relajar restricciones.')
            connection.execute('INSERT OR IGNORE INTO nowpayments_poll_scope(id,origin,account_fingerprint) VALUES(1,?,?)',
                               (self.client.origin, self.client.account_fingerprint))
            scope = connection.execute('SELECT * FROM nowpayments_poll_scope WHERE id=1').fetchone()
            if (scope['origin'], scope['account_fingerprint']) != (self.client.origin, self.client.account_fingerprint):
                raise FinancialOperationsDisabled('No mezclar live/test ni cambiar credenciales de asignaciones existentes.')

    def record(self, user_id, attempt_id):
        self._authorize()
        with self.database.connect() as connection:
            row = connection.execute('SELECT * FROM nowpayments_poll_links WHERE attempt_id=? AND user_id=?',
                                     (attempt_id, user_id)).fetchone()
        return dict(row) if row else None

    def _pause_for(self, error):
        if error.code=='rate_limited':
            with self.database.connect() as connection:
                connection.execute('UPDATE nowpayments_poll_scope SET paused_until=max(paused_until,?) WHERE id=1',
                                   (self.now()+max(60,error.retry_after),))

    async def create(self, user_id, attempt_id, *, costs=None):
        self._authorize()
        if not self.client.options.creation_enabled:
            raise FinancialOperationsDisabled('Creación real desactivada.')
        attempt = self.attempts.get(user_id, attempt_id)
        prefix = 'nowpayments:'+self.client.origin+':'
        if (attempt is None or attempt.method!='usdt_bep20' or attempt.amount.currency!='USD'
                or attempt.status!='pending' or not attempt.idempotency_key.startswith(prefix)):
            raise ValueError('Intento propio nuevo y autorizado requerido; no adoptar IDs DEMO.')
        old = self.record(user_id, attempt_id)
        if old:
            if old['state']=='ready' and old['expires_at']<=self.now():
                with self.database.connect() as connection:
                    connection.execute("UPDATE nowpayments_poll_links SET state='review',reason='expired_assignment',updated_at=? "
                        "WHERE attempt_id=? AND state='ready' AND expires_at<=?", (self.now(),attempt_id,self.now()))
                return self.record(user_id,attempt_id)
            return old
        if (not isinstance(costs,ConfirmedFeeEvidence) or costs.source!='account_confirmed'
                or costs.origin!=self.client.origin or costs.account_fingerprint!=self.client.account_fingerprint):
            raise NowPaymentsError('account_costs_unverified')
        with self.database.connect() as connection:
            frozen = connection.execute('SELECT * FROM checkout_items WHERE attempt_id=?', (attempt_id,)).fetchone()
            topup = connection.execute("SELECT * FROM wallet_operations WHERE id=? AND user_id=? AND kind='topup' AND status='pending'",
                                       (attempt.context_key,user_id)).fetchone() if attempt.purpose=='topup' else None
        with localcontext() as context:
            context.prec = 100
            if attempt.purpose=='checkout':
                if (not frozen or frozen['currency']!='USD' or frozen['product_key']!=attempt.context_key
                        or Decimal(frozen['unit_price'])*frozen['quantity']!=attempt.amount.amount):
                    raise ValueError('Producto, cantidad y total congelados requeridos.')
                cost = Decimal(frozen['unit_cost'])*frozen['quantity']
                target = cost*Decimal('1.30')
            else:
                if not topup or topup['amount_cents']!=usd_cents(attempt.amount.amount):
                    raise ValueError('Recarga exclusiva del propietario requerida.')
                cost, target = Decimal(0), attempt.amount.amount
        # No pedir dinero antes de conocer costos/FX de la cuenta. El mínimo y
        # estimate son dinámicos; su resultado no es el neto del comerciante.
        with self.database.connect() as connection:
            pause = connection.execute('SELECT paused_until FROM nowpayments_poll_scope WHERE id=1').fetchone()[0]
        if pause>self.now():
            raise NowPaymentsError('rate_limited',retry_after=pause-self.now())
        try:
            if not await self.client.available():
                raise NowPaymentsError('currency_unavailable')
            minimum, quote = await self.client.minimum(), await self.client.estimate(attempt.amount.amount)
        except NowPaymentsError as error:
            self._pause_for(error)
            raise
        estimate = evaluate_price(cost,attempt.amount.amount,costs,now=self.now(),minimum_usdt=minimum,quoted_usdt=quote)
        if not estimate.allowed or estimate.net_usd<target:
            raise NowPaymentsError('unprofitable_or_unknown_costs')
        with self.database.connect() as connection:
            connection.execute('BEGIN IMMEDIATE')
            old = connection.execute('SELECT * FROM nowpayments_poll_links WHERE attempt_id=?', (attempt_id,)).fetchone()
            if old:
                return dict(old)  # creating/uncertain no generan otro POST.
            pause = connection.execute('SELECT paused_until FROM nowpayments_poll_scope WHERE id=1').fetchone()[0]
            if pause > self.now():
                raise NowPaymentsError('rate_limited', retry_after=pause-self.now())
            current = connection.execute('SELECT status FROM payment_attempts WHERE id=? AND user_id=?', (attempt_id,user_id)).fetchone()
            if not current or current[0]!='pending' or attempt.expires_at<=self.now():
                raise ValueError('Intento cerrado.')
            connection.execute("INSERT INTO nowpayments_poll_links(attempt_id,user_id,state,price_amount,fees_json,expires_at,next_check,updated_at) "
                "VALUES(?,?,'creating',?,?,?,?,?)", (attempt_id,user_id,str(attempt.amount.amount),
                    json.dumps(asdict(costs),default=str,sort_keys=True,separators=(',',':')),
                    min(attempt.expires_at,costs.expires_at),self.now(),self.now()))
        try:
            payment = await self.client.create(attempt)
            if payment.order_id!=attempt.id or payment.price_amount!=attempt.amount.amount or payment.status!='waiting':
                raise NowPaymentsError('creation_context_mismatch')
            actual = evaluate_price(cost,attempt.amount.amount,costs,now=self.now(),minimum_usdt=minimum,quoted_usdt=payment.pay_amount)
            with self.database.connect() as connection:
                connection.execute('BEGIN IMMEDIATE')
                current = connection.execute('SELECT status FROM payment_attempts WHERE id=? AND user_id=?', (attempt_id,user_id)).fetchone()
                eligible = (actual.allowed and actual.net_usd>=target and current and current[0]=='pending'
                            and self.now()<min(attempt.expires_at,costs.expires_at))
                connection.execute("UPDATE nowpayments_poll_links SET state=?,payment_id=?,recipient=?,pay_amount=?,"
                    "provider_status='waiting',reason=?,updated_at=? WHERE attempt_id=? AND state='creating'",
                    ('ready' if eligible else 'review',payment.payment_id,payment.recipient,str(payment.pay_amount),
                     'assigned' if eligible else 'creation_closed_or_unprofitable',self.now(),attempt_id))
        except asyncio.CancelledError:
            # Cancelar una tarea después de reservar tampoco prueba que el
            # proveedor no creara el pago. Conservarlo sin otro POST.
            with self.database.connect() as connection:
                connection.execute("UPDATE nowpayments_poll_links SET state='uncertain',reason='creation_interrupted',updated_at=? "
                    "WHERE attempt_id=? AND state='creating'", (self.now(),attempt_id))
            raise
        except Exception as error:
            # Cualquier error tras reservar puede ocultar una creación consumada.
            # No reenviar POST, no imprimir excepciones HTTP ni adoptar otro pago.
            with self.database.connect() as connection:
                if isinstance(error,NowPaymentsError) and error.code=='rate_limited':
                    connection.execute('UPDATE nowpayments_poll_scope SET paused_until=max(paused_until,?) WHERE id=1',
                                       (self.now()+max(60,error.retry_after),))
                connection.execute("UPDATE nowpayments_poll_links SET state='uncertain',reason='creation_uncertain',updated_at=? "
                    "WHERE attempt_id=? AND state='creating'", (self.now(),attempt_id))
            raise NowPaymentsError('creation_uncertain') from None
        return self.record(user_id, attempt_id)

    def _claim(self):
        self._authorize()
        with self.database.connect() as connection:
            connection.execute('BEGIN IMMEDIATE')
            if connection.execute('SELECT paused_until FROM nowpayments_poll_scope WHERE id=1').fetchone()[0] > self.now():
                return None
            row = connection.execute("SELECT * FROM nowpayments_poll_links WHERE (state='ready' AND next_check<=?) "
                "OR (state='checking' AND lease_until<=?) ORDER BY next_check,attempt_id LIMIT 1", (self.now(),self.now())).fetchone()
            if not row:
                return None
            token = uuid.uuid4().hex
            connection.execute("UPDATE nowpayments_poll_links SET state='checking',lease_token=?,lease_until=? WHERE attempt_id=?",
                               (token,self.now()+30,row['attempt_id']))
            return dict(row), token

    def _save(self, row, token, state, reason, *, payment=None, delay=None, failure=False):
        with self.database.connect() as connection:
            connection.execute('BEGIN IMMEDIATE')
            current = connection.execute("SELECT * FROM nowpayments_poll_links WHERE attempt_id=? AND state='checking' AND lease_token=?",
                                         (row['attempt_id'],token)).fetchone()
            if not current or current['lease_until']<=self.now():
                return
            failures = current['failures']+1 if failure else 0
            if failures>=8:
                state, reason = 'review', 'retry_budget_exhausted'
            seconds = delay if delay is not None else self.client.options.poll_seconds
            digest = hashlib.sha256(json.dumps(asdict(payment),default=str,sort_keys=True,separators=(',',':')).encode()).hexdigest() if payment else None
            connection.execute('UPDATE nowpayments_poll_links SET state=?,reason=?,next_check=?,lease_token=NULL,lease_until=0,'
                'failures=?,provider_status=?,evidence_hash=COALESCE(?,evidence_hash),observed_amount=COALESCE(?,observed_amount),'
                'observed_net=COALESCE(?,observed_net),updated_at=? WHERE attempt_id=?',
                (state,reason,self.now()+seconds,failures,payment.status if payment else current['provider_status'],digest,
                 str(payment.actually_paid) if payment and payment.actually_paid is not None else None,
                 str(payment.net_amount) if payment and payment.net_amount is not None else None,self.now(),row['attempt_id']))
            status = payment.status if payment else current['provider_status']
            # El lease transitorio no es un cambio comercial. Conservar solo
            # cambios observables en la auditoría ya existente.
            if (reason,status)!=(current['reason'],current['provider_status']):
                attempt = connection.execute('SELECT status FROM payment_attempts WHERE id=?',(row['attempt_id'],)).fetchone()
                connection.execute('INSERT INTO payment_events(attempt_id,previous_status,status,reason) VALUES(?,?,?,?)',
                    (row['attempt_id'],attempt[0],attempt[0],('nowpayments_poll_'+reason)[:64]))

    def settlement_reason(self,attempt,row,payment):
        """Politica conservadora: una sola transferencia exacta y neto acreditable."""
        from .nowpayments import PaymentSnapshot
        if (type(payment) is not PaymentSnapshot or attempt is None or attempt.id!=row['attempt_id']
                or attempt.user_id!=row['user_id'] or attempt.method!='usdt_bep20' or attempt.purpose!='checkout'
                or attempt.amount.currency!='USD' or payment.order_id!=attempt.id or payment.payment_id!=row['payment_id']
                or payment.price_amount!=attempt.amount.amount or payment.price_amount!=Decimal(row['price_amount'])
                or payment.recipient!=row['recipient'] or payment.pay_amount!=Decimal(row['pay_amount'])):
            return 'api_context_conflict'
        if attempt.status not in ('pending','verifying') or self.now()>=min(attempt.expires_at,row['expires_at']):
            return 'closed_or_late'
        if payment.status=='partially_paid' or (payment.actually_paid is not None and payment.actually_paid<payment.pay_amount):
            return 'insufficient_payment'
        if payment.status!='finished':
            return 'terminal_status_required'
        if payment.actually_paid is None or payment.net_amount is None or payment.net_amount<=0:
            return 'amount_or_net_unverified'
        if payment.actually_paid>payment.pay_amount:
            return 'overpayment_requires_review'
        if payment.multiple_deposits:
            return 'multiple_deposits_require_review'
        if not payment.txid:
            return 'transaction_identifier_unavailable'
        if payment.net_amount>payment.actually_paid:
            return 'contradictory_net'
        try:
            values=json.loads(row['fees_json'])
            for name in ('percent','fixed_usd','processing_usd','settlement_usd','withdrawal_usd','usd_per_usdt'):
                values[name]=Decimal(values[name])
            fees=ConfirmedFeeEvidence(**values)
            if fees.origin!=self.client.origin or fees.account_fingerprint!=self.client.account_fingerprint:
                return 'account_costs_unverified'
            with self.database.connect() as connection:
                item=connection.execute('SELECT * FROM checkout_items WHERE attempt_id=?',(attempt.id,)).fetchone()
            if not item or item['product_key']!=attempt.context_key or item['currency']!='USD':
                return 'checkout_context_unverified'
            with localcontext() as context:
                context.prec=100
                cost=Decimal(item['unit_cost'])*item['quantity']
                if Decimal(item['unit_price'])*item['quantity']!=attempt.amount.amount:
                    return 'checkout_context_unverified'
                # El minimo ya se valido al crear la asignacion. Aqui se exige
                # integro ese importe persistido; no se inventa otro minimo.
                assessed=evaluate_price(cost,attempt.amount.amount,fees,now=self.now(),minimum_usdt=payment.pay_amount,quoted_usdt=payment.pay_amount)
                # outcome_amount es USDTBSC liquidado, no la estimacion /estimate.
                # El FX y el coste posterior de retiro requieren evidencia de cuenta.
                observed_net=payment.net_amount*fees.usd_per_usdt-fees.withdrawal_usd
                if not assessed.allowed or observed_net<cost*Decimal('1.30'):
                    return 'settled_net_below_target'
        except (ValueError,TypeError,KeyError,ArithmeticError):
            return 'account_costs_unverified'
        return None

    def _already_settled(self,row,payment):
        if payment.status!='finished' or payment.multiple_deposits or payment.actually_paid!=payment.pay_amount:
            return False
        with self.database.connect() as connection:
            settled=connection.execute('SELECT s.received_amount,s.net_amount FROM nowpayments_settlements s JOIN payment_receipts r ON r.attempt_id=s.attempt_id '
                'JOIN purchase_jobs j ON j.attempt_id=s.attempt_id WHERE s.attempt_id=? AND s.payment_id=? '
                'AND s.transaction_key=? AND s.source=? AND r.source=s.source AND r.evidence_hash=s.evidence_hash '
                'AND r.transaction_key=s.transaction_key AND j.user_id=?',
                (row['attempt_id'],payment.payment_id,payment.txid,self.receipt_source,row['user_id'])).fetchone()
            return bool(settled and Decimal(settled['received_amount'])==payment.actually_paid
                and payment.net_amount is not None and Decimal(settled['net_amount'])==payment.net_amount)

    async def _settle(self,row,token,payment):
        from .payments import PaymentReconciliation
        from .payment_verification import SettlementTerms
        from .bep20 import USDT_BSC_CONTRACT
        from .nowpayments import token_units
        self.authorize_settlement()
        attempt=self.attempts.get(row['user_id'],row['attempt_id'])
        reason=self.settlement_reason(attempt,row,payment)
        if reason:
            self._save(row,token,'review',reason,payment=payment)
            return
        terms=SettlementTerms('usdt_bep20','np:'+payment.payment_id,'USDT','bsc:56',payment.recipient,
            USDT_BSC_CONTRACT,token_units(payment.pay_amount),18)
        proof=_GatewayProof(self,row,token,payment,terms)
        engine=PaymentReconciliation(self.attempts,None,{'usdt_bep20':proof},actor_id=self.actor_id,gateway=self)
        previous=self.attempts.settlement_terms(row['user_id'],row['attempt_id'])
        if previous is None:
            engine.bind(row['user_id'],row['attempt_id'],terms)
        elif previous!=terms:
            self._save(row,token,'review','binding_conflict',payment=payment)
            return
        result=await engine.reconcile(row['user_id'],row['attempt_id'])
        if result.status=='paid' and self._already_settled(row,payment):
            self._save(row,token,'settled','financially_authorized',payment=payment)
        else:
            with self.database.connect() as connection:
                duplicate=connection.execute("SELECT 1 FROM payment_receipts WHERE method='usdt_bep20' AND transaction_key=? AND attempt_id!=?",
                    (payment.txid,row['attempt_id'])).fetchone()
            self._save(row,token,'review','duplicate_settlement' if duplicate else 'financial_authorization_rejected',payment=payment)

    async def tick(self, *, limit=10):
        if type(limit) is not int or not 1<=limit<=20:
            raise ValueError('invalid_batch_limit')
        processed = 0
        for _ in range(limit):
            claimed = self._claim()
            if claimed is None:
                break
            row, token = claimed
            try:
                payment = await self.client.query(row['payment_id'])
                attempt = self.attempts.get(row['user_id'],row['attempt_id'])
                matches = (attempt is not None and payment.order_id==attempt.id and payment.payment_id==row['payment_id']
                    and payment.price_amount==attempt.amount.amount and payment.price_amount==Decimal(row['price_amount'])
                    and payment.recipient==row['recipient'] and payment.pay_amount==Decimal(row['pay_amount']))
                if not matches:
                    self._save(row,token,'review','api_context_conflict',payment=payment)
                elif attempt.status=='paid' and self.client.options.settlement_enabled:
                    self.authorize_settlement()
                    done=self._already_settled(row,payment)
                    self._save(row,token,'settled' if done else 'review','financially_authorized' if done else 'receipt_conflict',payment=payment)
                elif attempt.status not in ('pending','verifying') or self.now()>=row['expires_at']:
                    # Consultar y conservar evidencia tardía, no convertirla en pagado.
                    self._save(row,token,'review','closed_or_late',payment=payment)
                elif payment.status=='finished':
                    if self.client.options.settlement_enabled:
                        await self._settle(row,token,payment)
                    else:
                        exact = payment.actually_paid==payment.pay_amount and payment.net_amount is not None and payment.net_amount>0
                        self._save(row,token,'review','finished_observed_financial_authorization_required' if exact else 'amount_or_net_unverified',payment=payment)
                elif payment.status in ('waiting','confirming','confirmed','sending'):
                    rank = {'waiting':0,'confirming':1,'confirmed':2,'sending':3}
                    if rank.get(row['provider_status'],-1)>rank[payment.status]:
                        self._save(row,token,'review','provider_status_regressed',payment=payment)
                    else:
                        self._save(row,token,'ready','awaiting_terminal_status',payment=payment)
                else:
                    reason='insufficient_payment' if self.client.options.settlement_enabled and payment.status=='partially_paid' else 'provider_not_authorized'
                    self._save(row,token,'review',reason,payment=payment)
            except NowPaymentsError as error:
                if error.code=='rate_limited':
                    delay = max(60,error.retry_after)
                    with self.database.connect() as connection:
                        connection.execute('UPDATE nowpayments_poll_scope SET paused_until=max(paused_until,?) WHERE id=1', (self.now()+delay,))
                else:
                    delay = min(900,60*2**min(row['failures'],4))+self.jitter()
                self._save(row,token,'ready','gateway_'+error.code,delay=delay,failure=True)
            processed += 1
        return processed

    async def run(self, stop):
        """Worker local explícito; ninguna tarea se crea al importar este módulo."""
        self._authorize()
        while not stop.is_set():
            try:
                await self.tick()
                with self.database.connect() as connection:
                    due = connection.execute("SELECT min(CASE WHEN state='checking' THEN lease_until ELSE next_check END) "
                        "FROM nowpayments_poll_links WHERE state IN ('ready','checking')").fetchone()[0]
                    pause = connection.execute('SELECT paused_until FROM nowpayments_poll_scope WHERE id=1').fetchone()[0]
                delay = self.client.options.poll_seconds if due is None else max(0.1,min(self.client.options.poll_seconds,max(due,pause)-self.now()))
            except Exception:
                logger.warning('nowpayments_poll_worker_unavailable')
                delay = self.client.options.poll_seconds
            try:
                await asyncio.wait_for(stop.wait(),timeout=delay)
            except TimeoutError:
                pass
