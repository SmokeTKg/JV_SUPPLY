"""Estados y lectura de pedidos; no se crean ni ejecutan compras."""

from enum import StrEnum
from decimal import Decimal, localcontext
from contextlib import nullcontext

from .money import Money

from .db.database import Database

_SUPPLIER_NOTICE_LEASE_SECONDS = 60
_SUPPLIER_NOTICE_INTERVAL_SECONDS = 3

_CANBOSO_EVIDENCE_TRIGGER = """CREATE TRIGGER IF NOT EXISTS canboso_evidence_private
BEFORE UPDATE OF supplier_evidence ON order_details
WHEN (OLD.supplier_evidence IS NOT NULL AND NEW.supplier_evidence IS NOT OLD.supplier_evidence)
 OR (NEW.supplier_evidence IS NOT NULL AND NOT EXISTS(
 SELECT 1 FROM orders o JOIN checkout_fulfillments f ON f.order_id=o.id
 JOIN checkout_items i ON i.attempt_id=f.attempt_id JOIN payment_attempts a ON a.id=f.attempt_id
 JOIN payment_receipts r ON r.attempt_id=a.id WHERE o.id=NEW.order_id AND i.provider_id='canboso'
 AND a.status='paid' AND a.user_id=o.user_id AND a.purpose='checkout'))
BEGIN SELECT RAISE(ABORT,'Preserve private supplier evidence'); END;"""


def install_canboso_evidence(database):
    """Extension aditiva EXPLICITA, tras respaldo/revision. Nunca en el arranque."""
    from .db.database import execute_migration
    with database.connect() as connection:
        connection.execute('BEGIN IMMEDIATE')
        columns={r['name']:r['type'] for r in connection.execute('PRAGMA table_info(order_details)')}
        if 'order_id' not in columns:
            raise ValueError('Existing order_details required')
        if 'supplier_evidence' not in columns:
            connection.execute('ALTER TABLE order_details ADD COLUMN supplier_evidence TEXT')
        execute_migration(connection,_CANBOSO_EVIDENCE_TRIGGER)
        OrderRepository._validate_canboso_evidence(connection)


class OrderStatus(StrEnum):
    DRAFT = "draft"
    PENDING = "pending"
    PROCESSING = "processing"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


STATUS_LABELS = {
    OrderStatus.DRAFT: "Borrador", OrderStatus.PENDING: "Pendiente",
    OrderStatus.PROCESSING: "En proceso", OrderStatus.COMPLETED: "Completado",
    OrderStatus.FAILED: "Fallido", OrderStatus.CANCELLED: "Cancelado",
}


