-- Trabajo persistente del motor comun. No contiene credenciales ni otro saldo.
CREATE TABLE IF NOT EXISTS purchase_jobs (
    attempt_id TEXT PRIMARY KEY REFERENCES payment_receipts(attempt_id),
    user_id INTEGER NOT NULL REFERENCES users(telegram_id),
    state TEXT NOT NULL DEFAULT 'queued' CHECK(state IN ('queued','claimed','completed','review')),
    delivery_state TEXT NOT NULL DEFAULT 'blocked' CHECK(delivery_state IN ('blocked','ready','sending','sent','review')),
    delivery_format TEXT CHECK(delivery_format IS NULL OR length(delivery_format) BETWEEN 1 AND 120),
    telegram_message_id INTEGER,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    CHECK((state='completed' AND delivery_state!='blocked') OR (state!='completed' AND delivery_state='blocked')),
    CHECK((delivery_state='sent' AND typeof(telegram_message_id)='integer' AND telegram_message_id>0)
       OR (delivery_state!='sent' AND telegram_message_id IS NULL))
);
CREATE TRIGGER IF NOT EXISTS purchase_job_initial BEFORE INSERT ON purchase_jobs
WHEN NEW.state!='queued' OR NEW.delivery_state!='blocked' OR NEW.delivery_format IS NOT NULL
 OR NEW.telegram_message_id IS NOT NULL OR NOT EXISTS(
    SELECT 1 FROM payment_attempts a JOIN checkout_items i ON i.attempt_id=a.id
    WHERE a.id=NEW.attempt_id AND a.user_id=NEW.user_id AND a.purpose='checkout' AND a.status='paid')
BEGIN SELECT RAISE(ABORT,'Se requiere un pago verificado para preparar la compra'); END;
CREATE TRIGGER IF NOT EXISTS purchase_job_transition BEFORE UPDATE ON purchase_jobs
WHEN NEW.attempt_id!=OLD.attempt_id OR NEW.user_id!=OLD.user_id OR NEW.created_at!=OLD.created_at
 OR NOT (NEW.state=OLD.state OR (OLD.state='queued' AND NEW.state='claimed')
    OR (OLD.state='claimed' AND NEW.state IN ('completed','review')) OR (OLD.state='review' AND NEW.state='completed'))
 OR NOT (NEW.delivery_state=OLD.delivery_state OR (OLD.delivery_state='blocked' AND NEW.delivery_state='ready' AND NEW.state='completed')
    OR (OLD.delivery_state='ready' AND NEW.delivery_state='sending') OR (OLD.delivery_state='sending' AND NEW.delivery_state IN ('sent','review')))
 OR (NEW.delivery_format IS NOT OLD.delivery_format AND NOT (OLD.state IN ('claimed','review') AND NEW.state='completed'))
 OR (NEW.telegram_message_id IS NOT OLD.telegram_message_id AND NOT (OLD.delivery_state='sending' AND NEW.delivery_state='sent'))
 OR (NEW.state='completed' AND NOT EXISTS(SELECT 1 FROM checkout_fulfillments f JOIN orders o ON o.id=f.order_id
    WHERE f.attempt_id=NEW.attempt_id AND o.user_id=NEW.user_id AND o.status='completed'))
BEGIN SELECT RAISE(ABORT,'Transicion de trabajo no permitida'); END;
CREATE TRIGGER IF NOT EXISTS purchase_job_no_delete BEFORE DELETE ON purchase_jobs
BEGIN SELECT RAISE(ABORT,'Trabajo persistente inmutable'); END;
CREATE TRIGGER IF NOT EXISTS payment_queue_verified_checkout AFTER UPDATE OF status ON payment_attempts
WHEN NEW.status='paid' AND NEW.purpose='checkout' AND EXISTS(SELECT 1 FROM checkout_items WHERE attempt_id=NEW.id)
BEGIN INSERT INTO purchase_jobs(attempt_id,user_id) VALUES(NEW.id,NEW.user_id); END;

-- Migracion idempotente de pagos ya verificados. No vuelve a ejecutar proveedores.
INSERT OR IGNORE INTO purchase_jobs(attempt_id,user_id)
SELECT a.id,a.user_id FROM payment_attempts a JOIN checkout_items i ON i.attempt_id=a.id WHERE a.status='paid' AND a.purpose='checkout';
UPDATE purchase_jobs SET state='claimed' WHERE state='queued' AND EXISTS(
    SELECT 1 FROM checkout_fulfillments f WHERE f.attempt_id=purchase_jobs.attempt_id);
-- Una entrega anterior pudo haberse enviado: nunca se reenvia por migrar.
UPDATE purchase_jobs SET state='review' WHERE state='claimed';
