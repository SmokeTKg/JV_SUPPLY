-- Fase 3: un solo registro de intentos. No habilita transportes ni cobros reales.
CREATE TABLE IF NOT EXISTS payment_attempts (
    id TEXT PRIMARY KEY NOT NULL CHECK(length(id)=32 AND id NOT GLOB '*[^a-f0-9]*'),
    user_id INTEGER NOT NULL REFERENCES users(telegram_id),
    method TEXT NOT NULL CHECK(method IN ('binance_pay','usdt_bep20','wallet')),
    purpose TEXT NOT NULL CHECK(purpose IN ('checkout','topup')),
    context_key TEXT NOT NULL CHECK(length(context_key) BETWEEN 1 AND 128),
    amount_minor INTEGER NOT NULL CHECK(typeof(amount_minor)='integer' AND amount_minor BETWEEN 1 AND 999999999999999999),
    scale INTEGER NOT NULL CHECK(typeof(scale)='integer' AND scale BETWEEN 0 AND 6),
    currency TEXT NOT NULL CHECK(currency IN ('USD','HNL','EUR','JPY','VND','KWD')),
    status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending','verifying','paid','expired','failed','cancelled')),
    idempotency_key TEXT NOT NULL CHECK(length(idempotency_key) BETWEEN 1 AND 128),
    created_at INTEGER NOT NULL CHECK(typeof(created_at)='integer'),
    expires_at INTEGER NOT NULL CHECK(typeof(expires_at)='integer' AND expires_at>created_at),
    external_reference TEXT UNIQUE CHECK(external_reference IS NULL),
    UNIQUE(user_id,idempotency_key)
);
CREATE INDEX IF NOT EXISTS payment_attempts_owner ON payment_attempts(user_id,created_at,id);
CREATE TRIGGER IF NOT EXISTS payment_attempt_initial BEFORE INSERT ON payment_attempts
WHEN NEW.status!='pending'
BEGIN SELECT RAISE(ABORT,'El intento debe iniciar sin pago'); END;
CREATE TRIGGER IF NOT EXISTS payment_attempt_immutable BEFORE UPDATE ON payment_attempts
WHEN NEW.id!=OLD.id OR NEW.user_id!=OLD.user_id OR NEW.method!=OLD.method
 OR NEW.purpose!=OLD.purpose OR NEW.context_key!=OLD.context_key
 OR NEW.amount_minor!=OLD.amount_minor OR NEW.scale!=OLD.scale OR NEW.currency!=OLD.currency
 OR NEW.idempotency_key!=OLD.idempotency_key OR NEW.created_at!=OLD.created_at
 OR NEW.expires_at!=OLD.expires_at OR NEW.external_reference IS NOT OLD.external_reference
 OR NOT ((OLD.status='pending' AND NEW.status IN ('verifying','expired','cancelled'))
      OR (OLD.status='verifying' AND NEW.status IN ('pending','paid','expired','failed','cancelled')))
BEGIN SELECT RAISE(ABORT,'Intento de demostracion inmutable'); END;
CREATE TRIGGER IF NOT EXISTS payment_attempt_no_delete BEFORE DELETE ON payment_attempts
BEGIN SELECT RAISE(ABORT,'El intento se conserva para auditoria'); END;

CREATE TABLE IF NOT EXISTS payment_events (
    id INTEGER PRIMARY KEY,
    attempt_id TEXT NOT NULL REFERENCES payment_attempts(id),
    previous_status TEXT,
    status TEXT NOT NULL CHECK(status IN ('pending','verifying','paid','expired','failed','cancelled')),
    reason TEXT NOT NULL DEFAULT 'state_transition' CHECK(length(reason) BETWEEN 1 AND 64),
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);
CREATE TRIGGER IF NOT EXISTS payment_event_insert AFTER INSERT ON payment_attempts
BEGIN INSERT INTO payment_events(attempt_id,status) VALUES(NEW.id,NEW.status); END;
CREATE TRIGGER IF NOT EXISTS payment_event_transition AFTER UPDATE OF status ON payment_attempts
BEGIN INSERT INTO payment_events(attempt_id,previous_status,status) VALUES(NEW.id,OLD.status,NEW.status); END;
CREATE TRIGGER IF NOT EXISTS payment_event_no_update BEFORE UPDATE ON payment_events
BEGIN SELECT RAISE(ABORT,'Auditoria inmutable'); END;
CREATE TRIGGER IF NOT EXISTS payment_event_consistent BEFORE INSERT ON payment_events
WHEN NOT EXISTS(SELECT 1 FROM payment_attempts WHERE id=NEW.attempt_id AND status=NEW.status)
BEGIN SELECT RAISE(ABORT,'Evento incompatible'); END;
CREATE TRIGGER IF NOT EXISTS payment_event_no_delete BEFORE DELETE ON payment_events
BEGIN SELECT RAISE(ABORT,'Auditoria inmutable'); END;

