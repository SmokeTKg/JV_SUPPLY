"""Billetera USD sobre el libro existente; sin cobros, compras ni aprobación de recargas."""

import re
import uuid
from contextlib import nullcontext
from dataclasses import dataclass
from decimal import Decimal, localcontext

from .db.database import Database
from .money import Money
from .security import require_admin


MAX_CENTS = 99999999999999


class WalletIntegrityError(ValueError):
    pass


class IdempotencyConflict(ValueError):
    pass


class FinancialOperationsDisabled(PermissionError):
    pass


def user_id_value(value):
    if type(value) is not int or not 0 < value <= 2**63-1:
        raise ValueError("Usuario inválido.")
    return value


def usd_cents(amount):
    if (not isinstance(amount, Decimal) or not amount.is_finite() or amount <= 0
            or amount.as_tuple().exponent < -2):
        raise ValueError("El importe requiere USD positivos con hasta dos decimales.")
    with localcontext() as context:
        context.prec = 40
        cents = amount * 100
        if cents > MAX_CENTS:
            raise ValueError("Importe fuera de rango.")
        return int(cents)


def cents_money(cents):
    with localcontext() as context:
        context.prec = 40
        return Money(Decimal(cents)/100, "USD")


def parse_topup_amount(text, minimum, maximum):
    value = text.strip() if isinstance(text, str) else ""
    if not re.fullmatch(r"[0-9]{1,12}(?:[.,][0-9]{1,2})?", value):
        raise ValueError("Importe inválido.")
    amount = Decimal(value.replace(",", "."))
    if not usd_cents(minimum) <= usd_cents(amount) <= usd_cents(maximum):
        raise ValueError("Importe fuera de los límites configurados.")
    return amount


@dataclass(frozen=True)
class PurchaseFunds:
    available: Money
    total: Money
    sufficient: bool
    payments_enabled: bool = False

    @property
    def can_pay(self):
        return False


