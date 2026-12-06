"""Inventario verificado, eventos y bandeja de salida transaccional de restock."""

import hashlib
import json
import logging
import uuid
from dataclasses import replace
from decimal import Decimal, InvalidOperation, localcontext

from .catalog import Product
from .catalog_service import product_key
from .db.database import Database
from .money import Money
from .extraction.documents import encode_document, parse_document


SEND_INTERVAL_SECONDS = 3.0
EVENT_MAX_AGE_SECONDS = 3600
SEND_LEASE_SECONDS = 300
logger = logging.getLogger(__name__)


def new_product_ready(event, product: Product) -> bool:
    """Una novedad comercial requiere unidades actuales, nunca un cero histórico."""
    if event["kind"] != "new":
        return True
    if product.market_current is not True or product.stock is None or product.stock <= 0:
        return False
    if event["stock"] is None:
        return True  # Primera cantidad conocida positiva de un producto nuevo.
    try:
        stock = Decimal(event["stock"])
    except (InvalidOperation, ValueError, TypeError):
        return False
    return stock.is_finite() and stock > 0


def added_units(event) -> Decimal | None:
    """Diferencia exacta entre las dos cantidades verificadas de un evento."""
    if event["kind"] not in {"restocked", "increase"} or event["previous_stock"] is None or event["stock"] is None:
        return None
    try:
        previous, current = Decimal(event["previous_stock"]), Decimal(event["stock"])
    except (InvalidOperation, ValueError, TypeError):
        return None
    if not previous.is_finite() or not current.is_finite() or previous < 0 or current <= previous:
        return None
    with localcontext() as context:
        context.prec = max(28, len(previous.as_tuple().digits), len(current.as_tuple().digits)) + abs(
            previous.as_tuple().exponent - current.as_tuple().exponent
        ) + 2
        return current - previous


def encode_product(product: Product) -> str:
    # Lista explícita de datos públicos: nunca credenciales ni requisitos privados.
    return encode_document({
        "external_id": product.external_id, "name": product.name, "category": product.category,
        "amount": str(product.cost.amount), "currency": product.cost.currency,
        "description": product.description, "stock": str(product.stock) if product.stock is not None else None,
        "sold": str(product.sold) if product.sold is not None else None,
        "available": product.available, "product_type": product.product_type,
        "image_url": product.image_url, "emoji": product.emoji,
        "promotions": list(product.promotions), "price_text": product.price_text,
        "normal_amount": str(product.normal_price.amount) if product.normal_price is not None else None,
        "price_type": product.price_type,
        "quoted_quantity": str(product.quoted_quantity) if product.quoted_quantity is not None else None,
    })


def decode_product(document: str) -> Product:
    data = parse_document(document)
    data["promotions"] = tuple(data.get("promotions", ()))
    cost = Money(Decimal(data.pop("amount")), data.pop("currency"))
    normal = data.pop("normal_amount", None)
    data["normal_price"] = Money(Decimal(normal), cost.currency) if normal is not None else None
    data["quoted_quantity"] = Decimal(data["quoted_quantity"]) if data.get("quoted_quantity") is not None else None
    for key in ("stock", "sold"):
        data[key] = Decimal(data[key]) if data[key] is not None else None
    return Product(**data, cost=cost, market_current=False)


