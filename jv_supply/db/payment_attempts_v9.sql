-- Solo intentos de demostración: esta fase no admite un estado pagado.
CREATE TABLE IF NOT EXISTS payment_attempts (
    id TEXT PRIMARY KEY NOT NULL CHECK(length(id)=32 AND id NOT GLOB '*[^a-f0-9]*'),
    user_id INTEGER NOT NULL REFERENCES users(telegram_id),
    method TEXT NOT NULL CHECK(method IN ('binance_pay','usdt_bep20')),
    purpose TEXT NOT NULL CHECK(purpose IN ('checkout','topup')),
    context_key TEXT NOT NULL CHECK(length(context_key) BETWEEN 1 AND 128),
    amount_minor INTEGER NOT NULL CHECK(typeof(amount_minor)='integer' AND amount_minor BETWEEN 1 AND 999999999999999999),
    scale INTEGER NOT NULL CHECK(typeof(scale)='integer' AND scale BETWEEN 0 AND 6),
    currency TEXT NOT NULL CHECK(currency IN ('USD','HNL','EUR','JPY','VND','KWD')),
    status TEXT NOT NULL DEFAULT 'unpaid' CHECK(status IN ('unpaid','expired','cancelled')),
    idempotency_key TEXT NOT NULL CHECK(length(idempotency_key) BETWEEN 1 AND 128),
    created_at INTEGER NOT NULL CHECK(typeof(created_at)='integer'),
    expires_at INTEGER NOT NULL CHECK(typeof(expires_at)='integer' AND expires_at>created_at),
    external_reference TEXT UNIQUE CHECK(external_reference IS NULL),
    UNIQUE(user_id,idempotency_key)
);
CREATE INDEX IF NOT EXISTS payment_attempts_owner ON payment_attempts(user_id,created_at,id);
CREATE TRIGGER IF NOT EXISTS payment_attempt_initial BEFORE INSERT ON payment_attempts
WHEN NEW.status!='unpaid'
BEGIN SELECT RAISE(ABORT,'El intento debe iniciar sin pago'); END;
CREATE TRIGGER IF NOT EXISTS payment_attempt_immutable BEFORE UPDATE ON payment_attempts
WHEN NEW.id!=OLD.id OR NEW.user_id!=OLD.user_id OR NEW.method!=OLD.method
 OR NEW.purpose!=OLD.purpose OR NEW.context_key!=OLD.context_key
 OR NEW.amount_minor!=OLD.amount_minor OR NEW.scale!=OLD.scale OR NEW.currency!=OLD.currency
 OR NEW.idempotency_key!=OLD.idempotency_key OR NEW.created_at!=OLD.created_at
 OR NEW.expires_at!=OLD.expires_at OR NEW.external_reference IS NOT OLD.external_reference
 OR OLD.status!='unpaid' OR NEW.status NOT IN ('expired','cancelled')
BEGIN SELECT RAISE(ABORT,'Intento de demostracion inmutable'); END;
CREATE TRIGGER IF NOT EXISTS payment_attempt_no_delete BEFORE DELETE ON payment_attempts
BEGIN SELECT RAISE(ABORT,'El intento se conserva para auditoria'); END;
