"""Conexiones breves: ejecutar los repositorios desde asyncio.to_thread."""

import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path
from typing import Iterator


SCHEMA_VERSION = 17


def extend_wallet_methods(connection, payment_sql, reference_sql):
    """Recrear solo los CHECK de dos tablas, conservando todas sus filas y triggers.

    SQLite no admite ALTER CHECK. Se usa el procedimiento de reconstrucción
    transaccional con FK desactivadas SOLO en esta conexión de migración.
    No se renombra el padre: las referencias de las tablas hijas no cambian.
    """
    old = []
    for table in ('payment_attempts', 'payment_bindings'):
        row = connection.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone()
        if row is not None and "'wallet'" not in row[0]:
            old.append(table)
    if not old:
        return
    previous_sql = reference_sql.replace("('binance_pay','usdt_bep20','wallet')", "('binance_pay','usdt_bep20')")
    validate_payment_schema(connection, previous_sql)
    for table in old:
        triggers = [row[0] for row in connection.execute("SELECT sql FROM sqlite_master WHERE type='trigger' AND tbl_name=?", (table,))]
        start = payment_sql.index('CREATE TABLE IF NOT EXISTS '+table+' (')
        end = payment_sql.index('\n);', start)+3
        connection.execute('CREATE TEMP TABLE migrate_wallet_rows AS SELECT * FROM '+table)
        connection.execute('DROP TABLE '+table)
        execute_migration(connection, payment_sql[start:end])
        connection.execute('INSERT INTO '+table+' SELECT * FROM temp.migrate_wallet_rows')
        connection.execute('DROP TABLE temp.migrate_wallet_rows')
        for trigger in triggers:
            execute_migration(connection, trigger)
    execute_migration(connection, payment_sql)


class SchemaCompatibilityError(RuntimeError):
    """El esquema encontrado no permite una migración segura sin intervención."""


def execute_migration(connection, script):
    """Ejecutar dentro de la transacción existente, sin el commit de executescript.

    complete_statement respeta comillas, comentarios y los BEGIN/END de triggers.
    También admite varias sentencias en una misma línea.
    """
    statement = []
    for character in script:
        statement.append(character)
        if character == ";" and sqlite3.complete_statement("".join(statement)):
            with closing(connection.execute("".join(statement))):
                pass
            statement.clear()
    if "".join(statement).strip():
        with closing(connection.execute("".join(statement))):
            pass


def _payment_objects(connection):
    with closing(connection.execute("SELECT type,name,sql FROM sqlite_master "
                                    "WHERE (tbl_name IN ('payment_attempts','payment_events','payment_bindings',"
                                    "'payment_receipts','payment_credits','payment_claims','checkout_items',"
                                    "'checkout_fulfillments','purchase_jobs','personal_pay_read_gates','personal_pay_reviews',"
                                    "'personal_pay_amounts','personal_pay_monitor_cache','personal_pay_state','personal_pay_candidate_evidence',"
                                    "'wallet_payment_links','wallet_purchase_refunds','bep20_deposits','bep20_tx_claims',"
                                    "'bep20_shared_deposits','bep20_shared_observations') "
                                    "OR name IN ('checkout_order_transition','checkout_delivery_immutable')) AND sql IS NOT NULL")) as cursor:
        return {(kind, name): " ".join(sql.split()) for kind, name, sql in cursor.fetchall()}


