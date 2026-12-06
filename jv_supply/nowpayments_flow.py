"""Pago/IPN/conciliación sobre el motor existente. Instalación solo DEMO temporal.

Sin importaciones desde bot.py, sockets, trabajos automáticos ni transporte real.
"""

import asyncio
from contextlib import closing
from dataclasses import asdict
from decimal import Decimal, localcontext
import hashlib
import json
import logging
from pathlib import Path
import sqlite3
import time
import uuid
import httpx

from .bep20 import USDT_BSC_CONTRACT
from .db.database import execute_migration, SchemaCompatibilityError
from .nowpayments import (IPN_PATH, MAX_BODY, IpnVerifier, NowPaymentsError, PaymentSnapshot,
                          PaymentCreationClient, token_units)
from .nowpayments_pricing import FeeEvidence, evaluate_price
from .payment_verification import Bep20Config, UsdtBep20Verifier, SettlementTerms, EvidenceRejected
from .payments import PaymentReconciliation
from .wallet import FinancialOperationsDisabled, user_id_value


def _digest(value):
    return hashlib.sha256(json.dumps(value,default=str,sort_keys=True,separators=(',',':')).encode()).hexdigest()


def _ipn_schema_objects(connection):
    return {(row[0],row[1]):' '.join(row[2].split()) for row in connection.execute(
        "SELECT type,name,sql FROM sqlite_master WHERE name LIKE 'nowpayments_%' AND sql IS NOT NULL")}


def validate_ipn_schema(connection):
    """Comparar DDL canónico sin modificar la conexión inspeccionada."""
    script=Path(__file__).with_name('db').joinpath('nowpayments_demo.sql').read_text(encoding='utf-8')
    with closing(sqlite3.connect(':memory:')) as reference:
        execute_migration(reference,script)
        expected=_ipn_schema_objects(reference)
    actual=_ipn_schema_objects(connection)
    if any(actual.get(key)!=value for key,value in expected.items()):
        raise SchemaCompatibilityError('Esquema NOWPayments DEMO incompatible.')


def prepare_ipn_schema(database):
    """Mismo esquema de inbox/cola; el llamador autoriza su base de ensayo."""
    script=Path(__file__).with_name('db').joinpath('nowpayments_demo.sql').read_text(encoding='utf-8')
    with database.connect() as connection:
        connection.execute('BEGIN IMMEDIATE')
        execute_migration(connection,script)
        validate_ipn_schema(connection)


def payment_context_matches(attempt, request, payment):
    return (attempt is not None and payment.order_id==attempt.id and payment.payment_id==request['payment_id']
            and payment.price_amount==attempt.amount.amount and payment.recipient==request['recipient']
            and str(token_units(payment.pay_amount))==request['amount_units'])


def persist_ipn(database, secret, body, signature, now):
    """Solo autenticación, contexto y commit del inbox/cola. Ningún efecto financiero."""
    data,digest=IpnVerifier(secret).verify(body,signature)
    payment=PaymentSnapshot.parse(data)
    from .payments import _attempt
    with database.connect() as connection:
        connection.execute('BEGIN IMMEDIATE')
        row=connection.execute('SELECT * FROM nowpayments_requests WHERE payment_id=?',(payment.payment_id,)).fetchone()
        if row is None:
            raise NowPaymentsError('unassigned_payment')
        if not connection.execute('SELECT 1 FROM nowpayments_queue WHERE attempt_id=?',(row['attempt_id'],)).fetchone():
            raise sqlite3.IntegrityError('missing_reconciliation_queue')
        attempt=_attempt(connection.execute('SELECT * FROM payment_attempts WHERE id=?',(row['attempt_id'],)).fetchone())
        if not payment_context_matches(attempt,row,payment):
            connection.execute("INSERT INTO nowpayments_audit(attempt_id,stage,reason,evidence_hash,created_at) VALUES(?,'ipn','ipn_context_conflict',?,?)",
                               (row['attempt_id'],digest,now))
            connection.execute("UPDATE nowpayments_requests SET state='review',state_reason='ipn_context_conflict' WHERE attempt_id=? AND state!='reconciled'",(row['attempt_id'],))
            return 'review'
        inserted=connection.execute('INSERT OR IGNORE INTO nowpayments_inbox(event_hash,attempt_id,provider_status,transaction_key,observed_amount,received_at) VALUES(?,?,?,?,?,?)',
            (digest,attempt.id,payment.status,payment.txid,str(payment.actually_paid) if payment.actually_paid is not None else None,now)).rowcount
        if inserted:
            changed=connection.execute("UPDATE nowpayments_queue SET generation=generation+1,next_check=? WHERE attempt_id=?",(now,attempt.id)).rowcount
            if changed!=1:
                raise sqlite3.IntegrityError('missing_reconciliation_queue')  # Rollback: nunca ACK de un evento sin cola.
            connection.execute("INSERT INTO nowpayments_audit(attempt_id,stage,reason,evidence_hash,created_at) VALUES(?,'ipn','ipn_accepted',?,?)",
                               (attempt.id,digest,now))
    return 'accepted' if inserted else 'duplicate'


