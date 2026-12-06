"""Stars -> purchase_jobs -> proveedores -> entrega privada, sin otro motor."""

import asyncio
from decimal import Decimal
import json
import logging
import math
from io import BytesIO
from telegram import InputFile

from .fulfillment import review_supplier_failure, supplier_balance_ready, send_supplier_wait_notices
from .orders import OrderRepository
from .payment_ui import delivery_card
from .providers.bite_purchase import BitePurchase, require_automatic_bite_product
from .providers.base import ProviderError, ProviderRateLimited
from .stars import StarsEconomics


logger=logging.getLogger(__name__)


class StarsOrderWorker:
    def __init__(self,stars,*,adapters=None,preflight=None,manual_supplier_topup=False):
        self.stars,self.adapters,self.preflight=stars,adapters or {},preflight
        self.orders=OrderRepository(stars.database,stars=stars)
        if type(manual_supplier_topup) is not bool:
            raise ValueError('invalid_supplier_topup_flag')
        self.manual_supplier_topup=manual_supplier_topup

    async def _purchase(self,row):
        await asyncio.to_thread(self.stars.authorize,'purchase')
        adapter=self.adapters.get(row['provider_id'])
        # Solo contrato real implementado. Un fixture no entra al modo live.
        if (not isinstance(adapter,BitePurchase) or adapter.testing!=self.stars.testing or not callable(self.preflight)):
            if self.manual_supplier_topup:
                await supplier_balance_ready(self.orders,row['user_id'],row['attempt_id'],None,waiting=True,
                    admin_ids=self.stars.admin_ids,now=self.stars.clock())
            return False
        adapter.authorize()
        try:
            item=await asyncio.wait_for(self.preflight(row['product_key']),timeout=15)
            if item is None:
                raise ValueError('product_unavailable')
            require_automatic_bite_product(item,row['quantity'])
            from .purchase_conversation import confirmed_maximum
            economics=json.loads(row['economics'])
            economics=StarsEconomics(Decimal(economics['net_usd_per_star']),Decimal(economics['fixed_cost_usd']),
                economics['expires_at'],economics['reference'])
            if (item is None or item.provider_id!=row['provider_id'] or item.product.external_id!=row['external_id']
                    or item.product.cost.currency!='USD' or confirmed_maximum(item.product)<row['quantity']
                    or item.product.cost.amount!=Decimal(row['unit_cost'])
                    or economics.quote(Decimal(row['unit_cost'])*row['quantity'],Decimal(row['unit_price'])*row['quantity'],
                        int(self.stars.clock()))>row['stars']):
                raise ValueError('stock_price_or_economics_changed')
        except ProviderRateLimited as error:
            await asyncio.to_thread(self._pause_preflight,row['attempt_id'],error.retry_after,False)
            return False
        except (ProviderError,TimeoutError):
            await asyncio.to_thread(self._pause_preflight,row['attempt_id'],60,True)
            return False
        except Exception:
            with self.stars.database.connect() as connection:
                connection.execute("UPDATE stars_checkouts SET hold_reason='preflight_requires_review' WHERE attempt_id=?",(row['attempt_id'],))
            return False
        balance=await supplier_balance_ready(self.orders,row['user_id'],row['attempt_id'],adapter,
            waiting=self.manual_supplier_topup,admin_ids=self.stars.admin_ids,now=self.stars.clock())
        if balance is None:
            return False
        order,request,claimed=await asyncio.to_thread(self.orders._prepare_paid_checkout,row['user_id'],row['attempt_id'],supplier_balance=balance)
        if not claimed:
            return False
        result=None
        try:
            result=await adapter.fulfill(request)
            await asyncio.to_thread(self.orders._complete_paid_checkout,row['user_id'],row['attempt_id'],result)
        except BaseException as error:
            # Una llamada iniciada puede haber debitado al proveedor: nunca POST
            # de nuevo. Conservar ID conocido para recuperacion SOLO mediante GET.
            await asyncio.to_thread(review_supplier_failure,self.orders,row['user_id'],row['attempt_id'],error,result)
            if isinstance(error,asyncio.CancelledError):
                raise
            return False
        return True

    def _pause_preflight(self,attempt_id,delay,failure):
        with self.stars.database.connect() as connection:
            connection.execute('BEGIN IMMEDIATE')
            connection.execute('UPDATE stars_checkouts SET preflight_after=?,preflight_failures=preflight_failures+? WHERE attempt_id=?',
                (int(self.stars.clock())+max(1,math.ceil(delay)),int(failure),attempt_id))
            connection.execute("UPDATE stars_checkouts SET hold_reason='preflight_unavailable_review' WHERE attempt_id=? AND preflight_failures>=8",(attempt_id,))

    async def _deliver(self,user_id,attempt_id):
        await asyncio.to_thread(self.stars.authorize,'delivery')
        job=await asyncio.to_thread(self.orders._claim_private_delivery,user_id,attempt_id)
        if not job:
            return False
        order=await asyncio.to_thread(self.orders.detail,user_id,job['order_id'])
        content=await asyncio.to_thread(self.orders.delivery,user_id,job['order_id'])
        if not order or not content:
            await asyncio.to_thread(self.orders._finish_private_delivery,user_id,attempt_id)
            return False
        order['delivery_format']=job['delivery_format']
        screen=delivery_card(order,content)
        try:
            if screen.document_text:
                message=await self.stars.bot.send_document(chat_id=user_id,
                    document=InputFile(BytesIO(screen.document_text.encode('utf-8')),filename='pedido.txt'),
                    caption=screen.text,protect_content=True)
            else:
                message=await self.stars.bot.send_message(chat_id=user_id,text=screen.html_text or screen.text,
                    parse_mode='HTML' if screen.html_text else None,protect_content=True)
            if type(message.message_id) is not int or message.message_id<=0:
                raise ValueError('invalid_delivery_response')
        except BaseException as error:
            await asyncio.to_thread(self.orders._finish_private_delivery,user_id,attempt_id)
            if isinstance(error,asyncio.CancelledError):
                raise
            return False
        await asyncio.to_thread(self.orders._finish_private_delivery,user_id,attempt_id,message.message_id)
        return True

    async def tick(self):
        rows=await asyncio.to_thread(self._pending)
        for row in rows:
            if row['state']=='queued' and self.stars.options.purchase:
                await self._purchase(row)
            if self.stars.options.delivery:
                await self._deliver(row['user_id'],row['attempt_id'])
        if self.manual_supplier_topup and self.stars.options.delivery:
            await asyncio.to_thread(self.stars.authorize,'delivery')
            async def private_notice(user_id,text):
                message=await self.stars.bot.send_message(chat_id=user_id,text=text)
                return message.message_id
            await send_supplier_wait_notices(self.orders,private_notice,self.stars.admin_ids,clock=self.stars.clock)
        return len(rows)

    def _pending(self):
        self.stars.authorize()
        with self.stars.database.connect() as connection:
            waiting=("AND NOT EXISTS(SELECT 1 FROM supplier_topup_waits w WHERE w.attempt_id=j.attempt_id AND w.state='awaiting_supplier_topup') "
                if self.orders._supplier_waits_installed(connection) else '')
            rows=[dict(r) for r in connection.execute('SELECT j.*,i.*,s.stars,s.economics FROM purchase_jobs j '
                'JOIN checkout_items i ON i.attempt_id=j.attempt_id JOIN stars_checkouts s ON s.attempt_id=j.attempt_id '
                'JOIN payment_receipts r ON r.attempt_id=j.attempt_id WHERE r.source=? AND s.refund_state=\'none\' '
                'AND s.hold_reason IS NULL AND s.preflight_after<=? AND (j.state=\'queued\' OR (j.state=\'completed\' AND j.delivery_state=\'ready\')) '
                +waiting+'ORDER BY j.created_at LIMIT 10',(self.stars.source,int(self.stars.clock())))]
        return rows

    async def recover(self,user_id,attempt_id):
        """Revision administrativa de ID de proveedor conocido; nunca otro POST."""
        self.stars.authorize('purchase')
        request,reference=await asyncio.to_thread(self.orders._recoverable_checkout,user_id,attempt_id)
        adapter=self.adapters.get(request.provider_id)
        if not isinstance(adapter,BitePurchase) or adapter.testing!=self.stars.testing:
            raise ValueError('supplier_recovery_not_available')
        result=await adapter.recover(request,reference)
        await asyncio.to_thread(self.orders._complete_paid_checkout,user_id,attempt_id,result)

    async def run(self,stop):
        # El callback solo despierta este worker; nunca espera a la compra.
        while not stop.is_set():
            self.stars.wake.clear()
            pause=60
            try:
                await self.tick()
                await self.stars.recover_payments()
                await self.tick()
            except Exception as error:
                from telegram.error import RetryAfter
                if isinstance(error,RetryAfter):
                    after=error.retry_after
                    pause=max(60,after.total_seconds() if hasattr(after,'total_seconds') else after)
                    with self.stars.database.connect() as connection:
                        connection.execute('UPDATE stars_scan SET paused_until=max(paused_until,?) WHERE id=1',
                            (int(self.stars.clock()+pause+1),))
                logger.warning('stars_order_worker_requires_review')
            wake=asyncio.create_task(self.stars.wake.wait())
            stopped=asyncio.create_task(stop.wait())
            try:
                await asyncio.wait((wake,stopped),timeout=pause,return_when=asyncio.FIRST_COMPLETED)
            finally:
                for task in (wake,stopped):
                    task.cancel()
                await asyncio.gather(wake,stopped,return_exceptions=True)
