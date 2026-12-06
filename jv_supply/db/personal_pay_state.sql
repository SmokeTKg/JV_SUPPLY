-- Una sola fuente financiera: payment_attempts + recibos existentes.
-- Esta vista proyecta los nombres del conciliador; no almacena otro estado.
CREATE VIEW IF NOT EXISTS personal_pay_state AS
SELECT p.id AS attempt_id,p.user_id,p.status AS attempt_status,a.reason,
 CASE WHEN p.status='paid' AND r.attempt_id IS NOT NULL THEN 'VERIFIED'
      WHEN p.status='expired' THEN 'EXPIRED'
      WHEN p.status IN ('failed','cancelled') THEN 'FAILED'
      WHEN p.status='verifying' THEN 'CHECKING'
      WHEN a.state='review' AND a.reason IN ('ambiguous_income','ambiguous_history','candidate_evidence_changed') THEN 'AMBIGUOUS'
      ELSE 'PENDING' END AS state
FROM payment_attempts p JOIN personal_pay_amounts a ON a.attempt_id=p.id
LEFT JOIN payment_receipts r ON r.attempt_id=p.id AND r.method=p.method;

-- Huella de una observación autenticada. NO prueba comprador ni finalidad.
CREATE TABLE IF NOT EXISTS personal_pay_candidate_evidence (
    attempt_id TEXT PRIMARY KEY REFERENCES personal_pay_amounts(attempt_id),
    transaction_key TEXT NOT NULL UNIQUE CHECK(length(transaction_key) BETWEEN 1 AND 128),
    evidence_hash TEXT NOT NULL CHECK(length(evidence_hash)=64 AND evidence_hash NOT GLOB '*[^a-f0-9]*'),
    received_at_ms INTEGER NOT NULL CHECK(typeof(received_at_ms)='integer' AND received_at_ms>0),
    recipient_evidence TEXT NOT NULL CHECK(recipient_evidence IN ('official_field','authenticated_context')),
    checked_at INTEGER NOT NULL CHECK(typeof(checked_at)='integer')
);
CREATE TRIGGER IF NOT EXISTS personal_candidate_owner BEFORE INSERT ON personal_pay_candidate_evidence
WHEN NOT EXISTS(SELECT 1 FROM personal_pay_amounts a JOIN payment_attempts p ON p.id=a.attempt_id
 WHERE a.attempt_id=NEW.attempt_id AND a.transaction_key=NEW.transaction_key
 AND a.state IN ('observed','expired','cancelled') AND p.method='binance_pay')
BEGIN SELECT RAISE(ABORT,'Candidato no asociado'); END;
CREATE TRIGGER IF NOT EXISTS personal_candidate_no_update BEFORE UPDATE ON personal_pay_candidate_evidence
BEGIN SELECT RAISE(ABORT,'Evidencia personal inmutable'); END;
CREATE TRIGGER IF NOT EXISTS personal_candidate_no_delete BEFORE DELETE ON personal_pay_candidate_evidence
BEGIN SELECT RAISE(ABORT,'Evidencia personal persistente'); END;
