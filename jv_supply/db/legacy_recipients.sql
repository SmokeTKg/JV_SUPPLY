-- Migración única de los esquemas 1-4 de JV Supply.
-- La única escritura de users desde Telegram era BotHandlers._register,
-- protegida por effective_chat.type == 'private'. Es evidencia de interacción
-- privada previa, aunque esas versiones solo guardaban telegram_id.
-- Telegram documenta que el ID del diálogo privado es ese mismo ID de usuario:
-- https://core.telegram.org/api/bots/ids#user-ids
-- No se aplica a importaciones posteriores ni consulta servicios externos.
CREATE TABLE IF NOT EXISTS recipient_backfill_runs (
    migration INTEGER PRIMARY KEY CHECK(migration=5),
    checked_at REAL NOT NULL,
    total_users INTEGER NOT NULL,
    verified_chats INTEGER NOT NULL,
    eligible_chats INTEGER NOT NULL,
    already_registered INTEGER NOT NULL,
    migrated_chats INTEGER NOT NULL,
    muted_chats INTEGER NOT NULL,
    blocked_chats INTEGER NOT NULL,
    not_migrated_chats INTEGER NOT NULL
);

CREATE TEMP TABLE jv_legacy_recipient_candidates AS
SELECT u.telegram_id AS user_id,
       COALESCE(o.started_at,(julianday(u.created_at)-2440587.5)*86400.0) AS started_at,
       o.user_id IS NOT NULL AS already_registered,
       CASE WHEN o.user_id IS NOT NULL THEN o.enabled
            WHEN p.enabled=0 OR p.blocked=1 THEN 0 ELSE 1 END AS enabled,
       CASE WHEN o.user_id IS NOT NULL THEN o.blocked
            WHEN p.blocked=1 OR EXISTS(
                SELECT 1 FROM notification_deliveries d
                LEFT JOIN restock_batches b ON b.id=d.batch_id
                WHERE d.user_id=u.telegram_id AND d.recipient_kind='private'
                  AND d.recipient_id=CAST(u.telegram_id AS TEXT)
                  AND d.last_error='telegram_forbidden'
                  AND COALESCE(b.created_at,d.created_at)>=COALESCE(p.enabled_at,0)
            ) THEN 1 ELSE 0 END AS blocked,
       CASE WHEN typeof(u.telegram_id)='integer' AND u.telegram_id BETWEEN 1 AND 1099511627775
            AND ((o.user_id IS NOT NULL AND o.chat_id=u.telegram_id AND o.started_at>0)
              OR (o.user_id IS NULL AND julianday(u.created_at)>2440587.5
                  AND julianday(u.updated_at)>=julianday(u.created_at)
                  AND julianday(u.updated_at)<=julianday('now')))
            THEN 1 ELSE 0 END AS verified,
       (julianday('now')-2440587.5)*86400.0 AS migrated_at
FROM users u
LEFT JOIN operational_chats o ON o.user_id=u.telegram_id
LEFT JOIN notification_preferences p ON p.user_id=u.telegram_id
WHERE NOT EXISTS(SELECT 1 FROM recipient_backfill_runs WHERE migration=5);

-- Las preferencias antiguas son necesarias para la FK de entregas. Su valor
-- predeterminado no cambia la decisión ya capturada de cada candidato.
INSERT OR IGNORE INTO notification_preferences(user_id,updated_at)
    SELECT user_id,migrated_at FROM jv_legacy_recipient_candidates
    WHERE verified=1 AND already_registered=0;

-- INSERT OR IGNORE conserva íntegros /silenciar, /reanudar y bloqueos actuales.
-- enabled_at es la fecha de migración: no se difunden eventos históricos.
INSERT OR IGNORE INTO operational_chats(user_id,chat_id,started_at,enabled_at,enabled,blocked,updated_at)
    SELECT user_id,user_id,started_at,migrated_at,
           CASE WHEN blocked=1 THEN 0 ELSE enabled END,blocked,migrated_at
    FROM jv_legacy_recipient_candidates WHERE verified=1 AND already_registered=0;

-- Solo totales: permite auditar la migración sin exponer datos personales.
INSERT OR IGNORE INTO recipient_backfill_runs
    SELECT 5,(julianday('now')-2440587.5)*86400.0,COUNT(*),
           COALESCE(SUM(verified),0),
           COALESCE(SUM(verified=1 AND enabled=1 AND blocked=0),0),
           COALESCE(SUM(verified=1 AND already_registered=1),0),
           COALESCE(SUM(verified=1 AND already_registered=0),0),
           COALESCE(SUM(verified=1 AND enabled=0 AND blocked=0),0),
           COALESCE(SUM(verified=1 AND blocked=1),0),
           COALESCE(SUM(verified=0),0)
    FROM jv_legacy_recipient_candidates;
DROP TABLE jv_legacy_recipient_candidates;
