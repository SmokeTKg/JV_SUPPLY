"""Checkout Stars operativo, inactivo por defecto. Sin Wallet ni NOWPayments.

La confirmacion se ingiere solo desde successful_payment del polling Telegram.
Una precheckout query, callback o texto de usuario no es evidencia de pago.
"""

import asyncio
from dataclasses import dataclass, asdict
from decimal import Decimal, ROUND_CEILING, localcontext
import hashlib
import json
from pathlib import Path
import re
import tempfile
import time

from telegram import Bot, LabeledPrice, SuccessfulPayment, RefundedPayment, StarTransactions, TransactionPartnerUser
from telegram.ext import ExtBot
from telegram.request import HTTPXRequest

from .wallet import FinancialOperationsDisabled, user_id_value


@dataclass(frozen=True)
class StarsOptions:
    invoices: bool = False
    settlement: bool = False
    purchase: bool = False
    delivery: bool = False
    refunds: bool = False

    def __post_init__(self):
        if any(type(v) is not bool for v in asdict(self).values()):
            raise ValueError('invalid_stars_flag')
        if any((self.invoices,self.purchase,self.delivery,self.refunds)) and not self.settlement:
            raise ValueError('stars_invoices_require_settlement')

    @classmethod
    def from_environment(cls,environment):
        flags = {}
        for name in ('invoices','settlement','purchase','delivery','refunds'):
            value = environment.get('STARS_'+name.upper()+'_ENABLED','false').strip().lower()
            if value not in ('true','false'):
                raise ValueError('invalid_stars_flag')
            flags[name] = value=='true'
        return cls(**flags)


@dataclass(frozen=True)
class StarsEconomics:
    # Estimacion conservadora aprobada, NO cotizacion fija oficial XTR/USD.
    net_usd_per_star: Decimal
    fixed_cost_usd: Decimal
    expires_at: int
    reference: str

    def validate(self,now):
        if (any(not isinstance(v,Decimal) or not v.is_finite() or v<0
                for v in (self.net_usd_per_star,self.fixed_cost_usd))
                or self.net_usd_per_star<=0 or self.net_usd_per_star>1
                or type(self.expires_at) is not int or self.expires_at<=now
                or not isinstance(self.reference,str) or not self.reference.strip() or len(self.reference)>128):
            raise ValueError('stars_economics_unverified')

    def quote(self,cost_usd,base_usd,now):
        self.validate(now)
        if any(not isinstance(v,Decimal) or not v.is_finite() or v<0 for v in (cost_usd,base_usd)):
            raise ValueError('stars_economics_unverified')
        with localcontext() as context:
            context.prec=100
            target=max(base_usd,cost_usd*Decimal('1.30'))
            stars=int(((target+self.fixed_cost_usd)/self.net_usd_per_star).to_integral_value(rounding=ROUND_CEILING))
        if not 1<=stars<=100000:
            raise ValueError('stars_amount_outside_local_policy')
        return stars


