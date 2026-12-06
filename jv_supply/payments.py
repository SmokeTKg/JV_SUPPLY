"""Intentos, estados y auditoria. Ningun boton constituye evidencia de pago."""

import time
import asyncio
import uuid
import re
import tempfile
from pathlib import Path
from contextlib import nullcontext
from dataclasses import dataclass, field
from decimal import Decimal, localcontext
from typing import Protocol
import httpx

from .money import Money
from .wallet import FinancialOperationsDisabled, IdempotencyConflict, user_id_value
from .payment_verification import (BinancePayVerifier, UsdtBep20Verifier, SettlementTerms,
                                   VerifiedReceipt, EvidenceRejected)


METHODS = {"binance_pay": "Binance Pay", "usdt_bep20": "USDT (BEP20)", "wallet": "Wallet", "telegram_stars": "Telegram Stars"}
TRANSITIONS = {"pending": frozenset(("verifying", "expired", "cancelled")),
               "verifying": frozenset(("pending", "paid", "failed", "expired", "cancelled")),
               "paid": frozenset(), "expired": frozenset(), "failed": frozenset(), "cancelled": frozenset()}


@dataclass(frozen=True)
class PaymentAttempt:
    id: str
    user_id: int
    method: str
    purpose: str
    context_key: str
    amount: Money
    status: str
    idempotency_key: str
    created_at: int
    expires_at: int
    external_reference: str | None = None


def _attempt(row):
    if row is None:
        return None
    values = dict(row)
    with localcontext() as context:
        context.prec = 40
        values["amount"] = Money(Decimal(values.pop("amount_minor")).scaleb(-values.pop("scale")), values.pop("currency"))
    return PaymentAttempt(**values)


