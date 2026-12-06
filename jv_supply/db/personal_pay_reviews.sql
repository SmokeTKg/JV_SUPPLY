-- Metadatos de lectura sobre la base existente; no son recibos ni otro libro.
CREATE TABLE IF NOT EXISTS personal_pay_read_gates (
    account_scope TEXT PRIMARY KEY CHECK(length(account_scope)=64 AND account_scope NOT GLOB '*[^a-f0-9]*'),
    next_allowed_at INTEGER NOT NULL CHECK(typeof(next_allowed_at)='integer' AND next_allowed_at>=0),
    lease_until INTEGER NOT NULL CHECK(typeof(lease_until)='integer' AND lease_until>=0),
    owner_token TEXT CHECK(owner_token IS NULL OR (length(owner_token)=32 AND owner_token NOT GLOB '*[^a-f0-9]*'))
);
CREATE TABLE IF NOT EXISTS personal_pay_reviews (
    attempt_id TEXT PRIMARY KEY REFERENCES payment_attempts(id),
    user_id INTEGER NOT NULL REFERENCES users(telegram_id),
    claim_hash TEXT NOT NULL CHECK(length(claim_hash)=64 AND claim_hash NOT GLOB '*[^a-f0-9]*'),
    state TEXT NOT NULL CHECK(state IN ('verifying','pending_verification','reused','ambiguous','api_error')),
    reason TEXT NOT NULL CHECK(length(reason) BETWEEN 1 AND 64),
    updated_at INTEGER NOT NULL CHECK(typeof(updated_at)='integer')
);
CREATE TRIGGER IF NOT EXISTS personal_pay_review_owner BEFORE INSERT ON personal_pay_reviews
WHEN NOT EXISTS(SELECT 1 FROM payment_attempts p JOIN payment_claims c ON c.attempt_id=p.id
    WHERE p.id=NEW.attempt_id AND p.user_id=NEW.user_id AND c.user_id=p.user_id
      AND p.method='binance_pay' AND p.status IN ('pending','verifying'))
BEGIN SELECT RAISE(ABORT,'Revision personal no autorizada'); END;
CREATE TRIGGER IF NOT EXISTS personal_pay_review_immutable BEFORE UPDATE ON personal_pay_reviews
WHEN NEW.attempt_id!=OLD.attempt_id OR NEW.user_id!=OLD.user_id OR NEW.claim_hash!=OLD.claim_hash
 OR NEW.updated_at<OLD.updated_at OR (OLD.state='reused' AND NEW.state!='reused')
BEGIN SELECT RAISE(ABORT,'Revision personal incompatible'); END;
CREATE TRIGGER IF NOT EXISTS personal_pay_review_no_delete BEFORE DELETE ON personal_pay_reviews
BEGIN SELECT RAISE(ABORT,'La revision personal se conserva'); END;
