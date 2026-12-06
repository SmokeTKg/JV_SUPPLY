"""Coordinación persistente de lectura Pay, sin autorización de operaciones reales.

Reutiliza intentos/claims/recibos; el contrato actual no demuestra el vínculo entre
comprobante y transactionId. Por ello nunca emite recibos ni crea purchase_jobs.
"""

import asyncio
from dataclasses import dataclass, field
from decimal import Decimal, localcontext
import hashlib
import re
import time
import uuid

from .binance_personal import (PersonalPayConfig, PersonalPayError, PersonalPayHistoryClient,
    PersonalPayUsage, _check_trade_fields, _identity_state)
from .payment_verification import EvidenceRejected, SettlementTerms, VerifiedReceipt
from .payments import _attempt
from .wallet import user_id_value


@dataclass(frozen=True)
class PersonalPayReview:
    state: str = "pending_verification"
    reason: str = "receipt_equivalence_not_documented"
    income_observed: bool = False
    recipient_evidence: str = "unavailable"

    @property
    def can_confirm(self):
        return False

    @property
    def can_enqueue(self):
        return False


class PersonalPayReconciler:
    """Consulta por evento explícito; nunca polling. Desactivado por defecto.

    Un gate por UID persiste entre procesos/reinicios: mínimo cinco minutos entre
    lecturas Pay, incluso tras un error. Retry-After puede prolongar ese mínimo.
    """

    def __init__(self, attempts, *, read_enabled=False, config_factory=PersonalPayConfig.from_environment,
                 client_factory=PersonalPayHistoryClient, clock=time.time):
        self.attempts, self.database = attempts, attempts.database
        self.enabled = read_enabled is True
        self.config_factory, self.client_factory, self.clock = config_factory, client_factory, clock

    @staticmethod
    def _event(connection, attempt_id, reason):
        connection.execute("INSERT INTO payment_events(attempt_id,previous_status,status,reason) "
                           "SELECT id,status,status,? FROM payment_attempts WHERE id=?", (reason, attempt_id))

    def _prepare(self, user_id, attempt_id, retry):
        now = int(self.clock())
        with self.database.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute("SELECT * FROM payment_attempts WHERE id=? AND user_id=?", (attempt_id, user_id)).fetchone()
            attempt = _attempt(row)
            if (attempt is None or attempt.method != "binance_pay" or attempt.status not in ("pending", "verifying")
                    or not attempt.created_at <= now < attempt.expires_at):
                return PersonalPayReview("closed", "attempt_unavailable")
            claim = connection.execute("SELECT client_reference FROM payment_claims WHERE attempt_id=? AND user_id=?",
                                       (attempt_id, user_id)).fetchone()
            if claim is None:
                return PersonalPayReview(reason="claim_missing")
            previous = connection.execute("SELECT * FROM personal_pay_reviews WHERE attempt_id=? AND user_id=?",
                                          (attempt_id, user_id)).fetchone()
            used = connection.execute("SELECT 1 FROM payment_receipts r LEFT JOIN payment_claims c ON c.attempt_id=r.attempt_id "
                                      "WHERE r.method='binance_pay' AND (r.transaction_key=? OR c.client_reference=?) LIMIT 1",
                                      (claim[0], claim[0])).fetchone()
            digest = hashlib.sha256(claim[0].encode("ascii")).hexdigest()
            if used:
                connection.execute("INSERT INTO personal_pay_reviews VALUES(?,?,?,'reused','duplicate_transaction',?) "
                                   "ON CONFLICT(attempt_id) DO UPDATE SET state='reused',reason='duplicate_transaction',updated_at=excluded.updated_at",
                                   (attempt_id, user_id, digest, now))
                connection.execute("UPDATE payment_attempts SET status='failed' WHERE id=? AND user_id=? AND status='verifying'",
                                   (attempt_id, user_id))
                self._event(connection, attempt_id, "personal_reference_reused")
                return PersonalPayReview("reused", "duplicate_transaction")
            if previous and (not retry or previous["state"] == "reused"
                             or (previous["state"] == "verifying" and now < previous["updated_at"] + 60)):
                state = "pending_verification" if previous["state"] == "verifying" else previous["state"]
                return PersonalPayReview(state, previous["reason"])
            usage = PersonalPayUsage.read(connection, claim[0])
            if usage.claim_owners != frozenset(((user_id, attempt_id),)):
                state, reason = "ambiguous", "claim_missing_or_ambiguous"
            else:
                state, reason = "verifying", "personal_review_started"
            connection.execute("INSERT INTO personal_pay_reviews VALUES(?,?,?,?,?,?) ON CONFLICT(attempt_id) DO UPDATE SET "
                               "state=excluded.state,reason=excluded.reason,updated_at=excluded.updated_at",
                               (attempt_id, user_id, digest, state, reason, now))
            self._event(connection, attempt_id, reason)
            if state == "ambiguous":
                return PersonalPayReview(state, reason)
            return attempt, claim[0], usage

    def _claim_gate(self, scope):
        now, token = int(self.clock()), uuid.uuid4().hex
        with self.database.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute("SELECT * FROM personal_pay_read_gates WHERE account_scope=?", (scope,)).fetchone()
            if row and (row["next_allowed_at"] > now or row["lease_until"] > now):
                return None
            connection.execute("INSERT INTO personal_pay_read_gates VALUES(?,?,?,?) ON CONFLICT(account_scope) DO UPDATE SET "
                               "next_allowed_at=excluded.next_allowed_at,lease_until=excluded.lease_until,owner_token=excluded.owner_token",
                               (scope, now + 300, now + 60, token))
        return token

    def _release_gate(self, scope, token, retry_after=0):
        with self.database.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            connection.execute("UPDATE personal_pay_read_gates SET lease_until=0,owner_token=NULL,"
                               "next_allowed_at=max(next_allowed_at,?) WHERE account_scope=? AND owner_token=?",
                               (int(self.clock()) + retry_after, scope, token))

    def _finish(self, user_id, attempt_id, review):
        with self.database.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            current = connection.execute("SELECT status,expires_at FROM payment_attempts WHERE id=? AND user_id=?",
                                         (attempt_id, user_id)).fetchone()
            if current is None or current[0] not in ("pending", "verifying") or current[1] <= int(self.clock()):
                return PersonalPayReview("closed", "attempt_unavailable")
            previous = connection.execute("SELECT state,reason FROM personal_pay_reviews WHERE attempt_id=? AND user_id=?",
                                          (attempt_id, user_id)).fetchone()
            if previous is None:
                return PersonalPayReview(reason="review_unavailable")
            connection.execute("UPDATE personal_pay_reviews SET state=?,reason=?,updated_at=? WHERE attempt_id=? AND user_id=?",
                               (review.state, review.reason, int(self.clock()), attempt_id, user_id))
            if tuple(previous) != (review.state, review.reason):
                self._event(connection, attempt_id, review.reason)
        return review

    def _evaluate(self, attempt, reference, usage, history, identity, config):
        if _identity_state(history, config.account_uid, identity) != "matched":
            return PersonalPayReview(reason="authenticated_account_not_matched")
        if history.incomplete_records or history.potentially_truncated:
            return PersonalPayReview(reason="history_incomplete_or_truncated")
        if len({trade.transaction_id for trade in history.trades}) != len(history.trades):
            return PersonalPayReview("ambiguous", "ambiguous_transaction")
        matches = [trade for trade in history.trades if trade.transaction_id == reference]
        if not matches:
            return PersonalPayReview(reason="no_exact_reference_in_window")
        trade = matches[0]
        if trade.order_type not in ("C2C", "PAY") or trade.amount <= 0:
            return PersonalPayReview(reason="not_an_admitted_incoming_payment")
        if trade.payer_uid == config.account_uid:
            return PersonalPayReview(reason="not_an_admitted_incoming_payment")
        if not attempt.created_at * 1000 <= trade.timestamp_ms < attempt.expires_at * 1000 or trade.timestamp_ms > int(self.clock() * 1000):
            return PersonalPayReview(reason="transaction_outside_attempt")
        if trade.recipient_uid is not None and trade.recipient_uid != config.account_uid:
            return PersonalPayReview(reason="recipient_mismatch")
        if trade.recipient_field_state in ("uid_unusable", "receiver_info_invalid"):
            return PersonalPayReview(reason="contradictory_recipient_fields")
        evidence = "official_field" if trade.recipient_uid is not None else "authenticated_context"
        terms = usage.bound_terms
        if terms is None:
            return PersonalPayReview(reason="settlement_terms_missing", income_observed=True, recipient_evidence=evidence)
        if (terms.method != "binance_pay" or terms.reference != attempt.id or terms.network != "binance_pay"
                or terms.recipient != config.account_uid or terms.token_contract):
            return PersonalPayReview(reason="binding_mismatch")
        from decimal import Decimal, localcontext
        with localcontext() as context:
            context.prec = 100
            expected = Decimal(terms.amount_units).scaleb(-terms.decimals)
        try:
            _check_trade_fields(trade, expected, terms.asset, config.account_uid, attempt.created_at,
                                self.clock(), attempt.expires_at, recipient_by_context=True)
        except EvidenceRejected as error:
            return PersonalPayReview(reason=str(error))
        # Una igualdad literal no es equivalencia oficial del comprobante ni vincula al comprador.
        return PersonalPayReview(reason="receipt_equivalence_not_documented", income_observed=True, recipient_evidence=evidence)

    async def review(self, user_id, attempt_id, *, retry=False):
        user_id_value(user_id)
        if not isinstance(attempt_id, str) or not re.fullmatch(r"[a-f0-9]{32}", attempt_id):
            raise ValueError("Referencia interna inválida.")
        if not self.enabled:
            return PersonalPayReview(reason="read_disabled")
        prepared = await asyncio.to_thread(self._prepare, user_id, attempt_id, retry)
        if isinstance(prepared, PersonalPayReview):
            return prepared
        attempt, reference, usage = prepared
        try:
            config = self.config_factory()
            config.require_credentials()
            if not config.account_uid:
                raise PersonalPayError("invalid_account_uid")
        except Exception:
            return await asyncio.to_thread(self._finish, user_id, attempt_id, PersonalPayReview("api_error", "personal_credentials_unavailable"))
        scope = hashlib.sha256(("binance-personal:" + config.account_uid).encode("ascii")).hexdigest()
        token = await asyncio.to_thread(self._claim_gate, scope)
        if token is None:
            return await asyncio.to_thread(self._finish, user_id, attempt_id, PersonalPayReview(reason="account_read_cooldown"))
        delay = 0
        try:
            client = self.client_factory(config)
            # No consultar historial de una cuenta distinta del propietario configurado.
            async with asyncio.timeout(25):
                identity = await client.account_identity(authorized=True)
                if identity.uid != config.account_uid:
                    result = PersonalPayReview(reason="authenticated_account_not_matched")
                else:
                    history = await client.history(authorized=True, days=1)
                    result = self._evaluate(attempt, reference, usage, history, identity, config)
        except PersonalPayError as error:
            delay = error.retry_after or 0
            reason = "personal_rate_limit" if error.code == "rate_limit" else "personal_read_failed"
            result = PersonalPayReview("api_error", reason)
        except asyncio.CancelledError:
            await asyncio.shield(asyncio.to_thread(self._finish, user_id, attempt_id,
                                                  PersonalPayReview(reason="personal_read_interrupted")))
            raise
        except Exception:
            # Nunca registrar excepciones de transportes, cuerpos, claves o referencias.
            result = PersonalPayReview("api_error", "personal_read_failed")
        finally:
            await asyncio.shield(asyncio.to_thread(self._release_gate, scope, token, delay))
        return await asyncio.to_thread(self._finish, user_id, attempt_id, result)