class RestockStore:
    def __init__(self, database: Database, provider_id: str, scope: str) -> None:
        self.database, self.provider_id, self.scope = database, provider_id, scope

    @property
    def identity(self) -> tuple[str, str]:
        return self.provider_id, self.scope

    def claim_poll(self, now: float, interval: float) -> str | None:
        with self.database.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            connection.execute("INSERT OR IGNORE INTO restock_sync(provider_id,scope) VALUES(?,?)", self.identity)
            row = connection.execute("SELECT next_poll FROM restock_sync WHERE provider_id=? AND scope=?", self.identity).fetchone()
            if row[0] > now:
                return None
            token = uuid.uuid4().hex
            connection.execute("UPDATE restock_sync SET last_attempt=?,next_poll=?,poll_token=? WHERE provider_id=? AND scope=?",
                               (now, now + interval, token, *self.identity))
            return token

    def fail_poll(self, token: str, now: float, delay: float, code: str) -> None:
        with self.database.connect() as connection:
            connection.execute("UPDATE restock_sync SET last_error=?,next_poll=MAX(next_poll,?),poll_token=NULL "
                               "WHERE provider_id=? AND scope=? AND poll_token=?",
                               (code, now + delay, *self.identity, token))

    def record(self, token: str, products: tuple[Product, ...], now: float) -> int | None:
        if any(product.market_current is not True for product in products):
            raise ValueError("Restock solo admite una respuesta recién verificada.")
        if len({product.external_id for product in products}) != len(products):
            raise ValueError("Respuesta con identificadores duplicados.")
        with self.database.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            state = connection.execute("SELECT * FROM restock_sync WHERE provider_id=? AND scope=?", self.identity).fetchone()
            if state is None or state["poll_token"] != token:
                return None
            revision, events = state["revision"] + 1, 0
            for product in products:
                old = connection.execute("SELECT stock,verified_at FROM restock_inventory WHERE provider_id=? AND scope=? AND product_id=?",
                                         (*self.identity, product.external_id)).fetchone()
                previous = Decimal(old["stock"]) if old and old["stock"] is not None else None
                stock = product.stock
                kind = None
                if state["initialized"]:
                    if old is None:
                        kind = "new"
                    elif previous is not None and stock is not None and stock > previous:
                        kind = "restocked" if previous == 0 else "increase"
                if stock == 0 or kind == "restocked":
                    # Una novedad agotada no debe revivir junto a su reposición.
                    # Solo cambia eventos sin publicar; nunca reescribe el historial enviado.
                    connection.execute("UPDATE restock_events SET status='suppressed' WHERE provider_id=? AND scope=? "
                                       "AND product_id=? AND kind='new' AND status='pending'",
                                       (*self.identity, product.external_id))
                if kind:
                    event_id = hashlib.sha256(f"{self.provider_id}\0{self.scope}\0{product.external_id}\0{revision}".encode()).hexdigest()
                    connection.execute("INSERT INTO restock_events(id,provider_id,scope,product_id,revision,kind,previous_stock,stock,created_at,status) "
                                       "VALUES(?,?,?,?,?,?,?,?,?,?)",
                                       (event_id, *self.identity, product.external_id, revision, kind,
                                        str(previous) if previous is not None else None, str(stock) if stock is not None else None,
                                        now, "suppressed" if kind == "new" and stock == 0 else "pending"))
                    events += 1
                saved = product if stock is not None else replace(product, stock=previous)
                verified_at = now if stock is not None else old["verified_at"] if old else None
                connection.execute("INSERT INTO restock_inventory(provider_id,scope,product_id,product_key,stock,verified_at,product_json) "
                                   "VALUES(?,?,?,?,?,?,?) ON CONFLICT(provider_id,scope,product_id) DO UPDATE SET "
                                   "stock=excluded.stock,verified_at=excluded.verified_at,product_json=excluded.product_json",
                                   (*self.identity, product.external_id, product_key(self.provider_id, product.external_id),
                                    str(saved.stock) if saved.stock is not None else None, verified_at, encode_product(saved)))
            connection.execute("UPDATE restock_sync SET initialized=MAX(initialized,?),revision=?,last_success=?,last_error=NULL,poll_token=NULL "
                               "WHERE provider_id=? AND scope=?", (int(bool(products)), revision, now, *self.identity))
            # Publica la lectura fresca para navegar; la detección nunca lee esta caché.
            connection.execute("INSERT INTO provider_catalog_cache VALUES(?,?,?,?) ON CONFLICT(provider_id,scope) DO UPDATE SET "
                               "verified_at=excluded.verified_at,products_json=excluded.products_json "
                               "WHERE excluded.verified_at>=provider_catalog_cache.verified_at",
                               (*self.identity, now, json.dumps([encode_product(product) for product in products], ensure_ascii=False)))
            return events

    def pending(self, products: tuple[Product, ...], *, now: float | None = None,
                max_age: float = EVENT_MAX_AGE_SECONDS, verified_at: float | None = None) -> list[dict]:
        """Novedades e incrementos FIFO, revalidados con la respuesta actual."""
        current = {product.external_id: product for product in products
                   if product.market_current is True and product.stock is not None}
        with self.database.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            if verified_at is not None:
                state = connection.execute('SELECT last_success,last_error FROM restock_sync WHERE provider_id=? AND scope=?',
                                           self.identity).fetchone()
                # El consumidor puede conservar una foto mientras el monitor ya
                # confirmó otra. No suprimir eventos nuevos usando stock antiguo.
                if state is None or state['last_success'] != verified_at or state['last_error']:
                    return []
            rows = connection.execute("SELECT * FROM restock_events WHERE provider_id=? AND scope=? AND status='pending' "
                                      "ORDER BY revision,rowid", self.identity).fetchall()
            selected = []
            expired_ids = []
            for row in rows:
                product = current.get(row["product_id"])
                if now is not None and now - row['created_at'] >= max_age:
                    changed = connection.execute("UPDATE restock_events SET status='suppressed' WHERE id=? AND NOT EXISTS "
                        "(SELECT 1 FROM notification_deliveries WHERE event_id=? AND status='sending')", (row['id'],row['id']))
                    if changed.rowcount:
                        expired_ids.append(row['id'])
                elif row["kind"] == "new" and (row["stock"] is not None and Decimal(row["stock"]) == 0
                                             or product is not None and product.stock <= 0):
                    # Incluye novedades cero pendientes de versiones anteriores.
                    connection.execute("UPDATE restock_events SET status='suppressed' WHERE id=?", (row["id"],))
                elif row["kind"] != "new" and (added_units(row) is None or (product is not None and product.stock <= 0)):
                    connection.execute("UPDATE restock_events SET status='suppressed' WHERE id=?", (row["id"],))
                elif product is not None and new_product_ready(row, product):
                    selected.append(dict(row))
        # Solo confirmar descartes cuyo commit ya terminó. Un reintento tras
        # rollback no debe producir mensajes informativos de éxito duplicados.
        if expired_ids:
            label = {'canboso':'Canboso','bite_store':'Bite Store'}.get(self.provider_id,self.provider_id)
            logger.info('[RESTOCK] %s | %d avisos caducados descartados',label,len(expired_ids))
            for event_id in expired_ids:
                logger.debug('[RESTOCK] Evento descartado | Proveedor: %s | Evento: %s | Motivo: event_expired',
                             self.provider_id,event_id)
        return selected

    def _next_notification_at(self, connection, channel: str) -> float:
        row = connection.execute("SELECT MAX(CASE WHEN retry_at > created_at + ? THEN retry_at ELSE created_at + ? END) "
                                 "FROM restock_batches WHERE provider_id=? AND scope=? AND channel_id=?",
                                 (SEND_INTERVAL_SECONDS, SEND_INTERVAL_SECONDS, *self.identity, channel)).fetchone()
        return row[0] if row[0] is not None else 0

    def next_notification_at(self, channel: str) -> float:
        with self.database.connect() as connection:
            return self._next_notification_at(connection, channel)

    def notification_due(self, channel: str, now: float) -> bool:
        return self.next_notification_at(channel) <= now

    def claim_batch(self, event_ids: tuple[str, ...], channel: str, now: float) -> str | None:
        if len(event_ids) != 1:
            return None
        with self.database.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            if self._next_notification_at(connection, channel) > now:
                return None
            placeholders = ",".join("?" for _ in event_ids)
            count = connection.execute(f"SELECT COUNT(*) FROM restock_events WHERE provider_id=? AND scope=? "
                                       f"AND status='pending' AND id IN ({placeholders})", (*self.identity, *event_ids)).fetchone()[0]
            if count != len(event_ids):
                return None
            if not self.current_for_send(connection, event_ids[0]):
                return None
            batch = uuid.uuid4().hex
            connection.execute("INSERT INTO restock_batches(id,provider_id,scope,channel_id,status,created_at) VALUES(?,?,?,?,'sending',?)",
                               (batch, *self.identity, channel, now))
            connection.execute(f"UPDATE restock_events SET status='sending',batch_id=? WHERE id IN ({placeholders})", (batch, *event_ids))
            return batch

    def current_for_send(self, connection, event_id: str, verified_at: float | None = None) -> bool:
        """Revalida en la transacción de reserva, incluso si cambió el snapshot."""
        row = connection.execute('SELECT i.stock,i.verified_at,s.last_success,s.last_error,c.verified_at AS cache_verified_at FROM restock_events e '
            'JOIN restock_inventory i ON i.provider_id=e.provider_id AND i.scope=e.scope AND i.product_id=e.product_id '
            'JOIN restock_sync s ON s.provider_id=e.provider_id AND s.scope=e.scope '
            'LEFT JOIN provider_catalog_cache c ON c.provider_id=e.provider_id AND c.scope=e.scope '
            'WHERE e.id=? AND e.provider_id=? AND e.scope=?', (event_id,*self.identity)).fetchone()
        return bool(row and row['stock'] is not None and Decimal(row['stock']) > 0
                    and row['verified_at'] == row['last_success'] and not row['last_error']
                    and (row['cache_verified_at'] is None or row['cache_verified_at'] <= row['last_success'])
                    and (verified_at is None or row['last_success'] == verified_at))

    def recover_sends(self, connection, now: float) -> set[str]:
        """Un proceso caído puede haber enviado: preservar incertidumbre, nunca reenviar."""
        batches = connection.execute("SELECT id FROM restock_batches WHERE provider_id=? AND scope=? "
            "AND status='sending' AND created_at<=?", (*self.identity,now-SEND_LEASE_SECONDS)).fetchall()
        changed = set()
        for batch in batches:
            changed.update(row[0] for row in connection.execute('SELECT event_id FROM notification_deliveries WHERE batch_id=?',(batch[0],)))
            connection.execute("UPDATE restock_batches SET status='uncertain',error_code='interrupted' WHERE id=?", (batch[0],))
            connection.execute("UPDATE notification_deliveries SET status='uncertain',last_error='interrupted' "
                               "WHERE batch_id=? AND status='sending'", (batch[0],))
            connection.execute("UPDATE restock_events SET status='uncertain' WHERE batch_id=? AND status='sending'", (batch[0],))
        return changed

    def finish_batch(self, batch: str, status: str, *, message_id: int | None = None, retry_at: float = 0, code: str | None = None) -> None:
        if status == 'sent' and message_id is None:
            raise ValueError('Falta confirmación de Telegram.')
        with self.database.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            changed = connection.execute("UPDATE restock_batches SET status=?,message_id=?,retry_at=?,error_code=? "
                               "WHERE id=? AND provider_id=? AND scope=? AND status='sending'", (status, message_id, retry_at, code, batch, *self.identity))
            if changed.rowcount != 1:
                return
            event_status = "pending" if status == "retry" else status
            connection.execute("UPDATE restock_events SET status=?,batch_id=? WHERE batch_id=? AND provider_id=? AND scope=?",
                               (event_status, None if status == "retry" else batch, batch, *self.identity))

    def stored_product(self, key: str) -> Product | None:
        with self.database.connect() as connection:
            row = connection.execute("SELECT product_json FROM restock_inventory WHERE provider_id=? AND scope=? AND product_key=?",
                                     (*self.identity, key)).fetchone()
        return decode_product(row[0]) if row else None

    def cycle_statistics(self, verified_at: float) -> dict:
        """Totales del ciclo verificado; enviados exige confirmación de Telegram."""
        with self.database.connect() as connection:
            events = dict(connection.execute("SELECT kind,COUNT(*) FROM restock_events WHERE provider_id=? AND scope=? AND created_at=? GROUP BY kind",
                                             (*self.identity, verified_at)).fetchall())
            deliveries = dict(connection.execute("SELECT status,COUNT(*) FROM restock_batches WHERE provider_id=? AND scope=? AND created_at>=? "
                                                 "AND (status<>'sent' OR message_id IS NOT NULL) GROUP BY status",
                                                 (*self.identity, verified_at)).fetchall())
        return {"new_products": events.get("new", 0), "restocks": events.get("restocked", 0) + events.get("increase", 0),
                "sent": deliveries.get("sent", 0), "retry": deliveries.get("retry", 0),
                "uncertain": deliveries.get("sending", 0) + deliveries.get("uncertain", 0),
                "failed": deliveries.get("failed", 0)}

    def catalog_counts(self, now: float, max_age: float = 60) -> dict:
        """Contadores de solo lectura; ausencia no significa eliminación ni cero."""
        with self.database.connect() as connection:
            connection.execute('BEGIN')
            rows=connection.execute('SELECT product_id,stock FROM restock_inventory WHERE provider_id=? AND scope=?',self.identity).fetchall()
            cached=connection.execute('SELECT verified_at,products_json FROM provider_catalog_cache WHERE provider_id=? AND scope=?',self.identity).fetchone()
            sync=connection.execute('SELECT last_attempt,last_error FROM restock_sync WHERE provider_id=? AND scope=?',self.identity).fetchone()
        result={'registered':len(rows),'received':None,'present':None,'absent':None,'new':None,
                'available':None,'exhausted':None,'unknown':None,'known_stock_differences':None,
                'fresh':False,'coverage':'not_recorded','snapshot_at':cached['verified_at'] if cached else None}
        if cached is None:
            return result
        try:
            products=tuple(decode_product(document) for document in json.loads(cached['products_json']))
            if len({p.external_id for p in products})!=len(products):
                raise ValueError('Identificadores ambiguos.')
        except (ValueError,TypeError,KeyError,ArithmeticError):
            result['coverage']='unverified'
            return result
        local={row['product_id']:row['stock'] for row in rows}
        ids={p.external_id for p in products}
        failed=bool(sync and sync['last_error'] in {'api_error','api_429','unverified_or_invalid','internal_error'}
                    and sync['last_attempt'] is not None and sync['last_attempt']>=cached['verified_at'])
        result.update(received=len(products),present=len(ids & local.keys()),absent=len(local.keys()-ids),new=len(ids-local.keys()),
            available=sum(p.stock is not None and p.stock>0 and p.available is not False for p in products),
            exhausted=sum(p.stock is not None and p.stock==0 for p in products),unknown=sum(p.stock is None for p in products),
            known_stock_differences=sum(p.external_id in local and p.stock is not None and local[p.external_id] is not None
                                        and p.stock!=Decimal(local[p.external_id]) for p in products),
            fresh=0<=now-cached['verified_at']<max_age and not failed)
        return result

    def status(self) -> dict:
        with self.database.connect() as connection:
            row = connection.execute("SELECT * FROM restock_sync WHERE provider_id=? AND scope=?", self.identity).fetchone()
            counts = connection.execute("SELECT status,COUNT(*) FROM restock_events WHERE provider_id=? AND scope=? GROUP BY status", self.identity).fetchall()
            inventory = connection.execute('SELECT COUNT(*) AS products,MIN(verified_at) AS oldest_verified_at,MAX(verified_at) AS latest_verified_at,'
                'SUM(CASE WHEN stock IS NULL THEN 1 ELSE 0 END) AS unknown FROM restock_inventory WHERE provider_id=? AND scope=?',self.identity).fetchone()
        return {"sync": dict(row) if row else {}, "events": dict(counts), 'inventory':dict(inventory)}
