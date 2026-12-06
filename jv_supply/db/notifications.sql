CREATE TABLE IF NOT EXISTS notification_preferences (
    user_id INTEGER PRIMARY KEY REFERENCES users(telegram_id),
    enabled INTEGER NOT NULL DEFAULT 0 CHECK(enabled IN (0,1)),
    mode TEXT NOT NULL DEFAULT 'all' CHECK(mode IN ('all','selected')),
    blocked INTEGER NOT NULL DEFAULT 0 CHECK(blocked IN (0,1)),
    enabled_at REAL NOT NULL DEFAULT 0,
    updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS notification_products (
    user_id INTEGER NOT NULL REFERENCES notification_preferences(user_id) ON DELETE CASCADE,
    provider_id TEXT NOT NULL,
    product_id TEXT NOT NULL,
    PRIMARY KEY(user_id, provider_id, product_id)
);
CREATE TABLE IF NOT EXISTS notification_events (
    event_id TEXT PRIMARY KEY REFERENCES restock_events(id),
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS notification_deliveries (
    id TEXT PRIMARY KEY,
    event_id TEXT NOT NULL REFERENCES restock_events(id),
    recipient_kind TEXT NOT NULL CHECK(recipient_kind IN ('channel','private')),
    recipient_id TEXT NOT NULL,
    user_id INTEGER REFERENCES notification_preferences(user_id),
    status TEXT NOT NULL DEFAULT 'pending'
        CHECK(status IN ('pending','retry','sending','sent','uncertain','failed','cancelled','suppressed')),
    created_at REAL NOT NULL,
    next_attempt_at REAL NOT NULL DEFAULT 0,
    attempts INTEGER NOT NULL DEFAULT 0,
    batch_id TEXT REFERENCES restock_batches(id),
    message_id INTEGER,
    last_error TEXT,
    UNIQUE(event_id, recipient_kind, recipient_id),
    CHECK((recipient_kind='channel' AND user_id IS NULL) OR (recipient_kind='private' AND user_id IS NOT NULL)),
    CHECK(recipient_kind<>'private' OR recipient_id=CAST(user_id AS TEXT)),
    CHECK(status<>'sent' OR message_id IS NOT NULL)
);
CREATE INDEX IF NOT EXISTS notification_delivery_queue ON notification_deliveries(status,created_at);
CREATE INDEX IF NOT EXISTS notification_delivery_user ON notification_deliveries(user_id,status);

-- Conserva la constancia de entregas antiguas sin reenviarlas al migrar.
INSERT OR IGNORE INTO notification_events(event_id,created_at)
    SELECT id,created_at FROM restock_events WHERE status<>'pending';
INSERT OR IGNORE INTO notification_deliveries
    (id,event_id,recipient_kind,recipient_id,status,created_at,attempts,batch_id,message_id,last_error)
    SELECT 'legacy:' || e.id || ':' || b.channel_id,e.id,'channel',b.channel_id,
           CASE WHEN e.status='sent' AND b.message_id IS NULL THEN 'uncertain' ELSE e.status END,e.created_at,
           1,b.id,b.message_id,b.error_code
    FROM restock_events e JOIN restock_batches b ON b.id=e.batch_id
    WHERE e.status IN ('sending','sent','uncertain','failed');