@dataclass(frozen=True)
class PersonalSettlementAuthorization:
    """Evidencia INTERNA de fuente independiente. No son campos de la API Pay.

    Hoy solo la suministra un doble de prueba autorizado sobre SQLite temporal.
    Una fila del historial o una declaración del cliente nunca la construyen.
    """
    attempt_id: str = field(repr=False)
    buyer_id: int
    transaction_id: str = field(repr=False)
    account_uid: str = field(repr=False)
    asset: str
    amount_units: int
    decimals: int
    received_at_ms: int
    candidate_hash: str = field(repr=False)
    evidence_hash: str = field(repr=False)
    buyer_order_proven: bool = False
    finality_proven: bool = False
    send_precision_proven: bool = False


@dataclass(frozen=True)
class PersonalAuthorizedReceipt(VerifiedReceipt):
    attempt_id: str
    buyer_id: int
    candidate_hash: str


class PersonalAmountAuthorizationAdapter:
    """Puente hacia PaymentReconciliation, con garantías adicionales obligatorias."""
    method = 'binance_pay'

    def __init__(self, database, authorizer=None, *, simulation=False, clock=time.time):
        self.database, self.authorizer, self.simulation, self.clock = database, authorizer, simulation, clock

    def _snapshot(self, connection, attempt):
        now = int(self.clock())
        return connection.execute('SELECT a.*,e.evidence_hash AS candidate_hash,e.received_at_ms FROM personal_pay_amounts a '
            'JOIN personal_pay_candidate_evidence e ON e.attempt_id=a.attempt_id AND e.transaction_key=a.transaction_key '
            'JOIN personal_pay_monitor_cache c ON c.account_scope=a.account_scope '
            'JOIN personal_pay_read_gates g ON g.account_scope=a.account_scope '
            "WHERE a.attempt_id=? AND a.user_id=? AND a.state='observed' AND a.reason='buyer_attribution_not_proven' "
            "AND c.reason='observations_saved_no_confirmation' AND c.failure_count=0 "
            'AND c.checked_at>=e.checked_at AND c.checked_at BETWEEN ? AND ? AND g.owner_token IS NULL',
            (attempt.id, attempt.user_id, now-300, now)).fetchone()

    @staticmethod
    def _terms_match(row, attempt, terms):
        from .personal_amounts import account_scope
        with localcontext() as context:
            context.prec = 100
            expected = Decimal(row['amount_micros']).scaleb(-6)
            quoted = Decimal(terms.amount_units).scaleb(-terms.decimals)
        return (terms.method == 'binance_pay' and terms.asset == 'USDT' and terms.network == 'binance_pay'
                and terms.reference == attempt.id and not terms.token_contract and quoted == expected
                and account_scope(terms.recipient) == row['account_scope'])

    async def verify(self, attempt, terms, *, notification=None):
        import tempfile
        from pathlib import Path
        from .wallet import FinancialOperationsDisabled
        if self.simulation is not True or not self.database.path.resolve().is_relative_to(Path(tempfile.gettempdir()).resolve()):
            raise FinancialOperationsDisabled('La autorización personal comercial permanece bloqueada.')
        if self.authorizer is None or notification is not None:
            return None
        with self.database.connect() as connection:
            row = self._snapshot(connection, attempt)
        if row is None or not self._terms_match(row, attempt, terms):
            return None
        proof = await self.authorizer.verify(attempt, terms)
        if (not isinstance(proof, PersonalSettlementAuthorization)
                or proof.buyer_order_proven is not True or proof.finality_proven is not True or proof.send_precision_proven is not True
                or proof.attempt_id != attempt.id or type(proof.buyer_id) is not int or proof.buyer_id != attempt.user_id
                or proof.transaction_id != row['transaction_key'] or proof.account_uid != terms.recipient or proof.asset != 'USDT'
                or type(proof.amount_units) is not int or type(proof.decimals) is not int or not 0 <= proof.decimals <= 8
                or proof.amount_units <= 0 or type(proof.received_at_ms) is not int or proof.received_at_ms != row['received_at_ms']
                or proof.candidate_hash != row['candidate_hash'] or not isinstance(proof.evidence_hash, str)
                or not re.fullmatch(r'[a-f0-9]{64}', proof.evidence_hash)):
            return None
        with localcontext() as context:
            context.prec = 100
            if Decimal(proof.amount_units).scaleb(-proof.decimals) != Decimal(row['amount_micros']).scaleb(-6):
                return None
        return PersonalAuthorizedReceipt('binance_pay', proof.transaction_id, proof.evidence_hash,
                                          attempt.id, attempt.user_id, proof.candidate_hash)

    def validate_commit(self, connection, attempt, terms, receipt):
        row = self._snapshot(connection, attempt)
        return (isinstance(receipt, PersonalAuthorizedReceipt) and receipt.attempt_id == attempt.id
                and receipt.buyer_id == attempt.user_id and row is not None and self._terms_match(row, attempt, terms)
                and row['transaction_key'] == receipt.transaction_key and row['candidate_hash'] == receipt.candidate_hash)


