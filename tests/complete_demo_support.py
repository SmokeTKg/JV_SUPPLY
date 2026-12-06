"""Arnés explícito, exclusivamente de pruebas. Nunca importado por el bot comercial.

Reutiliza handlers, SQL, Wallet, conciliación, pedidos y presentación existentes.
Los extremos HTTP, catálogo, compra, QR y Telegram son fixtures en memoria.
"""

import asyncio
from contextlib import closing
from contextvars import ContextVar
from dataclasses import replace
from decimal import Decimal, localcontext
import hashlib
import hmac
from io import BytesIO
import json
from pathlib import Path
import sqlite3
import tempfile
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
from PIL import Image

from jv_supply.bot import BotHandlers
from jv_supply.checkout_integration import CheckoutIntegration
from jv_supply.bep20 import USDT_BSC_CONTRACT
from jv_supply.bep20_qr import prepare_qr_screen, QrCheck
from jv_supply.config import Settings
from jv_supply.fulfillment import (FulfillmentCoordinator, DeliveryCoordinator, BITE_DELIVERY_FORMATS,
                                   canboso_delivery, parse_bite_delivery)
from jv_supply.money import Money
from jv_supply.nowpayments import NowPaymentsConfig, PaymentCreationClient, token_units
from jv_supply.nowpayments_flow import DemoNowPaymentsFlow
from jv_supply.nowpayments_pricing import FeeEvidence
from jv_supply.payment_ui import checkout_card
from jv_supply.payment_verification import ChainReceipt, TokenTransfer
from jv_supply.payments import PaymentReconciliation
from jv_supply.purchase_conversation import PurchaseConversations, confirmed_maximum
from jv_supply.wallet import WalletRepository, FinancialOperationsDisabled
from jv_supply.wallet_payments import WalletPayments
from jv_supply.users import UserRepository
from tests import test_purchase_conversation as fixtures
from tests.ui_assertions import require_callback


class _DefinitelyNotAccepted(Exception):
    """Solo el simulador puede demostrar que no aceptó el mensaje."""


class _WalletBridge(WalletPayments):
    def __init__(self, runtime):
        self.runtime=runtime
        super().__init__(runtime.engine)

    async def pay(self, user_id, attempt_id):
        self.runtime.guard()
        before=self.attempts.get(user_id,attempt_id)
        result=await super().pay(user_id,attempt_id)
        if result and result.status=='paid':
            self.runtime.authorized(result,reliable=before.status!='paid')
        return result


class _DemoHandlers(BotHandlers):
    def __init__(self,runtime):
        runtime.guard()
        super().__init__(Settings(),runtime.database,runtime.fixture.registry)
        self.runtime=runtime
        self.wallet=runtime.wallet
        self.payment_attempts=runtime.attempts
        self.wallet_payments=runtime.checkout
        self.purchases=PurchaseConversations(clock=lambda:runtime.fixture.now[0])

    async def callback(self,update,context):
        self.runtime.guard_update(update,context)
        return await super().callback(update,context)

    async def purchase_message(self,update,context):
        self.runtime.guard_update(update,context)
        return await super().purchase_message(update,context)

    async def _open_bep20_checkout(self,session,language):
        self.runtime.guard()
        ttl=max(1,min(600,int(session.expires_at-self.purchases.clock())))
        attempt=await self.runtime.checkout.open_usdt(session.owner[0],session.quoted_total,
            session.quoted_item,session.quantity,'checkout:'+session.token,self.runtime.fees(),ttl=ttl)
        current=self.purchases.update(session,stage='checkout',attempt_id=attempt.id,selected_method='usdt_bep20')
        return current,await self._checkout_screen(current,attempt,language)

    async def _checkout_screen(self,session,attempt,language,**options):
        if session.selected_method!='usdt_bep20' or attempt is None:
            return await super()._checkout_screen(session,attempt,language,**options)
        request=self.runtime.nowpayments.request(session.owner[0],attempt.id)
        if not request or request['state'] not in ('created','reconciled'):
            return await super()._checkout_screen(session,attempt,language,**options)
        # Proyección exclusivamente visual del contrato legado del renderizador:
        # 'shared' habilita el párrafo de dirección/controles. No se persiste ni
        # cambia la asignación EXCLUSIVA real del fixture nowpayments_requests.
        view={'attempt_id':attempt.id,'user_id':attempt.user_id,'source':'simulation',
              'address_mode':'shared','recipient':request['recipient'],'amount_units':request['amount_units']}
        screen=prepare_qr_screen(checkout_card(session,attempt,language),session,attempt,view,
                                 QrCheck(self.runtime.qr_fixture,''),language)
        self.runtime.screens[attempt.id]=screen
        return screen

    async def _purchase_callback(self,update,data,language):
        owner=self._purchase_owner(update)
        parts=data.split(':')
        session=(self.purchases.callback(owner,parts[2],update.callback_query.message)
                 if len(parts)==3 else None)
        if (session and parts[1]=='status' and session.stage=='checkout'
                and session.selected_method=='usdt_bep20' and session.attempt_id):
            await self.runtime.check(owner[0],session.attempt_id)
        await super()._purchase_callback(update,data,language)
        if session is None or parts[1] not in ('status','walletpay'):
            return
        session=self.purchases.get(owner)
        if session and session.attempt_id:
            attempt=self.payment_attempts.get(owner[0],session.attempt_id)
            if attempt and attempt.status=='paid':
                await self.runtime.checkout.dispatch_paid(owner[0],session.attempt_id)