def validate_payment_schema(connection, script):
    stars = connection.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='stars_scope'").fetchone()
    if stars:
        from ..stars_schema import stars_reference
        script = stars_reference(script)
    gateway = connection.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='nowpayments_finance_scope'").fetchone()
    if gateway:
        from ..nowpayments_polling import gateway_reference, NowPaymentsPolling
        script = gateway_reference(script)
        NowPaymentsPolling._validate_settlement_schema(connection)
    manual=connection.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='manual_binance_scope'").fetchone()
    if manual:
        from ..payments import manual_binance_reference,MANUAL_BINANCE_SQL,validate_manual_binance
        script=manual_binance_reference(script)+'\n'+MANUAL_BINANCE_SQL
        validate_manual_binance(connection)
    # La referencia se deriva del mismo DDL, sin duplicar columnas ni restricciones.
    # Esta conexión solo crea un esquema vacío en memoria y siempre se cierra.
    with closing(sqlite3.connect(":memory:")) as expected:
        expected.executescript(Path(__file__).with_name('schema.sql').read_text(encoding='utf-8'))
        expected.executescript(Path(__file__).with_name('storefront.sql').read_text(encoding='utf-8'))
        expected.executescript(script)
        required = _payment_objects(expected)
    actual = _payment_objects(connection)
    if not required or any(actual.get(key) != value for key, value in required.items()):
        raise SchemaCompatibilityError("payment_attempts: esquema incompatible; no se actualizará la versión ni se reemplazarán datos.")
    if stars:
        # Validar tambien todas las restricciones de la extension opcional.
        with closing(sqlite3.connect(':memory:')) as reference:
            execute_migration(reference,Path(__file__).with_name('schema.sql').read_text(encoding='utf-8'))
            execute_migration(reference,Path(__file__).with_name('storefront.sql').read_text(encoding='utf-8'))
            execute_migration(reference,script)
            execute_migration(reference,Path(__file__).with_name('stars.sql').read_text(encoding='utf-8'))
            for kind,name,sql in reference.execute("SELECT type,name,sql FROM sqlite_master WHERE name LIKE 'stars_%' AND sql IS NOT NULL"):
                row = connection.execute('SELECT sql FROM sqlite_master WHERE type=? AND name=?',(kind,name)).fetchone()
                if row is None or ' '.join(row[0].split())!=' '.join(sql.split()):
                    raise SchemaCompatibilityError('Stars schema incompatible; no se reparara silenciosamente.')
    for kind, table in required:
        if kind != 'table':
            continue
        # Los nombres salen exclusivamente del DDL local, nunca de entradas del cliente.
        with closing(connection.execute(f"PRAGMA foreign_key_check({table})")) as cursor:
            foreign_errors = cursor.fetchall()
        with closing(connection.execute(f"PRAGMA quick_check({table})")) as cursor:
            integrity = [row[0] for row in cursor.fetchall()]
        if foreign_errors or integrity != ["ok"]:
            raise SchemaCompatibilityError("payment_attempts: integridad incompatible; no se actualizará la versión ni se modificarán registros.")