class PersonalPayCheckoutCoordinator:
    """Conecta componentes existentes; ningún interruptor público habilita ventas.

    Producción conserva la vista ilustrativa. La conexión persistente completa se
    habilita únicamente inyectando motor/admin, cotización y transportes de prueba.
    """
    def __init__(self, reservations, monitor, *, engine=None, quote_source=None, account_uid=None,
                 authorizer=None, fulfillment=None, delivery=None, simulation=False):
        self.reservations, self.monitor = reservations, monitor
        self.engine, self.quote_source, self.account_uid = engine, quote_source, account_uid
        self.fulfillment, self.delivery, self.simulation = fulfillment, delivery, simulation
        self.enabled = simulation is True and engine is not None and quote_source is not None and account_uid is not None
        if self.enabled:
            engine.adapters['binance_pay'] = PersonalAmountAuthorizationAdapter(reservations.database, authorizer, simulation=True, clock=reservations.clock)

    def _authorize(self):
        from .wallet import FinancialOperationsDisabled
        if not self.enabled:
            raise FinancialOperationsDisabled('El checkout personal persistente requiere simulación autorizada; ventas reales bloqueadas.')
        self.engine._authorize()
        if self.engine.attempts.database.path.resolve() != self.reservations.database.path.resolve():
            raise ValueError('La conciliación debe utilizar la misma base.')

    def _open(self, user_id, total, item, quantity, key):
        from .personal_amounts import account_scope
        self._authorize()
        base = self.quote_source(total, item, quantity)
        with self.reservations.database.connect() as connection:
            connection.execute('BEGIN IMMEDIATE')
            attempt, reservation = self.reservations.create_checkout(user_id, total, item, quantity, key,
                base_usdt=base, scope=account_scope(self.account_uid), precision=6, _connection=connection)
            if attempt.status == 'pending':
                self.engine.bind(user_id, attempt.id, SettlementTerms('binance_pay', attempt.id, 'USDT', 'binance_pay',
                    self.account_uid, '', reservation.amount_micros, 6), _connection=connection)
            return attempt, reservation

    async def open(self, user_id, total, item, quantity, key):
        return await asyncio.to_thread(self._open, user_id, total, item, quantity, key)

    async def reconcile(self, user_id, attempt_id):
        self._authorize()
        status = await asyncio.to_thread(self.reservations.status, user_id, attempt_id)
        if status is None or status['state'] in ('AMBIGUOUS', 'EXPIRED', 'FAILED'):
            return status
        await self.engine.reconcile(user_id, attempt_id)
        return await asyncio.to_thread(self.reservations.status, user_id, attempt_id)

    async def run_once(self):
        """Un solo lote de lectura y luego prueba de autorización independiente."""
        self._authorize()
        await self.monitor.tick()
        with self.reservations.database.connect() as connection:
            pending = [tuple(row) for row in connection.execute(
                "SELECT s.user_id,s.attempt_id FROM personal_pay_state s JOIN personal_pay_amounts a ON a.attempt_id=s.attempt_id "
                "WHERE s.state IN ('PENDING','VERIFIED') AND a.state='observed' AND a.reason='buyer_attribution_not_proven'")]
        for user_id, attempt_id in pending:
            status = await self.reconcile(user_id, attempt_id)
            if status and status['state'] == 'VERIFIED':
                await self.fulfill(user_id, attempt_id)

    async def fulfill(self, user_id, attempt_id):
        self._authorize()
        status = await asyncio.to_thread(self.reservations.status, user_id, attempt_id)
        if status is None or status['state'] != 'VERIFIED' or self.fulfillment is None:
            return False
        await self.fulfillment.fulfill(user_id, attempt_id)
        return await self.delivery.deliver(user_id, attempt_id) if self.delivery is not None else False

    async def cancel(self, user_id, attempt_id):
        self._authorize()
        await asyncio.to_thread(self.reservations.attempts.cancel, user_id, attempt_id)
        await asyncio.to_thread(self.reservations.expire)
        return await asyncio.to_thread(self.reservations.status, user_id, attempt_id)
