"""Eventos e inventario en SQLite temporal: sin proveedores ni anuncios reales."""

import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, closing, nullcontext
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

from jv_supply.db.database import Database, SCHEMA_VERSION, validate_payment_schema
from jv_supply.restock_store import RestockStore, added_units, decode_product, encode_product
from tests.test_catalog import example_product


def verified(index: int = 0, stock: str | None = "0"):
    return replace(example_product(index), stock=Decimal(stock) if stock is not None else None,
                   available=Decimal(stock) > 0 if stock is not None else None, market_current=True)


class RestockStoreTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.database = Database(Path(self.temp.name) / "restock.sqlite3")
        self.database.initialize()
        self.store = RestockStore(self.database, "canboso", "test-account")
        self.now = 1000.0

    def sync(self, products: tuple):
        token = self.store.claim_poll(self.now, 60)
        self.assertIsNotNone(token)
        result = self.store.record(token, products, self.now)
        self.now += 60
        return result

    def rows(self, table: str):
        with self.database.connect() as connection:
            return connection.execute(f"SELECT * FROM {table} ORDER BY rowid").fetchall()

    def test_first_123_products_only_establish_baseline(self) -> None:
        self.assertEqual(self.sync(tuple(verified(index, "7") for index in range(123))), 0)
        self.assertEqual(len(self.rows("restock_inventory")), 123)
        self.assertEqual(len(self.rows("restock_events")), 0)
        self.assertEqual(self.store.status()["sync"]["initialized"], 1)

    def test_zero_to_positive_is_restock(self) -> None:
        self.sync((verified(),))
        self.assertEqual(self.sync((verified(stock="9"),)), 1)
        event = self.rows("restock_events")[0]
        self.assertEqual((event["kind"], event["previous_stock"], event["stock"], event["status"]),
                         ("restocked", "0", "9", "pending"))

    def test_positive_increase_is_detected(self) -> None:
        self.sync((verified(stock="2"),))
        self.sync((verified(stock="3"),))
        self.assertEqual(self.rows("restock_events")[0]["kind"], "increase")

    def test_equal_decreasing_and_exhausted_stock_do_not_announce(self) -> None:
        for stock in ("9", "9", "4", "0"):
            self.assertEqual(self.sync((verified(stock=stock),)), 0)
        self.assertEqual(self.rows("restock_inventory")[0]["stock"], "0")

    def test_new_product_is_detected_without_touching_commercial_catalog(self) -> None:
        self.sync((verified(),))
        self.sync((verified(), verified(123, "4")))
        self.assertEqual(self.rows("restock_events")[0]["kind"], "new")
        self.assertEqual(self.rows("restock_events")[0]["status"], "pending")
        self.assertEqual(len(self.rows("products")), 0)

    def test_new_product_with_zero_stock_is_suppressed_but_unknown_stock_waits_for_confirmation(self) -> None:
        self.sync((verified(),))
        self.sync((verified(), verified(1, "0"), verified(2, None)))
        self.assertEqual([row["status"] for row in self.rows("restock_events")], ["suppressed", "pending"])
        self.assertEqual(self.store.pending((verified(), verified(1, "0"), verified(2, None))), [])
        self.sync((verified(), verified(1, "2")))
        self.assertEqual(self.rows("restock_events")[-1]["kind"], "restocked")
        self.assertEqual([row["kind"] for row in self.store.pending((verified(), verified(1, "2")))], ["restocked"])

    def test_unknown_stock_does_not_replace_last_verified_quantity(self) -> None:
        self.sync((verified(stock="3"),))
        self.sync((verified(stock=None),))
        row = self.rows("restock_inventory")[0]
        self.assertEqual((row["stock"], row["verified_at"]), ("3", 1000))
        self.assertEqual(self.sync((verified(stock="3"),)), 0)

    def test_cached_or_historical_data_is_rejected_atomically(self) -> None:
        self.sync((verified(),))
        for current in (False, None):
            with self.subTest(current=current), self.assertRaises(ValueError):
                self.sync((replace(verified(stock="99"), market_current=current),))
            self.now += 60
        self.assertEqual(self.rows("restock_inventory")[0]["stock"], "0")
        self.assertEqual(len(self.rows("restock_events")), 0)

    def test_duplicate_product_ids_are_rejected(self) -> None:
        with self.assertRaises(ValueError):
            self.sync((verified(), verified(stock="3")))
        self.assertEqual(len(self.rows("restock_inventory")), 0)

    def test_repeated_response_token_cannot_create_more_events(self) -> None:
        token = self.store.claim_poll(self.now, 60)
        self.assertEqual(self.store.record(token, (verified(),), self.now), 0)
        self.assertIsNone(self.store.record(token, (verified(stock="9"),), self.now))
        self.assertEqual(self.rows("restock_inventory")[0]["stock"], "0")

    def test_distinct_restock_cycles_have_distinct_event_ids(self) -> None:
        for stock in ("0", "5", "0", "5"):
            self.sync((verified(stock=stock),))
        rows = self.rows("restock_events")
        self.assertEqual(len(rows), 2)
        self.assertNotEqual(rows[0]["id"], rows[1]["id"])

    def test_restart_preserves_baseline_and_pending_events(self) -> None:
        self.sync((verified(),))
        self.sync((verified(stock="5"),))
        self.store = RestockStore(Database(self.database.path), "canboso", "test-account")
        self.assertEqual(self.sync((verified(stock="5"),)), 0)
        self.assertEqual(len(self.rows("restock_events")), 1)

    def test_poll_claim_is_atomic_and_prevents_overlapping_workers(self) -> None:
        def claim(_):
            return RestockStore(self.database, "canboso", "test-account").claim_poll(1000, 60)
        with ThreadPoolExecutor(max_workers=2) as executor:
            tokens = list(executor.map(claim, range(2)))
        self.assertEqual(sum(token is not None for token in tokens), 1)
        self.assertIsNone(self.store.claim_poll(1059, 60))
        self.assertIsNotNone(self.store.claim_poll(1060, 60))

    def test_superseded_poll_result_is_not_applied(self) -> None:
        old = self.store.claim_poll(1000, 60)
        new = self.store.claim_poll(1060, 60)
        self.assertIsNone(self.store.record(old, (verified(stock="99"),), 1061))
        self.assertEqual(self.store.record(new, (verified(stock="3"),), 1061), 0)
        self.assertEqual(self.rows("restock_inventory")[0]["stock"], "3")

    def test_accounts_and_providers_have_independent_baselines(self) -> None:
        self.sync((verified(),))
        for provider, scope in (("canboso", "another-account"), ("other-provider", "test-account")):
            store = RestockStore(self.database, provider, scope)
            token = store.claim_poll(1000, 60)
            self.assertEqual(store.record(token, (verified(stock="9"),), 1000), 0)
        self.assertEqual(len(self.rows("restock_inventory")), 3)
        self.assertEqual(len(self.rows("restock_events")), 0)

    def test_pending_increases_remain_individual_and_exhausted_events_are_suppressed(self) -> None:
        for stock in ("0", "3", "8"):
            self.sync((verified(stock=stock),))
        pending = self.store.pending((verified(stock="8"),))
        self.assertEqual(len(pending), 2)
        self.assertEqual([row["stock"] for row in pending], ["3", "8"])
        self.assertEqual(self.store.pending((verified(stock="0"),)), [])
        self.assertEqual(self.store.status()["events"], {"suppressed": 2})

    def test_batch_claim_is_persistent_and_cannot_be_claimed_twice(self) -> None:
        self.sync((verified(),))
        self.sync((verified(stock="4"),))
        event = self.store.pending((verified(stock="4"),))[0]
        batch = self.store.claim_batch((event["id"],), "@test_channel", self.now)
        self.assertIsNotNone(batch)
        self.assertIsNone(self.store.claim_batch((event["id"],), "@test_channel", self.now))
        restarted = RestockStore(Database(self.database.path), "canboso", "test-account")
        self.assertEqual(restarted.pending((verified(stock="4"),)), [])
        self.assertEqual(restarted.status()["events"], {"sending": 1})

    def test_serialization_preserves_names_decimals_and_excludes_private_fields(self) -> None:
        product = replace(verified(stock="3.5"), name="🔥 API CodeX™ / 30 DÍAS", sold=Decimal("0"),
                          purchase_requirements={"secret": "DO-NOT-STORE"})
        document = encode_product(product)
        restored = decode_product(document)
        self.assertNotIn("DO-NOT-STORE", document)
        self.assertEqual((restored.name, restored.stock, restored.sold, restored.cost),
                         (product.name, product.stock, product.sold, product.cost))
        self.assertFalse(restored.market_current)

    def _create_legacy_database(self, path: Path) -> None:
        # El contexto de sqlite3.Connection gestiona la transacción; closing
        # libera el archivo incluso si falla la preparación de la prueba.
        with closing(sqlite3.connect(path)) as connection:
            with connection, closing(connection.cursor()) as cursor:
                schema = (Path(__file__).parents[1] / "jv_supply/db/schema.sql").read_text(encoding="utf-8")
                cursor.executescript(schema + "\nPRAGMA user_version=1;")
                cursor.execute("INSERT INTO users(telegram_id,first_name) VALUES(123,'Cliente')")
                cursor.execute("INSERT INTO providers(id,name) VALUES('canboso','Canboso')")
                cursor.execute("INSERT INTO products(provider_id,external_id,name,original_cost,currency) VALUES('canboso','original','Nombre Original','7.123','USD')")

    def test_version_one_migration_preserves_existing_data(self) -> None:
        path = Path(self.temp.name) / "legacy.sqlite3"
        self._create_legacy_database(path)
        database = Database(path)
        database.initialize()
        database.initialize()
        with database.connect() as connection:
            with closing(connection.cursor()) as cursor:
                self.assertEqual(cursor.execute("PRAGMA user_version").fetchone()[0], SCHEMA_VERSION)
                self.assertEqual(cursor.execute("SELECT first_name FROM users").fetchone()[0], "Cliente")
                self.assertEqual(tuple(cursor.execute("SELECT name,original_cost FROM products").fetchone()), ("Nombre Original", "7.123"))
                self.assertEqual(cursor.execute("SELECT COUNT(*) FROM restock_inventory").fetchone()[0], 0)

    def test_legacy_sqlite_files_are_released_before_temporary_directory_cleanup(self) -> None:
        real_connect = sqlite3.connect
        expected_validations = {
            "success": ("before_shared", "with_shared", "with_shared"),
            "fixture_exception": (),
            "query_exception": ("before_shared", "with_shared", "with_shared"),
            # La primera validación falla: rollback y migración completa al reintentar.
            "validation_exception": ("before_shared", "before_shared", "with_shared"),
        }
        for scenario in ("success", "fixture_exception", "query_exception", "validation_exception"):
            with self.subTest(scenario=scenario):
                with tempfile.TemporaryDirectory(dir=self.temp.name) as directory:
                    root = Path(directory)
                    path = root / "legacy.sqlite3"
                    # Retiene las conexiones: la prueba no depende del recolector
                    # de basura. Las salidas de emergencia preceden a la limpieza
                    # del directorio si falla alguna aserción de la regresión.
                    with ExitStack() as cleanup:
                        connections = []
                        initializations = 0
                        validation_phases = []

                        def tracked_connect(*args, **kwargs):
                            connection = real_connect(*args, **kwargs)
                            target = args[0] if args else kwargs["database"]
                            connections.append((target, connection))
                            cleanup.callback(connection.close)
                            return connection

                        def tracked_validation(connection, script):
                            phase = ("with_shared" if "CREATE TABLE IF NOT EXISTS bep20_shared_deposits (" in script
                                     else "before_shared")
                            validation_phases.append(phase)
                            return validate_payment_schema(connection, script)

                        with patch("sqlite3.connect", side_effect=tracked_connect), \
                                patch("jv_supply.db.database.validate_payment_schema", side_effect=tracked_validation):
                            if scenario == "fixture_exception":
                                with patch("pathlib.Path.read_text", return_value="INVALID SQL;"):
                                    with self.assertRaises(sqlite3.OperationalError):
                                        self._create_legacy_database(path)
                            else:
                                self._create_legacy_database(path)
                                database = Database(path)
                                initializations += 1
                                if scenario == "validation_exception":
                                    # La referencia de payment_attempts también debe
                                    # cerrarse si falla su inspección, sin depender del GC.
                                    with patch("jv_supply.db.database._payment_objects",
                                               side_effect=RuntimeError("Fallo simulado de validación")):
                                        with self.assertRaisesRegex(RuntimeError, "Fallo simulado de validación"):
                                            database.initialize()
                                else:
                                    database.initialize()
                                initializations += 1
                                database.initialize()
                                expected = self.assertRaises(RuntimeError) if scenario == "query_exception" else nullcontext()
                                with expected:
                                    with database.connect() as connection:
                                        with closing(connection.cursor()) as cursor:
                                            cursor.execute("SELECT * FROM products")
                                            if scenario == "query_exception":
                                                raise RuntimeError("Fallo simulado de consulta")
                                with self.assertRaises(sqlite3.ProgrammingError):
                                    cursor.fetchone()

                        # Verificar primero los cierres de TODAS las conexiones,
                        # tanto de archivo como de referencia en memoria.
                        for index, (target, connection) in enumerate(connections):
                            with self.assertRaises(sqlite3.ProgrammingError,
                                                   msg=f"La conexión {index} a {target!s} sigue abierta"):
                                connection.execute("SELECT 1")
                        file_connections = [(target, connection) for target, connection in connections if target != ":memory:"]
                        reference_connections = [connection for target, connection in connections if target == ":memory:"]
                        # Se conserva el control original de los cuatro accesos
                        # al archivo: fixture, dos inicializaciones y consulta.
                        self.assertEqual(len(file_connections), 1 if scenario == "fixture_exception" else 4)
                        self.assertTrue(all(Path(target).resolve() == path.resolve() for target, _ in file_connections))
                        self.assertEqual(initializations, 0 if scenario == "fixture_exception" else 2)
                        # v17 valida antes y después de añadir el esquema compartido;
                        # una inicialización ya migrada solo valida el esquema actual.
                        # Cada validación, incluso la fallida, abre UNA referencia
                        # efímera cerrada arriba; no abre de nuevo legacy.sqlite3.
                        self.assertEqual(tuple(validation_phases), expected_validations[scenario])
                        self.assertEqual(len(reference_connections), len(validation_phases))
                        self.assertTrue(path.is_file())
                        # Comprueba el bloqueo real en Windows mientras siguen
                        # vivas las referencias a todas las conexiones cerradas.
                        path.unlink()
                        self.assertFalse(path.exists())
                    self.assertEqual(list(root.iterdir()), [])
                self.assertFalse(root.exists())

    def test_added_units_use_exact_decimal_difference(self) -> None:
        for previous, current, expected in (("5", "35", "30"), ("0.1", "0.3", "0.2"),
                                             ("999999999999999999999999999999", "1000000000000000000000000000001", "2")):
            with self.subTest(previous=previous, current=current):
                event = {"kind": "increase", "previous_stock": previous, "stock": current}
                self.assertEqual(added_units(event), Decimal(expected))
        self.assertIsNone(added_units({"kind": "new", "previous_stock": None, "stock": "5"}))
        for stock in ("desconocido", "NaN", "Infinity", "-1", "0"):
            self.assertIsNone(added_units({"kind": "increase", "previous_stock": "0", "stock": stock}))

    def test_individual_queue_gap_is_persistent_and_claimed_atomically(self) -> None:
        self.sync((verified(), verified(1)))
        current = (verified(stock="5"), verified(1, "5"))
        self.sync(current)
        events = self.store.pending(current)
        ids = tuple(event["id"] for event in events)
        self.assertIsNone(self.store.claim_batch(ids, "@test_channel", 1120))
        batch = self.store.claim_batch((ids[0],), "@test_channel", 1120)
        self.store.finish_batch(batch, "sent", message_id=1)
        restarted = RestockStore(Database(self.database.path), "canboso", "test-account")
        self.assertFalse(restarted.notification_due("@test_channel", 1122.9))
        self.assertIsNone(restarted.claim_batch((ids[1],), "@test_channel", 1122.9))
        self.assertIsNotNone(restarted.claim_batch((ids[1],), "@test_channel", 1123))

    def test_unknown_or_unverified_stock_keeps_pending_event_without_publishing(self) -> None:
        self.sync((verified(),))
        self.sync((verified(stock="5"),))
        for products in ((), (verified(stock=None),), (replace(verified(stock="5"), market_current=False),)):
            self.assertEqual(self.store.pending(products), [])
            self.assertEqual(self.store.status()["events"], {"pending": 1})
        self.assertEqual(len(self.store.pending((verified(stock="5"),))), 1)

    def test_new_event_cannot_invent_an_added_quantity(self) -> None:
        self.sync((verified(),))
        self.sync((verified(), verified(1, "3")))
        ready = self.store.pending((verified(), verified(1, "3")))
        self.assertEqual(len(ready), 1)
        self.assertIsNone(added_units(ready[0]))