class OrderRepository:
    def __init__(self, database: Database, *, stars=None,manual=None) -> None:
        self.database = database
        self.stars = stars
        self.manual=manual

    @staticmethod
    def _validate_canboso_evidence(connection):
        from .db.database import SchemaCompatibilityError
        columns={r['name']:r['type'] for r in connection.execute('PRAGMA table_info(order_details)')}
        actual=connection.execute("SELECT sql FROM sqlite_master WHERE name='canboso_evidence_private' AND type='trigger'").fetchone()
        expected=_CANBOSO_EVIDENCE_TRIGGER.replace(' IF NOT EXISTS','').rstrip(';')
        if columns.get('supplier_evidence')!='TEXT' or not actual or ' '.join(actual[0].rstrip(';').split())!=' '.join(expected.split()):
            raise SchemaCompatibilityError('Canboso evidence migration requires explicit review')

    def require_canboso_evidence(self):
        self._simulation_only()
        with self.database.connect() as connection:
            self._validate_canboso_evidence(connection)

    def checkout_status(self,user_id,attempt_id):
        """Proyeccion privada persistida; no confirma pagos ni ejecuta jobs."""
        import sqlite3
        from contextlib import closing
        from .wallet import user_id_value
        user_id_value(user_id)
        with closing(sqlite3.connect(self.database.path.resolve().as_uri()+'?mode=ro',uri=True,timeout=2)) as connection:
            connection.row_factory=sqlite3.Row
            connection.execute('BEGIN')
            row=connection.execute('SELECT a.id,a.status,a.method,a.amount_minor,a.scale,a.currency,'
                'i.provider_id,i.product_name,i.quantity,r.source,j.state AS job_state,'
                'j.delivery_state,o.status AS order_state,o.id AS order_id FROM payment_attempts a '
                'JOIN checkout_items i ON i.attempt_id=a.id LEFT JOIN payment_receipts r ON r.attempt_id=a.id '
                'LEFT JOIN purchase_jobs j ON j.attempt_id=a.id AND j.user_id=a.user_id '
                'LEFT JOIN checkout_fulfillments f ON f.attempt_id=a.id LEFT JOIN orders o ON o.id=f.order_id AND o.user_id=a.user_id '
                "WHERE a.id=? AND a.user_id=? AND a.purpose='checkout' AND a.method IN ('wallet','usdt_bep20')",
                (attempt_id,user_id)).fetchone()
            if not row:
                return None
            result=dict(row)
            state=row['status']
            if state=='paid':
                state='manual_review'
                if row['source'] and row['job_state']:
                    if row['job_state']=='completed' and row['delivery_state']=='sent' and row['order_state']=='completed':
                        state='delivered'
                    elif row['job_state']!='review' and row['delivery_state'] not in ('review','sending'):
                        state='processing'
                        if self._supplier_waits_installed(connection):
                            waiting=connection.execute('SELECT state FROM supplier_topup_waits WHERE attempt_id=?',(attempt_id,)).fetchone()
                            if waiting and waiting[0] in ('awaiting_supplier_topup','recheck_requested') and row['job_state']=='queued':
                                state='awaiting_supplier_topup'
            elif state=='verifying':
                state='payment_review'
            elif state=='pending':
                for table in ('nowpayments_poll_links','nowpayments_requests','nowpayments_queue'):
                    if connection.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",(table,)).fetchone():
                        gateway=connection.execute('SELECT state FROM '+table+' WHERE attempt_id=?',(attempt_id,)).fetchone()
                        if gateway and gateway[0] in ('review','uncertain'):
                            state='payment_review'
                if connection.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='nowpayments_requests'").fetchone():
                    request=connection.execute('SELECT provider_status FROM nowpayments_requests WHERE attempt_id=?',(attempt_id,)).fetchone()
                    if request and request[0] in ('confirming','confirmed','partially_paid'):
                        state='payment_review'
            result['state']=state
            result['simulation']=row['source'] in ('simulation','stars_test','nowpayments_test')
            return result

    def checkout_pending(self,user_id):
        """Referencias propias aún sin una orden de fulfillment; solo lectura."""
        import sqlite3
        from contextlib import closing
        from .wallet import user_id_value
        user_id_value(user_id)
        with closing(sqlite3.connect(self.database.path.resolve().as_uri()+'?mode=ro',uri=True,timeout=2)) as connection:
            return tuple(row[0] for row in connection.execute(
                'SELECT a.id FROM payment_attempts a JOIN checkout_items i ON i.attempt_id=a.id '
                'LEFT JOIN checkout_fulfillments f ON f.attempt_id=a.id '
                "WHERE a.user_id=? AND a.purpose='checkout' AND a.method IN ('wallet','usdt_bep20') "
                "AND a.status IN ('pending','verifying','paid') AND f.attempt_id IS NULL "
                'ORDER BY a.created_at DESC,a.id DESC LIMIT 5',(user_id,)))

    def supplier_pending(self,actor_id,admin_ids,*,page=1):
        """Diagnostico privado sin capacidades financieras ni escrituras/migraciones."""
        import sqlite3
        from contextlib import closing
        from .security import require_admin
        require_admin(actor_id,admin_ids)
        if type(page) is not int or not 1<=page<=1000:
            raise ValueError('invalid_supplier_orders_page')
        with closing(sqlite3.connect(self.database.path.resolve().as_uri()+'?mode=ro',uri=True,timeout=2)) as connection:
            connection.row_factory=sqlite3.Row
            connection.execute('PRAGMA query_only=ON')
            connection.execute('BEGIN')
            tables={r[0] for r in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if not {'purchase_jobs','payment_attempts','payment_receipts','checkout_items'}<=tables:
                return {'schema_ready':False,'waits_ready':False,'rows':[],'more':False}
            waits_ready={'supplier_topup_waits','supplier_topup_notices'}<=tables
            columns=(",w.state AS wait_state,w.reason,w.balance_amount,w.balance_currency,w.observed_at,"
                "(SELECT n.state FROM supplier_topup_notices n WHERE n.attempt_id=a.id AND n.role='admin' AND n.chat_id=?) AS notice_state "
                if waits_ready else ',NULL AS wait_state,NULL AS reason,NULL AS balance_amount,NULL AS balance_currency,NULL AS observed_at,NULL AS notice_state ')
            join='LEFT JOIN supplier_topup_waits w ON w.attempt_id=a.id ' if waits_ready else ''
            parameters=(actor_id,) if waits_ready else ()
            rows=connection.execute('SELECT a.id AS attempt_id,a.method,r.source,j.state,j.delivery_state,'
                'i.provider_id,i.product_name,i.quantity,i.unit_cost,i.currency'+columns+
                'FROM purchase_jobs j JOIN payment_attempts a ON a.id=j.attempt_id '
                'JOIN payment_receipts r ON r.attempt_id=a.id JOIN checkout_items i ON i.attempt_id=a.id '+join+
                "WHERE a.status='paid' AND a.purpose='checkout' AND j.user_id=a.user_id "
                "AND (j.state!='completed' OR j.delivery_state!='sent') "
                'ORDER BY j.created_at,a.id LIMIT 6 OFFSET ?',parameters+((page-1)*5,)).fetchall()
            return {'schema_ready':True,'waits_ready':waits_ready,'rows':[dict(r) for r in rows[:5]],'more':len(rows)>5}

    def _payment_source(self):
        if self.manual is not None:
            self.manual.authorize()
            if self.manual.database is not self.database or self.stars is not None:
                raise ValueError('Manual payment scope mismatch')
            return self.manual.source
        if self.stars is not None:
            self.stars.authorize()
            if self.stars.database is not self.database:
                raise ValueError('Stars database mismatch')
            return self.stars.source
        return 'simulation'

    def _stars_display(self,connection,rows):
        # USD sigue siendo referencia de costo/catalogo, nunca cobro fiat real.
        if connection.execute("SELECT 1 FROM sqlite_master WHERE name='stars_checkouts'").fetchone():
            for order in rows:
                row=connection.execute('SELECT s.stars,s.refund_state FROM checkout_fulfillments f JOIN stars_checkouts s '
                    'ON s.attempt_id=f.attempt_id WHERE f.order_id=?',(order['id'],)).fetchone()
                if row:
                    order.update(sale_price=str(row['stars']),currency='XTR')
                    if row['refund_state']=='refunded':
                        order['status']='refunded'
        return rows

    def recent(self, user_id: int) -> list[dict]:
        with self.database.connect() as connection:
            return self._stars_display(connection,[dict(row) for row in connection.execute(
                "SELECT id, status, sale_price, currency FROM orders "
                "WHERE user_id = ? ORDER BY id DESC LIMIT 10", (user_id,),
            )])

    def history(self, user_id):
        with self.database.connect() as connection:
            rows = connection.execute(
                "SELECT o.id,o.status,o.sale_price,o.currency,o.created_at,f.attempt_id,"
                "COALESCE(d.product_name,p.name) AS product_name,d.quantity,COALESCE(d.refunded,0) AS refunded,"
                "d.delivery_content IS NOT NULL AND length(d.delivery_content)>0 AS has_delivery "
                "FROM orders o JOIN products p ON p.id=o.product_id LEFT JOIN order_details d ON d.order_id=o.id "
                "LEFT JOIN checkout_fulfillments f ON f.order_id=o.id "
                "WHERE o.user_id=? ORDER BY o.id DESC", (user_id,)).fetchall()
            refunds = connection.execute("SELECT order_id,amount FROM wallet_movements WHERE user_id=? AND kind='refund' AND order_id IS NOT NULL", (user_id,)).fetchall()
        returned = {}
        with localcontext() as context:
            context.prec = 40
            for row in refunds:
                returned[row[0]] = returned.get(row[0], Decimal(0)) + Decimal(row[1])
        result = []
        for row in rows:
            order = dict(row)
            if order["refunded"] or (returned.get(order["id"], Decimal(0)) > 0 and returned[order["id"]] >= Decimal(order["sale_price"])):
                order["status"] = "refunded"
            result.append(order)
        with self.database.connect() as connection:
            return self._stars_display(connection,result)

    def spent(self, user_id):
        # Salidas y devoluciones reales del monedero; no suma cotizaciones pendientes.
        with self.database.connect() as connection:
            rows = connection.execute("SELECT currency,amount FROM wallet_movements WHERE user_id=? "
                                      "AND order_id IS NOT NULL AND kind IN ('debit','refund') ORDER BY id", (user_id,)).fetchall()
        totals = {}
        with localcontext() as context:
            context.prec = 40
            for row in rows:
                totals[row[0]] = totals.get(row[0], Decimal(0)) - Decimal(row[1])
        return tuple(Money(value, currency) for currency, value in sorted(totals.items()))

    def detail(self, user_id, order_id):
        return next((row for row in self.history(user_id) if row["id"] == order_id), None)

    def delivery(self, user_id, order_id):
        with self.database.connect() as connection:
            # Autorización y reembolsos se leen en la misma instantánea SQLite.
            connection.execute("BEGIN")
            row = connection.execute("SELECT d.delivery_content,o.sale_price,o.currency FROM order_details d JOIN orders o ON o.id=d.order_id "
                                     "WHERE d.order_id=? AND o.user_id=? AND o.status='completed' AND d.refunded=0", (order_id, user_id)).fetchone()
            if row and connection.execute("SELECT 1 FROM sqlite_master WHERE name='stars_checkouts' AND type='table'").fetchone():
                held=connection.execute('SELECT 1 FROM checkout_fulfillments f JOIN stars_checkouts s ON s.attempt_id=f.attempt_id '
                    "WHERE f.order_id=? AND (s.refund_state!='none' OR s.hold_reason IS NOT NULL)",(order_id,)).fetchone()
                if held:
                    return None
            refunds = connection.execute("SELECT amount FROM wallet_movements WHERE user_id=? AND order_id=? AND currency=? AND kind='refund'",
                                         (user_id, order_id, row[2])).fetchall() if row else []
        if not row or not row[0]:
            return None
        with localcontext() as context:
            context.prec = 40
            refunded = sum((Decimal(value[0]) for value in refunds), Decimal(0))
        return None if refunded > 0 and refunded >= Decimal(row[1]) else row[0]

    def _simulation_only(self):
        if self.stars is not None or self.manual is not None:
            self._payment_source()
            return
        from pathlib import Path
        from tempfile import gettempdir
        from .wallet import FinancialOperationsDisabled
        if not self.database.path.resolve().is_relative_to(Path(gettempdir()).resolve()):
            raise FinancialOperationsDisabled('Las compras y entregas reales siguen desactivadas.')

    def _prepare_paid_checkout(self, user_id, attempt_id, *, supplier_balance=None,_connection=None):
        from .payments import _attempt
        from .fulfillment import FulfillmentRequest
        from .wallet import user_id_value
        self._simulation_only()
        user_id_value(user_id)
        with (self.database.connect() if _connection is None else nullcontext(_connection)) as connection:
            if _connection is None:
                connection.execute('BEGIN IMMEDIATE')
            row = connection.execute("SELECT a.* FROM payment_attempts a JOIN payment_receipts r ON r.attempt_id=a.id "
                "WHERE a.id=? AND a.user_id=? AND a.status='paid' AND a.purpose='checkout' AND r.source=?",
                (attempt_id, user_id,self._payment_source())).fetchone()
            if self.stars is not None:
                frozen=connection.execute('SELECT refund_state,hold_reason FROM stars_checkouts WHERE attempt_id=?',(attempt_id,)).fetchone()
                if not frozen or frozen[0]!='none' or frozen[1] is not None:
                    raise ValueError('Stars payment refunded or held')
            item = connection.execute('SELECT * FROM checkout_items WHERE attempt_id=?', (attempt_id,)).fetchone() if row else None
            if row is None or item is None:
                raise ValueError('Se requiere un pago verificado y su confirmacion de compra.')
            attempt = _attempt(row)
            with localcontext() as context:
                context.prec = 40
                total = Money(Decimal(item['unit_price'])*item['quantity'], item['currency']).rounded()
                cost = Money(Decimal(item['unit_cost'])*item['quantity'], item['currency'])
                profit = total.amount-cost.amount
            if attempt.amount != total or item['product_key'] != attempt.context_key or profit < 0:
                raise ValueError('La compra no coincide con el pago autorizado.')
            request = FulfillmentRequest(item['provider_id'], item['external_id'], item['quantity'],
                                         'checkout:'+attempt_id, cost, item['delivery_format'])
            previous = connection.execute('SELECT order_id FROM checkout_fulfillments WHERE attempt_id=?', (attempt_id,)).fetchone()
            job = connection.execute('SELECT state FROM purchase_jobs WHERE attempt_id=? AND user_id=?', (attempt_id, user_id)).fetchone()
            if job is None:
                raise ValueError('No existe un trabajo autorizado de compra.')
            waiting=None
            if self._supplier_waits_installed(connection):
                waiting=connection.execute('SELECT state FROM supplier_topup_waits WHERE attempt_id=?',(attempt_id,)).fetchone()
                if waiting and waiting['state']!='closed' and (waiting['state']!='recheck_requested'
                        or not isinstance(supplier_balance,Money) or supplier_balance.currency!=cost.currency
                        or supplier_balance.amount<cost.amount):
                    raise ValueError('awaiting_supplier_topup')
            claimed = previous is None
            if previous:
                order_id = previous[0]
            else:
                if job['state'] != 'queued':
                    raise ValueError('El trabajo requiere revision; no se repetira la compra.')
                product = connection.execute('SELECT id FROM products WHERE provider_id=? AND external_id=? AND currency=?',
                    (item['provider_id'], item['external_id'], item['currency'])).fetchone()
                if product is None:
                    raise ValueError('El producto requiere una asociacion local validada antes de comprar.')
                created = connection.execute("INSERT INTO orders(user_id,product_id,idempotency_key,status,original_cost,sale_price,"
                    "commission,net_profit,currency,price_source) VALUES(?,?,?,'processing',?,?,'0',?,?,?)",
                    (user_id, product['id'], request.idempotency_key, str(cost.amount), str(total.amount), str(profit), total.currency,
                     'manual_binance_usd_reference' if self.manual is not None else
                     'stars_catalog_reference_usd' if self.stars is not None else 'verified_checkout_simulation'))
                order_id = created.lastrowid
                connection.execute('INSERT INTO order_details(order_id,quantity,product_name) VALUES(?,?,?)',
                                   (order_id, item['quantity'], item['product_name']))
                connection.execute("INSERT INTO checkout_fulfillments VALUES(?,?,?)", (attempt_id, order_id,self._payment_source()))
                connection.execute("UPDATE purchase_jobs SET state='claimed' WHERE attempt_id=? AND user_id=?", (attempt_id, user_id))
                if waiting and waiting['state']=='recheck_requested':
                    connection.execute("UPDATE supplier_topup_waits SET state='closed' WHERE attempt_id=?",(attempt_id,))
                    connection.execute("UPDATE supplier_topup_notices SET state='cancelled' WHERE attempt_id=? AND state='pending'",(attempt_id,))
        return (None if _connection is not None else self.detail(user_id, order_id)), request, claimed

    def _complete_paid_checkout(self, user_id, attempt_id, result):
        from .fulfillment import FulfillmentResult
        from .wallet import user_id_value
        self._simulation_only()
        user_id_value(user_id)
        with self.database.connect() as connection:
            connection.execute('BEGIN IMMEDIATE')
            row = connection.execute("SELECT o.id,o.status,i.* FROM checkout_fulfillments f JOIN orders o ON o.id=f.order_id "
                "JOIN checkout_items i ON i.attempt_id=f.attempt_id JOIN payment_attempts a ON a.id=f.attempt_id "
                "JOIN payment_receipts r ON r.attempt_id=a.id "
                "WHERE f.attempt_id=? AND o.user_id=? AND a.user_id=? AND a.status='paid' AND r.source=?",
                (attempt_id, user_id, user_id,self._payment_source())).fetchone()
            if row is None:
                raise ValueError('Pedido privado no disponible.')
            if self.stars is not None:
                frozen=connection.execute('SELECT refund_state,hold_reason FROM stars_checkouts WHERE attempt_id=?',(attempt_id,)).fetchone()
                if not frozen or frozen[0]!='none' or frozen[1] is not None:
                    raise ValueError('Stars payment refunded or held')
            order_id = row['id']
            if row['status'] == 'processing':
                if (not isinstance(result, FulfillmentResult) or result.provider_id != row['provider_id']
                        or result.external_id != row['external_id'] or type(result.quantity) is not int or result.quantity != row['quantity']
                        or not isinstance(result.provider_order_id, str) or not 1 <= len(result.provider_order_id) <= 128
                        or any(ord(char)<32 for char in result.provider_order_id)
                        or result.status not in ('completed','processing')):
                    raise ValueError('La entrega no coincide con el pedido autorizado.')
                if self._supplier_reference_used(connection,row['provider_id'],result.provider_order_id,order_id):
                    raise ValueError('supplier_reference_conflict')
                if result.provider_evidence is not None:
                    import json
                    if row['provider_id']!='canboso' or not isinstance(result.provider_evidence,dict):
                        raise ValueError('Unexpected supplier evidence')
                    self._validate_canboso_evidence(connection)
                    def encode(value):
                        if isinstance(value,Decimal) and value.is_finite():
                            return format(value,'f')
                        raise ValueError('Invalid private supplier evidence')
                    content=json.dumps(result.provider_evidence,default=encode,ensure_ascii=False,separators=(',',':'))
                    if len(content.encode('utf-8'))>262144:
                        raise ValueError('Private supplier evidence too large')
                    connection.execute('UPDATE order_details SET supplier_evidence=? WHERE order_id=? AND supplier_evidence IS NULL',
                        (content,order_id))
                if result.status == 'completed':
                    if not isinstance(result.units, tuple) or len(result.units) != row['quantity'] or any(not isinstance(unit, str) or not unit for unit in result.units):
                        raise ValueError('La entrega esta incompleta.')
                    if result.format_label is not None and (not isinstance(result.format_label, str)
                            or not 1 <= len(result.format_label) <= 120 or any(ord(char)<32 for char in result.format_label)):
                        raise ValueError('Formato de entrega no verificable.')
                    connection.execute('UPDATE order_details SET delivery_content=? WHERE order_id=?', ('\n'.join(result.units), order_id))
                connection.execute('UPDATE orders SET status=?,provider_order_id=? WHERE id=?',
                                   (result.status, result.provider_order_id, order_id))
                if result.status == 'completed':
                    connection.execute("UPDATE purchase_jobs SET state='completed',delivery_state='ready',delivery_format=? WHERE attempt_id=? AND user_id=?",
                                       (result.format_label, attempt_id, user_id))
                else:
                    connection.execute("UPDATE purchase_jobs SET state='review' WHERE attempt_id=? AND user_id=? AND state='claimed'", (attempt_id, user_id))
        return self.detail(user_id, order_id)

    @staticmethod
    def _supplier_reference_used(connection,provider_id,reference,order_id):
        # La restriccion historica UNIQUE(product_id,provider_order_id) no cubre
        # dos productos del MISMO proveedor. Leer bajo BEGIN IMMEDIATE antes de
        # guardar credenciales o asignar el ID, sin modificar el esquema.
        return connection.execute('SELECT 1 FROM orders o JOIN products p ON p.id=o.product_id '
            'WHERE p.provider_id=? AND o.provider_order_id=? AND o.id!=? LIMIT 1',
            (provider_id,reference,order_id)).fetchone() is not None

    def _recoverable_checkout(self,user_id,attempt_id):
        """Contexto persistido para recuperar por ID; nunca reclama otra compra."""
        from .fulfillment import FulfillmentRequest
        from .wallet import user_id_value
        self._simulation_only()
        user_id_value(user_id)
        with self.database.connect() as connection:
            connection.execute('BEGIN')
            row=connection.execute('SELECT i.*,o.provider_order_id FROM checkout_fulfillments f '
                'JOIN orders o ON o.id=f.order_id JOIN checkout_items i ON i.attempt_id=f.attempt_id '
                'JOIN payment_attempts a ON a.id=f.attempt_id JOIN payment_receipts r ON r.attempt_id=a.id '
                'JOIN purchase_jobs j ON j.attempt_id=a.id WHERE a.id=? AND a.user_id=? AND o.user_id=? '
                "AND j.user_id=? AND a.status='paid' AND a.purpose='checkout' AND o.status='processing' "
                "AND j.state IN ('claimed','review') AND o.provider_order_id IS NOT NULL AND r.source=?",
                (attempt_id,user_id,user_id,user_id,self._payment_source())).fetchone()
            if not row:
                raise ValueError('provider_reference_required_for_recovery')
            if self.stars is not None:
                refund=connection.execute('SELECT refund_state,hold_reason FROM stars_checkouts WHERE attempt_id=?',(attempt_id,)).fetchone()
                if not refund or refund[0]!='none' or refund[1] is not None:
                    raise ValueError('Stars payment refunded or held')
            with localcontext() as context:
                context.prec=40
                cost=Money(Decimal(row['unit_cost'])*row['quantity'],row['currency'])
            request=FulfillmentRequest(row['provider_id'],row['external_id'],row['quantity'],
                'checkout:'+attempt_id,cost,row['delivery_format'])
            return request,row['provider_order_id']

    def _review_checkout_job(self, user_id, attempt_id, *, reason=None, provider_order_id=None):
        self._simulation_only()
        if reason not in (None,'supplier_insufficient_balance','supplier_purchase_forbidden','supplier_invalid_request',
                'supplier_authentication_failed','supplier_product_unavailable','supplier_stock_insufficient',
                'supplier_uncertain','supplier_interrupted','supplier_reference_conflict'):
            raise ValueError('Motivo de proveedor no admitido.')
        if provider_order_id is not None and (not isinstance(provider_order_id,str) or not 1<=len(provider_order_id)<=128
                or any(ord(c)<32 for c in provider_order_id)):
            raise ValueError('Referencia de proveedor invalida.')
        with self.database.connect() as connection:
            connection.execute('BEGIN IMMEDIATE')
            changed=connection.execute("UPDATE purchase_jobs SET state='review' WHERE attempt_id=? AND user_id=? AND state='claimed' "
                "AND EXISTS(SELECT 1 FROM payment_receipts r WHERE r.attempt_id=purchase_jobs.attempt_id AND r.source=?)",
                (attempt_id, user_id,self._payment_source()))
            if changed.rowcount!=1:
                return
            if provider_order_id is not None:
                order=connection.execute('SELECT o.id,o.provider_order_id,p.provider_id FROM checkout_fulfillments f '
                    'JOIN orders o ON o.id=f.order_id JOIN products p ON p.id=o.product_id '
                    'WHERE f.attempt_id=? AND o.user_id=?',(attempt_id,user_id)).fetchone()
                if order and self._supplier_reference_used(connection,order['provider_id'],provider_order_id,order['id']):
                    reason='supplier_reference_conflict'
                elif order and order['provider_order_id'] is None:
                    connection.execute('UPDATE orders SET provider_order_id=? WHERE id=?',(provider_order_id,order['id']))
                elif order and order['provider_order_id']!=provider_order_id:
                    reason='supplier_reference_conflict'
            if reason:
                connection.execute("INSERT INTO payment_events(attempt_id,previous_status,status,reason) VALUES(?,'paid','paid',?)",
                    (attempt_id,reason))

    def _claim_private_delivery(self, user_id, attempt_id):
        self._simulation_only()
        with self.database.connect() as connection:
            connection.execute('BEGIN IMMEDIATE')
            job = connection.execute("SELECT j.*,f.order_id FROM purchase_jobs j JOIN checkout_fulfillments f ON f.attempt_id=j.attempt_id "
                "JOIN orders o ON o.id=f.order_id JOIN payment_attempts a ON a.id=j.attempt_id JOIN payment_receipts r ON r.attempt_id=a.id "
                "WHERE j.attempt_id=? AND j.user_id=? AND o.user_id=? AND a.user_id=? AND a.status='paid' "
                "AND j.state='completed' AND o.status='completed' AND j.delivery_state='ready' AND r.source=?",
                (attempt_id, user_id, user_id, user_id,self._payment_source())).fetchone()
            if job is None:
                return None
            if self.stars is not None:
                row=connection.execute('SELECT refund_state,hold_reason FROM stars_checkouts WHERE attempt_id=?',(attempt_id,)).fetchone()
                if not row or row[0]!='none' or row[1] is not None:
                    return None
            connection.execute("UPDATE purchase_jobs SET delivery_state='sending' WHERE attempt_id=?", (attempt_id,))
            return dict(job)

    def _finish_private_delivery(self, user_id, attempt_id, message_id=None):
        self._simulation_only()
        state = 'sent' if type(message_id) is int and message_id>0 else 'review'
        with self.database.connect() as connection:
            connection.execute("UPDATE purchase_jobs SET delivery_state=?,telegram_message_id=? WHERE attempt_id=? AND user_id=? AND delivery_state='sending'",
                (state, message_id if state=='sent' else None, attempt_id, user_id))

    @staticmethod
    def _supplier_waits_installed(connection):
        return connection.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='supplier_topup_waits'").fetchone() is not None

    def _supplier_context(self,connection,user_id,attempt_id):
        row=connection.execute('SELECT i.*,a.user_id FROM payment_attempts a JOIN checkout_items i ON i.attempt_id=a.id '
            'JOIN payment_receipts r ON r.attempt_id=a.id JOIN purchase_jobs j ON j.attempt_id=a.id '
            "WHERE a.id=? AND a.user_id=? AND j.user_id=a.user_id AND a.status='paid' AND a.purpose='checkout' "
            "AND j.state='queued' AND r.source=? AND NOT EXISTS(SELECT 1 FROM checkout_fulfillments f WHERE f.attempt_id=a.id)",
            (attempt_id,user_id,self._payment_source())).fetchone()
        if row and self.stars is not None:
            released=connection.execute('SELECT refund_state,hold_reason FROM stars_checkouts WHERE attempt_id=?',(attempt_id,)).fetchone()
            if not released or released[0]!='none' or released[1] is not None:
                return None
        return dict(row) if row else None

    def _supplier_quote(self,user_id,attempt_id):
        self._simulation_only()
        with self.database.connect() as connection:
            connection.execute('BEGIN')
            return self._supplier_context(connection,user_id,attempt_id)

    def _wait_supplier_topup(self,user_id,attempt_id,balance,reason,admin_ids,now):
        self._simulation_only()
        from .wallet import user_id_value
        if reason not in ('insufficient_balance','balance_unknown','contract_unverified'):
            raise ValueError('invalid_supplier_wait_reason')
        for actor in admin_ids:
            user_id_value(actor)
        with self.database.connect() as connection:
            connection.execute('BEGIN IMMEDIATE')
            row=self._supplier_context(connection,user_id,attempt_id)
            if row is None:
                return False
            if not self._supplier_waits_installed(connection):
                raise ValueError('supplier_topup_migration_required')
            if balance is not None and (not isinstance(balance,Money) or balance.currency!=row['currency'] or balance.amount<0):
                raise ValueError('unverified_supplier_balance')
            before=connection.execute('SELECT * FROM supplier_topup_waits WHERE attempt_id=?',(attempt_id,)).fetchone()
            if before and before['state']=='closed':
                return False
            amount=format(balance.amount,'f') if balance is not None else None
            currency=balance.currency if balance is not None else None
            connection.execute('INSERT INTO supplier_topup_waits VALUES(?,?,?,?,?,?) ON CONFLICT(attempt_id) DO UPDATE '
                "SET state='awaiting_supplier_topup',reason=excluded.reason,balance_amount=excluded.balance_amount,"
                'balance_currency=excluded.balance_currency,observed_at=excluded.observed_at',
                (attempt_id,'awaiting_supplier_topup',reason,amount,currency,int(now)))
            for recipient,role in [(actor,'admin') for actor in sorted(admin_ids)]+[(user_id,'customer')]:
                connection.execute('INSERT OR IGNORE INTO supplier_topup_notices(attempt_id,chat_id,role) VALUES(?,?,?)',
                    (attempt_id,recipient,role))
            if not before or (before['state'],before['reason'],before['balance_amount'])!=('awaiting_supplier_topup',reason,amount):
                connection.execute("INSERT INTO payment_events(attempt_id,previous_status,status,reason) VALUES(?,'paid','paid',?)",
                    (attempt_id,'supplier_topup_'+reason))
            return True

    def request_supplier_resume(self,actor_id,admin_ids,attempt_id):
        self._simulation_only()
        from .security import require_admin
        require_admin(actor_id,admin_ids)
        if self.stars is not None:
            require_admin(actor_id,self.stars.admin_ids)
        with self.database.connect() as connection:
            connection.execute('BEGIN IMMEDIATE')
            owner=connection.execute('SELECT user_id FROM payment_attempts WHERE id=?',(attempt_id,)).fetchone()
            if not owner or self._supplier_context(connection,owner[0],attempt_id) is None:
                raise ValueError('paid_unclaimed_checkout_required')
            wait=connection.execute('SELECT state FROM supplier_topup_waits WHERE attempt_id=?',(attempt_id,)).fetchone()
            if not wait or wait[0]=='closed':
                raise ValueError('supplier_wait_required')
            changed=connection.execute("UPDATE supplier_topup_waits SET state='recheck_requested' WHERE attempt_id=? AND state='awaiting_supplier_topup'",(attempt_id,)).rowcount
            if changed:
                connection.execute("INSERT INTO payment_events(attempt_id,previous_status,status,reason) VALUES(?,'paid','paid','supplier_topup_recheck_requested')",(attempt_id,))
            return bool(changed)

    def _claim_supplier_notice(self,admin_ids,now):
        self._simulation_only()
        with self.database.connect() as connection:
            connection.execute('BEGIN IMMEDIATE')
            connection.execute("UPDATE supplier_topup_notices SET state='uncertain' WHERE state='sending' AND lease_until<=? "
                'AND attempt_id IN(SELECT attempt_id FROM payment_receipts WHERE source=?)',(int(now),self._payment_source()))
            rows=connection.execute('SELECT n.*,w.reason,w.balance_amount,w.balance_currency,i.provider_id,i.product_name,i.quantity,i.unit_cost,i.currency,a.user_id '
                'FROM supplier_topup_notices n JOIN supplier_topup_waits w ON w.attempt_id=n.attempt_id '
                'JOIN checkout_items i ON i.attempt_id=n.attempt_id JOIN payment_attempts a ON a.id=n.attempt_id '
                "JOIN payment_receipts r ON r.attempt_id=a.id WHERE n.state='pending' AND w.state='awaiting_supplier_topup' "
                'AND r.source=? ORDER BY n.attempt_id,n.role,n.chat_id LIMIT 20',(self._payment_source(),)).fetchall()
            for row in rows:
                if (row['role']=='admin' and row['chat_id'] not in admin_ids) or self._supplier_context(connection,row['user_id'],row['attempt_id']) is None:
                    connection.execute("UPDATE supplier_topup_notices SET state='cancelled' WHERE attempt_id=? AND chat_id=? AND role=?",
                        (row['attempt_id'],row['chat_id'],row['role']))
                    continue
                # Reserva compartida entre procesos para este destinatario.
                # lease_until conserva el instante del claim incluso tras sent.
                if connection.execute("SELECT 1 FROM supplier_topup_notices WHERE chat_id=? AND state IN ('sending','sent','uncertain') "
                        'AND lease_until>? LIMIT 1',
                        (row['chat_id'],int(now)+_SUPPLIER_NOTICE_LEASE_SECONDS-_SUPPLIER_NOTICE_INTERVAL_SECONDS)).fetchone():
                    continue
                connection.execute("UPDATE supplier_topup_notices SET state='sending',lease_until=? WHERE attempt_id=? AND chat_id=? AND role=?",
                    (int(now)+_SUPPLIER_NOTICE_LEASE_SECONDS,row['attempt_id'],row['chat_id'],row['role']))
                return dict(row)
            return None

    def _finish_supplier_notice(self,row,message_id=None):
        self._simulation_only()
        sent=type(message_id) is int and message_id>0
        with self.database.connect() as connection:
            connection.execute("UPDATE supplier_topup_notices SET state=?,message_id=? WHERE attempt_id=? AND chat_id=? AND role=? AND state='sending' "
                'AND EXISTS(SELECT 1 FROM payment_receipts r WHERE r.attempt_id=supplier_topup_notices.attempt_id AND r.source=?)',
                ('sent' if sent else 'uncertain',message_id if sent else None,row['attempt_id'],row['chat_id'],row['role'],self._payment_source()))
