"""Chats privados nuevos o migrados con evidencia y entregas persistentes."""

import hashlib
import logging
import time
import uuid
from collections import Counter
from collections.abc import Callable
from datetime import UTC, datetime

from .config import Settings
from .restock_store import SEND_INTERVAL_SECONDS, RestockStore


PRIVATE_INTERVAL_SECONDS = SEND_INTERVAL_SECONDS
# Una cola histórica no debe vaciarse aceleradamente al aplicar la reparación.
# Se retiene sin enviar entre este límite y la caducidad configurada del evento.
LIVE_EVENT_WINDOW_SECONDS = 300
logger = logging.getLogger(__name__)


class NotificationStore:
    def __init__(self, restock: RestockStore, settings: Settings, *, clock: Callable[[], float] = time.time) -> None:
        self.restock, self.database, self.settings, self.clock = restock, restock.database, settings, clock
        self.delivery_metrics = {'last_latency_seconds':None,'duplicate_claims':0}

    def _ensure(self, connection, user_id: int) -> None:
        connection.execute("INSERT OR IGNORE INTO notification_preferences(user_id,updated_at) VALUES(?,?)", (user_id, self.clock()))

    def chat(self, user_id: int) -> dict | None:
        with self.database.connect() as connection:
            row = connection.execute("SELECT * FROM operational_chats WHERE user_id=?", (user_id,)).fetchone()
        return dict(row) if row else None

    def register_start(self, user_id: int, chat_id: int) -> bool:
        """Registra únicamente /start privado; repetirlo nunca deshace /silenciar."""
        if type(user_id) is not int or type(chat_id) is not int or not 0 < user_id <= 2**63 - 1 or chat_id != user_id:
            raise ValueError("Se requiere el chat privado del usuario.")
        now = self.clock()
        with self.database.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            if connection.execute("SELECT 1 FROM operational_chats WHERE user_id=?", (user_id,)).fetchone():
                return False
            previous = connection.execute("SELECT enabled,blocked,enabled_at FROM notification_preferences WHERE user_id=?", (user_id,)).fetchone()
            blocked = bool(previous and previous["blocked"])
            muted = bool(previous and not previous["enabled"] and previous["enabled_at"] > 0)
            self._ensure(connection, user_id)  # FK de las entregas anteriores; no decide la audiencia.
            connection.execute("INSERT INTO operational_chats(user_id,chat_id,started_at,enabled_at,enabled,blocked,updated_at) VALUES(?,?,?,?,?,?,?)",
                               (user_id, chat_id, now, now, int(not blocked and not muted), int(blocked), now))
            return True

    def _eligible(self, connection, user_id: int, created: float) -> bool:
        return connection.execute("SELECT 1 FROM operational_chats WHERE user_id=? AND enabled=1 AND blocked=0 AND enabled_at<=?",
                                  (user_id, created)).fetchone() is not None

    def _settle(self, connection, event_id: str) -> None:
        counts = Counter(row[0] for row in connection.execute("SELECT status FROM notification_deliveries WHERE event_id=?", (event_id,)))
        if any(counts[state] for state in ("pending", "retry", "sending")):
            status = "pending"
        elif counts and set(counts) == {"sent"}:
            status = "sent"
        elif counts["uncertain"]:
            status = "uncertain"
        elif counts["failed"]:
            status = "failed"
        else:
            status = "suppressed"
        connection.execute("UPDATE restock_events SET status=? WHERE id=? AND status IN ('pending','sending')", (status, event_id))

    def _cancel_unmatched(self, connection, user_id: int) -> None:
        rows = connection.execute("SELECT d.id,d.event_id,e.created_at FROM notification_deliveries d "
                                  "JOIN restock_events e ON e.id=d.event_id WHERE d.user_id=? AND d.status IN ('pending','retry')", (user_id,)).fetchall()
        changed = set()
        for row in rows:
            if not self._eligible(connection, user_id, row["created_at"]):
                connection.execute("UPDATE notification_deliveries SET status='cancelled' WHERE id=?", (row["id"],))
                changed.add(row["event_id"])
        for event_id in changed:
            self._settle(connection, event_id)

    def set_enabled(self, user_id: int, enabled: bool) -> bool:
        """Controla chats registrados por /start o por la migración histórica."""
        with self.database.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            if not connection.execute("SELECT 1 FROM operational_chats WHERE user_id=?", (user_id,)).fetchone():
                return False
            if enabled:
                connection.execute("UPDATE operational_chats SET enabled_at=CASE WHEN enabled=0 OR blocked=1 THEN ? ELSE enabled_at END,"
                                   "enabled=1,blocked=0,updated_at=? WHERE user_id=?", (self.clock(), self.clock(), user_id))
            else:
                connection.execute("UPDATE operational_chats SET enabled=0,updated_at=? WHERE user_id=?", (self.clock(), user_id))
            self._cancel_unmatched(connection, user_id)
            return True

    def prepare(self, now: float) -> None:
        """Fija la audiencia una sola vez; no incorpora chats retroactivamente."""
        with self.database.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            recovered = self.restock.recover_sends(connection,now)
            if recovered:
                logger.warning('[RESTOCK] Recuperados envíos sin confirmar: %d | Sin reenvío automático | Proveedor: %s',len(recovered),self.restock.provider_id)
            for event_id in recovered:
                self._settle(connection,event_id)
            connection.execute("UPDATE restock_events SET status='suppressed' WHERE provider_id=? AND scope=? "
                               "AND status='pending' AND created_at<=? AND NOT EXISTS "
                               "(SELECT 1 FROM notification_deliveries d WHERE d.event_id=restock_events.id AND d.status='sending')",
                               (*self.restock.identity,now-self.settings.restock_event_max_age))
            connection.execute("UPDATE notification_deliveries SET status='suppressed',last_error='event_expired' WHERE status IN ('pending','retry') "
                "AND event_id IN (SELECT id FROM restock_events WHERE provider_id=? AND scope=? AND created_at<=?)",
                (*self.restock.identity,now-self.settings.restock_event_max_age))
            events = connection.execute("SELECT e.* FROM restock_events e LEFT JOIN notification_events n ON n.event_id=e.id "
                                        "WHERE e.provider_id=? AND e.scope=? AND e.status='pending' AND n.event_id IS NULL "
                                        "ORDER BY e.revision,e.rowid", self.restock.identity).fetchall()
            for event in events:
                connection.execute("INSERT INTO notification_events VALUES(?,?)", (event["id"], now))
                targets = []
                if self.settings.restock_channel_enabled:
                    targets.append(("channel", self.settings.restock_channel_id, None))
                if self.settings.restock_private_enabled:
                    users = connection.execute("SELECT user_id,chat_id FROM operational_chats WHERE enabled=1 AND blocked=0 ORDER BY user_id").fetchall()
                    targets.extend(("private", str(row["chat_id"]), row["user_id"]) for row in users if self._eligible(
                        connection, row["user_id"], event["created_at"]))
                for kind, recipient, user_id in targets:
                    identity = hashlib.sha256(f'{event["id"]}\0{kind}\0{recipient}'.encode()).hexdigest()
                    connection.execute("INSERT OR IGNORE INTO notification_deliveries(id,event_id,recipient_kind,recipient_id,user_id,created_at) "
                                       "VALUES(?,?,?,?,?,?)", (identity, event["id"], kind, recipient, user_id, event["created_at"]))
                self._settle(connection, event["id"])
            connection.execute("UPDATE notification_deliveries SET status='suppressed' WHERE status IN ('pending','retry') "
                               "AND event_id IN (SELECT id FROM restock_events WHERE provider_id=? AND scope=? AND status='suppressed')", self.restock.identity)

    def ready(self) -> list[dict]:
        with self.database.connect() as connection:
            rows = connection.execute("SELECT d.id AS delivery_id,d.event_id,d.recipient_kind,d.recipient_id,d.user_id "
                                      "FROM notification_deliveries d JOIN restock_events e ON e.id=d.event_id "
                                      "WHERE e.provider_id=? AND e.scope=? AND e.status='pending' AND d.status IN ('pending','retry') "
                                      "ORDER BY d.created_at,d.rowid", self.restock.identity).fetchall()
        return [dict(row) for row in rows]

    def _due(self, connection, delivery) -> float:
        # Reutiliza los intentos de la cola original para el límite global y 429.
        row = connection.execute("SELECT MAX(CASE WHEN retry_at>created_at+? THEN retry_at ELSE created_at+? END) "
                                 "FROM restock_batches",
                                 (SEND_INTERVAL_SECONDS, SEND_INTERVAL_SECONDS)).fetchone()
        due = max(row[0] or 0, delivery["next_attempt_at"])
        if delivery["recipient_kind"] == "private":
            row = connection.execute("SELECT MAX(created_at+?) FROM restock_batches WHERE channel_id=?",
                                     (PRIVATE_INTERVAL_SECONDS, delivery["recipient_id"])).fetchone()
            due = max(due, row[0] or 0)
        return due

    def global_due(self) -> float:
        with self.database.connect() as connection:
            row = connection.execute("SELECT MAX(CASE WHEN retry_at>created_at+? THEN retry_at ELSE created_at+? END) "
                                     "FROM restock_batches",
                                     (SEND_INTERVAL_SECONDS, SEND_INTERVAL_SECONDS)).fetchone()
            return row[0] or 0

    def due(self, delivery_id: str) -> float:
        with self.database.connect() as connection:
            row = connection.execute("SELECT * FROM notification_deliveries WHERE id=?", (delivery_id,)).fetchone()
            return self._due(connection, row) if row and row["status"] in {"pending", "retry"} else float("inf")

    def recent(self, created_at: float, now: float) -> bool:
        return 0 <= now-created_at < min(LIVE_EVENT_WINDOW_SECONDS, self.settings.restock_event_max_age)

    def claim(self, delivery_id: str, now: float, *, verified_at: float | None = None) -> str | None:
        if not self.settings.restock_enabled:
            return None
        with self.database.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute("SELECT d.*,e.provider_id,e.product_id,e.created_at AS event_created_at,e.status AS event_status "
                                     "FROM notification_deliveries d JOIN restock_events e ON e.id=d.event_id "
                                     "WHERE d.id=? AND e.provider_id=? AND e.scope=?", (delivery_id, *self.restock.identity)).fetchone()
            if not row or row["status"] not in {"pending", "retry"} or row["event_status"] != "pending":
                if row and row['status'] not in {'pending','retry'}:
                    self.delivery_metrics['duplicate_claims'] += 1
                return None
            if now-row['event_created_at'] >= self.settings.restock_event_max_age:
                connection.execute("UPDATE notification_deliveries SET status='suppressed',last_error='event_expired' WHERE id=?",(delivery_id,))
                self._settle(connection,row['event_id'])
                return None
            if not self.recent(row['event_created_at'], now):
                return None  # Retención visible, no borrar ni simular un envío.
            if not self.restock.current_for_send(connection,row['event_id'],verified_at):
                return None
            if row["recipient_kind"] == "private":
                if not self.settings.restock_private_enabled:
                    return None
                eligible = self._eligible(connection, row["user_id"], row["event_created_at"])
            else:
                if not self.settings.restock_channel_enabled:
                    return None
                eligible = row["recipient_id"] == self.settings.restock_channel_id
            if not eligible:
                connection.execute("UPDATE notification_deliveries SET status='cancelled' WHERE id=?", (delivery_id,))
                self._settle(connection, row["event_id"])
                return None
            if self._due(connection, row) > now:
                return None
            batch = uuid.uuid4().hex
            connection.execute("INSERT INTO restock_batches(id,provider_id,scope,channel_id,status,created_at) VALUES(?,?,?,?,'sending',?)",
                               (batch, *self.restock.identity, row["recipient_id"], now))
            connection.execute("UPDATE notification_deliveries SET status='sending',batch_id=?,attempts=attempts+1 WHERE id=?", (batch, delivery_id))
            return batch

    def finish(self, batch: str, status: str, *, message_id: int | None = None, retry_at: float = 0, code: str | None = None) -> None:
        if status == "sent" and message_id is None:
            raise ValueError("Falta confirmación de Telegram.")
        with self.database.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute("SELECT d.* FROM notification_deliveries d JOIN restock_events e ON e.id=d.event_id "
                                     "WHERE d.batch_id=? AND d.status='sending' AND e.provider_id=? AND e.scope=?", (batch, *self.restock.identity)).fetchone()
            if row is None:
                return
            connection.execute("UPDATE restock_batches SET status=?,message_id=?,retry_at=?,error_code=? WHERE id=?", (status, message_id, retry_at, code, batch))
            connection.execute("UPDATE notification_deliveries SET status=?,message_id=?,next_attempt_at=?,last_error=?,batch_id=? WHERE id=?",
                               (status, message_id, retry_at, code, None if status == "retry" else batch, row["id"]))
            if code == "telegram_forbidden" and row["recipient_kind"] == "private":
                connection.execute("UPDATE operational_chats SET enabled=0,blocked=1,updated_at=? WHERE user_id=?", (self.clock(), row["user_id"]))
                self._cancel_unmatched(connection, row["user_id"])
            self._settle(connection, row["event_id"])
            if status == 'sent':
                self.delivery_metrics['last_latency_seconds'] = max(0,self.clock()-row['created_at'])

    def eligible_count(self, at: float) -> int:
        with self.database.connect() as connection:
            return connection.execute("SELECT COUNT(*) FROM operational_chats WHERE enabled=1 AND blocked=0 AND enabled_at<=?", (at,)).fetchone()[0]

    def statistics(self) -> dict:
        with self.database.connect() as connection:
            connection.execute('BEGIN')
            counts = connection.execute("SELECT d.status,COUNT(*) FROM notification_deliveries d JOIN restock_events e ON e.id=d.event_id "
                                        "WHERE e.provider_id=? AND e.scope=? GROUP BY d.status", self.restock.identity).fetchall()
            active = connection.execute("SELECT COUNT(*) FROM operational_chats WHERE enabled=1 AND blocked=0").fetchone()[0]
            attempts = connection.execute('SELECT COALESCE(SUM(d.attempts),0),MIN(CASE WHEN d.status IN (\'pending\',\'retry\') THEN d.created_at END) '
                'FROM notification_deliveries d JOIN restock_events e ON e.id=d.event_id WHERE e.provider_id=? AND e.scope=?',self.restock.identity).fetchone()
            now = self.clock()
            queue = connection.execute("SELECT e.created_at,d.next_attempt_at FROM notification_deliveries d "
                "JOIN restock_events e ON e.id=d.event_id WHERE e.provider_id=? AND e.scope=? AND d.status IN ('pending','retry')",
                self.restock.identity).fetchall()
            sent = connection.execute("SELECT MAX(b.created_at) FROM notification_deliveries d JOIN restock_events e ON e.id=d.event_id "
                "JOIN restock_batches b ON b.id=d.batch_id WHERE e.provider_id=? AND e.scope=? AND d.status='sent' AND d.message_id IS NOT NULL",
                self.restock.identity).fetchone()[0]
            sync = connection.execute('SELECT last_success,last_error,next_poll FROM restock_sync WHERE provider_id=? AND scope=?',
                self.restock.identity).fetchone()
            global_due = connection.execute("SELECT MAX(CASE WHEN retry_at>created_at+? THEN retry_at ELSE created_at+? END) FROM restock_batches",
                (SEND_INTERVAL_SECONDS,SEND_INTERVAL_SECONDS)).fetchone()[0] or 0
        counts = dict(counts)
        recent_queue = [row for row in queue if self.recent(row['created_at'],now)]
        retry = min((max(now,global_due,row['next_attempt_at']) for row in recent_queue),default=now)
        return {"deliveries": counts, "active_chats": active,'attempts':attempts[0],
                'oldest_pending_at':attempts[1], 'queue_depth':len(queue),
                'oldest_pending_age_seconds':max(0,now-attempts[1]) if attempts[1] is not None else None,
                'recent_queue_depth':len(recent_queue), 'held_queue_depth':len(queue)-len(recent_queue),
                'last_confirmed_attempt_at':sent,
                'last_sync_at':sync['last_success'] if sync else None,
                'sync_error':sync['last_error'] if sync else None,
                'poll_retry_seconds':max(0,sync['next_poll']-now) if sync else None,
                'delivery_retry_seconds':max(0,retry-now) if recent_queue else None,
                'delivery_errors':counts.get('failed',0)+counts.get('uncertain',0),**self.delivery_metrics}

    def status_text(self, language="es") -> str:
        state = self.statistics()
        counts = state["deliveries"]
        latency = state['last_latency_seconds']
        attempt_label,duplicate_label,latency_label,failed_label = (('Attempts','Duplicate claims (process)','Last delivery latency','Failed')
            if language=='en' else ('Intentos','Reservas duplicadas (proceso)','Latencia de última entrega','Fallidas'))
        extra = f"\n{attempt_label}: {state['attempts']} · {duplicate_label}: {state['duplicate_claims']}\n{failed_label}: {counts.get('failed',0)}"
        if latency is not None:
            extra += f"\n{latency_label}: {latency:.3f} s"
        oldest = state['oldest_pending_age_seconds']
        last = state['last_confirmed_attempt_at']
        stamp = datetime.fromtimestamp(last,UTC).strftime('%Y-%m-%d %H:%M:%S UTC') if last is not None else '—'
        wait = state['delivery_retry_seconds']
        wait_text = f'{wait:.1f} s' if wait is not None else '—'
        if language == 'en':
            extra += (f"\nQueue depth: {state['queue_depth']} · Held by age: {state['held_queue_depth']}"
                      f"\nOldest queued: {int(oldest) if oldest is not None else 0} s"
                      f"\nLast confirmed send attempt: {stamp}\nDelivery wait: {wait_text}")
        else:
            extra += (f"\nCola: {state['queue_depth']} · Retenidas por edad: {state['held_queue_depth']}"
                      f"\nPendiente más antiguo: {int(oldest) if oldest is not None else 0} s"
                      f"\nÚltimo intento con acuse: {stamp}\nEspera de envío: {wait_text}")
        if language == "en":
            return (f"Notifications\nChannel: {'enabled' if self.settings.restock_channel_enabled else 'disabled'}\n"
                    f"Private: {'enabled' if self.settings.restock_private_enabled else 'disabled'}\n"
                    f"Notifications sent: {counts.get('sent',0)}\nPending notifications: {counts.get('pending',0)+counts.get('retry',0)}\n"
                    f"Unconfirmed deliveries: {counts.get('sending',0)+counts.get('uncertain',0)}\nActive chats: {state['active_chats']}"+extra)
        return (f"Notificaciones\nCanal: {'activado' if self.settings.restock_channel_enabled else 'desactivado'}\n"
                f"Privadas: {'activadas' if self.settings.restock_private_enabled else 'desactivadas'}\n"
                f"Notificaciones enviadas: {counts.get('sent', 0)}\n"
                f"Notificaciones pendientes: {counts.get('pending', 0) + counts.get('retry', 0)}\n"
                f"Entregas sin confirmar: {counts.get('sending', 0) + counts.get('uncertain', 0)}\n"
                f"Chats activos: {state['active_chats']}"+extra)