class StarsCheckout:
    def __init__(self,attempts,bot,*,options=None,economics=None,testing=False,clock=time.time,providers=(),admin_ids=frozenset()):
        if type(testing) is not bool:
            raise ValueError('invalid_testing_flag')
        self.attempts,self.database,self.bot=attempts,attempts.database,bot
        self.options,self.economics=options or StarsOptions(),economics
        self.testing,self.clock,self.providers=testing,clock,frozenset(providers)
        self.admin_ids=frozenset(admin_ids)
        self.wake=asyncio.Event()

    @property
    def source(self):
        return 'stars_test' if self.testing else 'telegram_stars'

    def authorize(self,action='settlement'):
        if not getattr(self.options,action):
            raise FinancialOperationsDisabled('Stars '+action+' desactivado.')
        if self.testing:
            if (type(self.bot) in (Bot,ExtBot) or not self.database.path.resolve().is_relative_to(Path(tempfile.gettempdir()).resolve())):
                raise FinancialOperationsDisabled('Pruebas Stars requieren bot falso y SQLite temporal.')
        elif type(self.bot) not in (Bot,ExtBot) or type(self.bot.request) is not HTTPXRequest:
            raise FinancialOperationsDisabled('Stars real requiere transporte Telegram oficial.')
        if not self.testing and self.bot.base_url!='https://api.telegram.org/bot'+self.bot.token:
            raise FinancialOperationsDisabled('Origen Telegram no autorizado.')
        with self.database.connect() as connection:
            row=connection.execute('SELECT origin,bot_id,actor_id FROM stars_scope WHERE id=1').fetchone()
        if not row or tuple(row[:2])!=('test' if self.testing else 'live',self.bot.id) or row['actor_id'] not in self.admin_ids:
            raise FinancialOperationsDisabled('Stars scope incompatible.')

    def read(self,user_id,attempt_id):
        self.authorize()
        with self.database.connect() as connection:
            row=connection.execute('SELECT s.*,a.user_id,a.status,a.created_at FROM stars_checkouts s JOIN payment_attempts a ON a.id=s.attempt_id '
                'WHERE s.attempt_id=? AND a.user_id=?',(attempt_id,user_id)).fetchone()
        return dict(row) if row else None

    def reserve(self,user_id,item,quantity,total,key):
        self.authorize('invoices')
        if item.provider_id not in self.providers or item.product.cost.currency!='USD' or total.currency!='USD':
            raise ValueError('supplier_purchase_contract_not_enabled')
        from .providers.bite_purchase import require_automatic_bite_product
        require_automatic_bite_product(item,quantity)
        if item.product.quoted_quantity is not None and item.product.quoted_quantity!=quantity:
            raise ValueError('exact_supplier_quantity_quote_required')
        if not isinstance(self.economics,StarsEconomics):
            raise ValueError('stars_economics_unverified')
        with localcontext() as context:
            context.prec=100
            cost=item.product.cost.amount*quantity
        stars=self.economics.quote(cost,total.amount,int(self.clock()))
        with self.database.connect() as connection:
            connection.execute('BEGIN IMMEDIATE')
            attempt=self.attempts.create_checkout(user_id,'telegram_stars',total,item,quantity,'stars:'+key,_connection=connection)
            old=connection.execute('SELECT * FROM stars_checkouts WHERE attempt_id=?',(attempt.id,)).fetchone()
            if old is None:
                payload='jvs:stars:'+attempt.id
                connection.execute('INSERT INTO stars_checkouts(attempt_id,payload,stars,economics,expires_at) VALUES(?,?,?,?,?)',
                    (attempt.id,payload,stars,json.dumps(asdict(self.economics),default=str,sort_keys=True),min(attempt.expires_at,self.economics.expires_at)))
                connection.execute("INSERT INTO payment_bindings(attempt_id,method,reference,asset,network,recipient,amount_units,decimals) "
                    "VALUES(?,'telegram_stars',?,'XTR','telegram',?,?,0)",(attempt.id,payload,str(self.bot.id),str(stars)))
        return attempt

    async def invoice(self,user_id,item,quantity,total,key):
        await asyncio.to_thread(self.authorize,'invoices')
        attempt=await asyncio.to_thread(self.reserve,user_id,item,quantity,total,key)
        row=await asyncio.to_thread(self._claim_invoice,attempt.id)
        if row is None:
            return attempt
        try:
            sent=await self.bot.send_invoice(chat_id=user_id,title=item.product.name[:32],
                description=('Pedido #'+attempt.id+' | '+str(quantity)+' unidades | /paysupport')[:255],
                payload=row['payload'],provider_token='',currency='XTR',prices=[LabeledPrice('Producto',row['stars'])],
                start_parameter='stars_'+attempt.id,protect_content=True)
            if type(sent.message_id) is not int or sent.message_id<=0:
                raise ValueError('invalid_invoice_response')
            await asyncio.to_thread(self._finish_invoice,attempt.id,'sent',sent.message_id)
        except BaseException:
            await asyncio.to_thread(self._finish_invoice,attempt.id,'uncertain')
            raise
        return attempt

    def _claim_invoice(self,attempt_id):
        with self.database.connect() as connection:
            connection.execute('BEGIN IMMEDIATE')
            row=connection.execute('SELECT s.*,a.status FROM stars_checkouts s JOIN payment_attempts a ON a.id=s.attempt_id WHERE s.attempt_id=?',(attempt_id,)).fetchone()
            if not row or row['invoice_state']!='reserved' or row['status']!='pending' or row['expires_at']<=int(self.clock()):
                return None
            connection.execute("UPDATE stars_checkouts SET invoice_state='sending' WHERE attempt_id=?",(attempt_id,))
        return dict(row)

    def _finish_invoice(self,attempt_id,state,message_id=None):
        with self.database.connect() as connection:
            connection.execute("UPDATE stars_checkouts SET invoice_state=?,message_id=? WHERE attempt_id=? AND invoice_state='sending'",
                (state,message_id,attempt_id))

    def precheckout(self,user_id,payload,currency,amount,query_id):
        self.authorize('invoices')
        if (currency!='XTR' or type(amount) is not int or not isinstance(query_id,str) or not 1<=len(query_id)<=256):
            return False
        with self.database.connect() as connection:
            connection.execute('BEGIN IMMEDIATE')
            row=connection.execute('SELECT s.*,a.user_id,a.status FROM stars_checkouts s JOIN payment_attempts a ON a.id=s.attempt_id WHERE payload=?',(payload,)).fetchone()
            if (not row or row['user_id']!=user_id or row['stars']!=amount or row['status']!='pending'
                    or row['expires_at']<=int(self.clock()) or row['refund_state']!='none'
                    or row['invoice_state'] not in ('sent','uncertain')
                    or row['precheckout_id'] not in (None,query_id)):
                return False
            connection.execute('UPDATE stars_checkouts SET precheckout_id=?,precheckout_at=? WHERE attempt_id=? AND precheckout_id IS NULL',
                (query_id,int(self.clock()),row['attempt_id']))
        return True

    def receive(self,user_id,payment,paid_at):
        """Solo invocado desde el handler de servicio autenticado Telegram."""
        self.authorize()
        user_id_value(user_id)
        if (type(payment) is not SuccessfulPayment or payment.currency!='XTR' or type(payment.total_amount) is not int
                or payment.total_amount<=0 or payment.is_recurring or type(paid_at) is not int or paid_at>int(self.clock())+30
                or not isinstance(payment.telegram_payment_charge_id,str)
                or not re.fullmatch(r'[A-Za-z0-9_:/+=.-]{1,256}',payment.telegram_payment_charge_id)):
            raise ValueError('stars_payment_invalid')
        with self.database.connect() as connection:
            connection.execute('BEGIN IMMEDIATE')
            row=connection.execute('SELECT s.*,a.user_id,a.status,a.created_at,a.expires_at AS attempt_expiry FROM stars_checkouts s '
                'JOIN payment_attempts a ON a.id=s.attempt_id WHERE payload=?',(payment.invoice_payload,)).fetchone()
            if not row or row['user_id']!=user_id or row['stars']!=payment.total_amount:
                raise ValueError('stars_payment_context_conflict')
            old=connection.execute('SELECT * FROM stars_charges WHERE charge_id=?',(payment.telegram_payment_charge_id,)).fetchone()
            if old:
                if (old['attempt_id'],old['user_id'],old['stars'])!=(row['attempt_id'],user_id,payment.total_amount):
                    raise ValueError('stars_charge_reused')
                return row['attempt_id'],bool(old['accepted'])
            digest=hashlib.sha256(json.dumps({'charge':payment.telegram_payment_charge_id,'payload':payment.invoice_payload,
                'buyer':user_id,'stars':payment.total_amount,'paid_at':paid_at},sort_keys=True).encode()).hexdigest()
            eligible=(row['status']=='pending' and row['refund_state']=='none' and row['hold_reason'] is None and row['precheckout_at'] is not None
                and row['created_at']<=row['precheckout_at']<=paid_at<row['expires_at']
                and row['invoice_state'] in ('sent','uncertain'))
            receipt_key=hashlib.sha256(payment.telegram_payment_charge_id.encode()).hexdigest()
            connection.execute('INSERT INTO stars_charges VALUES(?,?,?,?,?,?,?,?)',(payment.telegram_payment_charge_id,
                receipt_key,row['attempt_id'],user_id,payment.total_amount,paid_at,int(eligible),digest))
            if eligible:
                actor=connection.execute('SELECT actor_id FROM stars_scope WHERE id=1').fetchone()[0]
                connection.execute("UPDATE payment_attempts SET status='verifying' WHERE id=?",(row['attempt_id'],))
                connection.execute('INSERT INTO payment_receipts VALUES(?,?,?,?,?,?,?)',(row['attempt_id'],'telegram_stars',
                    receipt_key,digest,paid_at,actor,self.source))
                connection.execute("UPDATE payment_attempts SET status='paid' WHERE id=?",(row['attempt_id'],))
            else:
                connection.execute('INSERT INTO payment_events(attempt_id,previous_status,status,reason) VALUES(?,?,?,?)',
                    (row['attempt_id'],row['status'],row['status'],'stars_received_requires_review'))
        return row['attempt_id'],eligible

    async def refund(self,actor_id,admin_ids,user_id,attempt_id,*,reviewed_after_dispatch=False):
        from .security import require_admin
        self.authorize('refunds')
        require_admin(actor_id,admin_ids)
        require_admin(actor_id,self.admin_ids)
        if type(reviewed_after_dispatch) is not bool:
            raise ValueError('explicit_refund_review_required')
        with self.database.connect() as connection:
            connection.execute('BEGIN IMMEDIATE')
            row=connection.execute('SELECT s.*,c.charge_id FROM stars_checkouts s JOIN stars_charges c ON c.attempt_id=s.attempt_id '
                'WHERE s.attempt_id=? AND c.user_id=? ORDER BY c.accepted DESC LIMIT 1',(attempt_id,user_id)).fetchone()
            if not row or row['refund_state']!='none':
                return False
            if connection.execute('SELECT count(*) FROM stars_charges WHERE attempt_id=?',(attempt_id,)).fetchone()[0]!=1:
                raise ValueError('multiple_charges_require_manual_refund_review')
            # Se requiere revision antes de devolver una compra ya despachada.
            job=connection.execute('SELECT state FROM purchase_jobs WHERE attempt_id=?',(attempt_id,)).fetchone()
            if job and job[0]!='queued' and not reviewed_after_dispatch:
                raise ValueError('refund_requires_post_purchase_review')
            connection.execute("UPDATE stars_checkouts SET refund_state='requested' WHERE attempt_id=?",(attempt_id,))
            connection.execute("INSERT INTO stars_refunds VALUES(?,'requested',?,?)",(row['charge_id'],int(self.clock()),actor_id))
        try:
            result=await self.bot.refund_star_payment(user_id=user_id,telegram_payment_charge_id=row['charge_id'])
            if result is not True:
                raise ValueError('refund_response_uncertain')
        except BaseException:
            with self.database.connect() as connection:
                connection.execute("UPDATE stars_checkouts SET refund_state='uncertain' WHERE attempt_id=? AND refund_state='requested'",(attempt_id,))
                connection.execute("UPDATE stars_refunds SET state='uncertain' WHERE charge_id=? AND state='requested'",(row['charge_id'],))
            raise
        with self.database.connect() as connection:
            connection.execute("UPDATE stars_checkouts SET refund_state='refunded' WHERE attempt_id=? AND refund_state='requested'",(attempt_id,))
            connection.execute("UPDATE stars_refunds SET state='refunded' WHERE charge_id=? AND state='requested'",(row['charge_id'],))
            connection.execute('UPDATE order_details SET refunded=1 WHERE order_id IN '
                '(SELECT order_id FROM checkout_fulfillments WHERE attempt_id=?)',(attempt_id,))
        return True

    def record_refund(self,user_id,payment):
        self.authorize()
        if type(payment) is not RefundedPayment or payment.currency!='XTR' or type(payment.total_amount) is not int:
            raise ValueError('stars_refund_invalid')
        with self.database.connect() as connection:
            connection.execute('BEGIN IMMEDIATE')
            row=connection.execute('SELECT c.* FROM stars_charges c JOIN stars_checkouts s ON s.attempt_id=c.attempt_id '
                'WHERE c.charge_id=? AND c.user_id=? AND s.payload=?',
                (payment.telegram_payment_charge_id,user_id,payment.invoice_payload)).fetchone()
            if not row or row['stars']!=payment.total_amount:
                raise ValueError('stars_refund_context_conflict')
            old=connection.execute('SELECT state FROM stars_refunds WHERE charge_id=?',(row['charge_id'],)).fetchone()
            if old and old[0]=='refunded':
                return
            if old:
                connection.execute("UPDATE stars_refunds SET state='refunded',recorded_at=? WHERE charge_id=?",(int(self.clock()),row['charge_id']))
            else:
                connection.execute("INSERT INTO stars_refunds VALUES(?,'refunded',?,NULL)",(row['charge_id'],int(self.clock())))
            if row['accepted'] or connection.execute('SELECT count(*) FROM stars_charges WHERE attempt_id=?',(row['attempt_id'],)).fetchone()[0]==1:
                connection.execute("UPDATE stars_checkouts SET refund_state='refunded' WHERE attempt_id=?",(row['attempt_id'],))
                connection.execute('UPDATE order_details SET refunded=1 WHERE order_id IN '
                    '(SELECT order_id FROM checkout_fulfillments WHERE attempt_id=?)',(row['attempt_id'],))

    async def recover_payments(self):
        """Lee el libro oficial para recuperar actualizaciones perdidas.

        Cabeza + barrido paginado persistente, con solapamiento. No depende de
        adivinar el orden cronologico y no asocia por importe sin payload propio.
        No consulta ni compra a proveedores. Maximo dos paginas por ciclo.
        """
        self.authorize()
        with self.database.connect() as connection:
            scan=connection.execute('SELECT * FROM stars_scan WHERE id=1').fetchone()
        if max(scan['last_success']+60,scan['paused_until'])>int(self.clock()):
            return
        cursor=scan['next_offset']
        offsets=(0,cursor) if cursor else (0,)
        for offset in offsets:
            page=await self.bot.get_star_transactions(offset=offset,limit=100)
            if type(page) is not StarTransactions:
                raise ValueError('stars_history_invalid')
            for transaction in page.transactions:
                if transaction.nanostar_amount not in (None,0) or type(transaction.amount) is not int:
                    continue
                partner=transaction.source or transaction.receiver
                if type(partner) is not TransactionPartnerUser or partner.transaction_type!='invoice_payment' or partner.subscription_period:
                    continue
                with self.database.connect() as connection:
                    known=connection.execute('SELECT s.payload,s.attempt_id,a.user_id FROM stars_checkouts s JOIN payment_attempts a ON a.id=s.attempt_id '
                        'WHERE s.payload=? AND a.user_id=?',(partner.invoice_payload,partner.user.id)).fetchone()
                if not known:
                    continue
                try:
                    if transaction.source and transaction.amount>0:
                        # El Bot API documenta transaction.id == charge_id.
                        payment=SuccessfulPayment('XTR',transaction.amount,partner.invoice_payload,transaction.id,'')
                        await asyncio.to_thread(self.receive,partner.user.id,payment,int(transaction.date.timestamp()))
                    elif transaction.receiver and transaction.amount!=0:
                        payment=RefundedPayment('XTR',abs(transaction.amount),partner.invoice_payload,transaction.id)
                        await asyncio.to_thread(self.record_refund,partner.user.id,payment)
                except ValueError:
                    with self.database.connect() as connection:
                        connection.execute("UPDATE stars_checkouts SET hold_reason='history_context_conflict' WHERE attempt_id=?",(known['attempt_id'],))
            if offset==cursor:
                # Superponer 50 evita saltos por inserciones normales entre paginas.
                following=offset+50 if len(page.transactions)==100 else 0
                with self.database.connect() as connection:
                    connection.execute('UPDATE stars_scan SET next_offset=?,last_success=? WHERE id=1',(following,int(self.clock())))
