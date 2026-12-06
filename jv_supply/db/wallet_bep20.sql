-- Extensiones aditivas sobre intentos, ledger y trabajos existentes.
CREATE TABLE IF NOT EXISTS wallet_payment_links (
 attempt_id TEXT PRIMARY KEY REFERENCES payment_receipts(attempt_id),
 operation_id TEXT NOT NULL UNIQUE REFERENCES wallet_operations(id)
);
CREATE TRIGGER IF NOT EXISTS wallet_payment_link_guard BEFORE INSERT ON wallet_payment_links
WHEN NOT EXISTS(SELECT 1 FROM payment_attempts p JOIN wallet_operations o ON o.id=NEW.operation_id
 WHERE p.id=NEW.attempt_id AND p.user_id=o.user_id AND p.method='wallet' AND p.status='paid'
 AND o.kind='admin_debit' AND o.status='confirmed' AND o.idempotency_key='wallet-purchase:'||p.id
 AND p.currency='USD' AND o.amount_cents=p.amount_minor*CASE p.scale WHEN 0 THEN 100 WHEN 1 THEN 10 ELSE 1 END
 AND p.scale<=2)
BEGIN SELECT RAISE(ABORT,'Debito Wallet incompatible'); END;
CREATE TRIGGER IF NOT EXISTS wallet_payment_no_update BEFORE UPDATE ON wallet_payment_links
BEGIN SELECT RAISE(ABORT,'Debito Wallet inmutable'); END;
CREATE TRIGGER IF NOT EXISTS wallet_payment_no_delete BEFORE DELETE ON wallet_payment_links
BEGIN SELECT RAISE(ABORT,'Debito Wallet persistente'); END;
CREATE TABLE IF NOT EXISTS wallet_purchase_refunds (
 attempt_id TEXT PRIMARY KEY REFERENCES wallet_payment_links(attempt_id),
 operation_id TEXT NOT NULL UNIQUE REFERENCES wallet_operations(id)
);
CREATE TRIGGER IF NOT EXISTS wallet_refund_guard BEFORE INSERT ON wallet_purchase_refunds
WHEN NOT EXISTS(SELECT 1 FROM wallet_payment_links l JOIN wallet_operations d ON d.id=l.operation_id
 JOIN wallet_operations c ON c.id=NEW.operation_id JOIN purchase_jobs j ON j.attempt_id=l.attempt_id
 WHERE l.attempt_id=NEW.attempt_id AND d.user_id=c.user_id AND d.amount_cents=c.amount_cents
 AND c.kind='admin_credit' AND c.status='confirmed' AND c.idempotency_key='wallet-refund:'||l.attempt_id
 AND j.state='queued' AND NOT EXISTS(SELECT 1 FROM checkout_fulfillments f WHERE f.attempt_id=l.attempt_id))
BEGIN SELECT RAISE(ABORT,'Reembolso requiere compra no enviada'); END;
CREATE TRIGGER IF NOT EXISTS wallet_refund_no_update BEFORE UPDATE ON wallet_purchase_refunds
BEGIN SELECT RAISE(ABORT,'Reembolso inmutable'); END;
CREATE TRIGGER IF NOT EXISTS wallet_refund_no_delete BEFORE DELETE ON wallet_purchase_refunds
BEGIN SELECT RAISE(ABORT,'Reembolso persistente'); END;
CREATE TABLE IF NOT EXISTS bep20_deposits (
 attempt_id TEXT PRIMARY KEY REFERENCES payment_attempts(id),
 user_id INTEGER NOT NULL REFERENCES users(telegram_id),
 recipient TEXT UNIQUE CHECK(recipient IS NULL OR (length(recipient)=42 AND substr(recipient,1,2)='0x' AND substr(recipient,3) NOT GLOB '*[^a-f0-9]*')),
 amount_units TEXT CHECK(amount_units IS NULL OR (length(amount_units) BETWEEN 1 AND 78 AND amount_units NOT GLOB '*[^0-9]*' AND substr(amount_units,1,1) BETWEEN '1' AND '9')),
 source TEXT NOT NULL CHECK(source IN ('unconfigured','simulation')),
 CHECK((source='unconfigured' AND recipient IS NULL AND amount_units IS NULL) OR (source='simulation' AND recipient IS NOT NULL AND amount_units IS NOT NULL))
);
CREATE TRIGGER IF NOT EXISTS bep20_deposit_owner BEFORE INSERT ON bep20_deposits
WHEN NOT EXISTS(SELECT 1 FROM payment_attempts WHERE id=NEW.attempt_id AND user_id=NEW.user_id AND method='usdt_bep20' AND status='pending')
BEGIN SELECT RAISE(ABORT,'Deposito no autorizado'); END;
CREATE TRIGGER IF NOT EXISTS bep20_deposit_no_update BEFORE UPDATE ON bep20_deposits
BEGIN SELECT RAISE(ABORT,'Direccion e importe de deposito inmutables'); END;
CREATE TRIGGER IF NOT EXISTS bep20_deposit_no_delete BEFORE DELETE ON bep20_deposits
BEGIN SELECT RAISE(ABORT,'Las direcciones de deposito no se reciclan'); END;
CREATE TABLE IF NOT EXISTS bep20_tx_claims (
 attempt_id TEXT NOT NULL REFERENCES bep20_deposits(attempt_id),
 transaction_hash TEXT NOT NULL CHECK(length(transaction_hash)=66 AND substr(transaction_hash,1,2)='0x' AND substr(transaction_hash,3) NOT GLOB '*[^a-f0-9]*'),
 PRIMARY KEY(attempt_id,transaction_hash)
);
CREATE TRIGGER IF NOT EXISTS bep20_claim_no_update BEFORE UPDATE ON bep20_tx_claims
BEGIN SELECT RAISE(ABORT,'Referencia de deposito inmutable'); END;
CREATE TRIGGER IF NOT EXISTS bep20_claim_no_delete BEFORE DELETE ON bep20_tx_claims
BEGIN SELECT RAISE(ABORT,'Referencia de deposito persistente'); END;
