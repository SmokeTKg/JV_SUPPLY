-- Extension del sistema de Fase 3. No habilita pagos, compras o entregas reales.
CREATE TABLE IF NOT EXISTS payment_claims (
    attempt_id TEXT PRIMARY KEY REFERENCES payment_attempts(id),
    user_id INTEGER NOT NULL REFERENCES users(telegram_id),
    client_reference TEXT NOT NULL CHECK(length(client_reference) BETWEEN 1 AND 128
        AND client_reference NOT GLOB '*[^A-Za-z0-9_-]*'),
    created_at INTEGER NOT NULL CHECK(typeof(created_at)='integer')
);
CREATE TRIGGER IF NOT EXISTS payment_claim_owner BEFORE INSERT ON payment_claims
WHEN NOT EXISTS(SELECT 1 FROM payment_attempts WHERE id=NEW.attempt_id AND user_id=NEW.user_id
    AND method='binance_pay' AND status IN ('pending','verifying') AND expires_at>NEW.created_at)
BEGIN SELECT RAISE(ABORT,'Referencia de cliente incompatible'); END;
CREATE TRIGGER IF NOT EXISTS payment_claim_no_update BEFORE UPDATE ON payment_claims
BEGIN SELECT RAISE(ABORT,'Referencia de cliente inmutable'); END;
CREATE TRIGGER IF NOT EXISTS payment_claim_no_delete BEFORE DELETE ON payment_claims
BEGIN SELECT RAISE(ABORT,'Referencia de cliente inmutable'); END;

CREATE TABLE IF NOT EXISTS checkout_items (
    attempt_id TEXT PRIMARY KEY REFERENCES payment_attempts(id),
    product_key TEXT NOT NULL CHECK(length(product_key)=24),
    provider_id TEXT NOT NULL CHECK(provider_id IN ('canboso','bite_store')),
    external_id TEXT NOT NULL CHECK(length(external_id) BETWEEN 1 AND 128),
    product_name TEXT NOT NULL,
    quantity INTEGER NOT NULL CHECK(typeof(quantity)='integer' AND quantity>0),
    unit_price TEXT NOT NULL,
    unit_cost TEXT NOT NULL,
    currency TEXT NOT NULL,
    delivery_format TEXT
);
CREATE TRIGGER IF NOT EXISTS checkout_item_attempt BEFORE INSERT ON checkout_items
WHEN NOT EXISTS(SELECT 1 FROM payment_attempts WHERE id=NEW.attempt_id AND purpose='checkout'
    AND context_key=NEW.product_key AND currency=NEW.currency AND status='pending')
BEGIN SELECT RAISE(ABORT,'Producto incompatible con el intento'); END;
CREATE TRIGGER IF NOT EXISTS checkout_item_no_update BEFORE UPDATE ON checkout_items
BEGIN SELECT RAISE(ABORT,'Cotizacion inmutable'); END;
CREATE TRIGGER IF NOT EXISTS checkout_item_no_delete BEFORE DELETE ON checkout_items
BEGIN SELECT RAISE(ABORT,'Cotizacion inmutable'); END;

CREATE TABLE IF NOT EXISTS checkout_fulfillments (
    attempt_id TEXT PRIMARY KEY REFERENCES payment_receipts(attempt_id),
    order_id INTEGER NOT NULL UNIQUE REFERENCES orders(id),
    source TEXT NOT NULL CHECK(source='simulation')
);
CREATE TRIGGER IF NOT EXISTS checkout_fulfillment_link BEFORE INSERT ON checkout_fulfillments
WHEN NOT EXISTS(SELECT 1 FROM payment_attempts a JOIN checkout_items i ON i.attempt_id=a.id
    JOIN orders o ON o.id=NEW.order_id JOIN products p ON p.id=o.product_id
    WHERE a.id=NEW.attempt_id AND a.status='paid' AND a.purpose='checkout' AND o.user_id=a.user_id
    AND o.idempotency_key='checkout:'||a.id AND o.currency=a.currency
    AND p.provider_id=i.provider_id AND p.external_id=i.external_id)
BEGIN SELECT RAISE(ABORT,'Pedido incompatible con el pago verificado'); END;
CREATE TRIGGER IF NOT EXISTS checkout_fulfillment_no_update BEFORE UPDATE ON checkout_fulfillments
BEGIN SELECT RAISE(ABORT,'Enlace de pedido inmutable'); END;
CREATE TRIGGER IF NOT EXISTS checkout_fulfillment_no_delete BEFORE DELETE ON checkout_fulfillments
BEGIN SELECT RAISE(ABORT,'Enlace de pedido inmutable'); END;
CREATE TRIGGER IF NOT EXISTS checkout_order_transition BEFORE UPDATE ON orders
WHEN EXISTS(SELECT 1 FROM checkout_fulfillments WHERE order_id=OLD.id)
 AND (NEW.user_id!=OLD.user_id OR NEW.product_id!=OLD.product_id OR NEW.idempotency_key!=OLD.idempotency_key
    OR NEW.original_cost!=OLD.original_cost OR NEW.sale_price!=OLD.sale_price OR NEW.currency!=OLD.currency
    OR NEW.commission!=OLD.commission OR NEW.net_profit!=OLD.net_profit OR NEW.price_source!=OLD.price_source
    OR (OLD.provider_order_id IS NOT NULL AND NEW.provider_order_id IS NOT OLD.provider_order_id)
    OR OLD.status!='processing' OR NEW.status NOT IN ('processing','completed','failed','cancelled'))
BEGIN SELECT RAISE(ABORT,'Transicion de pedido no permitida'); END;
CREATE TRIGGER IF NOT EXISTS checkout_delivery_immutable BEFORE UPDATE ON order_details
WHEN EXISTS(SELECT 1 FROM checkout_fulfillments WHERE order_id=OLD.order_id)
 AND (NEW.quantity IS NOT OLD.quantity OR NEW.product_name IS NOT OLD.product_name
    OR (OLD.delivery_content IS NOT NULL AND NEW.delivery_content IS NOT OLD.delivery_content))
BEGIN SELECT RAISE(ABORT,'Entrega confirmada inmutable'); END;