def _amount(units):
    with localcontext() as context:
        context.prec=100
        return Decimal(units).scaleb(-18)


class _Fetched:
    def __init__(self, receipt):
        self.receipt=receipt

    async def transaction(self, txid):
        return self.receipt


class _CommitProof:
    def __init__(self, flow, token, receipt, proof_hash, terms):
        self.flow,self.token,self.receipt,self.proof_hash,self.terms=flow,token,receipt,proof_hash,terms

    async def verify(self, attempt, terms, *, notification=None):
        return self.receipt

    def validate_commit(self, connection, attempt, terms, receipt):
        row=connection.execute('SELECT * FROM nowpayments_queue WHERE attempt_id=?',(attempt.id,)).fetchone()
        request=connection.execute('SELECT * FROM nowpayments_requests WHERE attempt_id=?',(attempt.id,)).fetchone()
        proof=connection.execute("SELECT 1 FROM nowpayments_audit WHERE attempt_id=? AND reason='technical_confirmed' AND evidence_hash=?",
                                (attempt.id,self.proof_hash)).fetchone()
        return bool(terms==self.terms and receipt==self.receipt and row and request and proof and row['lease_token']==self.token and row['state']=='checking'
                    and row['lease_until']>self.flow.now() and request['state']=='created'
                    and request['quote_expires_at']>self.flow.now()
                    and self.flow._profit(attempt,request).allowed)


