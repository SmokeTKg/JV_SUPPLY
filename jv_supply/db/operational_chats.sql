-- Solo /start privado crea destinatarios. No se infieren a partir de users
-- ni de las preferencias históricas, que se conservan por compatibilidad.
CREATE TABLE IF NOT EXISTS operational_chats (
    user_id INTEGER PRIMARY KEY REFERENCES users(telegram_id),
    chat_id INTEGER NOT NULL UNIQUE CHECK(chat_id > 0 AND chat_id = user_id),
    started_at REAL NOT NULL,
    enabled_at REAL NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 1 CHECK(enabled IN (0,1)),
    blocked INTEGER NOT NULL DEFAULT 0 CHECK(blocked IN (0,1)),
    updated_at REAL NOT NULL
);

-- Una cola antigua no demuestra que el cliente haya recibido el aviso de /start.
UPDATE notification_deliveries SET status='cancelled'
    WHERE recipient_kind='private' AND status IN ('pending','retry');

-- Los nuevos productos históricos no se anuncian retroactivamente al migrar.
UPDATE restock_events SET status='suppressed' WHERE kind='new' AND status='pending';

-- Cierra eventos que solo tenían entregas privadas ahora canceladas.
UPDATE restock_events SET status='suppressed'
    WHERE status='pending'
      AND EXISTS(SELECT 1 FROM notification_events n WHERE n.event_id=restock_events.id)
      AND NOT EXISTS(SELECT 1 FROM notification_deliveries d WHERE d.event_id=restock_events.id
                     AND d.status NOT IN ('cancelled','suppressed'));
