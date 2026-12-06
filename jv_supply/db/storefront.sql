-- Migración aditiva: no cambia usuarios, pedidos, saldos ni eventos existentes.
CREATE TABLE IF NOT EXISTS user_ui_settings (
    user_id INTEGER PRIMARY KEY REFERENCES users(telegram_id),
    language TEXT NOT NULL DEFAULT 'es' CHECK(language IN ('es','en')),
    store_state TEXT NOT NULL DEFAULT '{}'
);
CREATE TABLE IF NOT EXISTS order_details (
    order_id INTEGER PRIMARY KEY REFERENCES orders(id),
    quantity INTEGER CHECK(quantity IS NULL OR (typeof(quantity)='integer' AND quantity > 0)),
    product_name TEXT,
    refunded INTEGER NOT NULL DEFAULT 0 CHECK(refunded IN (0,1)),
    delivery_content TEXT
);