class WalletRepository:
    def __init__(self, database: Database, admin_ids=frozenset()) -> None:
        self.database = database
        self.admin_ids = frozenset(admin_ids)

    def balances(self, user_id: int) -> tuple[Money, ...]:
        user_id_value(user_id)
        with self.database.connect() as connection:
            rows = connection.execute(
                "SELECT currency, amount FROM wallet_movements WHERE user_id = ? ORDER BY id",
                (user_id,),
            ).fetchall()
            if any(row["currency"] == "USD" for row in rows):
                self._balance(connection, user_id)
        balances: dict[str, Decimal] = {}
        with localcontext() as context:
            context.prec = 40
            for row in rows:
                balances[row["currency"]] = balances.get(row["currency"], Decimal("0")) + Decimal(row["amount"])
        return tuple(Money(amount, currency) for currency, amount in sorted(balances.items()))

    @staticmethod
    def _ensure(connection, user_id):
        connection.execute("INSERT OR IGNORE INTO wallets(user_id) VALUES(?)", (user_id,))

    @staticmethod
    def _balance(connection, user_id):
        rows = connection.execute("SELECT amount,kind FROM wallet_movements WHERE user_id=? AND currency='USD' ORDER BY id", (user_id,)).fetchall()
        total = 0
        for row in rows:
            try:
                value = Decimal(row["amount"])
                with localcontext() as context:
                    context.prec = 40
                    cents = value*100
                    if (not value.is_finite() or cents != cents.to_integral_value() or abs(cents) > MAX_CENTS
                            or (row["kind"] == "debit" and value > 0) or (row["kind"] != "debit" and value < 0)):
                        raise ValueError
                    total += int(cents)
            except (ValueError, ArithmeticError, TypeError):
                raise WalletIntegrityError("El saldo requiere revisión interna.") from None
        if not 0 <= total <= MAX_CENTS:
            raise WalletIntegrityError("El saldo requiere revisión interna.")
        return total

    def account(self, user_id):
        user_id_value(user_id)
        with self.database.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            self._ensure(connection, user_id)
            row = connection.execute("SELECT * FROM wallets WHERE user_id=?", (user_id,)).fetchone()
            amount = self._balance(connection, user_id)
        return {**dict(row), "available": cents_money(amount)}

    def available(self, user_id):
        return self.account(user_id)["available"]

    @staticmethod
    def _key(value):
        if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9:_-]{1,128}", value):
            raise ValueError("Referencia de operación inválida.")
        return value

    @staticmethod
    def _operation_id(value):
        if not isinstance(value, str) or not re.fullmatch(r"[a-f0-9]{32}", value):
            raise ValueError("Referencia de operación inválida.")
        return value

    def operation(self, user_id, operation_id):
        user_id_value(user_id)
        self._operation_id(operation_id)
        with self.database.connect() as connection:
            row = connection.execute("SELECT * FROM wallet_operations WHERE user_id=? AND id=?", (user_id, operation_id)).fetchone()
        return dict(row) if row else None

    def by_key(self, user_id, key):
        user_id_value(user_id)
        self._key(key)
        with self.database.connect() as connection:
            row = connection.execute("SELECT * FROM wallet_operations WHERE user_id=? AND idempotency_key=?", (user_id, key)).fetchone()
        return dict(row) if row else None

    def request_topup(self, user_id, amount, key, *, minimum=Decimal("1.00"), maximum=Decimal("500.00"), _connection=None):
        user_id_value(user_id)
        cents, key = usd_cents(amount), self._key(key)
        if not usd_cents(minimum) <= cents <= usd_cents(maximum):
            raise ValueError("Importe fuera de los límites configurados.")
        with (self.database.connect() if _connection is None else nullcontext(_connection)) as connection:
            if _connection is None:
                connection.execute("BEGIN IMMEDIATE")
            self._ensure(connection, user_id)
            self._balance(connection, user_id)  # Historial inconsistente: falla sin inventar saldo.
            previous = connection.execute("SELECT * FROM wallet_operations WHERE user_id=? AND idempotency_key=?", (user_id, key)).fetchone()
            if previous:
                if previous["kind"] != "topup" or previous["amount_cents"] != cents:
                    raise IdempotencyConflict("La referencia ya pertenece a otra operación.")
                return dict(previous)
            operation_id = uuid.uuid4().hex
            connection.execute("INSERT INTO wallet_operations(id,user_id,kind,amount_cents,status,idempotency_key,actor_id) VALUES(?,?,'topup',?,'pending',?,?)",
                               (operation_id, user_id, cents, key, user_id))
            return dict(connection.execute("SELECT * FROM wallet_operations WHERE id=?", (operation_id,)).fetchone())

    def cancel_topup(self, user_id, operation_id):
        return self._close_topup(user_id, operation_id, "cancelled", user_id)

    def reject_topup(self, actor_id, user_id, operation_id):
        user_id_value(actor_id)
        require_admin(actor_id, self.admin_ids)
        return self._close_topup(user_id, operation_id, "rejected", actor_id)

    def _close_topup(self, user_id, operation_id, status, actor_id):
        user_id_value(user_id)
        self._operation_id(operation_id)
        with self.database.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute("SELECT * FROM wallet_operations WHERE id=? AND user_id=? AND kind='topup'", (operation_id, user_id)).fetchone()
            if row is None:
                return None
            if row["status"] == status:
                return dict(row)
            if row["status"] != "pending":
                raise ValueError("La solicitud ya tiene un estado definitivo.")
            if connection.execute('SELECT 1 FROM payment_credits WHERE topup_id=?', (operation_id,)).fetchone():
                raise ValueError('La solicitud ya tiene una acreditacion verificada.')
            connection.execute("UPDATE wallet_operations SET status=?,actor_id=?,updated_at=strftime('%Y-%m-%dT%H:%M:%fZ','now') WHERE id=?", (status, actor_id, operation_id))
            # Cerrar la solicitud y sus intentos juntos: una verificacion en curso
            # debe observar la cancelacion antes de intentar acreditar el ledger.
            connection.execute("UPDATE payment_attempts SET status='cancelled' WHERE user_id=? AND purpose='topup' "
                               "AND context_key=? AND status IN ('pending','verifying')", (user_id, operation_id))
            return dict(connection.execute("SELECT * FROM wallet_operations WHERE id=?", (operation_id,)).fetchone())

    def admin_adjustment(self, actor_id, user_id, amount, kind, key, *, reason, _connection=None):
        """Solo integración interna autorizada. Ningún handler público llama a este método."""
        user_id_value(actor_id)
        require_admin(actor_id, self.admin_ids)
        user_id_value(user_id)
        cents, key = usd_cents(amount), self._key(key)
        if kind not in ("credit", "debit") or not isinstance(reason, str) or not 1 <= len(reason) <= 160 or any(ord(c)<32 for c in reason):
            raise ValueError("El ajuste requiere tipo y motivo válidos.")
        with (self.database.connect() if _connection is None else nullcontext(_connection)) as connection:
            if _connection is None:
                connection.execute("BEGIN IMMEDIATE")
            self._ensure(connection, user_id)
            previous = connection.execute("SELECT * FROM wallet_operations WHERE user_id=? AND idempotency_key=?", (user_id, key)).fetchone()
            if previous:
                if (previous["kind"], previous["amount_cents"], previous["actor_id"], previous["reason"]) != ("admin_"+kind, cents, actor_id, reason):
                    raise IdempotencyConflict("La referencia ya pertenece a otra operación.")
                return dict(previous)
            delta = cents if kind == "credit" else -cents
            if not 0 <= self._balance(connection, user_id)+delta <= MAX_CENTS:
                raise ValueError("Saldo insuficiente o fuera de rango.")
            operation_id = uuid.uuid4().hex
            movement = connection.execute("INSERT INTO wallet_movements(user_id,currency,amount,kind,idempotency_key) VALUES(?,'USD',?,?,?)",
                (user_id, format(cents_money(delta).amount, ".2f"), kind, "wallet:"+operation_id))
            connection.execute("INSERT INTO wallet_operations(id,user_id,kind,amount_cents,status,idempotency_key,movement_id,actor_id,reason) VALUES(?,?,?,?,'confirmed',?,?,?,?)",
                (operation_id, user_id, "admin_"+kind, cents, key, movement.lastrowid, actor_id, reason))
            connection.execute("UPDATE wallets SET updated_at=strftime('%Y-%m-%dT%H:%M:%fZ','now') WHERE user_id=?", (user_id,))
            return dict(connection.execute("SELECT * FROM wallet_operations WHERE id=?", (operation_id,)).fetchone())

    def history(self, user_id, page=0, page_size=5):
        user_id_value(user_id)
        if type(page) is not int or not 0 <= page <= 999999 or type(page_size) is not int or not 1 <= page_size <= 10:
            raise ValueError("Paginación inválida.")
        query = ("SELECT COALESCE(o.id,'LEG-'||m.id) AS reference,m.amount,COALESCE(o.kind,m.kind) AS kind,"
                 "CASE WHEN o.id IS NULL THEN 'recorded' ELSE 'confirmed' END AS status,m.created_at FROM wallet_movements m "
                 "LEFT JOIN wallet_operations o ON o.movement_id=m.id WHERE m.user_id=? AND m.currency='USD' "
                 "UNION ALL SELECT id,NULL,kind,status,created_at FROM wallet_operations WHERE user_id=? AND movement_id IS NULL")
        with self.database.connect() as connection:
            connection.execute("BEGIN")
            self._balance(connection, user_id)
            total = connection.execute("SELECT COUNT(*) FROM ("+query+")", (user_id,user_id)).fetchone()[0]
            pages = max(1, (total+page_size-1)//page_size)
            page = min(page, pages-1)
            rows = connection.execute("SELECT * FROM ("+query+") ORDER BY created_at DESC,reference DESC LIMIT ? OFFSET ?",
                                      (user_id,user_id,page_size,page*page_size)).fetchall()
            result = []
            for row in rows:
                data = dict(row)
                if connection.execute('SELECT 1 FROM wallet_payment_links WHERE operation_id=?',(data['reference'],)).fetchone():
                    data['kind'] = 'purchase'
                elif connection.execute('SELECT 1 FROM wallet_purchase_refunds WHERE operation_id=?',(data['reference'],)).fetchone():
                    data['kind'] = 'refund'
                if data["amount"] is None:
                    value = connection.execute("SELECT amount_cents FROM wallet_operations WHERE id=? AND user_id=?", (data["reference"],user_id)).fetchone()[0]
                    data["amount"] = cents_money(value)
                else:
                    data["amount"] = Money(Decimal(data["amount"]), "USD")
                result.append(data)
        return {"items": tuple(result), "total": total, "page": page, "pages": pages}

    def purchase_funds(self, user_id, total):
        if not isinstance(total, Money) or total.currency != "USD":
            raise ValueError("La billetera solo admite USD; no se realiza conversión.")
        usd_cents(total.amount)
        available = self.available(user_id)
        return PurchaseFunds(available, total, available.amount >= total.amount)

    def debit_purchase(self, user_id: int, total: Money, idempotency_key: str, *, order_id: int | None = None):
        raise FinancialOperationsDisabled("Las compras y los pagos todavía no están disponibles.")

    def confirm_topup(self, actor_id: int, operation_id: str):
        raise FinancialOperationsDisabled("Las recargas reales todavía no están disponibles.")

    def _debit_verified_purchase(self, connection, attempt, actor_id):
        from tempfile import gettempdir
        from pathlib import Path
        from .payment_verification import EvidenceRejected
        if not self.database.path.resolve().is_relative_to(Path(gettempdir()).resolve()):
            raise FinancialOperationsDisabled('Los débitos comerciales reales siguen desactivados.')
        if attempt.method != 'wallet' or attempt.purpose != 'checkout' or attempt.amount.currency != 'USD':
            raise WalletIntegrityError('Intento Wallet incompatible.')
        if self._balance(connection, attempt.user_id) < usd_cents(attempt.amount.amount):
            raise EvidenceRejected('wallet_insufficient')
        return self.admin_adjustment(actor_id, attempt.user_id, attempt.amount.amount, 'debit',
            'wallet-purchase:'+attempt.id, reason='wallet_purchase_simulation', _connection=connection)

    def _credit_verified_topup(self, connection, attempt, actor_id):
        """Solo el coordinador de simulacion; transaccion abierta, sin API publica."""
        from tempfile import gettempdir
        from pathlib import Path
        if not self.database.path.resolve().is_relative_to(Path(gettempdir()).resolve()):
            raise FinancialOperationsDisabled('Las acreditaciones reales siguen desactivadas.')
        require_admin(actor_id, self.admin_ids)
        cents = usd_cents(attempt.amount.amount)
        operation = connection.execute("SELECT * FROM wallet_operations WHERE id=? AND user_id=? AND kind='topup' AND status='pending'",
                                       (attempt.context_key, attempt.user_id)).fetchone()
        paid = connection.execute("SELECT id FROM payment_attempts WHERE id=? AND user_id=? AND status='paid' AND purpose='topup'",
                                  (attempt.id, attempt.user_id)).fetchone()
        if not operation or not paid or attempt.amount.currency != 'USD' or operation['amount_cents'] != cents:
            raise WalletIntegrityError('La acreditacion no coincide con la solicitud verificada.')
        if not 0 <= self._balance(connection, attempt.user_id)+cents <= MAX_CENTS:
            raise WalletIntegrityError('Saldo fuera de rango.')
        credit_id = uuid.uuid4().hex
        movement = connection.execute("INSERT INTO wallet_movements(user_id,currency,amount,kind,idempotency_key) VALUES(?,'USD',?,'credit',?)",
            (attempt.user_id, format(cents_money(cents).amount, '.2f'), 'wallet:'+credit_id))
        connection.execute("INSERT INTO wallet_operations(id,user_id,kind,amount_cents,status,idempotency_key,movement_id,actor_id,reason) "
                           "VALUES(?,?,'admin_credit',?,'confirmed',?,?,?,'verified_payment_simulation')",
                           (credit_id, attempt.user_id, cents, 'payment:'+attempt.id, movement.lastrowid, actor_id))
        connection.execute('INSERT INTO payment_credits VALUES(?,?,?)', (attempt.id, operation['id'], credit_id))
        connection.execute("UPDATE wallets SET updated_at=strftime('%Y-%m-%dT%H:%M:%fZ','now') WHERE user_id=?", (attempt.user_id,))