-- Condiciones de liquidación asignadas por un servidor autorizado, nunca por Telegram.
-- amount_units es entero decimal canónico, sin límite de precisión de SQLite/float.
CREATE TABLE IF NOT EXISTS payment_bindings (
    attempt_id TEXT PRIMARY KEY REFERENCES payment_attempts(id),
    method TEXT NOT NULL CHECK(method IN ('binance_pay','usdt_bep20','wallet')),
    reference TEXT NOT NULL CHECK(length(reference) BETWEEN 1 AND 128),
    asset TEXT NOT NULL CHECK(length(asset) BETWEEN 1 AND 12),
    network TEXT NOT NULL CHECK(length(network) BETWEEN 1 AND 32),
    recipient TEXT NOT NULL CHECK(length(recipient) BETWEEN 1 AND 128),
    token_contract TEXT NOT NULL DEFAULT '',
    amount_units TEXT NOT NULL CHECK(length(amount_units) BETWEEN 1 AND 78
        AND amount_units NOT GLOB '*[^0-9]*' AND substr(amount_units,1,1) BETWEEN '1' AND '9'),
    decimals INTEGER NOT NULL CHECK(typeof(decimals)='integer' AND decimals BETWEEN 0 AND 36),
    UNIQUE(method,network,reference)
);
CREATE TRIGGER IF NOT EXISTS payment_binding_owner BEFORE INSERT ON payment_bindings
WHEN NOT EXISTS(SELECT 1 FROM payment_attempts WHERE id=NEW.attempt_id AND method=NEW.method AND status='pending')
BEGIN SELECT RAISE(ABORT,'Asociacion incompatible'); END;
CREATE TRIGGER IF NOT EXISTS payment_binding_no_update BEFORE UPDATE ON payment_bindings
BEGIN SELECT RAISE(ABORT,'Asociacion inmutable'); END;
CREATE TRIGGER IF NOT EXISTS payment_binding_no_delete BEFORE DELETE ON payment_bindings
BEGIN SELECT RAISE(ABORT,'Asociacion inmutable'); END;

CREATE TABLE IF NOT EXISTS payment_receipts (
    attempt_id TEXT PRIMARY KEY REFERENCES payment_bindings(attempt_id),
    method TEXT NOT NULL,
    transaction_key TEXT NOT NULL CHECK(length(transaction_key) BETWEEN 1 AND 128),
    evidence_hash TEXT NOT NULL CHECK(length(evidence_hash)=64 AND evidence_hash NOT GLOB '*[^a-f0-9]*'),
    verified_at INTEGER NOT NULL CHECK(typeof(verified_at)='integer'),
    verified_by INTEGER NOT NULL REFERENCES users(telegram_id),
    source TEXT NOT NULL CHECK(source='simulation'),
    UNIQUE(method,transaction_key)
);
CREATE TRIGGER IF NOT EXISTS payment_receipt_link BEFORE INSERT ON payment_receipts
WHEN NOT EXISTS(SELECT 1 FROM payment_attempts WHERE id=NEW.attempt_id AND method=NEW.method AND status='verifying')
BEGIN SELECT RAISE(ABORT,'Verificacion incompatible'); END;
CREATE TRIGGER IF NOT EXISTS payment_receipt_no_update BEFORE UPDATE ON payment_receipts
BEGIN SELECT RAISE(ABORT,'Verificacion inmutable'); END;
CREATE TRIGGER IF NOT EXISTS payment_receipt_no_delete BEFORE DELETE ON payment_receipts
BEGIN SELECT RAISE(ABORT,'Verificacion inmutable'); END;
CREATE TRIGGER IF NOT EXISTS payment_paid_requires_receipt BEFORE UPDATE OF status ON payment_attempts
WHEN NEW.status='paid' AND NOT EXISTS(SELECT 1 FROM payment_receipts
    WHERE attempt_id=NEW.id AND method=NEW.method AND verified_at>=NEW.created_at AND verified_at<NEW.expires_at)
BEGIN SELECT RAISE(ABORT,'Confirmacion verificable requerida'); END;

-- Vincula la recarga a una operacion del libro existente; no hay otro libro de saldo.
CREATE TABLE IF NOT EXISTS payment_credits (
    attempt_id TEXT PRIMARY KEY REFERENCES payment_receipts(attempt_id),
    topup_id TEXT NOT NULL UNIQUE REFERENCES wallet_operations(id),
    credit_id TEXT NOT NULL UNIQUE REFERENCES wallet_operations(id)
);
CREATE TRIGGER IF NOT EXISTS payment_credit_link BEFORE INSERT ON payment_credits
WHEN NOT EXISTS(
    SELECT 1 FROM payment_attempts p JOIN wallet_operations t ON t.id=NEW.topup_id
    JOIN wallet_operations c ON c.id=NEW.credit_id
    WHERE p.id=NEW.attempt_id AND p.status='paid' AND p.purpose='topup' AND p.context_key=t.id
    AND t.user_id=p.user_id AND t.kind='topup' AND t.status='pending'
    AND c.user_id=p.user_id AND c.kind='admin_credit' AND c.status='confirmed'
    AND c.amount_cents=t.amount_cents AND c.idempotency_key='payment:'||p.id)
BEGIN SELECT RAISE(ABORT,'Acreditacion incompatible'); END;
CREATE TRIGGER IF NOT EXISTS payment_credit_no_update BEFORE UPDATE ON payment_credits
BEGIN SELECT RAISE(ABORT,'Acreditacion inmutable'); END;
CREATE TRIGGER IF NOT EXISTS payment_credit_no_delete BEFORE DELETE ON payment_credits
BEGIN SELECT RAISE(ABORT,'Acreditacion inmutable'); END;
