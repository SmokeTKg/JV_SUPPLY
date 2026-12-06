-- Fase 1: aditiva. El libro wallet_movements y sus importes históricos no se reescriben.
CREATE TABLE IF NOT EXISTS wallets (
    user_id INTEGER PRIMARY KEY REFERENCES users(telegram_id),
    currency TEXT NOT NULL DEFAULT 'USD' CHECK(currency='USD'),
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);
INSERT OR IGNORE INTO wallets(user_id) SELECT telegram_id FROM users;
CREATE TRIGGER IF NOT EXISTS wallet_for_new_user AFTER INSERT ON users
BEGIN INSERT OR IGNORE INTO wallets(user_id) VALUES(NEW.telegram_id); END;

CREATE TABLE IF NOT EXISTS wallet_operations (
    id TEXT PRIMARY KEY NOT NULL CHECK(length(id)=32 AND id NOT GLOB '*[^a-f0-9]*'),
    user_id INTEGER NOT NULL REFERENCES wallets(user_id),
    kind TEXT NOT NULL CHECK(kind IN ('topup','admin_credit','admin_debit')),
    amount_cents INTEGER NOT NULL CHECK(typeof(amount_cents)='integer' AND amount_cents BETWEEN 1 AND 99999999999999),
    status TEXT NOT NULL CHECK(status IN ('pending','confirmed','rejected','cancelled')),
    idempotency_key TEXT NOT NULL CHECK(length(idempotency_key) BETWEEN 1 AND 128),
    movement_id INTEGER UNIQUE REFERENCES wallet_movements(id),
    actor_id INTEGER NOT NULL CHECK(typeof(actor_id)='integer' AND actor_id>0),
    reason TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    UNIQUE(user_id,idempotency_key),
    CHECK((kind='topup' AND status IN ('pending','rejected','cancelled') AND movement_id IS NULL)
       OR (kind IN ('admin_credit','admin_debit') AND status='confirmed' AND movement_id IS NOT NULL))
);
CREATE INDEX IF NOT EXISTS wallet_operations_owner ON wallet_operations(user_id,created_at,id);
CREATE TABLE IF NOT EXISTS wallet_audit (
    id INTEGER PRIMARY KEY,
    operation_id TEXT NOT NULL REFERENCES wallet_operations(id),
    previous_status TEXT CHECK(previous_status IS NULL OR previous_status IN ('pending','confirmed','rejected','cancelled')),
    status TEXT NOT NULL CHECK(status IN ('pending','confirmed','rejected','cancelled')),
    actor_id INTEGER NOT NULL CHECK(typeof(actor_id)='integer' AND actor_id>0),
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    UNIQUE(operation_id,status)
);
CREATE TRIGGER IF NOT EXISTS wallet_operation_link BEFORE INSERT ON wallet_operations
WHEN NEW.movement_id IS NOT NULL
BEGIN
    SELECT CASE WHEN NOT EXISTS (
        SELECT 1 FROM wallet_movements m WHERE m.id=NEW.movement_id AND m.user_id=NEW.user_id
        AND m.currency='USD' AND m.order_id IS NULL
        AND m.idempotency_key='wallet:'||NEW.id
        AND m.kind=CASE NEW.kind WHEN 'admin_credit' THEN 'credit' ELSE 'debit' END
        AND m.amount=(CASE NEW.kind WHEN 'admin_debit' THEN '-' ELSE '' END)
            ||CAST(NEW.amount_cents/100 AS TEXT)||'.'||printf('%02d',NEW.amount_cents%100)
    ) THEN RAISE(ABORT,'Movimiento financiero incompatible') END;
END;
CREATE TRIGGER IF NOT EXISTS wallet_operation_immutable BEFORE UPDATE ON wallet_operations
WHEN NEW.id!=OLD.id OR NEW.user_id!=OLD.user_id OR NEW.kind!=OLD.kind OR NEW.amount_cents!=OLD.amount_cents
 OR NEW.idempotency_key!=OLD.idempotency_key OR NEW.movement_id IS NOT OLD.movement_id
 OR NEW.reason!=OLD.reason OR NEW.created_at!=OLD.created_at
 OR OLD.status!='pending' OR NEW.status NOT IN ('cancelled','rejected')
BEGIN SELECT RAISE(ABORT,'Operacion financiera inmutable'); END;
CREATE TRIGGER IF NOT EXISTS wallet_operation_no_delete BEFORE DELETE ON wallet_operations
BEGIN SELECT RAISE(ABORT,'Operacion financiera inmutable'); END;
CREATE TRIGGER IF NOT EXISTS wallet_audit_insert AFTER INSERT ON wallet_operations
BEGIN INSERT INTO wallet_audit(operation_id,status,actor_id) VALUES(NEW.id,NEW.status,NEW.actor_id); END;
CREATE TRIGGER IF NOT EXISTS wallet_audit_transition AFTER UPDATE ON wallet_operations
BEGIN INSERT INTO wallet_audit(operation_id,previous_status,status,actor_id)
VALUES(NEW.id,OLD.status,NEW.status,NEW.actor_id); END;
CREATE TRIGGER IF NOT EXISTS wallet_audit_consistent BEFORE INSERT ON wallet_audit
WHEN NOT EXISTS(SELECT 1 FROM wallet_operations WHERE id=NEW.operation_id AND status=NEW.status AND actor_id=NEW.actor_id)
BEGIN SELECT RAISE(ABORT,'Auditoria incompatible con la operacion'); END;
CREATE TRIGGER IF NOT EXISTS wallet_audit_no_update BEFORE UPDATE ON wallet_audit
BEGIN SELECT RAISE(ABORT,'Auditoria inmutable'); END;
CREATE TRIGGER IF NOT EXISTS wallet_audit_no_delete BEFORE DELETE ON wallet_audit
BEGIN SELECT RAISE(ABORT,'Auditoria inmutable'); END;
CREATE TRIGGER IF NOT EXISTS wallet_linked_movement_no_update BEFORE UPDATE ON wallet_movements
WHEN EXISTS(SELECT 1 FROM wallet_operations WHERE movement_id=OLD.id)
BEGIN SELECT RAISE(ABORT,'Movimiento confirmado inmutable'); END;
CREATE TRIGGER IF NOT EXISTS wallet_linked_movement_no_delete BEFORE DELETE ON wallet_movements
WHEN EXISTS(SELECT 1 FROM wallet_operations WHERE movement_id=OLD.id)
BEGIN SELECT RAISE(ABORT,'Movimiento confirmado inmutable'); END;
