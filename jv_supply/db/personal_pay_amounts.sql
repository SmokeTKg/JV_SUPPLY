-- Metadatos del intento existente. Los importes NO se reciclan, ni al cancelar.
CREATE TABLE IF NOT EXISTS personal_pay_amounts (
    attempt_id TEXT PRIMARY KEY REFERENCES payment_attempts(id),
    user_id INTEGER NOT NULL REFERENCES users(telegram_id),
    account_scope TEXT NOT NULL CHECK(length(account_scope)=64 AND account_scope NOT GLOB '*[^a-f0-9]*'),
    amount_micros INTEGER NOT NULL CHECK(typeof(amount_micros)='integer' AND amount_micros BETWEEN 1 AND 999999999999999999),
    base_micros INTEGER NOT NULL CHECK(typeof(base_micros)='integer' AND base_micros>0 AND amount_micros>=base_micros),
    precision INTEGER NOT NULL CHECK(typeof(precision)='integer' AND precision BETWEEN 1 AND 6
        AND amount_micros % CASE precision WHEN 1 THEN 100000 WHEN 2 THEN 10000 WHEN 3 THEN 1000 WHEN 4 THEN 100 WHEN 5 THEN 10 ELSE 1 END=0),
    created_at INTEGER NOT NULL CHECK(typeof(created_at)='integer'),
    expires_at INTEGER NOT NULL CHECK(typeof(expires_at)='integer' AND expires_at=created_at+900),
    state TEXT NOT NULL DEFAULT 'reserved' CHECK(state IN ('reserved','observed','review','expired','cancelled')),
    reason TEXT NOT NULL DEFAULT 'awaiting_income' CHECK(length(reason) BETWEEN 1 AND 64),
    transaction_key TEXT UNIQUE CHECK(transaction_key IS NULL OR length(transaction_key) BETWEEN 1 AND 128),
    reminder_state TEXT NOT NULL DEFAULT 'none' CHECK(reminder_state IN ('none','claimed','sent','uncertain','skipped')),
    UNIQUE(account_scope,amount_micros)
);
CREATE INDEX IF NOT EXISTS personal_pay_amounts_pending ON personal_pay_amounts(account_scope,state,expires_at);
CREATE TRIGGER IF NOT EXISTS personal_amount_owner BEFORE INSERT ON personal_pay_amounts
WHEN NEW.state!='reserved' OR NEW.transaction_key IS NOT NULL OR NEW.reminder_state!='none'
 OR NOT EXISTS(SELECT 1 FROM payment_attempts p JOIN checkout_items c ON c.attempt_id=p.id
 WHERE p.id=NEW.attempt_id AND p.user_id=NEW.user_id AND p.method='binance_pay' AND p.purpose='checkout'
 AND p.status='pending' AND p.created_at=NEW.created_at AND p.expires_at=NEW.expires_at)
BEGIN SELECT RAISE(ABORT,'Reserva personal incompatible'); END;
CREATE TRIGGER IF NOT EXISTS personal_amount_immutable BEFORE UPDATE ON personal_pay_amounts
WHEN NEW.attempt_id!=OLD.attempt_id OR NEW.user_id!=OLD.user_id OR NEW.account_scope!=OLD.account_scope
 OR NEW.amount_micros!=OLD.amount_micros OR NEW.base_micros!=OLD.base_micros OR NEW.precision!=OLD.precision
 OR NEW.created_at!=OLD.created_at OR NEW.expires_at!=OLD.expires_at
 OR (OLD.transaction_key IS NOT NULL AND NEW.transaction_key IS NOT OLD.transaction_key)
 OR (OLD.state IN ('expired','cancelled') AND NEW.state!=OLD.state)
 OR NOT (NEW.reminder_state=OLD.reminder_state OR (OLD.reminder_state='none' AND NEW.reminder_state IN ('claimed','skipped'))
         OR (OLD.reminder_state='claimed' AND NEW.reminder_state IN ('sent','uncertain')))
BEGIN SELECT RAISE(ABORT,'Reserva personal inmutable'); END;
CREATE TRIGGER IF NOT EXISTS personal_amount_no_delete BEFORE DELETE ON personal_pay_amounts
BEGIN SELECT RAISE(ABORT,'El importe no se reutiliza'); END;
CREATE TRIGGER IF NOT EXISTS personal_amount_transaction BEFORE UPDATE OF transaction_key ON personal_pay_amounts
WHEN NEW.transaction_key IS NOT NULL AND EXISTS(SELECT 1 FROM payment_receipts
 WHERE method='binance_pay' AND transaction_key=NEW.transaction_key AND attempt_id!=NEW.attempt_id)
BEGIN SELECT RAISE(ABORT,'Transaccion personal utilizada'); END;
CREATE TRIGGER IF NOT EXISTS personal_receipt_reserved_transaction BEFORE INSERT ON payment_receipts
WHEN NEW.method='binance_pay' AND EXISTS(SELECT 1 FROM personal_pay_amounts
 WHERE transaction_key=NEW.transaction_key AND attempt_id!=NEW.attempt_id)
BEGIN SELECT RAISE(ABORT,'Transaccion personal reservada'); END;
CREATE TABLE IF NOT EXISTS personal_pay_monitor_cache (
    account_scope TEXT PRIMARY KEY CHECK(length(account_scope)=64),
    checked_at INTEGER NOT NULL CHECK(typeof(checked_at)='integer'),
    failure_count INTEGER NOT NULL DEFAULT 0 CHECK(typeof(failure_count)='integer' AND failure_count>=0),
    reason TEXT NOT NULL CHECK(length(reason) BETWEEN 1 AND 64)
);
