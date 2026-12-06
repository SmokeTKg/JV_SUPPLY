CREATE TABLE IF NOT EXISTS snapshots (
    id TEXT PRIMARY KEY,
    scope TEXT NOT NULL,
    created_at REAL NOT NULL,
    origin TEXT NOT NULL CHECK(origin IN ('api', 'simulado')),
    endpoint TEXT NOT NULL,
    document TEXT NOT NULL,
    redactions INTEGER NOT NULL,
    exported INTEGER NOT NULL DEFAULT 0 CHECK(exported IN (0, 1))
);
CREATE TABLE IF NOT EXISTS extracted_products (
    snapshot_id TEXT NOT NULL REFERENCES snapshots(id),
    position INTEGER NOT NULL CHECK(position >= 0),
    external_id TEXT,
    name TEXT,
    description TEXT,
    product_type TEXT,
    price_amount TEXT,
    currency TEXT,
    stock TEXT,
    image TEXT,
    promotions_json TEXT,
    requirements_json TEXT,
    raw_json TEXT NOT NULL,
    PRIMARY KEY(snapshot_id, position)
);
CREATE TABLE IF NOT EXISTS sync_state (
    scope TEXT PRIMARY KEY,
    next_request_at REAL NOT NULL DEFAULT 0,
    snapshot_id TEXT REFERENCES snapshots(id)
);
CREATE TABLE IF NOT EXISTS image_evidence (
    snapshot_id TEXT NOT NULL,
    position INTEGER NOT NULL,
    status TEXT NOT NULL,
    source_url TEXT,
    digest TEXT,
    relative_path TEXT,
    checked_at REAL NOT NULL,
    PRIMARY KEY(snapshot_id, position),
    FOREIGN KEY(snapshot_id, position) REFERENCES extracted_products(snapshot_id, position)
);
CREATE INDEX IF NOT EXISTS snapshots_scope_date ON snapshots(scope, created_at);
