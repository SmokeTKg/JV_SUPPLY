-- Extension del recibo y job existentes. No contiene saldo ni otro pedido.
CREATE TABLE IF NOT EXISTS nowpayments_finance_scope (
 id INTEGER PRIMARY KEY CHECK(id=1),
 origin TEXT NOT NULL CHECK(origin IN ('live','test')),
 account_fingerprint TEXT NOT NULL CHECK(length(account_fingerprint)=64),
 actor_id INTEGER NOT NULL REFERENCES users(telegram_id)
);
CREATE TRIGGER IF NOT EXISTS nowpayments_finance_scope_fixed BEFORE UPDATE ON nowpayments_finance_scope
BEGIN SELECT RAISE(ABORT,'Finance scope immutable'); END;
CREATE TRIGGER IF NOT EXISTS nowpayments_finance_scope_keep BEFORE DELETE ON nowpayments_finance_scope
BEGIN SELECT RAISE(ABORT,'Preserve finance scope'); END;
CREATE TABLE IF NOT EXISTS nowpayments_settlements (
 attempt_id TEXT PRIMARY KEY REFERENCES payment_bindings(attempt_id),
 payment_id TEXT NOT NULL UNIQUE,
 transaction_key TEXT NOT NULL UNIQUE CHECK(length(transaction_key)=66 AND substr(transaction_key,1,2)='0x'
   AND substr(transaction_key,3) NOT GLOB '*[^a-f0-9]*'),
 evidence_hash TEXT NOT NULL CHECK(length(evidence_hash)=64 AND evidence_hash NOT GLOB '*[^a-f0-9]*'),
 received_amount TEXT NOT NULL,
 net_amount TEXT NOT NULL,
 authorized_at INTEGER NOT NULL,
 verified_by INTEGER NOT NULL REFERENCES users(telegram_id),
 source TEXT NOT NULL CHECK(source IN ('nowpayments_live','nowpayments_test'))
);
CREATE TRIGGER IF NOT EXISTS nowpayments_settlement_owner BEFORE INSERT ON nowpayments_settlements
WHEN NOT EXISTS(SELECT 1 FROM payment_attempts a JOIN nowpayments_poll_links l ON l.attempt_id=a.id
 JOIN nowpayments_finance_scope s ON s.id=1 JOIN nowpayments_poll_scope p ON p.id=s.id
 WHERE a.id=NEW.attempt_id AND a.user_id=l.user_id AND a.method='usdt_bep20' AND a.purpose='checkout'
 AND a.status='verifying' AND a.expires_at>NEW.authorized_at AND l.expires_at>NEW.authorized_at
 AND l.state='checking' AND l.lease_until>NEW.authorized_at AND l.payment_id=NEW.payment_id
 AND s.origin=p.origin AND s.account_fingerprint=p.account_fingerprint
 AND s.actor_id=NEW.verified_by AND NEW.source='nowpayments_'||s.origin)
BEGIN SELECT RAISE(ABORT,'Verified gateway assignment required'); END;
CREATE TRIGGER IF NOT EXISTS nowpayments_settlement_fixed BEFORE UPDATE ON nowpayments_settlements
BEGIN SELECT RAISE(ABORT,'Settlement immutable'); END;
CREATE TRIGGER IF NOT EXISTS nowpayments_settlement_keep BEFORE DELETE ON nowpayments_settlements
BEGIN SELECT RAISE(ABORT,'Preserve settlement'); END;
CREATE TRIGGER IF NOT EXISTS nowpayments_receipt_proof BEFORE INSERT ON payment_receipts
WHEN NEW.source IN ('nowpayments_live','nowpayments_test') AND (NEW.method!='usdt_bep20' OR NOT EXISTS(
 SELECT 1 FROM nowpayments_settlements s WHERE s.attempt_id=NEW.attempt_id
 AND s.transaction_key=NEW.transaction_key AND s.evidence_hash=NEW.evidence_hash
 AND s.verified_by=NEW.verified_by AND s.source=NEW.source AND s.authorized_at=NEW.verified_at))
BEGIN SELECT RAISE(ABORT,'Gateway proof required'); END;
