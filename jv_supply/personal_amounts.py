"""Reservas USDT y observación por lote, sobre payment_attempts; jamás autorizan pagos.

No reciclar importes es deliberado: una transferencia tardía no puede pagar otro
pedido. La cotización USDT debe proceder del servidor; no se supone USD=USDT.
"""

import asyncio
from contextlib import nullcontext
from dataclasses import dataclass, field
from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR, localcontext
import hashlib
import re
import time

from .binance_personal import PersonalPayConfig, PersonalPayError, PersonalPayHistoryClient, _identity_state, personal_candidate_hash
from .personal_reconciliation import PersonalPayReconciler
from .wallet import IdempotencyConflict, user_id_value
from .money import Money


@dataclass(frozen=True)
class PersonalAmountPreview:
    """Solo presentación en memoria. No es un intento, reserva ni cotización."""
    id: str
    base_price: Money
    amount: Decimal
    status: str = 'pending'
    reference_submitted: bool = False

    @property
    def display_amount(self):
        return format(self.amount, '.6f')

    @property
    def can_confirm(self):
        return False

    @property
    def can_enqueue(self):
        return False


def personal_amount_preview(total, token, ordinal):
    """Ejemplo numérico sintético; no aplica tipo de cambio ni lee credenciales."""
    if (not isinstance(total, Money) or total.currency != 'USD' or total.amount <= 0
            or not isinstance(token, str) or not re.fullmatch(r'[a-f0-9]{16}', token)
            or type(ordinal) is not int or not 1 <= ordinal <= 2**63-1):
        raise ValueError('Vista previa inválida.')
    with localcontext() as context:
        context.prec = 60
        illustrative = total.rounded().amount + Decimal(ordinal).scaleb(-6)
    return PersonalAmountPreview('DEMO-'+token, total, illustrative)


def account_scope(uid):
    if not isinstance(uid, str) or not re.fullmatch(r'[1-9][0-9]{0,31}', uid):
        raise ValueError('UID personal inválido.')
    return hashlib.sha256(('binance-personal:' + uid).encode('ascii')).hexdigest()


@dataclass(frozen=True)
class UniqueAmount:
    attempt_id: str
    user_id: int = field(repr=False)
    account_scope: str = field(repr=False)
    amount_micros: int
    base_micros: int
    precision: int
    created_at: int
    expires_at: int
    state: str
    reason: str
    transaction_key: str | None = field(repr=False)
    reminder_state: str

    @property
    def amount(self):
        with localcontext() as context:
            context.prec = 50
            return Decimal(self.amount_micros).scaleb(-6)

    @property
    def display_amount(self):
        return format(self.amount, f'.{self.precision}f')

    @property
    def can_confirm(self):
        return False  # Atribución comercial y estado definitivo todavía no demostrados.

    @property
    def can_enqueue(self):
        return False