class PaymentAttempts:
    def __init__(self, database, *, clock=time.time):
        self.database, self.clock = database, clock

    def create(self, user_id, method, amount, purpose, context_key, idempotency_key, *, ttl=600, _connection=None):
        user_id_value(user_id)
        if method not in METHODS or purpose not in ("checkout", "topup"):
            raise ValueError("Método o finalidad inválidos.")
        if not isinstance(amount, Money) or amount.amount <= 0:
            raise ValueError("Importe positivo requerido.")
        if purpose == "topup" and amount.currency != "USD":
            raise ValueError("La billetera utiliza USD; no se realizan conversiones.")
        if method == 'wallet' and (purpose != 'checkout' or amount.currency != 'USD'):
            raise ValueError('Wallet solo permite compras en USD.')
        if any(not isinstance(value, str) or not 1 <= len(value) <= 128 for value in (context_key, idempotency_key)):
            raise ValueError("Referencia interna inválida.")
        if type(ttl) is not int or not (1 <= ttl <= 600 or (ttl == 900 and method == 'binance_pay' and purpose == 'checkout')):
            raise ValueError("Vencimiento inválido.")
        scale = max(0, -amount.amount.as_tuple().exponent)
        with localcontext() as context:
            context.prec = 40
            minor = int(amount.amount.scaleb(scale))
        now = int(self.clock())
        with (self.database.connect() if _connection is None else nullcontext(_connection)) as connection:
            if _connection is None:
                connection.execute("BEGIN IMMEDIATE")
            old = _attempt(connection.execute(
                "SELECT * FROM payment_attempts WHERE user_id=? AND idempotency_key=?", (user_id, idempotency_key)).fetchone())
            if old:
                if (old.method, old.amount, old.purpose, old.context_key) != (method, amount, purpose, context_key):
                    raise IdempotencyConflict("La referencia ya corresponde a otro intento.")
                self._expire(connection, user_id, old.id, now)
                return _attempt(connection.execute("SELECT * FROM payment_attempts WHERE id=? AND user_id=?", (old.id, user_id)).fetchone())
            reference = uuid.uuid4().hex
            connection.execute("""INSERT INTO payment_attempts
                (id,user_id,method,purpose,context_key,amount_minor,scale,currency,idempotency_key,created_at,expires_at)
                VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                (reference, user_id, method, purpose, context_key, minor, scale, amount.currency, idempotency_key, now, now+ttl))
            return _attempt(connection.execute("SELECT * FROM payment_attempts WHERE id=? AND user_id=?", (reference, user_id)).fetchone())

    @staticmethod
    def _expire(connection, user_id, reference, now):
        connection.execute("UPDATE payment_attempts SET status='expired' WHERE id=? AND user_id=? AND status IN ('pending','verifying') AND expires_at<=?",
                           (reference, user_id, now))

    def get(self, user_id, reference):
        user_id_value(user_id)
        with self.database.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            self._expire(connection, user_id, reference, int(self.clock()))
            return _attempt(connection.execute("SELECT * FROM payment_attempts WHERE id=? AND user_id=?", (reference, user_id)).fetchone())

    def cancel(self, user_id, reference):
        user_id_value(user_id)
        with self.database.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            self._expire(connection, user_id, reference, int(self.clock()))
            connection.execute("UPDATE payment_attempts SET status='cancelled' WHERE id=? AND user_id=? AND status IN ('pending','verifying')", (reference, user_id))
            return _attempt(connection.execute("SELECT * FROM payment_attempts WHERE id=? AND user_id=?", (reference, user_id)).fetchone())

    def events(self, user_id, reference):
        user_id_value(user_id)
        with self.database.connect() as connection:
            return tuple(dict(row) for row in connection.execute(
                "SELECT e.* FROM payment_events e JOIN payment_attempts p ON p.id=e.attempt_id "
                "WHERE p.user_id=? AND p.id=? ORDER BY e.id", (user_id, reference)))

    def request_topup(self, wallet, user_id, method, amount, token, *, minimum=Decimal('1.00'), maximum=Decimal('500.00')):
        """Solicitud e intento del mismo propietario en una sola transaccion."""
        if wallet.database.path.resolve() != self.database.path.resolve():
            raise ValueError("La recarga debe utilizar la misma base.")
        with self.database.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            operation = wallet.request_topup(user_id, amount, "topup:"+token, minimum=minimum, maximum=maximum, _connection=connection)
            attempt = self.create(user_id, method, Money(amount, "USD"), "topup", operation["id"],
                                  "topup-method:"+operation["id"]+":"+method, _connection=connection)
            return operation, attempt

    def topup_attempt(self, user_id, operation_id):
        user_id_value(user_id)
        with self.database.connect() as connection:
            row = connection.execute("SELECT id FROM payment_attempts WHERE user_id=? AND purpose='topup' AND context_key=? "
                                     "ORDER BY CASE status WHEN 'paid' THEN 0 WHEN 'verifying' THEN 1 WHEN 'pending' THEN 2 ELSE 3 END, "
                                     "created_at DESC,id DESC LIMIT 1", (user_id, operation_id)).fetchone()
        return self.get(user_id, row[0]) if row else None

    def create_checkout(self, user_id, method, amount, item, quantity, key, *, ttl=600, _connection=None):
        """Congela el producto/cantidad de la confirmacion en el intento existente."""
        if (type(quantity) is not int or not 1 <= quantity <= 2**63-1 or item.product.market_current is not True
                or item.product.stock is None or item.product.stock < quantity):
            raise ValueError('Cantidad sin stock verificado.')
        unit = item.sale_price.rounded()
        with localcontext() as context:
            context.prec = 40
            if amount != Money(unit.amount*quantity, unit.currency).rounded():
                raise ValueError('El total no coincide con la confirmacion.')
        with (self.database.connect() if _connection is None else nullcontext(_connection)) as connection:
            if _connection is None:
                connection.execute('BEGIN IMMEDIATE')
            attempt = self.create(user_id, method, amount, 'checkout', item.key, key, ttl=ttl, _connection=connection)
            values = (attempt.id, item.key, item.provider_id, item.product.external_id, item.product.name, quantity,
                      str(unit.amount), str(item.product.cost.amount), unit.currency, item.product.product_type)
            previous = connection.execute('SELECT * FROM checkout_items WHERE attempt_id=?', (attempt.id,)).fetchone()
            if previous:
                if tuple(previous) != values:
                    raise IdempotencyConflict('La confirmacion ya pertenece a otra compra.')
            else:
                connection.execute('INSERT INTO checkout_items VALUES(?,?,?,?,?,?,?,?,?,?)', values)
            return attempt

    def submit_client_reference(self, user_id, reference, client_reference):
        """Dato no verificado del cliente. Nunca crea recibos, pagos o creditos."""
        user_id_value(user_id)
        value = client_reference.strip() if isinstance(client_reference, str) else ''
        if not re.fullmatch(r'[A-Za-z0-9_-]{1,128}', value):
            raise ValueError('ID de pago invalido. Usa entre 1 y 128 letras, numeros, guiones o guiones bajos.')
        now = int(self.clock())
        with self.database.connect() as connection:
            connection.execute('BEGIN IMMEDIATE')
            self._expire(connection, user_id, reference, now)
            attempt = _attempt(connection.execute('SELECT * FROM payment_attempts WHERE id=? AND user_id=?', (reference, user_id)).fetchone())
            if attempt is None or attempt.method != 'binance_pay' or attempt.status not in ('pending','verifying'):
                return None
            previous = connection.execute('SELECT * FROM payment_claims WHERE attempt_id=? AND user_id=?', (reference, user_id)).fetchone()
            if previous:
                if previous['client_reference'] != value:
                    raise IdempotencyConflict('El intento ya tiene un ID registrado para revision.')
                return dict(previous)
            connection.execute('INSERT INTO payment_claims VALUES(?,?,?,?)', (reference, user_id, value, now))
            connection.execute("INSERT INTO payment_events(attempt_id,previous_status,status,reason) VALUES(?,?,?,'client_reference_received')",
                               (reference, attempt.status, attempt.status))
            if attempt.status == 'pending':
                connection.execute("UPDATE payment_attempts SET status='verifying' WHERE id=? AND user_id=?", (reference, user_id))
                connection.execute("INSERT INTO payment_events(attempt_id,previous_status,status,reason) VALUES(?,'verifying','verifying','automatic_verification_blocked')", (reference,))
            return dict(connection.execute('SELECT * FROM payment_claims WHERE attempt_id=?', (reference,)).fetchone())

    def settlement_terms(self, user_id, reference):
        user_id_value(user_id)
        with self.database.connect() as connection:
            row = connection.execute('SELECT b.* FROM payment_bindings b JOIN payment_attempts p ON p.id=b.attempt_id '
                                     'WHERE p.user_id=? AND p.id=?', (user_id, reference)).fetchone()
        if row is None:
            return None
        values = dict(row)
        values.pop('attempt_id')
        values['amount_units'] = int(values['amount_units'])
        return SettlementTerms(**values)


class PaymentVerifier(Protocol):
    """Futura verificación del servidor con referencia oficial, nunca una captura del cliente."""
    async def verify(self, attempt: PaymentAttempt, terms, *, notification=None) -> "VerifiedReceipt | None": ...


class PaymentReconciliation:
    """Coordinador interno: simulacion aislada o gateway autenticado explicito.

    Ningun handler Telegram lo instancia ni acepta evidencia o asignaciones del cliente.
    Recibo, pago y job comparten BEGIN IMMEDIATE. El gateway solo paga pedidos;
    no utiliza Wallet ni habilita compras/entregas de proveedores.
    """

    def __init__(self, attempts, wallet, adapters=None, *, actor_id=None, simulation=False, gateway=None):
        self.attempts, self.wallet = attempts, wallet
        self.adapters, self.actor_id, self.simulation = adapters or {}, actor_id, simulation
        self.gateway = gateway

    def _authorize(self):
        from .security import require_admin
        if self.gateway is not None:
            from .nowpayments_polling import NowPaymentsPolling
            if (type(self.gateway) is not NowPaymentsPolling or self.simulation is not False
                    or self.attempts is not self.gateway.attempts or self.actor_id!=self.gateway.actor_id or self.wallet is not None):
                raise FinancialOperationsDisabled('Gateway financiero incompatible.')
            self.gateway.authorize_settlement()
            return
        if (self.simulation is not True
                or not self.attempts.database.path.resolve().is_relative_to(Path(tempfile.gettempdir()).resolve())
                or self.wallet.database.path.resolve() != self.attempts.database.path.resolve()):
            raise FinancialOperationsDisabled('La conciliacion y acreditacion reales estan desactivadas.')
        user_id_value(self.actor_id)
        require_admin(self.actor_id, self.wallet.admin_ids)

    @staticmethod
    def _event(connection, attempt, reason):
        status = connection.execute('SELECT status FROM payment_attempts WHERE id=?', (attempt.id,)).fetchone()[0]
        connection.execute('INSERT INTO payment_events(attempt_id,previous_status,status,reason) VALUES(?,?,?,?)',
                           (attempt.id, status, status, reason))

    def bind(self, user_id, reference, terms, *, _connection=None):
        self._authorize()
        user_id_value(user_id)
        if not isinstance(terms, SettlementTerms):
            raise ValueError('Condiciones de liquidacion requeridas.')
        with (self.attempts.database.connect() if _connection is None else nullcontext(_connection)) as connection:
            if _connection is None:
                connection.execute('BEGIN IMMEDIATE')
            self.attempts._expire(connection, user_id, reference, int(self.attempts.clock()))
            attempt = _attempt(connection.execute('SELECT * FROM payment_attempts WHERE id=? AND user_id=?', (reference, user_id)).fetchone())
            if attempt is None or attempt.status != 'pending' or attempt.method != terms.method:
                raise ValueError('Intento no disponible para asociacion.')
            reserved = connection.execute('SELECT amount_micros,account_scope FROM personal_pay_amounts WHERE attempt_id=?', (reference,)).fetchone()
            if reserved is not None:
                from .personal_amounts import account_scope
                with localcontext() as context:
                    context.prec = 100
                    quoted = Decimal(terms.amount_units).scaleb(-terms.decimals)
                    expected = Decimal(reserved[0]).scaleb(-6)
                if (terms.method != 'binance_pay' or terms.asset != 'USDT' or terms.network != 'binance_pay'
                        or terms.reference != reference or terms.token_contract or quoted != expected
                        or account_scope(terms.recipient) != reserved[1]):
                    raise ValueError('La liquidación no coincide con el importe personal reservado.')
            values = (reference, terms.method, terms.reference, terms.asset, terms.network, terms.recipient,
                      terms.token_contract, str(terms.amount_units), terms.decimals)
            previous = connection.execute('SELECT * FROM payment_bindings WHERE attempt_id=?', (reference,)).fetchone()
            if previous:
                if tuple(previous) != values:
                    raise IdempotencyConflict('El intento ya tiene otra asociacion.')
                return
            connection.execute('INSERT INTO payment_bindings VALUES(?,?,?,?,?,?,?,?,?)', values)
            self._event(connection, attempt, 'settlement_bound')

    def _resolve(self, user_id, reference, status, reason):
        with self.attempts.database.connect() as connection:
            connection.execute('BEGIN IMMEDIATE')
            self.attempts._expire(connection, user_id, reference, int(self.attempts.clock()))
            attempt = _attempt(connection.execute('SELECT * FROM payment_attempts WHERE id=? AND user_id=?', (reference, user_id)).fetchone())
            if attempt and attempt.status == 'verifying':
                connection.execute('UPDATE payment_attempts SET status=? WHERE id=?', (status, reference))
                self._event(connection, _attempt(connection.execute('SELECT * FROM payment_attempts WHERE id=?', (reference,)).fetchone()), reason)
        return self.attempts.get(user_id, reference)


    async def reconcile(self, user_id, reference, *, notification=None):
        self._authorize()
        user_id_value(user_id)
        attempt = self.attempts.get(user_id, reference)
        if self.gateway is not None and (attempt is None or attempt.method!='usdt_bep20' or attempt.purpose!='checkout'):
            raise FinancialOperationsDisabled('El gateway no acredita Wallet ni autoriza otros metodos.')
        if attempt is None or attempt.status in ('paid', 'expired', 'failed', 'cancelled'):
            return attempt
        with self.attempts.database.connect() as connection:
            connection.execute('BEGIN IMMEDIATE')
            current = _attempt(connection.execute('SELECT * FROM payment_attempts WHERE id=? AND user_id=?', (reference, user_id)).fetchone())
            if current.status not in ('pending', 'verifying'):
                return current
            row = connection.execute('SELECT * FROM payment_bindings WHERE attempt_id=?', (reference,)).fetchone()
            if row is None:
                raise ValueError('No existe asociacion autorizada de liquidacion.')
            values = dict(row)
            values.pop('attempt_id')
            values['amount_units'] = int(values['amount_units'])
            terms = SettlementTerms(**values)
            if current.status == 'pending':
                connection.execute("UPDATE payment_attempts SET status='verifying' WHERE id=?", (reference,))
        adapter = self.adapters.get(attempt.method)
        try:
            if adapter is None:
                raise FinancialOperationsDisabled('Adaptador no configurado.')
            receipt = await adapter.verify(attempt, terms, notification=notification)
        except EvidenceRejected as error:
            status = 'pending' if str(error) in ('unverifiable_notification','wallet_insufficient') else 'failed'
            return self._resolve(user_id, reference, status, 'verification_rejected')
        except (OSError, TimeoutError, httpx.TransportError):
            return self._resolve(user_id, reference, 'pending', 'connection_error')
        except Exception:
            self._resolve(user_id, reference, 'pending', 'verification_unavailable')
            raise
        if receipt is None:
            return self._resolve(user_id, reference, 'pending', 'awaiting_confirmation')
        if not isinstance(receipt, VerifiedReceipt) or receipt.method != attempt.method:
            return self._resolve(user_id, reference, 'failed', 'receipt_mismatch')
        with self.attempts.database.connect() as connection:
            connection.execute('BEGIN IMMEDIATE')
            self.attempts._expire(connection, user_id, reference, int(self.attempts.clock()))
            current = _attempt(connection.execute('SELECT * FROM payment_attempts WHERE id=? AND user_id=?', (reference, user_id)).fetchone())
            if current.status != 'verifying':
                return current
            validate_commit = getattr(type(adapter), 'validate_commit', None)
            if callable(validate_commit) and validate_commit(adapter, connection, current, terms, receipt) is not True:
                connection.execute("UPDATE payment_attempts SET status='pending' WHERE id=?", (reference,))
                self._event(connection, current, 'personal_authorization_stale')
                return _attempt(connection.execute('SELECT * FROM payment_attempts WHERE id=?', (reference,)).fetchone())
            duplicate = connection.execute('SELECT attempt_id FROM payment_receipts WHERE method=? AND transaction_key=?',
                                           (receipt.method, receipt.transaction_key)).fetchone()
            if duplicate is None and receipt.method == 'binance_pay':
                duplicate = connection.execute('SELECT attempt_id FROM personal_pay_amounts WHERE transaction_key=? AND attempt_id!=?',
                                               (receipt.transaction_key, reference)).fetchone()
            credited = connection.execute('SELECT attempt_id FROM payment_credits WHERE topup_id=?', (current.context_key,)).fetchone()
            if duplicate or (current.purpose == 'topup' and credited):
                connection.execute("UPDATE payment_attempts SET status='failed' WHERE id=?", (reference,))
                self._event(connection, current, 'duplicate_settlement')
            else:
                wallet_debit = None
                source='simulation'
                verified_at=int(self.attempts.clock())
                if self.gateway is not None:
                    # La prueba se valida otra vez dentro del mismo BEGIN IMMEDIATE.
                    # No aceptar adaptadores genericos ni notificaciones del cliente.
                    from .nowpayments_polling import _GatewayProof
                    if type(adapter) is not _GatewayProof or adapter.gateway is not self.gateway:
                        raise FinancialOperationsDisabled('Evidencia de gateway requerida.')
                    adapter.commit(connection,current,receipt,verified_at=verified_at)
                    source=self.gateway.receipt_source
                if current.method == 'wallet':
                    try:
                        wallet_debit = self.wallet._debit_verified_purchase(connection, current, self.actor_id)
                    except EvidenceRejected:
                        connection.execute("UPDATE payment_attempts SET status='pending' WHERE id=?", (reference,))
                        self._event(connection, current, 'wallet_insufficient')
                        return _attempt(connection.execute('SELECT * FROM payment_attempts WHERE id=?', (reference,)).fetchone())
                connection.execute('INSERT INTO payment_receipts VALUES(?,?,?,?,?,?,?)',
                    (reference, receipt.method, receipt.transaction_key, receipt.evidence_hash, verified_at, self.actor_id, source))
                connection.execute("UPDATE payment_attempts SET status='paid' WHERE id=?", (reference,))
                if current.purpose == 'topup':
                    # Solo simulacion autorizada; reutiliza wallet_movements y wallet_operations.
                    self.wallet._credit_verified_topup(connection, current, self.actor_id)
                if wallet_debit is not None:
                    connection.execute('INSERT INTO wallet_payment_links VALUES(?,?)', (current.id, wallet_debit['id']))
        return self.attempts.get(user_id, reference)


# Extension opcional: instalacion explicita tras respaldo. Nunca en el arranque.
MANUAL_BINANCE_SQL = """
CREATE TABLE IF NOT EXISTS manual_binance_scope (
 id INTEGER PRIMARY KEY CHECK(id=1), receiver TEXT NOT NULL,
 origin TEXT NOT NULL CHECK(origin IN ('live','test'))
);
CREATE TABLE IF NOT EXISTS manual_binance_admins (user_id INTEGER PRIMARY KEY REFERENCES users(telegram_id));
CREATE TABLE IF NOT EXISTS manual_binance_orders (
 attempt_id TEXT PRIMARY KEY REFERENCES payment_attempts(id), receiver TEXT NOT NULL,
 usdt_units TEXT NOT NULL CHECK(usdt_units NOT GLOB '*[^0-9]*' AND substr(usdt_units,1,1) BETWEEN '1' AND '9'),
 usd_per_usdt TEXT NOT NULL, rate_hash TEXT NOT NULL CHECK(length(rate_hash)=64),
 rate_time INTEGER NOT NULL, rate_source TEXT NOT NULL CHECK(rate_source='kraken:USDT/USD:bid'),
 state TEXT NOT NULL CHECK(state IN ('awaiting_proof','submitted','approved','rejected')),
 photo_id TEXT, photo_unique TEXT UNIQUE, photo_message INTEGER,
 transaction_key TEXT UNIQUE, verified_units TEXT, reviewed_by INTEGER REFERENCES manual_binance_admins(user_id)
);
CREATE TABLE IF NOT EXISTS manual_binance_notices (
 attempt_id TEXT NOT NULL REFERENCES manual_binance_orders(attempt_id), admin_id INTEGER NOT NULL REFERENCES manual_binance_admins(user_id),
 state TEXT NOT NULL CHECK(state IN ('sending','sent','uncertain')), message_id INTEGER,
 PRIMARY KEY(attempt_id,admin_id)
);
CREATE TABLE IF NOT EXISTS manual_binance_prompts (
 attempt_id TEXT NOT NULL REFERENCES manual_binance_orders(attempt_id), admin_id INTEGER NOT NULL REFERENCES manual_binance_admins(user_id),
 kind TEXT NOT NULL CHECK(kind IN ('confirm','credentials')), message_id INTEGER,
 state TEXT NOT NULL CHECK(state IN ('sending','ready','done','uncertain')),
 PRIMARY KEY(attempt_id,admin_id,kind), UNIQUE(admin_id,message_id)
);
CREATE TABLE IF NOT EXISTS manual_binance_uploads (
 attempt_id TEXT PRIMARY KEY REFERENCES manual_binance_orders(attempt_id),
 user_id INTEGER NOT NULL REFERENCES users(telegram_id), message_id INTEGER,
 state TEXT NOT NULL CHECK(state IN ('sending','ready','uncertain')), UNIQUE(user_id,message_id)
);
CREATE TRIGGER IF NOT EXISTS manual_binance_scope_fixed BEFORE UPDATE ON manual_binance_scope
BEGIN SELECT RAISE(ABORT,'Preserve manual Binance scope'); END;
CREATE TRIGGER IF NOT EXISTS manual_binance_scope_keep BEFORE DELETE ON manual_binance_scope
BEGIN SELECT RAISE(ABORT,'Preserve manual Binance scope'); END;
CREATE TRIGGER IF NOT EXISTS manual_binance_order_initial BEFORE INSERT ON manual_binance_orders
WHEN NEW.state!='awaiting_proof' OR NEW.photo_id IS NOT NULL OR NEW.transaction_key IS NOT NULL OR NEW.reviewed_by IS NOT NULL
 OR NEW.receiver!=(SELECT receiver FROM manual_binance_scope WHERE id=1)
 OR NOT EXISTS(SELECT 1 FROM payment_attempts a JOIN checkout_items i ON i.attempt_id=a.id
 WHERE a.id=NEW.attempt_id AND a.method='binance_pay' AND a.purpose='checkout' AND a.status='pending' AND a.currency='USD')
BEGIN SELECT RAISE(ABORT,'Manual checkout owner mismatch'); END;
CREATE TRIGGER IF NOT EXISTS manual_binance_order_fixed BEFORE UPDATE ON manual_binance_orders
WHEN NEW.attempt_id!=OLD.attempt_id OR NEW.receiver!=OLD.receiver OR NEW.usdt_units!=OLD.usdt_units
 OR NEW.usd_per_usdt!=OLD.usd_per_usdt OR NEW.rate_hash!=OLD.rate_hash OR NEW.rate_time!=OLD.rate_time OR NEW.rate_source!=OLD.rate_source
 OR (OLD.photo_id IS NOT NULL AND (NEW.photo_id IS NOT OLD.photo_id OR NEW.photo_unique IS NOT OLD.photo_unique OR NEW.photo_message IS NOT OLD.photo_message))
 OR NOT ((OLD.state='awaiting_proof' AND NEW.state='submitted' AND NEW.photo_id IS NOT NULL)
   OR (OLD.state='submitted' AND NEW.state IN ('approved','rejected')))
BEGIN SELECT RAISE(ABORT,'Preserve manual proof and quote'); END;
CREATE TRIGGER IF NOT EXISTS manual_binance_order_keep BEFORE DELETE ON manual_binance_orders
BEGIN SELECT RAISE(ABORT,'Preserve manual payment history'); END;
CREATE TRIGGER IF NOT EXISTS manual_binance_receipt_proof BEFORE INSERT ON payment_receipts
WHEN NEW.source IN ('binance_manual','binance_manual_test') AND NOT EXISTS(
 SELECT 1 FROM manual_binance_orders m JOIN manual_binance_scope s ON s.id=1
 JOIN payment_attempts a ON a.id=m.attempt_id JOIN payment_bindings b ON b.attempt_id=a.id
 JOIN manual_binance_admins d ON d.user_id=m.reviewed_by
 WHERE m.attempt_id=NEW.attempt_id AND m.state='approved' AND m.photo_id IS NOT NULL
 AND m.transaction_key=NEW.transaction_key AND m.reviewed_by=NEW.verified_by AND m.verified_units=m.usdt_units
 AND NEW.source=CASE s.origin WHEN 'live' THEN 'binance_manual' ELSE 'binance_manual_test' END
 AND a.method='binance_pay' AND a.purpose='checkout' AND a.status='verifying' AND NEW.method=a.method
 AND b.reference=a.id AND b.network='binance_pay' AND b.asset='USDT' AND b.decimals=8
 AND b.recipient=m.receiver AND b.amount_units=m.usdt_units)
BEGIN SELECT RAISE(ABORT,'Independent admin verification required'); END;
"""


def manual_binance_reference(script):
    script=script.replace("CHECK(source='simulation')","CHECK(source IN ('simulation'))")
    def extend(match):
        values=match[1]
        for source in ('binance_manual','binance_manual_test'):
            if "'"+source+"'" not in values:
                values+=",'"+source+"'"
        return 'CHECK(source IN ('+values+'))'
    return re.sub(r'CHECK\(source IN \(([^)]+)\)\)',extend,script)


def validate_manual_binance(connection):
    import sqlite3
    from contextlib import closing
    from .db.database import execute_migration,SchemaCompatibilityError
    with closing(sqlite3.connect(':memory:')) as reference:
        # Solo nombres de columnas para construir la referencia de los triggers.
        reference.executescript('CREATE TABLE users(telegram_id INTEGER PRIMARY KEY); CREATE TABLE payment_attempts(id TEXT PRIMARY KEY); '
            'CREATE TABLE payment_receipts(source TEXT); CREATE TABLE payment_bindings(attempt_id TEXT); CREATE TABLE checkout_items(attempt_id TEXT);')
        execute_migration(reference,MANUAL_BINANCE_SQL)
        for kind,name,sql in reference.execute("SELECT type,name,sql FROM sqlite_master WHERE name LIKE 'manual_binance_%' AND sql IS NOT NULL"):
            actual=connection.execute('SELECT sql FROM sqlite_master WHERE type=? AND name=?',(kind,name)).fetchone()
            if not actual or ' '.join(actual[0].split())!=' '.join(sql.split()):
                raise SchemaCompatibilityError('Manual Binance schema requires explicit review')


@dataclass(frozen=True)
class ManualBinanceQuote:
    usd: Money
    usdt: Decimal
    usd_per_usdt: Decimal
    observed_at: int
    expires_at: int
    evidence_hash: str
    issuer: object = field(repr=False,compare=False)


class ManualBinanceCheckout:
    """Revision humana sobre intentos/pedidos existentes. Sin compras ni Wallet."""
    def __init__(self,attempts,receiver,admin_ids,*,enabled=False,testing=False,transport=None,clock=time.time):
        from .orders import OrderRepository
        self.attempts,self.database=attempts,attempts.database
        self.receiver,self.admin_ids=receiver,frozenset(admin_ids)
        self.enabled,self.testing,self.transport,self.clock=enabled,testing,transport,clock
        self.orders=OrderRepository(self.database,manual=self)
        self._fx_lock=asyncio.Lock()
        self._fx_paused=0

    @property
    def source(self):
        return 'binance_manual_test' if self.testing else 'binance_manual'

    def authorize(self,actor=None):
        from .security import require_admin
        if (self.enabled is not True or type(self.testing) is not bool or not re.fullmatch(r'[1-9][0-9]{0,31}',self.receiver or '')
                or not self.admin_ids):
            raise FinancialOperationsDisabled('Binance Pay manual no configurado o desactivado.')
        if self.testing:
            if (not self.database.path.resolve().is_relative_to(Path(tempfile.gettempdir()).resolve())
                    or not isinstance(self.transport,httpx.MockTransport)):
                raise FinancialOperationsDisabled('Solo SQLite y HTTP de ensayo propios.')
        elif self.transport is not None:
            raise FinancialOperationsDisabled('Transporte comercial inyectado rechazado.')
        if abs(self.clock()-self.attempts.clock())>2:
            raise FinancialOperationsDisabled('Relojes financieros incompatibles.')
        with self.database.connect() as connection:
            validate_manual_binance(connection)
            scope=connection.execute('SELECT receiver,origin FROM manual_binance_scope WHERE id=1').fetchone()
            admins={row[0] for row in connection.execute('SELECT user_id FROM manual_binance_admins')}
        if not scope or tuple(scope)!=(self.receiver,'test' if self.testing else 'live') or admins!=self.admin_ids:
            raise FinancialOperationsDisabled('La configuracion no coincide con el ambito revisado.')
        if actor is not None:
            require_admin(actor,self.admin_ids)

    def install(self):
        """Migracion opcional EXPLICITA. Nunca llamada por el bot."""
        from .db.database import execute_migration,validate_payment_schema
        if (not re.fullmatch(r'[1-9][0-9]{0,31}',self.receiver or '') or not self.admin_ids
                or (self.testing and not self.database.path.resolve().is_relative_to(Path(tempfile.gettempdir()).resolve()))):
            raise ValueError('Validar receptor, administradores y base antes de migrar.')
        reference='\n'.join(Path(__file__).with_name('db').joinpath(name).read_text(encoding='utf-8') for name in (
            'payment_attempts.sql','checkout.sql','purchase_jobs.sql','personal_pay_reviews.sql','personal_pay_amounts.sql',
            'personal_pay_state.sql','wallet_bep20.sql','bep20_shared.sql'))
        with self.database.connect() as connection:
            connection.execute('PRAGMA foreign_keys=OFF')
            connection.execute('BEGIN IMMEDIATE')
            validate_payment_schema(connection,reference)
            if not connection.execute("SELECT 1 FROM sqlite_master WHERE name='manual_binance_scope'").fetchone():
                if not self.testing:
                    if connection.execute("SELECT 1 FROM sqlite_master WHERE name='ipn_receiver_guard'").fetchone():
                        raise FinancialOperationsDisabled('Staging no puede aceptar pagos manuales reales.')
                    if connection.execute("SELECT 1 FROM payment_receipts WHERE source IN ('simulation','stars_test','nowpayments_test') LIMIT 1").fetchone():
                        raise FinancialOperationsDisabled('Revisar y separar historial de pruebas antes de activar dinero real.')
                for actor in self.admin_ids:
                    user_id_value(actor)
                    if not connection.execute('SELECT 1 FROM users WHERE telegram_id=?',(actor,)).fetchone():
                        raise ValueError('Cada administrador debe haber iniciado el bot.')
                for table in ('payment_receipts','checkout_fulfillments'):
                    ddl=connection.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name=?",(table,)).fetchone()[0]
                    objects=[row[0] for row in connection.execute("SELECT sql FROM sqlite_master WHERE tbl_name=? AND type IN ('index','trigger') AND sql IS NOT NULL",(table,))]
                    connection.execute('CREATE TEMP TABLE manual_copy AS SELECT * FROM '+table)
                    connection.execute('DROP TABLE '+table)
                    connection.execute(manual_binance_reference(ddl))
                    connection.execute('INSERT INTO '+table+' SELECT * FROM temp.manual_copy')
                    connection.execute('DROP TABLE temp.manual_copy')
                    for sql in objects:
                        execute_migration(connection,sql)
                execute_migration(connection,MANUAL_BINANCE_SQL)
                connection.execute('INSERT INTO manual_binance_scope VALUES(1,?,?)',(self.receiver,'test' if self.testing else 'live'))
                connection.executemany('INSERT INTO manual_binance_admins VALUES(?)',[(actor,) for actor in self.admin_ids])
            validate_payment_schema(connection,reference)
            if connection.execute('PRAGMA foreign_key_check').fetchall():
                raise ValueError('Migracion manual inconsistente; rollback.')
            scope=connection.execute('SELECT receiver,origin FROM manual_binance_scope WHERE id=1').fetchone()
            admins={row[0] for row in connection.execute('SELECT user_id FROM manual_binance_admins')}
            if tuple(scope)!=(self.receiver,'test' if self.testing else 'live') or admins!=self.admin_ids:
                raise ValueError('No cambiar receptor ni administradores de un ambito existente.')

    async def quote(self,total):
        """Referencia spot USD por USDT, no cotizacion de Binance Pay/NOWPayments."""
        import asyncio
        from decimal import ROUND_CEILING
        from email.utils import parsedate_to_datetime
        import hashlib
        from .nowpayments import parse_json,decimal_value
        self.authorize()
        if total.currency!='USD' or total.amount<=0:
            raise ValueError('Solo precios USD confirmados.')
        async with self._fx_lock:
            if self.clock()<self._fx_paused:
                raise ValueError('Cotizacion temporalmente limitada; intentalo mas tarde.')
            documents=[]
            async with httpx.AsyncClient(transport=self.transport,timeout=5,follow_redirects=False,trust_env=False) as client:
                for endpoint in ('AssetPairs','Ticker'):
                    if documents:
                        await asyncio.sleep(1 if not self.testing else 0)
                    async with client.stream('GET','https://api.kraken.com/0/public/'+endpoint,params={'pair':'USDTUSD'}) as response:
                        if response.status_code!=200:
                            raw=response.headers.get('Retry-After','')
                            self._fx_paused=self.clock()+max(60,int(raw) if re.fullmatch(r'[0-9]{1,9}',raw) else 60)
                            raise ValueError('Cotizacion no disponible.')
                        raw=bytearray()
                        async for chunk in response.aiter_bytes(chunk_size=8192):
                            raw.extend(chunk)
                            if len(raw)>65536:
                                raise ValueError('Cotizacion no verificable.')
                        data=parse_json(bytes(raw))
                        if data.get('error')!=[] or not isinstance(data.get('result'),dict) or len(data['result'])!=1:
                            raise ValueError('Mercado USD/USDT no verificable.')
                        try:
                            stamp=parsedate_to_datetime(response.headers['Date'])
                            if stamp.tzinfo is None:
                                raise ValueError
                            observed=int(stamp.timestamp())
                        except (KeyError,TypeError,ValueError,OverflowError):
                            raise ValueError('Fecha de cotizacion no verificable.') from None
                        if abs(self.clock()-observed)>30:
                            raise ValueError('Cotizacion caducada.')
                        documents.append((data,bytes(raw),observed))
            key,pair=next(iter(documents[0][0]['result'].items()))
            if (not isinstance(pair,dict) or pair.get('base')!='USDT' or pair.get('quote')!='ZUSD'
                    or pair.get('wsname')!='USDT/USD' or pair.get('status')!='online'):
                raise ValueError('Par de cotizacion incorrecto o suspendido.')
            ticker=documents[1][0]['result'].get(key)
            if not isinstance(ticker,dict) or not isinstance(ticker.get('b'),list) or not isinstance(ticker.get('a'),list) or not ticker['b'] or not ticker['a']:
                raise ValueError('Precio de mercado incompleto.')
            bid,ask=decimal_value(ticker['b'][0]),decimal_value(ticker['a'][0])
            if bid>ask:
                raise ValueError('Cotizacion contradictoria.')
            with localcontext() as context:
                context.prec=100
                amount=(total.amount/bid).quantize(Decimal('0.00000001'),rounding=ROUND_CEILING)
            if amount<=0 or amount>=Decimal('1e18'):
                raise ValueError('Importe fuera de rango.')
            digest=hashlib.sha256(b'\n'.join(doc[1] for doc in documents)).hexdigest()
            return ManualBinanceQuote(total,amount,bid,documents[1][2],documents[1][2]+60,digest,self)

    def open(self,user,total,item,quantity,key,quote):
        self.authorize()
        if (not isinstance(quote,ManualBinanceQuote) or quote.issuer is not self or quote.usd!=total
                or not quote.observed_at<=int(self.clock())<quote.expires_at):
            raise ValueError('Cotizacion caducada o ajena al pedido.')
        from decimal import ROUND_CEILING
        from .nowpayments import decimal_value
        rate=decimal_value(quote.usd_per_usdt)
        with localcontext() as context:
            context.prec=100
            if quote.usdt!=(total.amount/rate).quantize(Decimal('0.00000001'),rounding=ROUND_CEILING):
                raise ValueError('Importe de cotizacion inconsistente.')
        with self.database.connect() as connection:
            connection.execute('BEGIN IMMEDIATE')
            if not connection.execute('SELECT 1 FROM products WHERE provider_id=? AND external_id=? AND currency=?',
                    (item.provider_id,item.product.external_id,total.currency)).fetchone():
                raise ValueError('Producto sin referencia local validada; no pedir fondos.')
            attempt=self.attempts.create_checkout(user,'binance_pay',total,item,quantity,key,_connection=connection)
            previous=connection.execute('SELECT * FROM manual_binance_orders WHERE attempt_id=?',(attempt.id,)).fetchone()
            if not previous:
                if attempt.status!='pending':
                    raise ValueError('Pedido cerrado.')
                with localcontext() as context:
                    context.prec=100
                    units=str(int(quote.usdt.scaleb(8)))
                connection.execute("INSERT INTO manual_binance_orders(attempt_id,receiver,usdt_units,usd_per_usdt,rate_hash,rate_time,rate_source,state) VALUES(?,?,?,?,?,?,'kraken:USDT/USD:bid','awaiting_proof')",
                    (attempt.id,self.receiver,units,str(quote.usd_per_usdt),quote.evidence_hash,quote.observed_at))
                connection.execute('INSERT INTO payment_bindings VALUES(?,?,?,?,?,?,?,?,?)',
                    (attempt.id,'binance_pay',attempt.id,'USDT','binance_pay',self.receiver,'',units,8))
            return attempt

    def detail(self,user,attempt_id):
        self.authorize()
        with self.database.connect() as connection:
            row=connection.execute('SELECT m.*,a.user_id,a.status,a.expires_at,i.product_name,i.quantity '
                'FROM manual_binance_orders m JOIN payment_attempts a ON a.id=m.attempt_id JOIN checkout_items i ON i.attempt_id=a.id '
                'WHERE a.id=? AND a.user_id=?',(attempt_id,user)).fetchone()
        return dict(row) if row else None

    def submit(self,user,attempt_id,file_id,unique_id,message_id):
        self.authorize()
        if (not isinstance(file_id,str) or not 1<=len(file_id)<=512 or not isinstance(unique_id,str) or not 1<=len(unique_id)<=256
                or type(message_id) is not int or message_id<=0):
            raise ValueError('Imagen no valida.')
        with self.database.connect() as connection:
            connection.execute('BEGIN IMMEDIATE')
            row=connection.execute('SELECT m.state,a.status FROM manual_binance_orders m JOIN payment_attempts a ON a.id=m.attempt_id WHERE a.id=? AND a.user_id=?',
                (attempt_id,user)).fetchone()
            if not row or row['state']!='awaiting_proof':
                return False
            if row['status'] not in ('pending','verifying'):
                return False
            # Conservar tambien la captura tardia: nunca confirma un pago vencido.
            connection.execute("UPDATE manual_binance_orders SET state='submitted',photo_id=?,photo_unique=?,photo_message=? WHERE attempt_id=?",
                (file_id,unique_id,message_id,attempt_id))
            self.attempts._expire(connection,user,attempt_id,int(self.clock()))
            connection.execute("UPDATE payment_attempts SET status='verifying' WHERE id=? AND status='pending'",(attempt_id,))
            return True

    def reserve_upload(self,user,attempt_id):
        row=self.detail(user,attempt_id)
        if not row or row['state']!='awaiting_proof' or row['status'] not in ('pending','verifying'):
            return False
        with self.database.connect() as connection:
            return bool(connection.execute("INSERT OR IGNORE INTO manual_binance_uploads VALUES(?,?,NULL,'sending')",(attempt_id,user)).rowcount)

    def bind_upload(self,user,attempt_id,message_id=None):
        self.authorize()
        with self.database.connect() as connection:
            connection.execute("UPDATE manual_binance_uploads SET message_id=?,state=? WHERE attempt_id=? AND user_id=? AND state='sending'",
                (message_id,'ready' if type(message_id) is int else 'uncertain',attempt_id,user))

    def upload(self,user,reply_id=None):
        self.authorize()
        with self.database.connect() as connection:
            query=('SELECT u.attempt_id FROM manual_binance_uploads u JOIN manual_binance_orders m ON m.attempt_id=u.attempt_id '
                "WHERE u.user_id=? AND u.state='ready' AND m.state='awaiting_proof'")
            parameters=(user,)
            if reply_id is not None:
                query+=' AND u.message_id=?'
                parameters+=(reply_id,)
            rows=connection.execute(query+' LIMIT 2',parameters).fetchall()
        return rows[0][0] if len(rows)==1 else None

    def admin_detail(self,admin,attempt_id):
        self.authorize(admin)
        with self.database.connect() as connection:
            row=connection.execute('SELECT user_id FROM payment_attempts WHERE id=?',(attempt_id,)).fetchone()
        return self.detail(row[0],attempt_id) if row else None

    def reserve_notice(self,admin,attempt_id):
        self.authorize(admin)
        with self.database.connect() as connection:
            connection.execute('BEGIN IMMEDIATE')
            row=connection.execute("SELECT a.user_id FROM manual_binance_orders m JOIN payment_attempts a ON a.id=m.attempt_id WHERE m.attempt_id=? AND m.photo_id IS NOT NULL",(attempt_id,)).fetchone()
            if not row:
                return None
            changed=connection.execute("INSERT OR IGNORE INTO manual_binance_notices VALUES(?,?,'sending',NULL)",(attempt_id,admin)).rowcount
        return self.detail(row['user_id'],attempt_id) if changed else None

    def finish_notice(self,admin,attempt_id,message_id=None):
        self.authorize(admin)
        with self.database.connect() as connection:
            connection.execute("UPDATE manual_binance_notices SET state=?,message_id=? WHERE attempt_id=? AND admin_id=? AND state='sending'",
                ('sent' if type(message_id) is int else 'uncertain',message_id,attempt_id,admin))

    def reserve_prompt(self,admin,attempt_id,kind):
        self.authorize(admin)
        if kind not in ('confirm','credentials'):
            raise ValueError('Accion invalida.')
        with self.database.connect() as connection:
            connection.execute('BEGIN IMMEDIATE')
            row=connection.execute('SELECT state FROM manual_binance_orders WHERE attempt_id=?',(attempt_id,)).fetchone()
            if not row or row[0]!=('submitted' if kind=='confirm' else 'approved'):
                return False
            return bool(connection.execute("INSERT OR IGNORE INTO manual_binance_prompts VALUES(?,?,?,NULL,'sending')",(attempt_id,admin,kind)).rowcount)

    def bind_prompt(self,admin,attempt_id,kind,message_id=None):
        self.authorize(admin)
        with self.database.connect() as connection:
            connection.execute("UPDATE manual_binance_prompts SET state=?,message_id=? WHERE attempt_id=? AND admin_id=? AND kind=? AND state='sending'",
                ('ready' if type(message_id) is int else 'uncertain',message_id,attempt_id,admin,kind))

    def prompt(self,admin,message_id):
        self.authorize(admin)
        with self.database.connect() as connection:
            row=connection.execute("SELECT * FROM manual_binance_prompts WHERE admin_id=? AND message_id=? AND state='ready'",(admin,message_id)).fetchone()
        return dict(row) if row else None

    def review(self,admin,attempt_id,*,transaction=None,received=None,reject=False):
        import hashlib
        self.authorize(admin)
        with self.database.connect() as connection:
            connection.execute('BEGIN IMMEDIATE')
            row=connection.execute('SELECT m.*,a.user_id,a.status,a.created_at,a.expires_at FROM manual_binance_orders m '
                'JOIN payment_attempts a ON a.id=m.attempt_id WHERE a.id=?',(attempt_id,)).fetchone()
            if not row or row['state']!='submitted':
                return False
            if reject:
                connection.execute("UPDATE manual_binance_orders SET state='rejected',reviewed_by=? WHERE attempt_id=?",(admin,attempt_id))
                connection.execute("UPDATE payment_attempts SET status='cancelled' WHERE id=? AND status IN ('pending','verifying')",(attempt_id,))
                return True
            if row['status']!='verifying' or int(self.clock())>=row['expires_at']:
                raise ValueError('Pedido cerrado o vencido: requiere resolucion individual, sin entrega automatica.')
            if not isinstance(transaction,str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,128}',transaction):
                raise ValueError('Referencia de transferencia invalida.')
            if connection.execute("SELECT 1 FROM payment_receipts WHERE method='binance_pay' AND upper(transaction_key)=upper(?)",(transaction,)).fetchone():
                raise ValueError('La referencia ya fue utilizada; no se confirma otro pedido.')
            from .nowpayments import decimal_value
            amount=decimal_value(received)
            with localcontext() as context:
                context.prec=100
                units=amount.scaleb(8)
                if units!=units.to_integral_value() or str(int(units))!=row['usdt_units']:
                    raise ValueError('El importe realmente recibido no coincide. No se confirma.')
            connection.execute("UPDATE manual_binance_orders SET state='approved',transaction_key=?,verified_units=?,reviewed_by=? WHERE attempt_id=?",
                (transaction,row['usdt_units'],admin,attempt_id))
            digest=hashlib.sha256((attempt_id+'|'+transaction+'|'+row['usdt_units']+'|'+str(admin)).encode()).hexdigest()
            connection.execute('INSERT INTO payment_receipts VALUES(?,?,?,?,?,?,?)',
                (attempt_id,'binance_pay',transaction,digest,int(self.clock()),admin,self.source))
            connection.execute("UPDATE payment_attempts SET status='paid' WHERE id=? AND status='verifying'",(attempt_id,))
            self.orders._prepare_paid_checkout(row['user_id'],attempt_id,_connection=connection)
            connection.execute("UPDATE purchase_jobs SET state='review' WHERE attempt_id=? AND state='claimed'",(attempt_id,))
            connection.execute("UPDATE manual_binance_prompts SET state='done' WHERE attempt_id=? AND kind='confirm' AND state='ready'",(attempt_id,))
            return True

    def stage_delivery(self,admin,attempt_id,content):
        self.authorize(admin)
        if not isinstance(content,str) or not content.strip() or len(content)>32000:
            raise ValueError('Credenciales vacias o demasiado largas.')
        with self.database.connect() as connection:
            connection.execute('BEGIN IMMEDIATE')
            row=connection.execute('SELECT f.order_id,a.user_id,j.state,j.delivery_state FROM checkout_fulfillments f '
                'JOIN payment_attempts a ON a.id=f.attempt_id JOIN payment_receipts r ON r.attempt_id=a.id JOIN purchase_jobs j ON j.attempt_id=a.id '
                "WHERE a.id=? AND a.status='paid' AND r.source=? AND f.source=r.source",(attempt_id,self.source)).fetchone()
            if not row or row['state']!='review' or row['delivery_state']!='blocked':
                return None
            changed=connection.execute('UPDATE order_details SET delivery_content=? WHERE order_id=? AND delivery_content IS NULL',(content,row['order_id'])).rowcount
            if not changed:
                return None
            connection.execute("UPDATE orders SET status='completed' WHERE id=? AND user_id=? AND status='processing'",(row['order_id'],row['user_id']))
            connection.execute("UPDATE purchase_jobs SET state='completed',delivery_state='ready',delivery_format='manual_text' WHERE attempt_id=?",(attempt_id,))
            connection.execute("UPDATE manual_binance_prompts SET state='done' WHERE attempt_id=? AND kind='credentials' AND state='ready'",(attempt_id,))
            return row['user_id']

    def delivery_status(self,admin,attempt_id):
        self.authorize(admin)
        with self.database.connect() as connection:
            row=connection.execute('SELECT j.user_id,j.delivery_state FROM purchase_jobs j JOIN payment_receipts r ON r.attempt_id=j.attempt_id '
                "JOIN payment_attempts a ON a.id=j.attempt_id WHERE a.id=? AND a.status='paid' AND r.source=?",(attempt_id,self.source)).fetchone()
        return dict(row) if row else None

    async def deliver(self,user,attempt_id,sender):
        self.authorize()
        import asyncio
        from .payment_ui import delivery_card
        job=await asyncio.to_thread(self.orders._claim_private_delivery,user,attempt_id)
        if not job:
            return False
        order=await asyncio.to_thread(self.orders.detail,user,job['order_id'])
        content=await asyncio.to_thread(self.orders.delivery,user,job['order_id'])
        if order is None or content is None:
            await asyncio.to_thread(self.orders._finish_private_delivery,user,attempt_id)
            return False
        order['delivery_format']='Texto enviado por la tienda'
        try:
            message=await sender(user,delivery_card(order,content))
        except Exception:
            await asyncio.to_thread(self.orders._finish_private_delivery,user,attempt_id)
            return False  # Incierto: nunca reenvio automatico ni segunda compra.
        if type(message) is not int or message<=0:
            await asyncio.to_thread(self.orders._finish_private_delivery,user,attempt_id)
            return False
        await asyncio.to_thread(self.orders._finish_private_delivery,user,attempt_id,message)
        return True

