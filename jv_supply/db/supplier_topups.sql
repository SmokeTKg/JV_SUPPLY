-- Extension opcional del job existente: no crea pedidos, saldos ni recibos.
CREATE TABLE IF NOT EXISTS supplier_topup_waits (
 attempt_id TEXT PRIMARY KEY REFERENCES purchase_jobs(attempt_id),
 state TEXT NOT NULL CHECK(state IN ('awaiting_supplier_topup','recheck_requested','closed')),
 reason TEXT NOT NULL CHECK(reason IN ('insufficient_balance','balance_unknown','contract_unverified')),
 balance_amount TEXT,
 balance_currency TEXT,
 observed_at INTEGER NOT NULL CHECK(typeof(observed_at)='integer'),
 CHECK((balance_amount IS NULL AND balance_currency IS NULL) OR
   (balance_amount IS NOT NULL AND length(balance_amount) BETWEEN 1 AND 40 AND balance_currency IS NOT NULL))
);
CREATE TRIGGER IF NOT EXISTS supplier_wait_initial BEFORE INSERT ON supplier_topup_waits
WHEN NEW.state!='awaiting_supplier_topup' OR NOT EXISTS(
 SELECT 1 FROM purchase_jobs j JOIN payment_attempts a ON a.id=j.attempt_id
 JOIN payment_receipts r ON r.attempt_id=a.id JOIN checkout_items i ON i.attempt_id=a.id
 WHERE j.attempt_id=NEW.attempt_id AND j.state='queued' AND a.user_id=j.user_id
 AND a.status='paid' AND a.purpose='checkout')
 OR EXISTS(SELECT 1 FROM checkout_fulfillments WHERE attempt_id=NEW.attempt_id)
BEGIN SELECT RAISE(ABORT,'Paid unclaimed checkout required'); END;
CREATE TRIGGER IF NOT EXISTS supplier_wait_transition BEFORE UPDATE ON supplier_topup_waits
WHEN NEW.attempt_id!=OLD.attempt_id OR OLD.state='closed'
 OR NOT (NEW.state=OLD.state OR
   (OLD.state='awaiting_supplier_topup' AND NEW.state='recheck_requested') OR
   (OLD.state='recheck_requested' AND NEW.state IN ('awaiting_supplier_topup','closed')))
 OR (NEW.state='closed' AND NOT EXISTS(SELECT 1 FROM purchase_jobs j
   JOIN checkout_fulfillments f ON f.attempt_id=j.attempt_id
   WHERE j.attempt_id=NEW.attempt_id AND j.state='claimed'))
BEGIN SELECT RAISE(ABORT,'Supplier wait transition forbidden'); END;
CREATE TRIGGER IF NOT EXISTS supplier_wait_keep BEFORE DELETE ON supplier_topup_waits
BEGIN SELECT RAISE(ABORT,'Preserve supplier wait'); END;
CREATE TABLE IF NOT EXISTS supplier_topup_notices (
 attempt_id TEXT NOT NULL REFERENCES supplier_topup_waits(attempt_id),
 chat_id INTEGER NOT NULL CHECK(typeof(chat_id)='integer' AND chat_id>0),
 role TEXT NOT NULL CHECK(role IN ('admin','customer')),
 state TEXT NOT NULL DEFAULT 'pending' CHECK(state IN ('pending','sending','sent','uncertain','failed','cancelled')),
 lease_until INTEGER NOT NULL DEFAULT 0,
 message_id INTEGER,
 PRIMARY KEY(attempt_id,chat_id,role),
 CHECK((state='sent' AND typeof(message_id)='integer' AND message_id>0) OR
   (state!='sent' AND message_id IS NULL))
);
CREATE TRIGGER IF NOT EXISTS supplier_notice_initial BEFORE INSERT ON supplier_topup_notices
WHEN NEW.state!='pending' OR NEW.message_id IS NOT NULL OR NEW.lease_until!=0
BEGIN SELECT RAISE(ABORT,'New supplier notice must be pending'); END;
CREATE TRIGGER IF NOT EXISTS supplier_notice_transition BEFORE UPDATE ON supplier_topup_notices
WHEN NEW.attempt_id!=OLD.attempt_id OR NEW.chat_id!=OLD.chat_id OR NEW.role!=OLD.role
 OR NOT ((OLD.state='pending' AND NEW.state IN ('sending','cancelled')) OR
   (OLD.state='sending' AND NEW.state IN ('sent','uncertain','failed')))
BEGIN SELECT RAISE(ABORT,'Supplier notice transition forbidden'); END;
CREATE TRIGGER IF NOT EXISTS supplier_notice_keep BEFORE DELETE ON supplier_topup_notices
BEGIN SELECT RAISE(ABORT,'Preserve supplier notice'); END;
