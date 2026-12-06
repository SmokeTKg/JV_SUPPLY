"""Migracion opcional explicita: no abre ni modifica SQLite al importar."""

from pathlib import Path

from .db.database import execute_migration, SchemaCompatibilityError


TABLES = ('payment_attempts','payment_bindings','payment_receipts','checkout_fulfillments')


def _supplier_topup_reference():
    import sqlite3
    from contextlib import closing
    script=Path(__file__).with_name('db').joinpath('supplier_topups.sql').read_text(encoding='utf-8')
    query="SELECT type,name,sql FROM sqlite_master WHERE tbl_name IN ('supplier_topup_waits','supplier_topup_notices') AND sql IS NOT NULL"
    with closing(sqlite3.connect(':memory:')) as reference:
        execute_migration(reference,script)
        expected={(r[0],r[1]):' '.join(r[2].split()) for r in reference.execute(query)}
    return query,expected


def _validate_supplier_topups(connection,reference):
    query,expected=reference
    actual={(r[0],r[1]):' '.join(r[2].split()) for r in connection.execute(query)}
    if (actual!=expected or connection.execute('PRAGMA foreign_key_check(supplier_topup_waits)').fetchall()
            or connection.execute('PRAGMA foreign_key_check(supplier_topup_notices)').fetchall()):
        raise SchemaCompatibilityError('Supplier wait schema requires explicit reviewed migration')


def validate_supplier_topups(database):
    """Solo lectura comercial; referencia vacia en memoria, siempre cerrada."""
    reference=_supplier_topup_reference()
    with database.connect() as connection:
        _validate_supplier_topups(connection,reference)


def install_supplier_topups(database):
    """Migracion aditiva EXPLICITA, despues de respaldo y aprobacion. Nunca al arrancar."""
    script=Path(__file__).with_name('db').joinpath('supplier_topups.sql').read_text(encoding='utf-8')
    reference=_supplier_topup_reference()
    with database.connect() as connection:
        connection.execute('BEGIN IMMEDIATE')
        if not connection.execute("SELECT 1 FROM sqlite_master WHERE name='purchase_jobs'").fetchone():
            raise SchemaCompatibilityError('Existing purchase_jobs required')
        execute_migration(connection,script)
        _validate_supplier_topups(connection,reference)


def stars_reference(script):
    return script.replace("('binance_pay','usdt_bep20','wallet')",
        "('binance_pay','usdt_bep20','wallet','telegram_stars')").replace(
        "CHECK(source='simulation')", "CHECK(source IN ('simulation','telegram_stars','stars_test'))").replace(
        "CHECK(source IN ('simulation','nowpayments_live','nowpayments_test'))",
        "CHECK(source IN ('simulation','telegram_stars','stars_test','nowpayments_live','nowpayments_test'))")


def install_stars(database, *, origin, bot_id, actor_id):
    """Requiere copia de seguridad/aplicacion autorizada. Conserva filas y UNIQUE.

    Solo cuatro CHECK se amplian. No se renombra el padre ni se ejecutan triggers
    de eventos al copiar. FK desactivadas exclusivamente en esta transaccion;
    se comprueban todas antes de commit. El bot no llama esta funcion.
    """
    from .db.database import validate_payment_schema
    if (origin not in ('live','test') or type(bot_id) is not int or bot_id<=0
            or type(actor_id) is not int or actor_id<=0):
        raise ValueError('invalid_stars_scope')
    reference = '\n'.join(Path(__file__).with_name('db').joinpath(name).read_text(encoding='utf-8') for name in (
        'payment_attempts.sql','checkout.sql','purchase_jobs.sql','personal_pay_reviews.sql',
        'personal_pay_amounts.sql','personal_pay_state.sql','wallet_bep20.sql','bep20_shared.sql'))
    with database.connect() as connection:
        connection.execute('PRAGMA foreign_keys=OFF')
        connection.execute('BEGIN IMMEDIATE')
        validate_payment_schema(connection,reference)
        exists = connection.execute("SELECT 1 FROM sqlite_master WHERE name='stars_scope'").fetchone()
        if exists:
            scope = connection.execute('SELECT origin,bot_id,actor_id FROM stars_scope WHERE id=1').fetchone()
            if not scope or tuple(scope)!=(origin,bot_id,actor_id):
                raise ValueError('stars_scope_mismatch')
            return
        if origin=='live' and connection.execute("SELECT 1 FROM payment_receipts WHERE source='simulation' LIMIT 1").fetchone():
            raise ValueError('separate_simulation_history_before_live')
        for table in TABLES:
            ddl = connection.execute('SELECT sql FROM sqlite_master WHERE type=\'table\' AND name=?',(table,)).fetchone()[0]
            objects = [r[0] for r in connection.execute("SELECT sql FROM sqlite_master WHERE type IN ('index','trigger') AND sql IS NOT NULL AND tbl_name=? "
                "ORDER BY CASE type WHEN 'index' THEN 0 ELSE 1 END",(table,))]
            connection.execute('CREATE TEMP TABLE stars_migrate_rows AS SELECT * FROM '+table)
            connection.execute('DROP TABLE '+table)
            connection.execute(stars_reference(ddl))
            connection.execute('INSERT INTO '+table+' SELECT * FROM temp.stars_migrate_rows')
            connection.execute('DROP TABLE temp.stars_migrate_rows')
            for sql in objects:
                execute_migration(connection,sql)
        execute_migration(connection,Path(__file__).with_name('db').joinpath('stars.sql').read_text(encoding='utf-8'))
        connection.execute('INSERT INTO stars_scope VALUES(1,?,?,?)',(origin,bot_id,actor_id))
        connection.execute('INSERT INTO stars_scan(id) VALUES(1)')
        validate_payment_schema(connection,reference)
        if connection.execute('PRAGMA foreign_key_check').fetchall():
            raise SchemaCompatibilityError('Stars migration foreign key mismatch')
