-- Metadatos del proveedor sobre payment_attempts. Solo instalación DEMO temporal.
CREATE TABLE IF NOT EXISTS nowpayments_requests (
 attempt_id TEXT PRIMARY KEY REFERENCES payment_attempts(id),
 state TEXT NOT NULL CHECK(state IN ('creating','created','uncertain','review','reconciled')),
 payment_id TEXT UNIQUE,
 recipient TEXT UNIQUE,
 amount_units TEXT,
 minimum_units TEXT NOT NULL,
 fees_json TEXT NOT NULL,
 quote_expires_at INTEGER NOT NULL,
 state_reason TEXT NOT NULL DEFAULT 'request_reserved',
 provider_status TEXT NOT NULL DEFAULT 'not_created',
 source TEXT NOT NULL DEFAULT 'simulation' CHECK(source='simulation')
);
CREATE TRIGGER IF NOT EXISTS nowpayments_request_owner BEFORE INSERT ON nowpayments_requests
WHEN NEW.state!='creating' OR NEW.payment_id IS NOT NULL OR NEW.recipient IS NOT NULL OR NOT EXISTS(
 SELECT 1 FROM payment_attempts a WHERE a.id=NEW.attempt_id AND a.method='usdt_bep20' AND a.status='pending')
BEGIN SELECT RAISE(ABORT,'Intento no autorizado para NOWPayments DEMO'); END;
CREATE TRIGGER IF NOT EXISTS nowpayments_request_immutable BEFORE UPDATE ON nowpayments_requests
WHEN NEW.attempt_id!=OLD.attempt_id OR NEW.source!=OLD.source OR NEW.minimum_units!=OLD.minimum_units
 OR NEW.quote_expires_at!=OLD.quote_expires_at
 OR NEW.fees_json!=OLD.fees_json
 OR (OLD.payment_id IS NOT NULL AND NEW.payment_id IS NOT OLD.payment_id)
 OR (OLD.recipient IS NOT NULL AND NEW.recipient IS NOT OLD.recipient)
 OR (OLD.amount_units IS NOT NULL AND NEW.amount_units IS NOT OLD.amount_units)
 OR (OLD.state='reconciled' AND NEW.state!='reconciled')
BEGIN SELECT RAISE(ABORT,'Asignacion NOWPayments inmutable'); END;
CREATE TRIGGER IF NOT EXISTS nowpayments_request_no_delete BEFORE DELETE ON nowpayments_requests
BEGIN SELECT RAISE(ABORT,'Conservar referencia historica NOWPayments'); END;

CREATE TABLE IF NOT EXISTS nowpayments_inbox (
 event_hash TEXT PRIMARY KEY,
 attempt_id TEXT NOT NULL REFERENCES nowpayments_requests(attempt_id),
 provider_status TEXT NOT NULL,
 transaction_key TEXT,
 observed_amount TEXT,
 received_at INTEGER NOT NULL,
 source TEXT NOT NULL DEFAULT 'simulation' CHECK(source='simulation')
);
CREATE TRIGGER IF NOT EXISTS nowpayments_inbox_no_update BEFORE UPDATE ON nowpayments_inbox
BEGIN SELECT RAISE(ABORT,'IPN autenticado inmutable'); END;
CREATE TRIGGER IF NOT EXISTS nowpayments_inbox_no_delete BEFORE DELETE ON nowpayments_inbox
BEGIN SELECT RAISE(ABORT,'Conservar IPN historico'); END;

CREATE TABLE IF NOT EXISTS nowpayments_queue (
 attempt_id TEXT PRIMARY KEY REFERENCES nowpayments_requests(attempt_id),
 state TEXT NOT NULL CHECK(state IN ('pending','checking','done','review')),
 next_check INTEGER NOT NULL,
 lease_token TEXT,
 lease_until INTEGER NOT NULL DEFAULT 0,
 attempts INTEGER NOT NULL DEFAULT 0 CHECK(attempts>=0)
 ,generation INTEGER NOT NULL DEFAULT 0
 ,claimed_generation INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS nowpayments_audit (
 id INTEGER PRIMARY KEY,
 attempt_id TEXT NOT NULL REFERENCES nowpayments_requests(attempt_id),
 stage TEXT NOT NULL,
 reason TEXT NOT NULL,
 evidence_hash TEXT,
 elapsed_ms INTEGER NOT NULL DEFAULT 0 CHECK(elapsed_ms>=0),
 created_at INTEGER NOT NULL,
 source TEXT NOT NULL DEFAULT 'simulation' CHECK(source='simulation')
);
CREATE TRIGGER IF NOT EXISTS nowpayments_audit_no_update BEFORE UPDATE ON nowpayments_audit
BEGIN SELECT RAISE(ABORT,'Auditoria NOWPayments inmutable'); END;
CREATE TRIGGER IF NOT EXISTS nowpayments_audit_no_delete BEFORE DELETE ON nowpayments_audit
BEGIN SELECT RAISE(ABORT,'Conservar auditoria NOWPayments'); END;
CREATE TABLE IF NOT EXISTS nowpayments_runtime (
 id INTEGER PRIMARY KEY CHECK(id=1),
 paused_until INTEGER NOT NULL DEFAULT 0
);
