-- Extension de evidencia DEMO, instalada solo explicitamente en SQLite temporal.
-- No migra produccion ni crea otro ledger, intento, recibo o estado de pago.
CREATE TABLE IF NOT EXISTS bep20_attribution_observations (
 id INTEGER PRIMARY KEY,
 attempt_id TEXT NOT NULL,
 user_id INTEGER NOT NULL,
 purpose TEXT NOT NULL CHECK(purpose IN ('topup','checkout')),
 context_key TEXT NOT NULL,
 chain_id INTEGER NOT NULL CHECK(chain_id=56),
 token_contract TEXT NOT NULL CHECK(token_contract='0x55d398326f99059ff775485246999027b3197955'),
 recipient TEXT NOT NULL CHECK(length(recipient)=42 AND substr(recipient,1,2)='0x' AND substr(recipient,3) NOT GLOB '*[^a-f0-9]*'),
 sender_observed TEXT CHECK(sender_observed IS NULL OR (length(sender_observed)=42 AND substr(sender_observed,1,2)='0x' AND substr(sender_observed,3) NOT GLOB '*[^a-f0-9]*')),
 transaction_hash TEXT NOT NULL,
 log_index INTEGER NOT NULL CHECK(typeof(log_index)='integer' AND log_index>=0),
 received_units TEXT NOT NULL CHECK(length(received_units) BETWEEN 1 AND 78 AND received_units NOT GLOB '*[^0-9]*' AND substr(received_units,1,1) BETWEEN '1' AND '9'),
 required_units TEXT CHECK(required_units IS NULL OR (length(required_units) BETWEEN 1 AND 78 AND required_units NOT GLOB '*[^0-9]*' AND substr(required_units,1,1) BETWEEN '1' AND '9')),
 decimals INTEGER NOT NULL CHECK(decimals=18),
 block_number INTEGER NOT NULL CHECK(typeof(block_number)='integer' AND block_number>=0),
 block_hash TEXT NOT NULL CHECK(length(block_hash)=66 AND substr(block_hash,1,2)='0x' AND substr(block_hash,3) NOT GLOB '*[^a-f0-9]*'),
 block_time INTEGER NOT NULL CHECK(typeof(block_time)='integer'),
 confirmations INTEGER NOT NULL CHECK(typeof(confirmations)='integer' AND confirmations>0),
 finalized_number INTEGER NOT NULL CHECK(typeof(finalized_number)='integer' AND finalized_number>=block_number
   AND finalized_number<=block_number+confirmations-1),
 evidence_hash TEXT NOT NULL CHECK(length(evidence_hash)=64 AND evidence_hash NOT GLOB '*[^a-f0-9]*'),
 proof_hash TEXT NOT NULL CHECK(proof_hash='' OR (length(proof_hash)=64 AND proof_hash NOT GLOB '*[^a-f0-9]*')),
 authority_reference TEXT NOT NULL DEFAULT '',
 quote_reference TEXT NOT NULL DEFAULT '',
 quote_issued_at INTEGER CHECK(quote_issued_at IS NULL OR (typeof(quote_issued_at)='integer' AND quote_issued_at>=0)),
 quote_expires_at INTEGER CHECK(quote_expires_at IS NULL OR (typeof(quote_expires_at)='integer' AND quote_expires_at>=0)),
 outcome TEXT NOT NULL CHECK(outcome IN ('attributed','pending','review','conflict')),
 reason TEXT NOT NULL CHECK(length(reason) BETWEEN 1 AND 64),
 observed_at INTEGER NOT NULL CHECK(typeof(observed_at)='integer'),
 source TEXT NOT NULL CHECK(source='simulation'),
 FOREIGN KEY(attempt_id,transaction_hash) REFERENCES bep20_tx_claims(attempt_id,transaction_hash),
 UNIQUE(attempt_id,transaction_hash,log_index,evidence_hash,proof_hash,outcome,reason),
 CHECK(outcome!='attributed' OR (proof_hash!='' AND authority_reference!='' AND quote_reference!=''
   AND required_units=received_units AND quote_issued_at IS NOT NULL AND quote_expires_at IS NOT NULL
   AND quote_issued_at<=block_time AND block_time<quote_expires_at AND observed_at<quote_expires_at))
);
CREATE UNIQUE INDEX IF NOT EXISTS bep20_attribution_one_attempt ON bep20_attribution_observations(attempt_id) WHERE outcome='attributed';
CREATE UNIQUE INDEX IF NOT EXISTS bep20_attribution_one_event ON bep20_attribution_observations(chain_id,token_contract,transaction_hash,log_index) WHERE outcome='attributed';
CREATE UNIQUE INDEX IF NOT EXISTS bep20_attribution_one_authority_reference ON bep20_attribution_observations(authority_reference) WHERE outcome='attributed';
CREATE TRIGGER IF NOT EXISTS bep20_attribution_owner BEFORE INSERT ON bep20_attribution_observations
WHEN NOT EXISTS(SELECT 1 FROM payment_attempts p JOIN bep20_deposits d ON d.attempt_id=p.id
 WHERE p.id=NEW.attempt_id AND p.user_id=NEW.user_id AND d.user_id=NEW.user_id AND p.method='usdt_bep20'
 AND p.purpose=NEW.purpose AND p.context_key=NEW.context_key)
BEGIN SELECT RAISE(ABORT,'Evidencia de atribucion incompatible'); END;
CREATE TRIGGER IF NOT EXISTS bep20_attribution_authorized BEFORE INSERT ON bep20_attribution_observations
WHEN NEW.outcome='attributed' AND NOT EXISTS(
 SELECT 1 FROM payment_attempts p JOIN bep20_deposits d ON d.attempt_id=p.id JOIN payment_bindings b ON b.attempt_id=p.id
 WHERE p.id=NEW.attempt_id AND p.status='pending' AND p.user_id=NEW.user_id AND d.source='simulation'
 AND d.recipient=NEW.recipient AND d.amount_units=NEW.required_units
 AND NOT EXISTS(SELECT 1 FROM bep20_shared_deposits s WHERE s.attempt_id=p.id)
 AND b.method='usdt_bep20' AND b.network='bsc:56' AND b.asset='USDT' AND b.reference=NEW.transaction_hash
 AND b.recipient=NEW.recipient AND b.token_contract=NEW.token_contract AND b.amount_units=NEW.required_units AND b.decimals=18
 AND NEW.quote_issued_at>=p.created_at AND NEW.quote_issued_at<=NEW.observed_at
 AND NEW.quote_expires_at<=p.expires_at AND NEW.observed_at<p.expires_at)
BEGIN SELECT RAISE(ABORT,'Atribucion independiente requerida'); END;
CREATE TRIGGER IF NOT EXISTS bep20_attribution_no_update BEFORE UPDATE ON bep20_attribution_observations
BEGIN SELECT RAISE(ABORT,'Evidencia de atribucion inmutable'); END;
CREATE TRIGGER IF NOT EXISTS bep20_attribution_no_delete BEFORE DELETE ON bep20_attribution_observations
BEGIN SELECT RAISE(ABORT,'Evidencia de atribucion persistente'); END;
