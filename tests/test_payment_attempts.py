"""Fase 2: SQLite temporal y proveedores falsos; ninguna verificación o cobro real."""

import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal, localcontext
from pathlib import Path
from unittest.mock import AsyncMock, patch

from jv_supply.db.database import Database, SCHEMA_VERSION
from jv_supply.money import Money
from jv_supply.payments import BinancePayVerifier, PaymentAttempts, UsdtBep20Verifier
from jv_supply.wallet import FinancialOperationsDisabled, IdempotencyConflict
from jv_supply.users import UserRepository


class PaymentAttemptTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.database = Database(Path(temp.name)/"payments.sqlite3")
        self.database.initialize()
        for user in (101, 202):
            UserRepository(self.database).register(user, "Simulado", None)
        self.now = [1700000000]
        self.store = PaymentAttempts(self.database, clock=lambda: self.now[0])

    def create(self, **changes):
        values = dict(user_id=101, method="binance_pay", amount=Money(Decimal("13.00"), "USD"),
                      purpose="checkout", context_key="original-composite-key", idempotency_key="unique-session")
        values.update(changes)
        return self.store.create(**values)

    def count(self):
        with self.database.connect() as connection:
            return connection.execute("SELECT COUNT(*) FROM payment_attempts").fetchone()[0]

    def test_attempt_is_unpaid_owned_expiring_and_without_external_reference(self):
        attempt = self.create()
        self.assertRegex(attempt.id, r"^[a-f0-9]{32}$")
        self.assertEqual((attempt.user_id, attempt.method, attempt.amount, attempt.status),
                         (101, "binance_pay", Money(Decimal("13.00"), "USD"), "pending"))
        self.assertEqual((attempt.created_at, attempt.expires_at), (self.now[0], self.now[0]+600))
        self.assertIsNone(attempt.external_reference)

    def test_idempotency_returns_same_attempt_without_extending_expiry(self):
        original = self.create()
        self.now[0] += 100
        self.assertEqual(self.create(), original)
        self.assertEqual(self.count(), 1)

    def test_conflicting_idempotency_payload_is_rejected(self):
        self.create()
        for changes in ({"amount": Money(Decimal(20), "USD")}, {"method": "usdt_bep20"},
                        {"context_key": "different-product"}, {"purpose": "topup"}):
            with self.subTest(changes=changes), self.assertRaises(IdempotencyConflict):
                self.create(**changes)
        self.assertEqual(self.count(), 1)

    def test_owner_isolation_in_read_cancel_and_same_idempotency_key(self):
        first = self.create()
        self.assertIsNone(self.store.get(202, first.id))
        self.assertIsNone(self.store.cancel(202, first.id))
        second = self.create(user_id=202)
        self.assertNotEqual(first.id, second.id)
        self.assertEqual(self.store.get(101, first.id).status, "pending")

    def test_expired_attempt_cannot_be_recreated_or_cancelled_as_unpaid(self):
        first = self.create()
        self.now[0] += 600
        repeated = self.create()
        self.assertEqual((repeated.id, repeated.status, repeated.expires_at), (first.id, "expired", first.expires_at))
        self.assertEqual(self.store.cancel(101, first.id).status, "expired")
        self.assertEqual(self.count(), 1)

    def test_cancel_is_idempotent_and_does_not_create_money(self):
        first = self.create()
        self.assertEqual(self.store.cancel(101, first.id).status, "cancelled")
        self.assertEqual(self.create().status, "cancelled")
        self.assertEqual(self.count(), 1)

    def test_restarting_preserves_attempt_and_idempotency(self):
        first = self.create()
        self.database.initialize()
        reopened = PaymentAttempts(Database(self.database.path), clock=lambda: self.now[0])
        self.assertEqual(reopened.get(101, first.id), first)
        self.assertEqual(reopened.create(101, first.method, first.amount, first.purpose, first.context_key, first.idempotency_key), first)

    def test_decimal_precision_does_not_use_float_or_ambient_context(self):
        with localcontext() as context:
            context.prec = 4
            amount = Money(Decimal("123456789.91"), "USD")
            attempt = self.create(amount=amount)
        self.assertEqual(attempt.amount, amount)
        with self.database.connect() as connection:
            row = connection.execute("SELECT amount_minor,scale,typeof(amount_minor) FROM payment_attempts").fetchone()
            self.assertEqual(tuple(row), (12345678991, 2, "integer"))

    def test_other_currency_is_preserved_and_never_converted_to_usd_or_usdt(self):
        for currency, value in (("VND", "26000"), ("KWD", "12.345")):
            amount = Money(Decimal(value), currency)
            result = self.create(amount=amount, idempotency_key=currency)
            self.assertEqual(result.amount, amount)
        with self.assertRaises(ValueError):
            self.create(purpose="topup", amount=Money(Decimal(1), "VND"))

    def test_invalid_amount_method_owner_and_deadline_cannot_be_recorded(self):
        for changes in ({"method": "unknown"}, {"method": "external"}, {"user_id": -1}, {"user_id": True},
                        {"amount": 13.00}, {"amount": Money(Decimal(0), "USD")},
                        {"amount": Money(Decimal(-1), "USD")}, {"ttl": 0}, {"ttl": 601},
                        {"purpose": "purchase-confirmed"}, {"idempotency_key": ""}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                self.create(**changes)
        self.assertEqual(self.count(), 0)

    def test_unregistered_user_is_rejected_without_creating_a_wallet(self):
        with self.assertRaises(sqlite3.IntegrityError):
            self.create(user_id=303)
        self.assertEqual(self.count(), 0)

    def test_concurrent_requests_create_exactly_one_attempt(self):
        with ThreadPoolExecutor(max_workers=8) as pool:
            attempts = list(pool.map(lambda _: self.create(), range(16)))
        self.assertEqual(len({attempt.id for attempt in attempts}), 1)
        self.assertEqual(self.count(), 1)

    def test_schema_forbids_paid_states_external_references_and_rewriting_amounts(self):
        first = self.create()
        for expression in ("status='paid'", "status='confirmed'", "amount_minor=999", "user_id=202",
                           "method='usdt_bep20'", "external_reference='client-supplied-txid'", "expires_at=expires_at+1"):
            with self.subTest(expression=expression), self.assertRaises(sqlite3.IntegrityError), self.database.connect() as connection:
                connection.execute("UPDATE payment_attempts SET "+expression+" WHERE id=?", (first.id,))
        self.assertEqual(self.store.get(101, first.id), first)

    def test_attempts_never_write_wallet_orders_or_delivery_tables(self):
        with self.database.connect() as connection:
            names = [r[0] for r in connection.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT IN ('payment_attempts','payment_events')")]
            before = {name: [tuple(row) for row in connection.execute('SELECT * FROM "'+name+'"')] for name in names}
        self.create()
        self.create(method="usdt_bep20", idempotency_key="second")
        with self.database.connect() as connection:
            after = {name: [tuple(row) for row in connection.execute('SELECT * FROM "'+name+'"')] for name in names}
        self.assertEqual(after, before)

    def test_version_eight_migration_preserves_every_existing_row_and_is_repeatable(self):
        # Construir la versión anterior en un archivo temporal independiente.
        legacy = Database(self.database.path.with_name("legacy-v8.sqlite3"))
        root = Path(__file__).parents[1]/"jv_supply/db"
        scripts = ("schema.sql", "restock.sql", "notifications.sql", "operational_chats.sql",
                   "legacy_recipients.sql", "catalog_cache.sql", "storefront.sql", "wallet.sql")
        with legacy.connect() as connection:
            connection.executescript("\n".join((root/name).read_text(encoding="utf-8") for name in scripts))
            connection.execute("PRAGMA user_version=8")
        UserRepository(legacy).register(101, "Legado", None)
        with legacy.connect() as connection:
            connection.execute("INSERT INTO wallet_movements(user_id,currency,amount,kind,idempotency_key) VALUES(101,'USD','5.00','credit','legacy')")
            names = [r[0] for r in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")]
            before = {name: [tuple(row) for row in connection.execute('SELECT * FROM "'+name+'"')] for name in names}
        legacy.initialize()
        legacy.initialize()
        with legacy.connect() as connection:
            self.assertEqual(connection.execute("PRAGMA user_version").fetchone()[0], SCHEMA_VERSION)
            for name in names:
                self.assertEqual([tuple(row) for row in connection.execute('SELECT * FROM "'+name+'"')], before[name])
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM payment_attempts").fetchone()[0], 0)
        # Windows: el archivo ya no tiene conexiones abiertas después de migrar/consultar.
        renamed = legacy.path.with_suffix(".released")
        legacy.path.rename(renamed)
        renamed.rename(legacy.path)

    def test_migration_error_rolls_back_without_altering_legacy_data(self):
        # Inicializar v8 sin ejecutar el SQL nuevo, después provocar un fallo de migración.
        original = Path.read_text
        with self.database.connect() as connection:
            connection.executescript("DROP TRIGGER payment_attempt_no_delete; DROP TRIGGER payment_attempt_immutable; DROP TRIGGER payment_attempt_initial; DROP TABLE payment_attempts; PRAGMA user_version=8;")
        def invalid(path, *args, **kwargs):
            value = original(path, *args, **kwargs)
            return value+"\nINVALID SQL;" if path.name == "payment_attempts.sql" else value
        with patch.object(Path, "read_text", new=invalid), self.assertRaises(sqlite3.OperationalError):
            self.database.initialize()
        with self.database.connect() as connection:
            self.assertEqual(connection.execute("PRAGMA user_version").fetchone()[0], 8)
            self.assertIsNone(connection.execute("SELECT name FROM sqlite_master WHERE name='payment_attempts'").fetchone())
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM users").fetchone()[0], 2)
        self.database.initialize()


class PaymentVerificationBoundaryTests(unittest.IsolatedAsyncioTestCase):
    async def test_both_official_verifiers_are_disabled_without_network_or_a_paid_result(self):
        with patch("httpx.AsyncClient.send", new=AsyncMock(side_effect=AssertionError("Sin red"))) as network:
            for verifier in (BinancePayVerifier(), UsdtBep20Verifier()):
                with self.subTest(verifier=type(verifier).__name__), self.assertRaises(FinancialOperationsDisabled):
                    await verifier.verify(None)
            network.assert_not_awaited()

    async def test_no_customer_screenshot_or_transaction_id_is_accepted_as_verification(self):
        for verifier in (BinancePayVerifier(), UsdtBep20Verifier()):
            with self.assertRaises(TypeError):
                await verifier.verify(None, screenshot="image", txid="customer-text")
