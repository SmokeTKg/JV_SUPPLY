"""Persistencia, integridad referencial, aislamiento e idempotencia."""

import sqlite3
import tempfile
import unittest
from pathlib import Path

from jv_supply.admin import AdminService, ADMIN_SECTIONS
from jv_supply.db.database import Database, SCHEMA_VERSION
from jv_supply.orders import OrderRepository
from jv_supply.users import UserRepository
from jv_supply.wallet import WalletRepository


class DatabaseTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.database = Database(Path(self.temp.name) / "test.sqlite3")
        self.database.initialize()
        self.users = UserRepository(self.database)
        self.users.register(123, "Cliente", None)

    def test_schema_initialization_is_repeatable(self) -> None:
        self.database.initialize()
        with self.database.connect() as connection:
            self.assertEqual(connection.execute("PRAGMA user_version").fetchone()[0], SCHEMA_VERSION)
            self.assertEqual(connection.execute("PRAGMA foreign_keys").fetchone()[0], 1)

    def test_profile_is_updated_without_duplicates_or_sql_injection(self) -> None:
        name = "Cliente'; DROP TABLE users; --"
        self.users.register(123, name, "nuevo")
        with self.database.connect() as connection:
            rows = connection.execute("SELECT * FROM users").fetchall()
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["first_name"], name)
            self.assertEqual(rows[0]["username"], "nuevo")

    def test_invalid_user_is_rejected(self) -> None:
        for user_id in (0, -1, True, 2**64):
            with self.subTest(user_id=user_id), self.assertRaises(ValueError):
                self.users.register(user_id, "Cliente", None)

    def test_empty_account_has_no_invented_transactions(self) -> None:
        self.assertEqual(WalletRepository(self.database).balances(123), ())
        self.assertEqual(OrderRepository(self.database).recent(123), [])

    def _draft(self, connection, key: str, user_id: int = 123) -> None:
        connection.execute("INSERT OR IGNORE INTO providers (id, name) VALUES ('demo', 'Prueba')")
        connection.execute("INSERT OR IGNORE INTO products (id, provider_id, external_id, name, original_cost, currency) VALUES (1, 'demo', 'sample', 'Prueba', '10.1234', 'USD')")
        connection.execute(
            "INSERT INTO orders (user_id, product_id, idempotency_key, original_cost, sale_price, commission, net_profit, currency, price_source) VALUES (?, 1, ?, '10.1234', '13.16', '0.00', '3.04', 'USD', 'global')",
            (user_id, key),
        )

    def test_duplicate_order_key_is_rejected_atomically(self) -> None:
        with self.database.connect() as connection:
            self._draft(connection, "same-key")
        with self.assertRaises(sqlite3.IntegrityError), self.database.connect() as connection:
            self._draft(connection, "same-key")
        with self.database.connect() as connection:
            row = connection.execute("SELECT COUNT(*), original_cost, status FROM orders").fetchone()
            self.assertEqual(tuple(row), (1, "10.1234", "draft"))

    def test_orders_belong_only_to_their_user(self) -> None:
        with self.database.connect() as connection:
            self._draft(connection, "owned-key")
        self.assertEqual(len(OrderRepository(self.database).recent(123)), 1)
        self.assertEqual(OrderRepository(self.database).recent(999), [])

    def test_foreign_keys_prevent_orphans(self) -> None:
        with self.assertRaises(sqlite3.IntegrityError), self.database.connect() as connection:
            self._draft(connection, "bad-user", user_id=999)

    def test_newer_database_is_not_silently_downgraded(self) -> None:
        with self.database.connect() as connection:
            connection.execute(f"PRAGMA user_version = {SCHEMA_VERSION+1}")
        with self.assertRaises(RuntimeError):
            self.database.initialize()

    def test_admin_service_checks_permissions_for_every_section(self) -> None:
        service = AdminService(self.database, frozenset({123}))
        self.assertIn("Usuarios: 1", service.overview(123))
        with self.assertRaises(PermissionError):
            service.overview(999)
        for section in ADMIN_SECTIONS:
            with self.subTest(section=section):
                with self.assertRaises(PermissionError):
                    service.section(999, section)
                self.assertIn("siguiente fase", service.section(123, section))