class CompleteDemo:
    """Sin token, claves privadas, ruta DB externa ni modo de producción.

    enabled=True solo construye fixtures en un TemporaryDirectory nuevo propio.
    No hay inyección de transportes comerciales o comandos de confirmación.
    """
    def __init__(self,*,enabled=False,ipn_staging=False):
        if enabled is not True:
            raise FinancialOperationsDisabled('El arnés requiere activación explícita de pruebas.')
        if type(ipn_staging) is not bool:
            raise FinancialOperationsDisabled('El modo staging del arnés requiere un booleano.')
        self.enabled=True
        self.fixture=fixtures.PurchaseConversationTests()
        try:
            self.fixture.setUp()
            if ipn_staging:
                # Solo clonar la base que acaba de crear ESTE fixture, antes de
                # construir sus coordinadores o crear pagos. Nunca aceptar rutas.
                from jv_supply.ipn_server import GUARD_SQL, STAGING_FILENAME, InboxDatabase, staging_path
                destination=staging_path(str(self.fixture.database.path.parent.resolve()/STAGING_FILENAME))
                with destination.open('xb'):
                    pass
                with self.fixture.database.connect() as source,closing(sqlite3.connect(destination)) as target:
                    source.backup(target)
                    target.execute(GUARD_SQL)
                    target.execute("INSERT INTO ipn_receiver_guard VALUES(1,'staging_only_no_finance',1)")
                    target.commit()
                self.fixture.database=InboxDatabase(destination)
            self.database=self.fixture.database
            self._owned_path=self.database.path.resolve()
            self._closed=False
            self._epoch=[1700000000]
            self.ipn_secret='synthetic-asgi-e2e-ipn-only' if ipn_staging else 'synthetic-complete-demo-ipn'
            self._providers={'canboso':self.fixture.first,'bite_store':self.fixture.second}
            self.payments={}
            self.http_calls=[]
            self.supplier_calls=[]
            self.remote_orders={}
            self.sent=[]
            self.telegram_attempts=0
            self.provider_fault=None
            self.telegram_fault=None
            self.before_supplier=None
            self.before_delivery=None
            self.minimum=Decimal('0.01')
            self.fee_overrides={}
            self.screens={}
            self._setup_metadata()
            self.wallet=WalletRepository(self.database,frozenset((999,)))
            UserRepository(self.database).register(999,'Administrador sintético',None)
            from jv_supply.payments import PaymentAttempts
            self.attempts=PaymentAttempts(self.database,clock=lambda:self._epoch[0])
            self.engine=PaymentReconciliation(self.attempts,self.wallet,actor_id=999,simulation=True)
            self.client=PaymentCreationClient(NowPaymentsConfig('synthetic-asgi-e2e-key-only' if ipn_staging else 'synthetic-complete-demo-key',self.ipn_secret),
                simulation=True,transport=httpx.MockTransport(self._http),sleep=AsyncMock())
            self.chain=SimpleNamespace(transaction=self._chain)
            self.nowpayments=DemoNowPaymentsFlow(self.engine,self.client,self.chain,simulation_finance=True)
            self.nowpayments.prepare_demo()
            self._build_checkout()
            self.handlers=_DemoHandlers(self)
            self.fixture.handlers=self.handlers
            self.fixture.bot.send_message=AsyncMock()
            self.fixture.bot.edit_message_caption=AsyncMock()
            self._decorate_updates()
            self._build_workers()
            self._dispatch_slots=asyncio.Semaphore(2)
            self._delivery_attempt=ContextVar('demo_delivery_attempt',default=None)
            image=BytesIO()
            with Image.new('RGB',(1200,1200),'white') as canvas:
                canvas.save(image,format='PNG')
            # Imagen opaca de fixture: NO QR legible, NO archivo del propietario.
            # Comprueba foto/caption; las pruebas QR existentes cubren decodificación.
            self.qr_fixture=image.getvalue()
        except BaseException:
            self.fixture.doCleanups()
            raise

    def guard(self):
        if (self.enabled is not True or self._closed or self.database.path.resolve()!=self._owned_path
                or not self._owned_path.is_relative_to(Path(tempfile.gettempdir()).resolve())):
            raise FinancialOperationsDisabled('Solo entorno temporal propio del arnés.')

    def _build_workers(self):
        self.purchase=FulfillmentCoordinator(self.handlers.orders,
            {provider:SimpleNamespace(fulfill=self._adapter(provider)) for provider in self._providers},
            simulation=True,actor_id=999,admin_ids=frozenset((999,)))
        self.output=DeliveryCoordinator(self.handlers.orders,SimpleNamespace(send_private=self._send_private),
            simulation=True,actor_id=999,admin_ids=frozenset((999,)))

    def _checkout_scope(self):
        self.guard()
        return self.engine

    def _build_checkout(self):
        self.checkout=CheckoutIntegration(database=self.database,wallet=_WalletBridge(self),
            nowpayments=self.nowpayments,scope=self._checkout_scope,dispatch=self._dispatch,simulation=True)

    def guard_update(self,update,context):
        self.guard()
        if (not isinstance(update,SimpleNamespace) or context is not self.fixture.context
                or context.bot is not self.fixture.bot):
            raise FinancialOperationsDisabled('Solo actualizaciones y Telegram en memoria.')

    def close(self):
        if not self._closed:
            self.guard()
            self._closed=True
            self.fixture.doCleanups()

    def _setup_metadata(self):
        self.guard()
        with self.database.connect() as connection:
            connection.executescript('''
            CREATE TABLE demo_pipeline_audit (
             id INTEGER PRIMARY KEY, attempt_id TEXT NOT NULL REFERENCES payment_attempts(id),
             stage TEXT NOT NULL, outcome TEXT NOT NULL, elapsed_ns INTEGER NOT NULL DEFAULT 0,
             source TEXT NOT NULL DEFAULT 'simulation' CHECK(source='simulation'));
            CREATE TABLE demo_pipeline_latency (
             attempt_id TEXT PRIMARY KEY REFERENCES payment_attempts(id),
             authorized_ns INTEGER, delivered_ns INTEGER,
             source TEXT NOT NULL DEFAULT 'simulation' CHECK(source='simulation'));
            ''')

    def rows(self,table):
        self.guard()
        allowed={'payment_attempts','payment_receipts','payment_bindings','purchase_jobs','wallet_movements',
                 'wallet_operations','payment_credits','orders','order_details','nowpayments_requests',
                 'nowpayments_inbox','nowpayments_audit','nowpayments_queue','demo_pipeline_audit','demo_pipeline_latency'}
        if table not in allowed:
            raise ValueError('Tabla de diagnóstico no permitida.')
        with self.database.connect() as connection:
            return [dict(row) for row in connection.execute('SELECT * FROM '+table)]

    def audit(self,attempt_id,stage,outcome,elapsed_ns=0):
        self.guard()
        with self.database.connect() as connection:
            connection.execute('INSERT INTO demo_pipeline_audit(attempt_id,stage,outcome,elapsed_ns) VALUES(?,?,?,?)',
                (attempt_id,stage,outcome,max(0,elapsed_ns)))

    def authorized(self,attempt,*,reliable):
        self.guard()
        with self.database.connect() as connection:
            inserted=connection.execute('INSERT OR IGNORE INTO demo_pipeline_latency(attempt_id,authorized_ns) VALUES(?,?)',
                (attempt.id,time.time_ns() if reliable else None)).rowcount
        if inserted:
            self.audit(attempt.id,'authorization','observed' if reliable else 'recovered_without_origin')

    def fees(self):
        return replace(FeeEvidence(Decimal('0'),Decimal('0'),Decimal('0'),Decimal('0'),Decimal('0'),Decimal('1'),
                                   self._epoch[0]+250),**self.fee_overrides)

    def advance(self,seconds):
        self.guard()
        if type(seconds) is not int or seconds<0:
            raise ValueError('Tiempo simulado inválido.')
        self._epoch[0]+=seconds
        self.fixture.now[0]+=seconds

    def seed_wallet(self,user_id,amount):
        self.guard()
        return self.wallet.admin_adjustment(999,user_id,amount,'credit','demo-seed:'+str(user_id),reason='explicit_test_fixture')

    def _decorate_updates(self):
        original=self.fixture.update
        def update(*args,**kwargs):
            result=original(*args,**kwargs)
            query=result.callback_query
            if query:
                query.edit_message_caption=AsyncMock()
                async def edit_media(**values):
                    query.message.photo=(SimpleNamespace(),)
                    return query.message
                query.edit_message_media=AsyncMock(side_effect=edit_media)
            return result
        self.fixture.update=update

    async def catalog(self):
        self.guard()
        items=await self.fixture.items()
        with self.database.connect() as connection:
            for item in items:
                connection.execute('INSERT OR IGNORE INTO providers(id,name) VALUES(?,?)',(item.provider_id,'Fixture '+item.provider_id))
                connection.execute('INSERT OR IGNORE INTO products(provider_id,external_id,name,original_cost,currency) VALUES(?,?,?,?,?)',
                    (item.provider_id,item.product.external_id,item.product.name,str(item.product.cost.amount),item.product.cost.currency))
        return items

    async def select(self,provider='canboso',*,user_id=101):
        self.guard()
        item=next(item for item in await self.catalog() if item.provider_id==provider)
        return await self.fixture.open(item,user_id=user_id)

    async def quantity(self,text,*,user_id=101):
        self.guard()
        await self.fixture.type_text(text,user_id=user_id)
        return self.fixture.last()

    async def choose(self,update,method):
        self.guard()
        if method not in ('Wallet','USDT (BEP20)'):
            raise ValueError('Método fuera del arnés actual.')
        return await self.fixture.click(update,require_callback(self.fixture.last()['reply_markup'],text=method))

    async def click(self,update,action):
        self.guard()
        session=self.fixture.session(update.effective_user.id)
        if session is None:
            raise ValueError('Consulta caducada.')
        return await self.fixture.click(update,'demo:'+action+':'+session.token)

    def _http(self,request):
        self.guard()
        self.http_calls.append((request.method,request.url.path))
        path=request.url.path
        if path=='/v1/currencies':
            return httpx.Response(200,json={'currencies':['usdtbsc']})
        if path=='/v1/merchant/coins':
            return httpx.Response(200,json={'selectedCurrencies':['USDTBSC']})
        if path=='/v1/min-amount':
            return httpx.Response(200,json={'currency_from':'usdtbsc','currency_to':'usdtbsc','min_amount':str(self.minimum)})
        if path=='/v1/estimate':
            return httpx.Response(200,json={'currency_from':'usd','currency_to':'usdtbsc',
                'amount_from':request.url.params['amount'],'estimated_amount':request.url.params['amount']})
        if path=='/v1/payment' and request.method=='POST':
            data=json.loads(request.content)
            identifier=str(10000+len(self.payments))
            self.payments[identifier]={'payment_id':identifier,'order_id':data['order_id'],'payment_status':'waiting',
                'price_currency':'usd','price_amount':data['price_amount'],'pay_currency':'usdtbsc',
                'pay_amount':data['price_amount'],'pay_address':'0x'+format(int(identifier),'040x')}
            return httpx.Response(201,json=self.payments[identifier])
        if path.startswith('/v1/payment/') and request.method=='GET':
            return httpx.Response(200,json=self.payments[path.rsplit('/',1)[1]])
        raise AssertionError('HTTP no esperado en simulación.')

    def payment(self,attempt_id):
        return next(value for value in self.payments.values() if value['order_id']==attempt_id)

    def state(self,attempt_id,status,*,ipn=False,**changes):
        """Control del extremo remoto de pruebas; jamás callback público."""
        self.guard()
        if status not in ('waiting','confirming','confirmed','finished','partially_paid','failed','expired'):
            raise ValueError('Estado remoto de prueba no permitido.')
        value=self.payment(attempt_id)
        value.update(payment_status=status)
        if status=='finished':
            value.update(actually_paid=value['pay_amount'],outcome_amount=value['pay_amount'],
                outcome_currency='usdtbsc',payin_hash='0x'+format(int(value['payment_id']),'064x'))
        value.update(changes)
        if ipn:
            return self.ipn(attempt_id)

    def ipn(self,attempt_id,*,valid=True):
        self.guard()
        value=self.payment(attempt_id)
        body=json.dumps(value,separators=(',',':')).encode()
        canonical=json.dumps(value,sort_keys=True,separators=(',',':')).encode()
        signature=hmac.new(self.ipn_secret.encode(),canonical,hashlib.sha512).hexdigest()
        return self.nowpayments.ingest(body,signature if valid else '0'*128)

    async def _chain(self,txid):
        self.guard()
        value=next(value for value in self.payments.values() if value.get('payin_hash')==txid)
        with self.database.connect() as connection:
            created=connection.execute('SELECT created_at FROM payment_attempts WHERE id=?',(value['order_id'],)).fetchone()[0]
        return ChainReceipt(txid,56,True,100,'0x'+'d'*64,'0x'+'d'*64,120,115,created,
            (TokenTransfer(USDT_BSC_CONTRACT,value['pay_address'],token_units(value['pay_amount']),0),))

    async def check(self,user_id,attempt_id):
        self.guard()
        before=self.attempts.get(user_id,attempt_id)
        if before is None:
            raise ValueError('Intento ajeno o desconocido.')
        result=await self.checkout.check(user_id,attempt_id)
        if result and result.status=='paid':
            self.authorized(result,reliable=before.status!='paid')
        return result

    async def poll(self):
        self.guard()
        before={row['id']:row['status'] for row in self.rows('payment_attempts')}
        results=await self.checkout.process_pending()
        for result in results:
            if result and result.status=='paid':
                self.authorized(result,reliable=before.get(result.id)!='paid')
        await self.drain()

    async def _preflight(self,attempt_id):
        with self.database.connect() as connection:
            frozen=connection.execute('SELECT * FROM checkout_items WHERE attempt_id=?',(attempt_id,)).fetchone()
        if not frozen:
            return False
        raw=await self._providers[frozen['provider_id']].products()
        priced=await self.handlers.catalog.service.price_products(frozen['provider_id'],tuple(raw))
        current=next((item for item in priced if item.product.external_id==frozen['external_id']),None)
        return bool(current and current.product.market_current is True and current.product.available is not False
            and confirmed_maximum(current.product)>=frozen['quantity']
            and current.sale_price==Money(Decimal(frozen['unit_price']),frozen['currency'])
            and current.product.cost==Money(Decimal(frozen['unit_cost']),frozen['currency']))

    def _adapter(self,provider):
        async def fulfill(request):
            self.guard()
            self.supplier_calls.append((provider,request.idempotency_key,request.quantity))
            if self.before_supplier:
                await self.before_supplier(request)
            if self.provider_fault=='timeout_before_accept':
                raise TimeoutError('synthetic_provider_timeout')
            if request.idempotency_key in self.remote_orders:
                raise AssertionError('La prueba detectó una compra externa repetida.')
            units=tuple('SIMULADO | '+provider+' | SIN VALOR | '+str(index+1) for index in range(request.quantity))
            if provider=='bite_store':
                result=parse_bite_delivery({'ok':True,'status':'delivered','amount':request.maximum_cost.amount,
                    'orderId':'SIM-'+request.idempotency_key,'deliveredKeys':list(units)},request,
                    format_id=request.delivery_format if request.delivery_format in BITE_DELIVERY_FORMATS else None)
            else:
                result=canboso_delivery(request,'SIM-'+request.idempotency_key,units,format_label='DEMO')
            self.remote_orders[request.idempotency_key]=result
            if self.provider_fault=='timeout_after_accept':
                raise TimeoutError('synthetic_uncertain_purchase')
            return result
        return fulfill

    async def _send_private(self,user_id,screen):
        self.guard()
        attempt_id=self._delivery_attempt.get()
        with self.database.connect() as connection:
            row=connection.execute("SELECT j.attempt_id FROM purchase_jobs j JOIN checkout_fulfillments f ON f.attempt_id=j.attempt_id "
                "WHERE j.user_id=? AND j.attempt_id=? AND j.delivery_state='sending'",(user_id,attempt_id)).fetchone()
        if row is None:
            raise ValueError('Sin entrega reclamada para este usuario.')
        for retry in range(2):
            self.telegram_attempts+=1
            try:
                if self.telegram_fault=='known_not_sent_once' and retry==0:
                    raise _DefinitelyNotAccepted()
                if self.telegram_fault=='known_not_sent_always':
                    raise _DefinitelyNotAccepted()
                if self.before_delivery:
                    await self.before_delivery(user_id,screen)
                message_id=5000+len(self.sent)
                self.sent.append((user_id,screen,attempt_id,message_id))
                if self.telegram_fault=='timeout_after_accept':
                    raise TimeoutError('synthetic_telegram_uncertain')
                await self.fixture.bot.send_message(chat_id=user_id,text=screen.html_text or screen.text,
                    reply_markup=screen.markup,parse_mode='HTML' if screen.html_text else None)
                return message_id
            except _DefinitelyNotAccepted:
                self.audit(attempt_id,'telegram','known_not_sent')
                if retry==1:
                    raise

    async def _dispatch(self,user_id,attempt_id):
        async with self._dispatch_slots:
            with self.database.connect() as connection:
                row=connection.execute('SELECT * FROM purchase_jobs WHERE attempt_id=? AND user_id=?',(attempt_id,user_id)).fetchone()
            if not row:
                return
            if row['state']=='queued':
                try:
                    fresh=await self._preflight(attempt_id)
                except Exception:
                    fresh=False
                if not fresh:
                    # Reclamar solo la revisión local; no se llama al proveedor.
                    _,_,claimed=self.handlers.orders._prepare_paid_checkout(user_id,attempt_id)
                    if claimed:
                        self.handlers.orders._review_checkout_job(user_id,attempt_id)
                        self.audit(attempt_id,'preflight','stock_or_price_unverified')
                    return
                start=time.perf_counter_ns()
                try:
                    await self.purchase.fulfill(user_id,attempt_id)
                finally:
                    self.audit(attempt_id,'purchase','finished_or_review',time.perf_counter_ns()-start)
            with self.database.connect() as connection:
                row=connection.execute('SELECT * FROM purchase_jobs WHERE attempt_id=? AND user_id=?',(attempt_id,user_id)).fetchone()
            if row['state']=='completed' and row['delivery_state']=='ready':
                start=time.perf_counter_ns()
                token=self._delivery_attempt.set(attempt_id)
                try:
                    delivered=await self.output.deliver(user_id,attempt_id)
                finally:
                    self._delivery_attempt.reset(token)
                self.audit(attempt_id,'telegram','sent' if delivered else 'review',time.perf_counter_ns()-start)
                if delivered:
                    with self.database.connect() as connection:
                        connection.execute('UPDATE demo_pipeline_latency SET delivered_ns=? WHERE attempt_id=? AND delivered_ns IS NULL',
                            (time.time_ns(),attempt_id))

    async def drain(self,*,user_id=None):
        self.guard()
        with self.database.connect() as connection:
            rows=connection.execute("SELECT j.user_id,j.attempt_id FROM purchase_jobs j JOIN payment_attempts a ON a.id=j.attempt_id "
                "WHERE a.status='paid' AND (j.state='queued' OR (j.state='completed' AND j.delivery_state='ready')) "
                "AND (? IS NULL OR j.user_id=?)",(user_id,user_id)).fetchall()
        for row in rows:
            attempt=self.attempts.get(row['user_id'],row['attempt_id'])
            self.authorized(attempt,reliable=False)  # No inventar origen tras reinicio.
        await asyncio.gather(*(self.checkout.dispatch_paid(row['user_id'],row['attempt_id']) for row in rows))

    def restart(self):
        """Solo después de detener las tareas del arnés; nunca reinicia JV Supply."""
        self.guard()
        for row in self.rows('purchase_jobs'):
            if row['state']=='claimed':
                self.handlers.orders._review_checkout_job(row['user_id'],row['attempt_id'])
                self.audit(row['attempt_id'],'recovery','uncertain_purchase')
            if row['delivery_state']=='sending':
                self.handlers.orders._finish_private_delivery(row['user_id'],row['attempt_id'])
                self.audit(row['attempt_id'],'recovery','uncertain_delivery')
        # Reconstruir coordinadores/handlers contra la MISMA SQLite temporal.
        # Los extremos remotos simulados conservan sus respuestas, como un
        # proveedor externo. No se reutiliza la conversación efímera anterior.
        from jv_supply.payments import PaymentAttempts
        self.wallet=WalletRepository(self.database,frozenset((999,)))
        self.attempts=PaymentAttempts(self.database,clock=lambda:self._epoch[0])
        self.engine=PaymentReconciliation(self.attempts,self.wallet,actor_id=999,simulation=True)
        self.nowpayments=DemoNowPaymentsFlow(self.engine,self.client,self.chain,simulation_finance=True)
        self.nowpayments.prepare_demo()
        self._build_checkout()
        self.handlers=_DemoHandlers(self)
        self.fixture.handlers=self.handlers
        self._build_workers()

    def latencies(self):
        return summarize_latencies(self.latency_samples())

    def latency_samples(self):
        self.guard()
        samples={'authorization_to_delivery':[],'purchase':[],'telegram':[]}
        for row in self.rows('demo_pipeline_latency'):
            if row['authorized_ns'] is not None and row['delivered_ns'] is not None and row['delivered_ns']>=row['authorized_ns']:
                samples['authorization_to_delivery'].append(row['delivered_ns']-row['authorized_ns'])
        for row in self.rows('demo_pipeline_audit'):
            if row['stage'] in ('purchase','telegram') and row['elapsed_ns']>0:
                samples[row['stage']].append(row['elapsed_ns'])
        return samples


def summarize_latencies(samples):
    """Percentiles de rango más próximo; ns medidos, salida decimal en ms."""
    result={}
    for name,values in samples.items():
        ordered=sorted(values)
        with localcontext() as context:
            context.prec=60
            result[name]={'samples':len(ordered),
                'p50_ms':str(Decimal(ordered[(len(ordered)*50+99)//100-1]).scaleb(-6)) if ordered else None,
                'p95_ms':str(Decimal(ordered[(len(ordered)*95+99)//100-1]).scaleb(-6)) if ordered else None}
    return result