class DemoNowPaymentsFlow:
    def __init__(self, engine, client, blockchain, *, simulation_finance=False, confirmations=15):
        self.engine,self.client,self.blockchain=engine,client,blockchain
        self.attempts,self.database=engine.attempts,engine.attempts.database
        self.simulation_finance=simulation_finance
        if type(confirmations) is not int or confirmations<1:
            raise ValueError('Confirmaciones inválidas.')
        self.confirmations=confirmations
        self.wake=asyncio.Event()

    def authorize(self):
        self.engine._authorize()
        if not isinstance(self.client,PaymentCreationClient):
            raise FinancialOperationsDisabled('Se requiere cliente DEMO de creación desacoplado.')
        self.client.authorize()

    def now(self):
        return int(self.attempts.clock())

    def prepare_demo(self):
        self.authorize()
        prepare_ipn_schema(self.database)

    def _audit(self, connection, attempt_id, stage, reason, evidence_hash=None, elapsed_ms=0):
        connection.execute('INSERT INTO nowpayments_audit(attempt_id,stage,reason,evidence_hash,elapsed_ms,created_at) VALUES(?,?,?,?,?,?)',
            (attempt_id,stage,reason,evidence_hash,max(0,int(elapsed_ms)),self.now()))

    def _pause_remaining(self):
        with self.database.connect() as connection:
            row=connection.execute('SELECT paused_until FROM nowpayments_runtime WHERE id=1').fetchone()
            return max(0,row[0]-self.now()) if row else 0

    def _save_pause(self, error):
        if error.code=='rate_limited':
            with self.database.connect() as connection:
                connection.execute('INSERT INTO nowpayments_runtime(id,paused_until) VALUES(1,?) '
                    'ON CONFLICT(id) DO UPDATE SET paused_until=max(paused_until,excluded.paused_until)',(self.now()+max(1,error.retry_after),))

    def request(self, user_id, attempt_id):
        self.authorize()
        user_id_value(user_id)
        with self.database.connect() as connection:
            row=connection.execute('SELECT n.* FROM nowpayments_requests n JOIN payment_attempts a ON a.id=n.attempt_id '
                'WHERE n.attempt_id=? AND a.user_id=?',(attempt_id,user_id)).fetchone()
            return dict(row) if row else None

    def _profit(self, attempt, request, quote=None):
        from .nowpayments_pricing import ProfitAssessment
        data=json.loads(request['fees_json'])
        for key in ('percent','fixed_usd','processing_usd','settlement_usd','withdrawal_usd','usd_per_usdt'):
            data[key]=Decimal(data[key]) if data[key] is not None else None
        fees=FeeEvidence(**data)
        units=quote if quote is not None else _amount(request['amount_units'])
        with self.database.connect() as connection:
            item=connection.execute('SELECT * FROM checkout_items WHERE attempt_id=?',(attempt.id,)).fetchone()
        if attempt.purpose=='checkout':
            if item is None or item['currency']!='USD':
                return ProfitAssessment(False,'missing_frozen_product')
            with localcontext() as context:
                context.prec=100
                cost=Decimal(item['unit_cost'])*item['quantity']
            return evaluate_price(cost,attempt.amount.amount,fees,now=self.now(),
                minimum_usdt=_amount(request['minimum_units']),quoted_usdt=units)
        # La recarga tiene que cubrir el pasivo USD que se acreditaría, sin
        # aplicar a ese pasivo un recargo de producto ni asumir USD=USDT.
        from .wallet import usd_cents
        with self.database.connect() as connection:
            topup=connection.execute("SELECT 1 FROM wallet_operations WHERE id=? AND user_id=? AND kind='topup' AND status='pending' AND amount_cents=?",
                (attempt.context_key,attempt.user_id,usd_cents(attempt.amount.amount))).fetchone()
        if topup is None:
            return ProfitAssessment(False,'topup_unavailable')
        result=evaluate_price(Decimal('0'),attempt.amount.amount,fees,now=self.now(),
            minimum_usdt=_amount(request['minimum_units']),quoted_usdt=units)
        return ProfitAssessment(result.allowed and result.net_usd>=attempt.amount.amount,
            'topup_funded' if result.allowed and result.net_usd>=attempt.amount.amount else 'topup_costs_uncovered',
            result.required_usd,result.net_usd)

    async def create_request(self, user_id, attempt_id, fees):
        self.authorize()
        attempt=self.attempts.get(user_id,attempt_id)
        if attempt is None or attempt.method!='usdt_bep20' or attempt.status!='pending' or attempt.amount.currency!='USD':
            raise NowPaymentsError('attempt_unavailable')
        old=self.request(user_id,attempt_id)
        if old is not None:
            return old  # Creating/uncertain NO vuelven a emitir un POST.
        if not isinstance(fees,FeeEvidence):
            raise NowPaymentsError('unverified_costs')
        if self._pause_remaining():
            raise NowPaymentsError('rate_limited',retry_after=self._pause_remaining())
        try:
            if not await self.client.available():
                raise NowPaymentsError('currency_unavailable')
            minimum,quote=await self.client.minimum(),await self.client.estimate(attempt.amount.amount)
        except NowPaymentsError as error:
            self._save_pause(error)
            raise
        fee_json=json.dumps(asdict(fees),default=str,sort_keys=True)
        provisional={'fees_json':fee_json,'minimum_units':str(token_units(minimum))}
        if not self._profit(attempt,provisional,quote).allowed:
            raise NowPaymentsError('costs_or_minimum_not_authorized')
        with self.database.connect() as connection:
            connection.execute('BEGIN IMMEDIATE')
            self.attempts._expire(connection,user_id,attempt_id,self.now())
            status=connection.execute('SELECT status FROM payment_attempts WHERE id=?',(attempt_id,)).fetchone()[0]
            if status!='pending':
                raise NowPaymentsError('attempt_closed')
            if connection.execute('SELECT 1 FROM nowpayments_requests WHERE attempt_id=?',(attempt_id,)).fetchone():
                return self.request(user_id,attempt_id)
            connection.execute("INSERT INTO nowpayments_requests(attempt_id,state,minimum_units,fees_json,quote_expires_at) VALUES(?,'creating',?,?,?)",
                (attempt_id,str(token_units(minimum)),fee_json,min(attempt.expires_at,fees.expires_at,self.now()+300)))
            self._audit(connection,attempt_id,'creation','creation_reserved')
        try:
            payment=await self.client.create(attempt)
            if (payment.order_id!=attempt.id or payment.price_amount!=attempt.amount.amount
                    or payment.status!='waiting' or payment.pay_amount!=quote):
                raise NowPaymentsError('creation_mismatch')
            with self.database.connect() as connection:
                connection.execute('BEGIN IMMEDIATE')
                connection.execute("UPDATE nowpayments_requests SET state='created',payment_id=?,recipient=?,amount_units=?,state_reason='created',provider_status='waiting' WHERE attempt_id=? AND state='creating'",
                    (payment.payment_id,payment.recipient,str(token_units(payment.pay_amount)),attempt_id))
                connection.execute("INSERT INTO nowpayments_queue(attempt_id,state,next_check) VALUES(?,'pending',?)",(attempt_id,self.now()))
                self._audit(connection,attempt_id,'creation','created',_digest(asdict(payment)))
        except (NowPaymentsError,sqlite3.IntegrityError) as error:
            if isinstance(error,NowPaymentsError):
                self._save_pause(error)
            with self.database.connect() as connection:
                connection.execute("UPDATE nowpayments_requests SET state='uncertain',state_reason='creation_uncertain' WHERE attempt_id=? AND state='creating'",(attempt_id,))
                self._audit(connection,attempt_id,'creation','creation_uncertain')
        self.wake.set()
        return self.request(user_id,attempt_id)

    @staticmethod
    def _matches(attempt, request, payment):
        return payment_context_matches(attempt,request,payment)

    def ingest(self, body, signature):
        """Solo autenticación + inbox/cola atómicos. Sin API, compra o crédito."""
        self.authorize()
        return persist_ipn(self.database,self.client.config.ipn_secret,body,signature,self.now())

    def _claim(self, user_id, attempt_id):
        self.authorize()
        user_id_value(user_id)
        token=uuid.uuid4().hex
        with self.database.connect() as connection:
            connection.execute('BEGIN IMMEDIATE')
            owner=connection.execute('SELECT 1 FROM payment_attempts WHERE id=? AND user_id=?',(attempt_id,user_id)).fetchone()
            if owner is None:
                raise NowPaymentsError('attempt_unavailable')
            exhausted=connection.execute("SELECT 1 FROM nowpayments_queue WHERE attempt_id=? AND attempts>=20 "
                "AND (state='pending' OR (state='checking' AND lease_until<=?))",(attempt_id,self.now())).fetchone()
            if exhausted:
                connection.execute("UPDATE nowpayments_queue SET state='review',lease_token=NULL WHERE attempt_id=?",(attempt_id,))
                self._audit(connection,attempt_id,'verification','retry_limit')
                return None
            changed=connection.execute("UPDATE nowpayments_queue SET state='checking',lease_token=?,lease_until=?,attempts=attempts+1,claimed_generation=generation "
                "WHERE attempt_id=? AND attempts<20 AND ((state='pending' AND next_check<=?) OR (state='checking' AND lease_until<=?))",
                (token,self.now()+30,attempt_id,self.now(),self.now())).rowcount
            return token if changed else None

    def _finish(self, attempt_id, token, state, reason, *, delay=60, proof=None, elapsed_ms=0):
        with self.database.connect() as connection:
            connection.execute('BEGIN IMMEDIATE')
            row=connection.execute('SELECT * FROM nowpayments_queue WHERE attempt_id=? AND lease_token=? AND state=\'checking\'',(attempt_id,token)).fetchone()
            if row is None:
                return
            next_check=self.now()+(0 if row['generation']>row['claimed_generation'] else delay)
            connection.execute('UPDATE nowpayments_queue SET state=?,next_check=?,lease_token=NULL,lease_until=0 WHERE attempt_id=?',
                ('review' if state=='pending' and row['attempts']>=20 else state,next_check,attempt_id))
            self._audit(connection,attempt_id,'verification',reason,proof,elapsed_ms)

    async def check(self, user_id, attempt_id):
        token=self._claim(user_id,attempt_id)
        if token is None:
            return None
        start=time.perf_counter()
        request=self.request(user_id,attempt_id)
        attempt=self.attempts.get(user_id,attempt_id)
        try:
            if self._pause_remaining():
                self._finish(attempt_id,token,'pending','rate_limited',delay=self._pause_remaining())
                return attempt
            if attempt.status=='paid':
                self._finish(attempt_id,token,'done','already_reconciled')
                return attempt
            if request['state']!='created' or attempt.status not in ('pending','verifying'):
                self._finish(attempt_id,token,'review','closed_or_review')
                return attempt
            payment=await self.client.query(request['payment_id'])
            proof=_digest(asdict(payment))
            if not self._matches(attempt,request,payment):
                self._finish(attempt_id,token,'review','api_context_conflict',proof=proof)
                return attempt
            with self.database.connect() as connection:
                connection.execute('UPDATE nowpayments_requests SET provider_status=? WHERE attempt_id=? AND state=\'created\'',(payment.status,attempt_id))
                self._audit(connection,attempt_id,'api','status_'+payment.status,proof,(time.perf_counter()-start)*1000)
            if payment.status in ('waiting','confirming','confirmed','sending'):
                self._finish(attempt_id,token,'pending',payment.status,proof=proof)
                return attempt
            if (payment.status!='finished' or payment.actually_paid!=payment.pay_amount or not payment.txid
                    or payment.net_amount is None or payment.net_amount<=0):
                self._finish(attempt_id,token,'review','payment_not_authorized',proof=proof)
                return attempt
            if self.now()>=request['quote_expires_at'] or not self._profit(attempt,request).allowed:
                self._finish(attempt_id,token,'review','quote_or_profit_unverified',proof=proof)
                return attempt
            fees=json.loads(request['fees_json'])
            with localcontext() as context:
                context.prec=100
                received_usd=payment.net_amount*Decimal(fees['usd_per_usdt'])
                target=attempt.amount.amount if attempt.purpose=='topup' else self._profit_target(attempt)
                # En el fixture outcome_amount es neto del procesador: no volver
                # a descontar su porcentaje/procesamiento/liquidación. Solo costo
                # de retiro adicional, declarado aparte en la evidencia sintética.
                net_sufficient=received_usd-Decimal(fees['withdrawal_usd'])>=target
            if not net_sufficient:
                self._finish(attempt_id,token,'review','net_below_target',proof=proof)
                return attempt
            terms=SettlementTerms('usdt_bep20',payment.txid,'USDT','bsc:56',payment.recipient,
                                  USDT_BSC_CONTRACT,token_units(payment.pay_amount),18)
            chain_start=time.perf_counter()
            receipt=await self.blockchain.transaction(payment.txid)
            verifier=UsdtBep20Verifier(Bep20Config(USDT_BSC_CONTRACT,payment.recipient,18,self.confirmations,56),_Fetched(receipt))
            verified=await verifier.verify(attempt,terms)
            with self.database.connect() as connection:
                self._audit(connection,attempt_id,'blockchain','checked',proof,(time.perf_counter()-chain_start)*1000)
            if verified is None:
                self._finish(attempt_id,token,'pending','blockchain_pending',proof=proof)
                return attempt
            if not self.simulation_finance:
                self._finish(attempt_id,token,'review','simulation_finance_disabled',proof=proof)
                return attempt
            with self.database.connect() as connection:
                self._audit(connection,attempt_id,'verification','technical_confirmed',proof)
            adapter=_CommitProof(self,token,verified,proof,terms)
            # Misma máquina, mismas tablas/ledger, sin reemplazar otros adaptadores.
            reconciler=PaymentReconciliation(self.attempts,self.engine.wallet,{'usdt_bep20':adapter},
                actor_id=self.engine.actor_id,simulation=True)
            current=self.attempts.get(user_id,attempt_id)
            if current.status=='pending':
                reconciler.bind(user_id,attempt_id,terms)
            elif current.status!='verifying':
                self._finish(attempt_id,token,'review','closed_during_verification',proof=proof)
                return current
            result=await reconciler.reconcile(user_id,attempt_id)
            if result.status=='paid':
                with self.database.connect() as connection:
                    connection.execute("UPDATE nowpayments_requests SET state='reconciled',state_reason='simulation_reconciled' WHERE attempt_id=?",(attempt_id,))
                self._finish(attempt_id,token,'done','simulation_reconciled',proof=proof,elapsed_ms=(time.perf_counter()-start)*1000)
            else:
                self._finish(attempt_id,token,'review','commit_not_authorized',proof=proof)
            return result
        except NowPaymentsError as error:
            self._save_pause(error)
            self._finish(attempt_id,token,'pending',error.code,delay=max(60,error.retry_after))
        except (EvidenceRejected,sqlite3.IntegrityError,ValueError):
            self._finish(attempt_id,token,'review','evidence_conflict')
        except (OSError,TimeoutError,httpx.TransportError):
            self._finish(attempt_id,token,'pending','verification_unavailable')
        return self.attempts.get(user_id,attempt_id)

    def _profit_target(self, attempt):
        with self.database.connect() as connection:
            row=connection.execute('SELECT unit_cost,quantity FROM checkout_items WHERE attempt_id=?',(attempt.id,)).fetchone()
        with localcontext() as context:
            context.prec=100
            return Decimal(row['unit_cost'])*row['quantity']*Decimal('1.30')

    async def process_pending(self, *, limit=20, concurrency=2):
        self.authorize()
        if type(limit) is not int or not 1<=limit<=20 or type(concurrency) is not int or not 1<=concurrency<=4:
            raise ValueError('Límites de procesamiento inválidos.')
        with self.database.connect() as connection:
            rows=connection.execute("SELECT a.user_id,q.attempt_id FROM nowpayments_queue q JOIN payment_attempts a ON a.id=q.attempt_id "
                "WHERE (q.state='pending' AND q.next_check<=?) OR (q.state='checking' AND q.lease_until<=?) LIMIT ?",
                (self.now(),self.now(),limit)).fetchall()
        semaphore=asyncio.Semaphore(concurrency)
        async def run(row):
            async with semaphore:
                return await self.check(row['user_id'],row['attempt_id'])
        return await asyncio.gather(*(run(row) for row in rows))


