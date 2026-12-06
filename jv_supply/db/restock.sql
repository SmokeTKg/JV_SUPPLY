CREATE TABLE IF NOT EXISTS restock_sync (
    provider_id TEXT NOT NULL,
    scope TEXT NOT NULL,
    initialized INTEGER NOT NULL DEFAULT 0 CHECK(initialized IN (0,1)),
    revision INTEGER NOT NULL DEFAULT 0,
    last_attempt REAL,
    last_success REAL,
    next_poll REAL NOT NULL DEFAULT 0,
    poll_token TEXT,
    last_error TEXT,
    PRIMARY KEY(provider_id, scope)
);
CREATE TABLE IF NOT EXISTS restock_inventory (
    provider_id TEXT NOT NULL,
    scope TEXT NOT NULL,
    product_id TEXT NOT NULL,
    product_key TEXT NOT NULL,
    stock TEXT,
    verified_at REAL,
    product_json TEXT NOT NULL,
    PRIMARY KEY(provider_id, scope, product_id),
    UNIQUE(provider_id, scope, product_key)
);
CREATE TABLE IF NOT EXISTS restock_batches (
    id TEXT PRIMARY KEY,
    provider_id TEXT NOT NULL,
    scope TEXT NOT NULL,
    channel_id TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('sending','sent','uncertain','retry','failed')),
    created_at REAL NOT NULL,
    retry_at REAL NOT NULL DEFAULT 0,
    message_id INTEGER,
    error_code TEXT
);
CREATE TABLE IF NOT EXISTS restock_events (
    id TEXT PRIMARY KEY,
    provider_id TEXT NOT NULL,
    scope TEXT NOT NULL,
    product_id TEXT NOT NULL,
    revision INTEGER NOT NULL,
    kind TEXT NOT NULL CHECK(kind IN ('new','restocked','increase')),
    previous_stock TEXT,
    stock TEXT,
    created_at REAL NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('pending','sending','sent','uncertain','suppressed','failed')),
    batch_id TEXT REFERENCES restock_batches(id),
    UNIQUE(provider_id, scope, product_id, revision)
);
CREATE INDEX IF NOT EXISTS restock_events_pending ON restock_events(provider_id, scope, status, revision);
