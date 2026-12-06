-- Metadatos de consulta, NO otro ledger, intento de pago o cola de compras.
CREATE TABLE IF NOT EXISTS nowpayments_poll_scope (
 id INTEGER PRIMARY KEY CHECK(id=1),
 origin TEXT NOT NULL CHECK(origin IN ('live','test')),
 account_fingerprint TEXT NOT NULL CHECK(length(account_fingerprint)=64),
 paused_until INTEGER NOT NULL DEFAULT 0
);
CREATE TRIGGER IF NOT EXISTS nowpayments_poll_scope_fixed BEFORE UPDATE ON nowpayments_poll_scope
WHEN NEW.id!=OLD.id OR NEW.origin!=OLD.origin OR NEW.account_fingerprint!=OLD.account_fingerprint
BEGIN SELECT RAISE(ABORT,'Gateway scope immutable'); END;
CREATE TRIGGER IF NOT EXISTS nowpayments_poll_scope_no_delete BEFORE DELETE ON nowpayments_poll_scope
BEGIN SELECT RAISE(ABORT,'Preserve gateway scope'); END;
CREATE TABLE IF NOT EXISTS nowpayments_poll_links (
 attempt_id TEXT PRIMARY KEY REFERENCES payment_attempts(id),
 user_id INTEGER NOT NULL REFERENCES users(telegram_id),
 payment_id TEXT UNIQUE,
 state TEXT NOT NULL CHECK(state IN ('creating','ready','checking','uncertain','review')),
 recipient TEXT,
 pay_amount TEXT,
 price_amount TEXT NOT NULL,
 fees_json TEXT NOT NULL,
 expires_at INTEGER NOT NULL,
 next_check INTEGER NOT NULL,
 lease_token TEXT,
 lease_until INTEGER NOT NULL DEFAULT 0,
 failures INTEGER NOT NULL DEFAULT 0 CHECK(failures>=0),
 provider_status TEXT NOT NULL DEFAULT 'not_created',
 evidence_hash TEXT,
 observed_amount TEXT,
 observed_net TEXT,
 reason TEXT NOT NULL DEFAULT 'creation_reserved',
 updated_at INTEGER NOT NULL
);
CREATE TRIGGER IF NOT EXISTS nowpayments_poll_owner BEFORE INSERT ON nowpayments_poll_links
WHEN NEW.state!='creating' OR NEW.payment_id IS NOT NULL OR NOT EXISTS(
 SELECT 1 FROM payment_attempts a WHERE a.id=NEW.attempt_id AND a.user_id=NEW.user_id
 AND a.method='usdt_bep20' AND a.status='pending' AND a.currency='USD')
BEGIN SELECT RAISE(ABORT,'Gateway attempt owner mismatch'); END;
CREATE TRIGGER IF NOT EXISTS nowpayments_poll_binding_fixed BEFORE UPDATE ON nowpayments_poll_links
WHEN NEW.attempt_id!=OLD.attempt_id OR NEW.user_id!=OLD.user_id
 OR NEW.price_amount!=OLD.price_amount OR NEW.fees_json!=OLD.fees_json OR NEW.expires_at!=OLD.expires_at
 OR (OLD.payment_id IS NOT NULL AND NEW.payment_id IS NOT OLD.payment_id)
 OR (OLD.recipient IS NOT NULL AND NEW.recipient IS NOT OLD.recipient)
 OR (OLD.pay_amount IS NOT NULL AND NEW.pay_amount IS NOT OLD.pay_amount)
 OR (OLD.state IN ('review','uncertain') AND NEW.state!=OLD.state)
BEGIN SELECT RAISE(ABORT,'Gateway assignment immutable'); END;
CREATE TRIGGER IF NOT EXISTS nowpayments_poll_no_delete BEFORE DELETE ON nowpayments_poll_links
BEGIN SELECT RAISE(ABORT,'Preserve gateway evidence'); END;
CREATE INDEX IF NOT EXISTS nowpayments_poll_due ON nowpayments_poll_links(state,next_check);