class IpnApplication:
    """ASGI sin servidor/listen. Recibir no compra, concilia ni acredita."""
    def __init__(self, flow, *, response_timeout=2):
        self.flow=flow
        if not 0<response_timeout<=2.5:
            raise ValueError('Plazo IPN inválido.')
        self.response_timeout=response_timeout

    async def __call__(self, scope, receive, send):
        status=404
        if scope.get('type')!='http':
            return
        if scope.get('type')=='http' and scope.get('path')==IPN_PATH:
            status=405
            if scope.get('method')=='POST':
                headers=scope.get('headers',[])
                signatures=[value for key,value in headers if key.lower()==b'x-nowpayments-sig']
                types=[value for key,value in headers if key.lower()==b'content-type']
                status=415
                if len(types)==1 and types[0].split(b';')[0].strip().lower()==b'application/json':
                    status=400
                    body=bytearray()
                    try:
                        if len(signatures)!=1:
                            raise NowPaymentsError('unauthenticated_ipn')
                        signature=signatures[0].decode('ascii')
                        if len(signature)!=128 or any(char not in '0123456789abcdefABCDEF' for char in signature):
                            raise NowPaymentsError('unauthenticated_ipn')
                        encodings=[v for k,v in headers if k.lower()==b'content-encoding']
                        if encodings and encodings!=[b'identity']:
                            status=415
                            raise NowPaymentsError('unsupported_encoding')
                        lengths=[v for k,v in headers if k.lower()==b'content-length']
                        if lengths:
                            if len(lengths)!=1 or not lengths[0].isdigit() or len(lengths[0])>8:
                                raise NowPaymentsError('invalid_length')
                            if int(lengths[0])>MAX_BODY:
                                status=413
                                raise NowPaymentsError('invalid_body')
                        async with asyncio.timeout(self.response_timeout):
                            while True:
                                message=await receive()
                                if message.get('type')!='http.request':
                                    raise NowPaymentsError('invalid_http_body')
                                part=message.get('body',b'')
                                if not isinstance(part,bytes):
                                    raise NowPaymentsError('invalid_http_body')
                                body.extend(part)
                                if len(body)>MAX_BODY:
                                    status=413
                                    raise NowPaymentsError('invalid_body')
                                if not message.get('more_body',False):
                                    break
                            if lengths and len(body)!=int(lengths[0]):
                                raise NowPaymentsError('invalid_length')
                            status=503  # Timeout durante commit: no dar un ACK prematuro.
                            result=await asyncio.to_thread(self.flow.ingest,bytes(body),signature)
                            self.flow.wake.set()  # En el loop ASGI, después del commit del hilo.
                            logging.getLogger(__name__).debug('ipn_inbox_committed result=%s',result)
                        status=200
                    except (NowPaymentsError,UnicodeError):
                        if status==503:
                            status=400
                    except TimeoutError:
                        status=503 if status==503 else 408
                        logging.getLogger(__name__).warning('ipn_request_timeout status=%s',status)
                    except (sqlite3.Error,FinancialOperationsDisabled):
                        status=503  # No ACK antes del commit; permite reintento seguro del emisor.
                        logging.getLogger(__name__).warning('ipn_persistence_unavailable')
                    except Exception:
                        status=503
                        logging.getLogger(__name__).error('ipn_internal_error')  # Nunca cuerpo/traceback/secretos.
        await send({'type':'http.response.start','status':status,'headers':[(b'content-type',b'text/plain'),(b'cache-control',b'no-store')]})
        await send({'type':'http.response.body','body':b'OK' if status==200 else b'Not accepted'})
