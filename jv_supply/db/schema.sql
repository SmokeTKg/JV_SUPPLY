CREATE TABLE IF NOT EXISTS users (
    telegram_id INTEGER PRIMARY KEY CHECK (telegram_id > 0),
    first_name TEXT NOT NULL,
    username TEXT,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);
CREATE TABLE IF NOT EXISTS providers (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 0 CHECK (enabled IN (0, 1)),
    markup_percent TEXT
);
CREATE TABLE IF NOT EXISTS categories (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    markup_percent TEXT
);
CREATE TABLE IF NOT EXISTS products (
    id INTEGER PRIMARY KEY,
    provider_id TEXT NOT NULL REFERENCES providers(id),
    external_id TEXT NOT NULL,
    category_id TEXT REFERENCES categories(id),
    name TEXT NOT NULL,
    original_cost TEXT NOT NULL,
    currency TEXT NOT NULL CHECK (length(currency) = 3),
    manual_price TEXT,
    markup_percent TEXT,
    active INTEGER NOT NULL DEFAULT 0 CHECK (active IN (0, 1)),
    UNIQUE (provider_id, external_id)
);
CREATE TABLE IF NOT EXISTS orders (
    id INTEGER PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(telegram_id),
    product_id INTEGER NOT NULL REFERENCES products(id),
    idempotency_key TEXT NOT NULL UNIQUE,
    status TEXT NOT NULL DEFAULT 'draft'
        CHECK (status IN ('draft', 'pending', 'processing', 'completed', 'failed', 'cancelled')),
    original_cost TEXT NOT NULL,
    sale_price TEXT NOT NULL,
    commission TEXT NOT NULL,
    net_profit TEXT NOT NULL,
    currency TEXT NOT NULL CHECK (length(currency) = 3),
    price_source TEXT NOT NULL,
    provider_order_id TEXT,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    UNIQUE (id, user_id, currency),
    UNIQUE (product_id, provider_order_id)
);
CREATE TABLE IF NOT EXISTS wallet_movements (
    id INTEGER PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(telegram_id),
    currency TEXT NOT NULL CHECK (length(currency) = 3),
    amount TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('credit', 'debit', 'refund')),
    idempotency_key TEXT NOT NULL UNIQUE,
    order_id INTEGER,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    FOREIGN KEY (order_id, user_id, currency) REFERENCES orders(id, user_id, currency)
);
CREATE INDEX IF NOT EXISTS orders_user ON orders(user_id, created_at);
CREATE INDEX IF NOT EXISTS wallet_user_currency ON wallet_movements(user_id, currency);
