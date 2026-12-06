"""Reinicialización segura: datos sintéticos y SQLite exclusivamente temporal."""

import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

from jv_supply.db.database import Database, SCHEMA_VERSION, SchemaCompatibilityError, execute_migration
from jv_supply.money import Money
from jv_supply.payments import PaymentAttempts
from jv_supply.users import UserRepository
from jv_supply.wallet import WalletRepository


ROOT = Path(__file__).parents[1]/"jv_supply/db"
SCRIPTS = ("schema.sql", "restock.sql", "notifications.sql", "operational_chats.sql", "legacy_recipients.sql",
           "catalog_cache.sql", "storefront.sql", "wallet.sql", "payment_attempts.sql")


class DatabaseMigrationTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.database = Database(self.root/"migration.sqlite3")

    def legacy(self, version, *, name="migration.sqlite3", payment_script=None):
        database = Database(self.root/name)
        scripts = [(ROOT/script).read_text(encoding="utf-8") for script in SCRIPTS[:version]]
        if version == 9 and payment_script is not None:
            scripts[-1] = payment_script
        with database.connect() as connection:
            connection.executescript("BEGIN IMMEDIATE;\n"+"\n".join(scripts)+f"\nPRAGMA user_version={version};\nCOMMIT;")
        return database

    def seed(self, database):
        for user in (101, 202):
            UserRepository(database).register(user, "Cliente simulado", None)
        with database.connect() as connection:
            connection.execute("INSERT INTO providers(id,name) VALUES('canboso','Simulado')")
            connection.execute("INSERT INTO products(id,provider_id,external_id,name,original_cost,currency) VALUES(1,'canboso','original','Producto original','10','USD')")
            connection.execute("""INSERT INTO orders(id,user_id,product_id,idempotency_key,status,original_cost,sale_price,
                commission,net_profit,currency,price_source) VALUES(1,101,1,'synthetic-order','completed','10','13','0','3','USD','global')""")
            connection.execute("INSERT INTO wallet_movements(user_id,currency,amount,kind,idempotency_key) VALUES(101,'USD','20.00','credit','synthetic-credit')")
            connection.execute("INSERT INTO wallet_movements(user_id,currency,amount,kind,idempotency_key,order_id) VALUES(101,'USD','-13.00','debit','synthetic-debit',1)")
            tables = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if "wallet_operations" in tables:
            WalletRepository(database).request_topup(101, Decimal("5.00"), "pending-request")
        if "payment_attempts" in tables:
            for user, method in ((101, "binance_pay"), (202, "usdt_bep20")):
                PaymentAttempts(database).create(user, method, Money(Decimal("13.00"), "USD"), "checkout", "original-key", "same-key")

    def snapshot(self, database=None):
        with (database or self.database).connect() as connection:
            tables = [row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
            return {table: [tuple(row) for row in connection.execute(f'SELECT * FROM "{table}" ORDER BY rowid')] for table in tables}

    def version(self, database=None):
        with (database or self.database).connect() as connection:
            return connection.execute("PRAGMA user_version").fetchone()[0]

    def test_empty_database_creates_all_migrations_and_unpaid_attempt_schema(self):
        self.database.initialize()
        self.assertEqual(self.version(), SCHEMA_VERSION)
        rows = self.snapshot()
        for table in ("users", "wallet_movements", "orders", "wallets", "wallet_operations", "payment_attempts"):
            self.assertEqual(rows[table], [], f"Se inventaron registros en {table}")
        with self.database.connect() as connection:
            names = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE tbl_name='payment_attempts'")}
        self.assertTrue({"payment_attempts", "payment_attempts_owner", "payment_attempt_initial",
                         "payment_attempt_immutable", "payment_attempt_no_delete"} <= names)

    def test_repeated_initialization_preserves_every_user_balance_movement_order_and_attempt(self):
        self.database.initialize()
        self.seed(self.database)
        before = self.snapshot()
        for _ in range(3):
            self.database.initialize()
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(WalletRepository(self.database).available(101), Money(Decimal("7.00"), "USD"))
        self.assertEqual(WalletRepository(self.database).available(202), Money(Decimal("0.00"), "USD"))
        with self.database.connect() as connection:
            rows = connection.execute("SELECT user_id,method,status FROM payment_attempts ORDER BY user_id").fetchall()
        self.assertEqual([tuple(row) for row in rows], [(101, "binance_pay", "pending"), (202, "usdt_bep20", "pending")])

    def test_real_legacy_versions_one_through_eight_upgrade_without_rewriting_existing_rows(self):
        for version in range(1, 9):
            with self.subTest(version=version):
                database = self.legacy(version, name=f"version-{version}.sqlite3")
                self.seed(database)
                before = self.snapshot(database)
                database.initialize()
                database.initialize()
                after = self.snapshot(database)
                self.assertEqual(self.version(database), SCHEMA_VERSION)
                for table, rows in before.items():
                    if version < 5 and table in ("operational_chats", "notification_preferences"):
                        # La migración histórica v5 registra los usuarios antiguos.
                        self.assertEqual({row[0] for row in after[table]}, {101, 202})
                        continue
                    self.assertEqual(after[table], rows, f"Se modificó {table} al migrar v{version}")

    def test_existing_original_payment_ddl_and_older_version_are_compatible(self):
        # Simular exactamente el DDL previo a IF NOT EXISTS, conservando registros.
        old = (ROOT/"payment_attempts.sql").read_text(encoding="utf-8").replace(" IF NOT EXISTS", "")
        self.legacy(9, payment_script=old)
        self.seed(self.database)
        before = self.snapshot()
        with self.database.connect() as connection:
            connection.execute("PRAGMA user_version=8")
        self.database.initialize()
        self.assertEqual(self.version(), SCHEMA_VERSION)
        after = self.snapshot()
        for table, rows in before.items():
            self.assertEqual(after[table], rows)
        for table in ('payment_claims','checkout_items','checkout_fulfillments'):
            self.assertEqual(after[table], [])

    def test_downgraded_version_markers_do_not_duplicate_or_replace_existing_payment_data(self):
        self.database.initialize()
        self.seed(self.database)
        before = self.snapshot()
        for version in (3, 5, 6, 8):
            with self.subTest(version=version):
                with self.database.connect() as connection:
                    connection.execute(f"PRAGMA user_version={version}")
                self.database.initialize()
                self.assertEqual(self.version(), SCHEMA_VERSION)
                self.assertEqual(self.snapshot(), before)

    def test_payment_script_can_be_executed_twice_without_touching_data_or_guards(self):
        self.database.initialize()
        self.seed(self.database)
        before = self.snapshot()
        script = (ROOT/"payment_attempts.sql").read_text(encoding="utf-8")
        with self.database.connect() as connection:
            execute_migration(connection, script)
            execute_migration(connection, script)
        self.assertEqual(self.snapshot(), before)
        with self.assertRaises(sqlite3.IntegrityError), self.database.connect() as connection:
            connection.execute("UPDATE payment_attempts SET status='paid'")

    def test_missing_payment_indexes_and_guards_are_added_during_upgrade_without_recreating_table(self):
        self.database.initialize()
        self.seed(self.database)
        before = self.snapshot()
        with self.database.connect() as connection:
            connection.executescript("DROP INDEX payment_attempts_owner; DROP TRIGGER payment_attempt_initial; "
                                     "DROP TRIGGER payment_attempt_immutable; DROP TRIGGER payment_attempt_no_delete; PRAGMA user_version=8;")
        self.database.initialize()
        self.assertEqual(self.snapshot(), before)
        for sql in ("UPDATE payment_attempts SET amount_minor=1", "DELETE FROM payment_attempts"):
            with self.subTest(sql=sql), self.assertRaises(sqlite3.IntegrityError), self.database.connect() as connection:
                connection.execute(sql)

    def test_current_version_with_missing_guard_fails_without_overwriting_data(self):
        self.database.initialize()
        self.seed(self.database)
        before = self.snapshot()
        with self.database.connect() as connection:
            connection.execute("DROP TRIGGER payment_attempt_immutable")
        with self.assertRaisesRegex(SchemaCompatibilityError, "esquema incompatible"):
            self.database.initialize()
        self.assertEqual(self.version(), SCHEMA_VERSION)
        self.assertEqual(self.snapshot(), before)

    def test_incompatible_existing_table_blocks_upgrade_without_forcing_version_or_data_changes(self):
        script = (ROOT/"payment_attempts.sql").read_text(encoding="utf-8").replace(
            "amount_minor BETWEEN 1 AND 999999999999999999", "amount_minor BETWEEN 0 AND 999999999999999999")
        self.legacy(9, payment_script=script)
        self.seed(self.database)
        before = self.snapshot()
        with self.database.connect() as connection:
            connection.execute("PRAGMA user_version=8")
        with self.assertRaises(SchemaCompatibilityError):
            self.database.initialize()
        self.assertEqual(self.version(), 8)
        self.assertEqual(self.snapshot(), before)

    def test_existing_trigger_with_same_name_but_weaker_behavior_is_not_silently_accepted(self):
        self.database.initialize()
        self.seed(self.database)
        before = self.snapshot()
        with self.database.connect() as connection:
            connection.executescript("DROP TRIGGER payment_attempt_immutable; "
                "CREATE TRIGGER payment_attempt_immutable BEFORE UPDATE ON payment_attempts BEGIN SELECT 1; END; PRAGMA user_version=8;")
        with self.assertRaises(SchemaCompatibilityError):
            self.database.initialize()
        self.assertEqual(self.version(), 8)
        self.assertEqual(self.snapshot(), before)

    def test_failure_after_payment_creation_rolls_back_all_objects_version_and_rows(self):
        self.legacy(8)
        self.seed(self.database)
        before = self.snapshot()
        original = Path.read_text
        def invalid(path, *args, **kwargs):
            text = original(path, *args, **kwargs)
            return text+"\nINVALID SQL;" if path.name == "payment_attempts.sql" else text
        with patch.object(Path, "read_text", new=invalid), self.assertRaises(sqlite3.OperationalError):
            self.database.initialize()
        self.assertEqual(self.version(), 8)
        self.assertEqual(self.snapshot(), before)
        with self.database.connect() as connection:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM sqlite_master WHERE tbl_name='payment_attempts'").fetchone()[0], 0)
        self.database.initialize()

    def test_orphan_payment_rows_are_detected_without_deleting_them_or_advancing_version(self):
        self.database.initialize()
        self.seed(self.database)
        with closing(sqlite3.connect(self.database.path)) as connection, connection:
            connection.execute("PRAGMA foreign_keys=OFF")
            connection.execute("PRAGMA user_version=8")
            connection.execute("""INSERT INTO payment_attempts(id,user_id,method,purpose,context_key,amount_minor,scale,currency,
                idempotency_key,created_at,expires_at) VALUES(? ,303,'binance_pay','checkout','original',1300,2,'USD','orphan',1,601)""", ("f"*32,))
        before = self.snapshot()
        with self.assertRaisesRegex(SchemaCompatibilityError, "integridad incompatible"):
            self.database.initialize()
        self.assertEqual(self.version(), 8)
        self.assertEqual(self.snapshot(), before)

    def test_preexisting_invalid_amount_is_detected_without_silently_repairing_history(self):
        self.database.initialize()
        self.seed(self.database)
        with self.database.connect() as connection:
            connection.execute("PRAGMA ignore_check_constraints=ON")
            connection.execute("PRAGMA user_version=8")
            connection.execute("""INSERT INTO payment_attempts(id,user_id,method,purpose,context_key,amount_minor,scale,currency,
                idempotency_key,created_at,expires_at) VALUES(?,101,'binance_pay','checkout','original',0,2,'USD','invalid',1,601)""", ("f"*32,))
        before = self.snapshot()
        with self.assertRaisesRegex(SchemaCompatibilityError, "integridad incompatible"):
            self.database.initialize()
        self.assertEqual(self.version(), 8)
        self.assertEqual(self.snapshot(), before)

    def test_script_executor_preserves_trigger_bodies_literals_comments_and_same_line_statements(self):
        self.database.initialize()
        script = """-- Un comentario; no es otra sentencia.
            CREATE TABLE parser_test(value TEXT); CREATE TABLE parser_audit(value TEXT);
            CREATE TRIGGER parser_trigger AFTER INSERT ON parser_test BEGIN
                INSERT INTO parser_audit VALUES('trigger; one'); INSERT INTO parser_audit VALUES('trigger; two');
            END;
            INSERT INTO parser_test VALUES('original; value'); -- Comentario final sin sentencia
        """
        with self.database.connect() as connection:
            execute_migration(connection, script)
            self.assertEqual(connection.execute("SELECT value FROM parser_test").fetchone()[0], "original; value")
            self.assertEqual([r[0] for r in connection.execute("SELECT value FROM parser_audit ORDER BY rowid")], ["trigger; one", "trigger; two"])

    def test_concurrent_initializers_recheck_version_and_preserve_owner_isolation(self):
        self.database.initialize()
        self.seed(self.database)
        before = self.snapshot()
        with self.database.connect() as connection:
            connection.execute("PRAGMA user_version=8")
        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(lambda _: Database(self.database.path).initialize(), range(8)))
        self.assertEqual(self.version(), SCHEMA_VERSION)
        self.assertEqual(self.snapshot(), before)
        with self.database.connect() as connection:
            attempts = connection.execute("SELECT id,user_id FROM payment_attempts ORDER BY user_id").fetchall()
        store = PaymentAttempts(self.database)
        self.assertIsNone(store.get(202, attempts[0]["id"]))
        self.assertIsNone(store.get(101, attempts[1]["id"]))

    def test_failed_validation_closes_connections_and_allows_windows_rename(self):
        self.database.initialize()
        with self.database.connect() as connection:
            connection.execute("DROP TRIGGER payment_attempt_initial")
        with self.assertRaises(SchemaCompatibilityError):
            self.database.initialize()
        renamed = self.database.path.with_suffix(".released")
        self.database.path.rename(renamed)
        renamed.rename(self.database.path)
        with self.database.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            self.assertEqual(connection.execute("PRAGMA user_version").fetchone()[0], SCHEMA_VERSION)