class PersonalAmountReservations:
    def __init__(self, attempts, *, clock=time.time):
        self.attempts, self.database, self.clock = attempts, attempts.database, clock

    @staticmethod
    def _get(connection, user_id, attempt_id):
        row = connection.execute('SELECT * FROM personal_pay_amounts WHERE attempt_id=? AND user_id=?',
                                 (attempt_id, user_id)).fetchone()
        return UniqueAmount(**dict(row)) if row else None

    def get(self, user_id, attempt_id):
        user_id_value(user_id)
        with self.database.connect() as connection:
            return self._get(connection, user_id, attempt_id)

    def status(self, user_id, attempt_id):
        user_id_value(user_id)
        with self.database.connect() as connection:
            row = connection.execute('SELECT * FROM personal_pay_state WHERE attempt_id=? AND user_id=?',
                                     (attempt_id, user_id)).fetchone()
            return dict(row) if row else None

    def reserve(self, user_id, attempt_id, base_usdt, scope, *, precision=6, max_extra=Decimal('0.01'), _connection=None):
        user_id_value(user_id)
        if (not isinstance(base_usdt, Decimal) or not base_usdt.is_finite() or base_usdt <= 0
                or base_usdt > Decimal('999999999999') or type(precision) is not int or not 1 <= precision <= 6
                or not isinstance(max_extra, Decimal) or not max_extra.is_finite() or not Decimal('0') <= max_extra <= Decimal('1')
                or not isinstance(scope, str) or not re.fullmatch(r'[a-f0-9]{64}', scope)):
            raise ValueError('Reserva USDT inválida.')
        with localcontext() as context:
            context.prec = 60
            base = int((base_usdt * 1_000_000).to_integral_value(rounding=ROUND_CEILING))
            step = 10 ** (6 - precision)
            first = ((base + step - 1) // step) * step
            ceiling = int(((base_usdt + max_extra) * 1_000_000).to_integral_value(rounding=ROUND_FLOOR))
        with (self.database.connect() if _connection is None else nullcontext(_connection)) as connection:
            if _connection is None:
                connection.execute('BEGIN IMMEDIATE')
            previous = self._get(connection, user_id, attempt_id)
            if previous:
                if (previous.base_micros, previous.account_scope, previous.precision) != (base, scope, precision):
                    raise IdempotencyConflict('Cotización personal ya reservada.')
                return previous
            attempt = connection.execute('SELECT * FROM payment_attempts WHERE id=? AND user_id=?', (attempt_id, user_id)).fetchone()
            if (attempt is None or attempt['status'] != 'pending' or attempt['method'] != 'binance_pay'
                    or attempt['purpose'] != 'checkout' or attempt['expires_at'] - attempt['created_at'] != 900
                    or not attempt['created_at'] <= int(self.clock()) < attempt['expires_at']):
                raise ValueError('Intento personal no disponible.')
            occupied = {row[0] for row in connection.execute(
                'SELECT amount_micros FROM personal_pay_amounts WHERE account_scope=? AND amount_micros BETWEEN ? AND ?',
                (scope, first, ceiling))}
            candidate = next((value for value in range(first, ceiling + 1, step) if value not in occupied), None)
            if candidate is None:
                raise ValueError('No quedan importes únicos en el margen autorizado.')
            connection.execute('INSERT INTO personal_pay_amounts(attempt_id,user_id,account_scope,amount_micros,base_micros,precision,created_at,expires_at) '
                               'VALUES(?,?,?,?,?,?,?,?)', (attempt_id, user_id, scope, candidate, base, precision, attempt['created_at'], attempt['expires_at']))
            connection.execute("INSERT INTO payment_events(attempt_id,previous_status,status,reason) VALUES(?,'pending','pending','personal_amount_reserved')", (attempt_id,))
            return self._get(connection, user_id, attempt_id)

    def create_checkout(self, user_id, total, item, quantity, key, *, base_usdt, scope, precision=6, _connection=None):
        """Intento, producto congelado y reserva en una misma transacción."""
        with (self.database.connect() if _connection is None else nullcontext(_connection)) as connection:
            if _connection is None:
                connection.execute('BEGIN IMMEDIATE')
            attempt = self.attempts.create_checkout(user_id, 'binance_pay', total, item, quantity, key, ttl=900, _connection=connection)
            reservation = self.reserve(user_id, attempt.id, base_usdt, scope, precision=precision, _connection=connection)
            return attempt, reservation

    def expire(self):
        now = int(self.clock())
        with self.database.connect() as connection:
            connection.execute('BEGIN IMMEDIATE')
            connection.execute("UPDATE payment_attempts SET status='expired' WHERE status IN ('pending','verifying') AND expires_at<=? "
                               'AND id IN (SELECT attempt_id FROM personal_pay_amounts)', (now,))
            connection.execute("UPDATE personal_pay_amounts SET state=(SELECT status FROM payment_attempts WHERE id=attempt_id),reason='attempt_closed' "
                               "WHERE state NOT IN ('expired','cancelled') AND attempt_id IN (SELECT id FROM payment_attempts WHERE status IN ('expired','cancelled'))")

    def claim_reminders(self):
        """A lo sumo un envío. Ante caída tras reclamar, no reenviar a ciegas."""
        now = int(self.clock())
        with self.database.connect() as connection:
            connection.execute('BEGIN IMMEDIATE')
            rows = connection.execute("SELECT a.attempt_id,a.user_id,a.expires_at FROM personal_pay_amounts a JOIN payment_attempts p ON p.id=a.attempt_id "
                                      "WHERE a.reminder_state='none' AND a.state='reserved' AND p.status='pending' AND a.created_at+600<=? AND a.expires_at>?",
                                      (now, now)).fetchall()
            for row in rows:
                connection.execute("UPDATE personal_pay_amounts SET reminder_state='claimed' WHERE attempt_id=? AND reminder_state='none'", (row[0],))
            return [tuple(row) for row in rows]


class PersonalAmountMonitor:
    """Una consulta para todos los pendientes. Lecturas y mensajes apagados por defecto."""
    def __init__(self, reservations, *, read_enabled=False, reminder_sender=None,
                 config_factory=PersonalPayConfig.from_environment, client_factory=PersonalPayHistoryClient, clock=time.time):
        self.reservations, self.database = reservations, reservations.database
        self.enabled, self.reminder_sender = read_enabled is True, reminder_sender
        self.config_factory, self.client_factory, self.clock = config_factory, client_factory, clock
        self.gate = PersonalPayReconciler(reservations.attempts, clock=clock)
        self._task = None

    def _eligible(self, scope):
        with self.database.connect() as connection:
            return connection.execute("SELECT 1 FROM personal_pay_amounts a JOIN payment_attempts p ON p.id=a.attempt_id "
                                      "WHERE a.account_scope=? AND ((p.status IN ('pending','verifying') AND a.expires_at>?) "
                                      "OR (p.status IN ('expired','cancelled') AND a.expires_at>?)) LIMIT 1",
                                      (scope, int(self.clock()), int(self.clock())-86400)).fetchone() is not None

    def _cache(self, scope, reason, failed=False):
        with self.database.connect() as connection:
            connection.execute('BEGIN IMMEDIATE')
            row = connection.execute('SELECT failure_count FROM personal_pay_monitor_cache WHERE account_scope=?', (scope,)).fetchone()
            count = min(12, (row[0] if row else 0) + 1) if failed else 0
            connection.execute('INSERT INTO personal_pay_monitor_cache VALUES(?,?,?,?) ON CONFLICT(account_scope) DO UPDATE SET '
                               'checked_at=excluded.checked_at,failure_count=excluded.failure_count,reason=excluded.reason',
                               (scope, int(self.clock()), count, reason))
            return min(3600, 300 * 2 ** max(0, count - 1)) if failed else 0

    def _checking(self, scope, *, finished=False):
        """Estado financiero existente; no duplicar la máquina en metadatos."""
        now = int(self.clock())
        with self.database.connect() as connection:
            connection.execute('BEGIN IMMEDIATE')
            if finished:
                connection.execute("UPDATE payment_attempts SET status='pending' WHERE status='verifying' AND expires_at>? "
                                   'AND id IN (SELECT attempt_id FROM personal_pay_amounts WHERE account_scope=?)', (now, scope))
            else:
                connection.execute("UPDATE payment_attempts SET status='verifying' WHERE status='pending' AND expires_at>? "
                                   'AND id IN (SELECT attempt_id FROM personal_pay_amounts WHERE account_scope=?)', (now, scope))

    @staticmethod
    def _candidate(connection, reservation, trade, scope, now):
        digest = personal_candidate_hash(trade, scope)
        previous = connection.execute('SELECT evidence_hash FROM personal_pay_candidate_evidence WHERE attempt_id=?', (reservation.attempt_id,)).fetchone()
        if previous:
            return previous[0] == digest
        connection.execute('INSERT INTO personal_pay_candidate_evidence VALUES(?,?,?,?,?,?)',
            (reservation.attempt_id, trade.transaction_id, digest, trade.timestamp_ms,
             'official_field' if trade.recipient_uid is not None else 'authenticated_context', int(now)))
        return True

    def _ambiguous_batch(self, scope):
        with self.database.connect() as connection:
            connection.execute('BEGIN IMMEDIATE')
            rows = connection.execute("SELECT a.attempt_id FROM personal_pay_amounts a JOIN payment_attempts p ON p.id=a.attempt_id "
                "WHERE a.account_scope=? AND p.status IN ('pending','verifying') AND a.expires_at>? "
                "AND (a.state!='review' OR a.reason!='ambiguous_history')", (scope, int(self.clock()))).fetchall()
            for row in rows:
                connection.execute("UPDATE personal_pay_amounts SET state='review',reason='ambiguous_history' WHERE attempt_id=?", (row[0],))
                connection.execute("INSERT INTO payment_events(attempt_id,previous_status,status,reason) SELECT id,status,status,'ambiguous_history' "
                                   'FROM payment_attempts WHERE id=?', (row[0],))

    def apply_history(self, scope, history, identity, uid):
        """Instantánea por lote + reserva canónica de transactionId; no recibo financiero."""
        if (account_scope(uid) != scope or _identity_state(history, uid, identity) != 'matched'):
            return 'authenticated_account_not_matched'
        if history.incomplete_records or history.potentially_truncated:
            return 'history_incomplete_or_truncated'
        if len({trade.transaction_id for trade in history.trades}) != len(history.trades):
            self._ambiguous_batch(scope)
            return 'ambiguous_history'
        now = self.clock()
        with self.database.connect() as connection:
            connection.execute('BEGIN IMMEDIATE')
            rows = connection.execute("SELECT a.* FROM personal_pay_amounts a JOIN payment_attempts p ON p.id=a.attempt_id "
                                      "WHERE a.account_scope=? AND ((a.state IN ('reserved','observed','review') AND p.status IN ('pending','verifying') AND a.expires_at>?) "
                                      "OR (a.state IN ('expired','cancelled') AND a.expires_at>?))",
                                      (scope, int(now), int(now)-86400)).fetchall()
            for row in rows:
                reservation = UniqueAmount(**dict(row))
                matches = [trade for trade in history.trades if trade.asset == 'USDT' and trade.amount == reservation.amount]
                # Incluso dos ingresos exactos no identifican inequívocamente la operación.
                if not matches:
                    continue
                reason, state, transaction = 'ambiguous_income', 'review', reservation.transaction_key
                closed = reservation.state in ('expired', 'cancelled')
                if closed:
                    state = reservation.state
                if len(matches) == 1:
                    trade = matches[0]
                    valid = (trade.order_type in ('C2C', 'PAY') and trade.amount > 0 and trade.payer_uid != uid
                             and trade.recipient_uid in (None, uid)
                             and trade.recipient_field_state not in ('uid_unusable', 'receiver_info_invalid')
                             and reservation.created_at * 1000 <= trade.timestamp_ms
                             and (closed or trade.timestamp_ms < reservation.expires_at * 1000)
                             and trade.timestamp_ms <= int(now * 1000))
                    used = connection.execute("SELECT 1 FROM payment_receipts WHERE method='binance_pay' AND transaction_key=? "
                                              'UNION ALL SELECT 1 FROM personal_pay_amounts WHERE transaction_key=? AND attempt_id!=?',
                                              (trade.transaction_id, trade.transaction_id, reservation.attempt_id)).fetchone()
                    if used:
                        reason = 'transaction_already_used'
                    elif not valid:
                        reason = 'income_fields_or_window_invalid'
                    elif transaction is not None and transaction != trade.transaction_id:
                        reason = 'ambiguous_income'
                    else:
                        state = reservation.state if closed else 'observed'
                        reason = 'late_income_requires_review' if closed else 'buyer_attribution_not_proven'
                        transaction = trade.transaction_id
                        previous = connection.execute('SELECT evidence_hash FROM personal_pay_candidate_evidence WHERE attempt_id=?', (reservation.attempt_id,)).fetchone()
                        if previous and previous[0] != personal_candidate_hash(trade, scope):
                            state, reason = (reservation.state if closed else 'review'), 'candidate_evidence_changed'
                if (reservation.state, reservation.reason, reservation.transaction_key) != (state, reason, transaction):
                    connection.execute('UPDATE personal_pay_amounts SET state=?,reason=?,transaction_key=? WHERE attempt_id=?',
                                       (state, reason, transaction, reservation.attempt_id))
                    connection.execute('INSERT INTO payment_events(attempt_id,previous_status,status,reason) SELECT id,status,status,? '
                                       'FROM payment_attempts WHERE id=?', (reason, reservation.attempt_id))
                if state == 'observed' or (closed and reason == 'late_income_requires_review'):
                    if not self._candidate(connection, reservation, matches[0], scope, now):
                        connection.execute("UPDATE personal_pay_amounts SET state=?,reason='candidate_evidence_changed' WHERE attempt_id=?",
                                           (reservation.state if closed else 'review', reservation.attempt_id))
        return 'observations_saved_no_confirmation'

    async def _remind(self):
        if self.reminder_sender is None:
            return
        for attempt_id, user_id, expires_at in await asyncio.to_thread(self.reservations.claim_reminders):
            state = 'uncertain'
            try:
                # El emisor autorizado vuelve a comprobar propietario/estado antes de enviar.
                sent = await self.reminder_sender(user_id, attempt_id, expires_at)
                state = 'sent' if sent else 'uncertain'
            except asyncio.CancelledError:
                raise
            except Exception:
                pass  # Sin excepciones de transportes ni identificadores en logs.
            finally:
                with self.database.connect() as connection:
                    connection.execute("UPDATE personal_pay_amounts SET reminder_state=? WHERE attempt_id=? AND reminder_state='claimed'", (state, attempt_id))

    async def tick(self):
        await asyncio.to_thread(self.reservations.expire)
        await self._remind()
        if not self.enabled:
            return 'read_disabled'
        try:
            config = self.config_factory()
            config.require_credentials()
            scope = account_scope(config.account_uid)
        except Exception:
            return 'personal_credentials_unavailable'
        if not await asyncio.to_thread(self._eligible, scope):
            return 'no_pending_orders'
        token = await asyncio.to_thread(self.gate._claim_gate, scope)
        if token is None:
            return 'account_read_cooldown'
        delay = 0
        try:
            await asyncio.to_thread(self._checking, scope)
            client = self.client_factory(config)
            async with asyncio.timeout(25):
                identity = await client.account_identity(authorized=True)
                if identity.uid != config.account_uid:
                    reason = 'authenticated_account_not_matched'
                else:
                    history = await client.history(authorized=True, days=1)
                    reason = await asyncio.to_thread(self.apply_history, scope, history, identity, config.account_uid)
            delay = await asyncio.to_thread(self._cache, scope, reason)
        except PersonalPayError as error:
            reason = 'personal_rate_limit' if error.code == 'rate_limit' else 'personal_read_failed'
            delay = max(error.retry_after or 0, await asyncio.to_thread(self._cache, scope, reason, True))
        except asyncio.CancelledError:
            await asyncio.shield(asyncio.to_thread(self._cache, scope, 'personal_read_interrupted', True))
            raise
        except Exception:
            reason = 'personal_read_failed'
            delay = await asyncio.to_thread(self._cache, scope, reason, True)
        finally:
            await asyncio.shield(asyncio.to_thread(self._checking, scope, finished=True))
            await asyncio.shield(asyncio.to_thread(self.reservations.expire))
            await asyncio.shield(asyncio.to_thread(self.gate._release_gate, scope, token, delay))
        return reason

    async def start(self):
        if self._task is None:
            self._task = asyncio.create_task(self._run())

    async def _run(self):
        while True:
            try:
                await self.tick()
            except asyncio.CancelledError:
                raise
            except Exception:
                pass  # La siguiente vuelta respeta el gate persistente, sin volcar datos.
            await asyncio.sleep(30)  # Mantenimiento local; el historial nunca más de cada 300 s.

    async def stop(self):
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None