class Database:
    def __init__(self, path: Path) -> None:
        self.path = path

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        connection = sqlite3.connect(self.path, timeout=5)
        try:
            connection.row_factory = sqlite3.Row
            with closing(connection.execute("PRAGMA foreign_keys = ON")):
                pass
            with connection:
                yield connection
        finally:
            connection.close()

    def initialize(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as connection:
            with closing(connection.execute("PRAGMA journal_mode = WAL")):
                pass
            if connection.execute('PRAGMA user_version').fetchone()[0] < 16:
                connection.execute('PRAGMA foreign_keys=OFF')
            # Reservar antes de leer la versión: dos inicializaciones no migran
            # sobre una versión observada antes de que terminase la otra.
            with closing(connection.execute("BEGIN IMMEDIATE")):
                pass
            with closing(connection.execute("PRAGMA user_version")) as cursor:
                version = cursor.fetchone()[0]
            if version > SCHEMA_VERSION:
                raise RuntimeError("La base de datos pertenece a una versión más reciente.")
            payment_sql = Path(__file__).with_name("payment_attempts.sql").read_text(encoding="utf-8")
            legacy_sql = Path(__file__).with_name("payment_attempts_v9.sql").read_text(encoding="utf-8")
            with closing(connection.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='payment_attempts'")) as cursor:
                original = cursor.fetchone()
            legacy_payments = original is not None and "'unpaid'" in original[0]
            if version < SCHEMA_VERSION:
                scripts = []
                if version == 0:
                    scripts.append("schema.sql")
                if version < 2:
                    scripts.append("restock.sql")
                if version < 3:
                    scripts.append("notifications.sql")
                if version < 4:
                    scripts.append("operational_chats.sql")
                if version < 5:
                    scripts.append("legacy_recipients.sql")
                if version < 6:
                    scripts.append("catalog_cache.sql")
                if version < 7:
                    scripts.append("storefront.sql")
                if version < 8:
                    scripts.append("wallet.sql")
                if version < 9:
                    scripts.append("payment_attempts.sql")
                for name in scripts:
                    script = (legacy_sql if legacy_payments else payment_sql) if name == "payment_attempts.sql" else Path(__file__).with_name(name).read_text(encoding="utf-8")
                    execute_migration(connection, script)
            if legacy_payments:
                if version >= 10:
                    raise SchemaCompatibilityError("payment_attempts: esquema incompatible con la version actual.")
                execute_migration(connection, legacy_sql)
                validate_payment_schema(connection, legacy_sql)
                execute_migration(connection, """
                    DROP TRIGGER payment_attempt_initial;
                    DROP TRIGGER payment_attempt_immutable;
                    DROP TRIGGER payment_attempt_no_delete;
                    DROP INDEX payment_attempts_owner;
                    ALTER TABLE payment_attempts RENAME TO payment_attempts_v9;
                """)
                execute_migration(connection, payment_sql)
                # Identidades, importes, fechas e idempotencia se conservan.
                # Cada conversion de estado queda registrada por los triggers nuevos.
                execute_migration(connection, """
                    INSERT INTO payment_attempts(id,user_id,method,purpose,context_key,amount_minor,scale,currency,
                        idempotency_key,created_at,expires_at,external_reference)
                    SELECT id,user_id,method,purpose,context_key,amount_minor,scale,currency,
                        idempotency_key,created_at,expires_at,external_reference FROM payment_attempts_v9 ORDER BY rowid;
                    UPDATE payment_attempts SET status='expired' WHERE id IN
                        (SELECT id FROM payment_attempts_v9 WHERE status='expired');
                    UPDATE payment_attempts SET status='cancelled' WHERE id IN
                        (SELECT id FROM payment_attempts_v9 WHERE status='cancelled');
                    DROP TABLE payment_attempts_v9;
                """)
            elif version < 10:
                # v13 solo añade metadatos de lectura; no reparar ni reejecutar
                # silenciosamente el DDL financiero de una base v10-v12.
                execute_migration(connection, payment_sql)
            # Comprobar incluso la versión actual: una tabla con el mismo nombre
            # no prueba que existan sus restricciones financieras.
            checkout_sql = Path(__file__).with_name('checkout.sql').read_text(encoding='utf-8')
            if version < 11:
                execute_migration(connection, checkout_sql)
            jobs_sql = Path(__file__).with_name('purchase_jobs.sql').read_text(encoding='utf-8')
            if version < 12:
                execute_migration(connection, jobs_sql)
            personal_sql = Path(__file__).with_name('personal_pay_reviews.sql').read_text(encoding='utf-8')
            if version < 13:
                execute_migration(connection, personal_sql)
            amounts_sql = Path(__file__).with_name('personal_pay_amounts.sql').read_text(encoding='utf-8')
            if version < 14:
                execute_migration(connection, amounts_sql)
            state_sql = Path(__file__).with_name('personal_pay_state.sql').read_text(encoding='utf-8')
            if version < 15:
                execute_migration(connection, state_sql)
            reference_sql = payment_sql+'\n'+checkout_sql+'\n'+jobs_sql+'\n'+personal_sql+'\n'+amounts_sql+'\n'+state_sql
            if version < 16:
                extend_wallet_methods(connection, payment_sql, reference_sql)
            commerce_sql = Path(__file__).with_name('wallet_bep20.sql').read_text(encoding='utf-8')
            if version < 16:
                execute_migration(connection, commerce_sql)
            shared_sql = Path(__file__).with_name('bep20_shared.sql').read_text(encoding='utf-8')
            if version < 17:
                validate_payment_schema(connection, reference_sql+'\n'+commerce_sql)
                execute_migration(connection, shared_sql)
            validate_payment_schema(connection, reference_sql+'\n'+commerce_sql+'\n'+shared_sql)
            if connection.execute('PRAGMA foreign_key_check').fetchall():
                raise SchemaCompatibilityError('Relaciones SQLite incompatibles; migración revertida.')
            if version < SCHEMA_VERSION:
                with closing(connection.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")):
                    pass
