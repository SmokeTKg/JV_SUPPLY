-- Extension opcional sobre los intentos, recibos y purchase_jobs existentes.
CREATE TABLE stars_scope (
 id INTEGER PRIMARY KEY CHECK(id=1),
 origin TEXT NOT NULL CHECK(origin IN ('live','test')),
 bot_id INTEGER NOT NULL CHECK(bot_id>0),
 actor_id INTEGER NOT NULL REFERENCES users(telegram_id)
);
CREATE TRIGGER stars_scope_fixed BEFORE UPDATE ON stars_scope
BEGIN SELECT RAISE(ABORT,'Stars scope immutable'); END;
CREATE TRIGGER stars_scope_keep BEFORE DELETE ON stars_scope
BEGIN SELECT RAISE(ABORT,'Preserve Stars scope'); END;
CREATE TABLE stars_scan (
 id INTEGER PRIMARY KEY CHECK(id=1) REFERENCES stars_scope(id),
 next_offset INTEGER NOT NULL DEFAULT 0 CHECK(next_offset>=0),
 paused_until INTEGER NOT NULL DEFAULT 0,
 last_success INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE stars_checkouts (
 attempt_id TEXT PRIMARY KEY REFERENCES payment_attempts(id),
 payload TEXT NOT NULL UNIQUE,
 stars INTEGER NOT NULL CHECK(typeof(stars)='integer' AND stars>0),
 economics TEXT NOT NULL,
 expires_at INTEGER NOT NULL,
 invoice_state TEXT NOT NULL DEFAULT 'reserved' CHECK(invoice_state IN ('reserved','sending','sent','uncertain')),
 message_id INTEGER,
 precheckout_id TEXT UNIQUE,
 precheckout_at INTEGER,
 hold_reason TEXT,
 preflight_after INTEGER NOT NULL DEFAULT 0,
 preflight_failures INTEGER NOT NULL DEFAULT 0 CHECK(preflight_failures>=0),
 refund_state TEXT NOT NULL DEFAULT 'none' CHECK(refund_state IN ('none','requested','refunded','uncertain'))
);
CREATE TRIGGER stars_checkout_owner BEFORE INSERT ON stars_checkouts
WHEN NOT EXISTS(SELECT 1 FROM payment_attempts WHERE id=NEW.attempt_id
 AND method='telegram_stars' AND purpose='checkout' AND currency='USD' AND status='pending')
BEGIN SELECT RAISE(ABORT,'Stars checkout mismatch'); END;
CREATE TRIGGER stars_checkout_fixed BEFORE UPDATE ON stars_checkouts
WHEN NEW.attempt_id!=OLD.attempt_id OR NEW.payload!=OLD.payload OR NEW.stars!=OLD.stars
 OR NEW.economics!=OLD.economics OR NEW.expires_at!=OLD.expires_at
 OR (OLD.precheckout_id IS NOT NULL AND NEW.precheckout_id IS NOT OLD.precheckout_id)
 OR (OLD.precheckout_at IS NOT NULL AND NEW.precheckout_at IS NOT OLD.precheckout_at)
 OR NOT (NEW.invoice_state=OLD.invoice_state OR (OLD.invoice_state='reserved' AND NEW.invoice_state='sending')
 OR (OLD.invoice_state='sending' AND NEW.invoice_state IN ('sent','uncertain')))
 OR NOT (NEW.refund_state=OLD.refund_state OR (OLD.refund_state='none' AND NEW.refund_state IN ('requested','refunded'))
 OR (OLD.refund_state='requested' AND NEW.refund_state IN ('refunded','uncertain'))
 OR (OLD.refund_state='uncertain' AND NEW.refund_state='refunded'))
BEGIN SELECT RAISE(ABORT,'Stars assignment immutable'); END;
CREATE TABLE stars_charges (
 charge_id TEXT PRIMARY KEY,
 receipt_key TEXT NOT NULL UNIQUE CHECK(length(receipt_key)=64),
 attempt_id TEXT NOT NULL REFERENCES stars_checkouts(attempt_id),
 user_id INTEGER NOT NULL REFERENCES users(telegram_id),
 stars INTEGER NOT NULL CHECK(typeof(stars)='integer' AND stars>0),
 paid_at INTEGER NOT NULL,
 accepted INTEGER NOT NULL CHECK(accepted IN (0,1)),
 evidence_hash TEXT NOT NULL CHECK(length(evidence_hash)=64)
);
CREATE UNIQUE INDEX stars_one_accepted_charge ON stars_charges(attempt_id) WHERE accepted=1;
CREATE TRIGGER stars_charge_fixed BEFORE UPDATE ON stars_charges
BEGIN SELECT RAISE(ABORT,'Stars charge immutable'); END;
CREATE TRIGGER stars_charge_keep BEFORE DELETE ON stars_charges
BEGIN SELECT RAISE(ABORT,'Preserve Stars charge'); END;
CREATE TABLE stars_refunds (
 charge_id TEXT PRIMARY KEY REFERENCES stars_charges(charge_id),
 state TEXT NOT NULL CHECK(state IN ('requested','uncertain','refunded')),
 recorded_at INTEGER NOT NULL,
 actor_id INTEGER REFERENCES users(telegram_id)
);
CREATE TRIGGER stars_refund_fixed BEFORE UPDATE ON stars_refunds
WHEN NEW.charge_id!=OLD.charge_id OR NEW.actor_id IS NOT OLD.actor_id OR OLD.state='refunded'
 OR NEW.state NOT IN ('uncertain','refunded')
BEGIN SELECT RAISE(ABORT,'Stars refund transition forbidden'); END;
CREATE TRIGGER stars_refund_keep BEFORE DELETE ON stars_refunds
BEGIN SELECT RAISE(ABORT,'Preserve Stars refund'); END;
CREATE TRIGGER stars_checkout_keep BEFORE DELETE ON stars_checkouts
BEGIN SELECT RAISE(ABORT,'Preserve Stars checkout'); END;
CREATE TRIGGER stars_receipt_guard BEFORE INSERT ON payment_receipts
WHEN NEW.method='telegram_stars' OR NEW.source IN ('telegram_stars','stars_test')
BEGIN
 SELECT CASE WHEN NOT EXISTS(SELECT 1 FROM stars_charges c JOIN stars_checkouts s ON s.attempt_id=c.attempt_id
 JOIN stars_scope g ON g.id=1 JOIN payment_bindings b ON b.attempt_id=c.attempt_id
 JOIN payment_attempts a ON a.id=c.attempt_id
 WHERE c.attempt_id=NEW.attempt_id AND c.receipt_key=NEW.transaction_key AND c.accepted=1
 AND a.user_id=c.user_id AND a.method='telegram_stars' AND a.purpose='checkout' AND a.currency='USD'
 AND c.stars=s.stars AND a.created_at<=c.paid_at AND c.paid_at<s.expires_at
 AND s.precheckout_at IS NOT NULL AND s.precheckout_at<=c.paid_at AND s.refund_state='none' AND s.hold_reason IS NULL
 AND NEW.method='telegram_stars' AND NEW.evidence_hash=c.evidence_hash AND NEW.verified_at=c.paid_at
 AND NEW.verified_by=g.actor_id AND b.asset='XTR' AND b.network='telegram'
 AND b.recipient=CAST(g.bot_id AS TEXT)
 AND b.reference=s.payload AND b.amount_units=CAST(s.stars AS TEXT) AND b.decimals=0
 AND NEW.source=CASE g.origin WHEN 'live' THEN 'telegram_stars' ELSE 'stars_test' END)
 THEN RAISE(ABORT,'Authentic Stars charge required') END;
END;
CREATE TRIGGER stars_fulfillment_guard BEFORE INSERT ON checkout_fulfillments
WHEN NEW.source!='simulation'
BEGIN
 SELECT CASE WHEN NOT EXISTS(SELECT 1 FROM payment_receipts r WHERE r.attempt_id=NEW.attempt_id
 AND r.method='telegram_stars' AND r.source=NEW.source)
 THEN RAISE(ABORT,'Stars fulfillment source mismatch') END;
END;
