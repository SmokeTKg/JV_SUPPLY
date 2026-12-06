-- v17: metadatos aditivos. Se conserva intacta la exclusividad de bep20_deposits.
CREATE TABLE IF NOT EXISTS bep20_shared_deposits (
 attempt_id TEXT PRIMARY KEY REFERENCES bep20_deposits(attempt_id),
 recipient TEXT NOT NULL CHECK(length(recipient)=42 AND substr(recipient,1,2)='0x' AND substr(recipient,3) NOT GLOB '*[^a-f0-9]*'
   AND recipient!='0x0000000000000000000000000000000000000000' AND recipient!='0x55d398326f99059ff775485246999027b3197955'),
 amount_units TEXT CHECK(amount_units IS NULL OR (length(amount_units) BETWEEN 1 AND 78 AND amount_units NOT GLOB '*[^0-9]*'
   AND substr(amount_units,1,1) BETWEEN '1' AND '9')),
 source TEXT NOT NULL CHECK(source IN ('unconfigured','simulation')),
 CHECK((source='unconfigured' AND amount_units IS NULL) OR (source='simulation' AND amount_units IS NOT NULL))
);
CREATE INDEX IF NOT EXISTS bep20_shared_recipient ON bep20_shared_deposits(recipient,amount_units);
CREATE TRIGGER IF NOT EXISTS bep20_shared_owner BEFORE INSERT ON bep20_shared_deposits
WHEN NOT EXISTS(SELECT 1 FROM bep20_deposits d JOIN payment_attempts p ON p.id=d.attempt_id
 WHERE d.attempt_id=NEW.attempt_id AND d.recipient IS NULL AND d.source='unconfigured'
 AND p.method='usdt_bep20' AND p.status='pending')
 OR EXISTS(SELECT 1 FROM bep20_deposits WHERE recipient=NEW.recipient)
BEGIN SELECT RAISE(ABORT,'Asignacion compartida incompatible'); END;
CREATE TRIGGER IF NOT EXISTS bep20_exclusive_not_shared BEFORE INSERT ON bep20_deposits
WHEN NEW.recipient IS NOT NULL AND EXISTS(SELECT 1 FROM bep20_shared_deposits WHERE recipient=NEW.recipient)
BEGIN SELECT RAISE(ABORT,'Direccion ya reservada como compartida'); END;
CREATE TRIGGER IF NOT EXISTS bep20_shared_no_update BEFORE UPDATE ON bep20_shared_deposits
BEGIN SELECT RAISE(ABORT,'Asignacion compartida inmutable'); END;
CREATE TRIGGER IF NOT EXISTS bep20_shared_no_delete BEFORE DELETE ON bep20_shared_deposits
BEGIN SELECT RAISE(ABORT,'Asignacion compartida persistente'); END;

-- Recibo observado NO equivale a pago ni reserva la propiedad del TXID.
CREATE TABLE IF NOT EXISTS bep20_shared_observations (
 attempt_id TEXT NOT NULL,
 transaction_hash TEXT NOT NULL,
 evidence_hash TEXT NOT NULL CHECK(length(evidence_hash)=64 AND evidence_hash NOT GLOB '*[^a-f0-9]*'),
 observed_at INTEGER NOT NULL CHECK(typeof(observed_at)='integer'),
 PRIMARY KEY(attempt_id,transaction_hash),
 FOREIGN KEY(attempt_id) REFERENCES bep20_shared_deposits(attempt_id),
 FOREIGN KEY(attempt_id,transaction_hash) REFERENCES bep20_tx_claims(attempt_id,transaction_hash)
);
CREATE INDEX IF NOT EXISTS bep20_shared_observed_tx ON bep20_shared_observations(transaction_hash);
CREATE TRIGGER IF NOT EXISTS bep20_shared_observation_no_update BEFORE UPDATE ON bep20_shared_observations
BEGIN SELECT RAISE(ABORT,'Observacion compartida inmutable'); END;
CREATE TRIGGER IF NOT EXISTS bep20_shared_observation_no_delete BEFORE DELETE ON bep20_shared_observations
BEGIN SELECT RAISE(ABORT,'Observacion compartida persistente'); END;
CREATE TRIGGER IF NOT EXISTS bep20_shared_no_automatic_paid BEFORE UPDATE OF status ON payment_attempts
WHEN NEW.status='paid' AND EXISTS(SELECT 1 FROM bep20_shared_deposits WHERE attempt_id=NEW.id)
BEGIN SELECT RAISE(ABORT,'Atribucion y control de direccion compartida no demostrados'); END;
