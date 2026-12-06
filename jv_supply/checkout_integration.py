"""Puertos de checkout preparados, sin registro en el bot ni activación comercial.

Solo el arnés propietario de una SQLite temporal puede habilitar simulación.
Se delegan estados, ledger, recibos y jobs a los motores existentes. No se crean
tablas, transportes, tareas, handlers, cotizaciones o mecanismos de confirmación.
"""

import asyncio

from .nowpayments_flow import DemoNowPaymentsFlow
from .fulfillment import FulfillmentCoordinator, DeliveryCoordinator
from .wallet import FinancialOperationsDisabled
from .wallet_payments import WalletPayments


class CheckoutIntegration:
    """Contrato inactivo por defecto para Wallet, NOWPayments y despacho.

    scope() debe comprobar la propiedad del entorno y devolver el motor actual.
    Se inyectan purchase/delivery/preflight existentes o, por compatibilidad,
    dispatch(user_id,attempt_id). Nunca ambos modos. Ninguno construye aqui un
    transporte de compra o de Telegram.
    No existe modo real ni habilitación mediante variables de entorno.
    """

    def __init__(self, *, database=None, wallet=None, nowpayments=None,
                 scope=None, dispatch=None, simulation=False, purchase=None, delivery=None, preflight=None):
        self.database, self.wallet, self.nowpayments = database, wallet, nowpayments
        self.purchase,self.delivery,self.preflight=purchase,delivery,preflight
        self._native=any(port is not None for port in (purchase,delivery,preflight))
        self._external_dispatch=dispatch is not None
        self.scope,self.simulation=scope,simulation
        self.dispatch=self._dispatch_existing if self._native and dispatch is None else dispatch
        self._slots=asyncio.Semaphore(3)

    def _authorize(self):
        # Antes de leer SQLite o invocar siquiera una dependencia.
        if (self.simulation is not True or not callable(self.scope)
                or not callable(self.dispatch)):
            raise FinancialOperationsDisabled('Integración comercial desactivada.')
        if (not isinstance(self.wallet, WalletPayments)
                or not isinstance(self.nowpayments, DemoNowPaymentsFlow)):
            raise FinancialOperationsDisabled('Solo coordinadores de simulación existentes.')
        current = self.scope()
        if (current is not self.nowpayments.engine or current is not self.wallet.engine
                or self.database is not current.attempts.database
                or self.database is not current.wallet.database
                or self.database is not self.nowpayments.database
                or self.wallet.wallet is not current.wallet
                or self.nowpayments.attempts is not current.attempts
                or self.wallet.attempts is not current.attempts
                or self.nowpayments.simulation_finance is not True):
            raise FinancialOperationsDisabled('Ámbito financiero aislado incompatible o caducado.')
        # Mantiene administrador, ruta temporal, MockTransport y simulación.
        self.nowpayments.authorize()
        if self._native and (self._external_dispatch or not isinstance(self.purchase,FulfillmentCoordinator)
                or not isinstance(self.delivery,DeliveryCoordinator) or not callable(self.preflight)
                or self.purchase.orders is not self.delivery.orders
                or self.purchase.orders.database is not self.database or self.purchase.orders.stars is not None
                or self.purchase.simulation is not True or self.delivery.simulation is not True
                or self.delivery.sender is None
                or self.purchase.actor_id!=current.actor_id or self.delivery.actor_id!=current.actor_id):
            raise FinancialOperationsDisabled('Coordinadores de compra/entrega fuera del ambito autorizado.')
        return current.attempts

    def _attempt(self, user_id, attempt_id, method=None):
        attempts = self._authorize()
        attempt = attempts.get(user_id, attempt_id)
        if (attempt is None or attempt.method not in ('wallet', 'usdt_bep20')
                or (method is not None and attempt.method != method)):
            raise ValueError('Intento ajeno o método no permitido.')
        return attempt

    def open(self, user_id, total, item, quantity, key):
        """Puerto Wallet compatible con el handler actual: aún no debita."""
        self._authorize()
        return self.wallet.open(user_id, total, item, quantity, key)

    async def pay(self, user_id, attempt_id):
        self._attempt(user_id, attempt_id, 'wallet')
        return await self.wallet.pay(user_id, attempt_id)

    async def open_usdt(self, user_id, total, item, quantity, key, fees, *, ttl=600):
        attempts = self._authorize()
        attempt = await asyncio.to_thread(attempts.create_checkout, user_id, 'usdt_bep20',
            total, item, quantity, key, ttl=ttl)
        # La creación incierta NO se repite: lo controla create_request().
        await self.nowpayments.create_request(user_id, attempt.id, fees)
        return attempt

    async def check(self, user_id, attempt_id):
        self._attempt(user_id, attempt_id, 'usdt_bep20')
        # Un texto/TXID del cliente nunca es un argumento de autorización.
        return await self.nowpayments.check(user_id, attempt_id)

    async def process_pending(self):
        self._authorize()
        results=await self.nowpayments.process_pending()
        if self._native:
            await self.resume_orders()
        return results

    async def _dispatch_existing(self,user_id,attempt_id):
        """Unir los coordinadores existentes, sin otro motor ni tablas nuevas."""
        self._authorize()
        async with self._slots:
            with self.database.connect() as connection:
                row=connection.execute('SELECT state FROM purchase_jobs WHERE attempt_id=? AND user_id=?',
                    (attempt_id,user_id)).fetchone()
            if not row:
                return
            if row['state']=='queued':
                # Lectura fresca antes de reclamar la compra. Un error temporal
                # conserva queued; nunca se convierte en stock cero o pago nuevo.
                if await self.preflight(attempt_id) is not True:
                    _,_,claimed=await asyncio.to_thread(self.purchase.orders._prepare_paid_checkout,user_id,attempt_id)
                    if claimed:
                        await asyncio.to_thread(self.purchase.orders._review_checkout_job,user_id,attempt_id)
                    return
                await self.purchase.fulfill(user_id,attempt_id)
            if self.purchase.manual_supplier_topup:
                await self.delivery.notify_supplier_waits()
            # El coordinador de entrega solo reclama completed/ready del mismo
            # comprador. review/sending/sent nunca vuelven a enviarse aqui.
            return await self.delivery.deliver(user_id,attempt_id)

    async def resume_orders(self,*,limit=10):
        """Reanudar jobs autorizados tras reinicio; excluye compras inciertas."""
        self._authorize()
        if not self._native:
            raise FinancialOperationsDisabled('Se requieren los coordinadores existentes conectados.')
        if type(limit) is not int or not 1<=limit<=20:
            raise ValueError('invalid_batch_limit')
        with self.database.connect() as connection:
            waiting=("AND NOT EXISTS(SELECT 1 FROM supplier_topup_waits w WHERE w.attempt_id=j.attempt_id AND w.state='awaiting_supplier_topup') "
                if self.purchase.orders._supplier_waits_installed(connection) else '')
            rows=connection.execute('SELECT j.user_id,j.attempt_id FROM purchase_jobs j '
                'JOIN payment_attempts a ON a.id=j.attempt_id JOIN payment_receipts r ON r.attempt_id=a.id '
                "WHERE a.user_id=j.user_id AND a.status='paid' AND a.purpose='checkout' AND r.source='simulation' "
                "AND (j.state='queued' OR (j.state='completed' AND j.delivery_state='ready')) "
                +waiting+'ORDER BY j.created_at,j.attempt_id LIMIT ?',(limit,)).fetchall()
        results=await asyncio.gather(*(self.dispatch_paid(row['user_id'],row['attempt_id']) for row in rows),
            return_exceptions=True)
        for result in results:
            if isinstance(result,BaseException):
                raise result
        if self.purchase.manual_supplier_topup:
            await self.delivery.notify_supplier_waits()
        return len(rows)

    async def recover_purchase(self,user_id,attempt_id):
        """Recuperacion por ID persistido y entrega; nunca otro POST."""
        attempt=self._attempt(user_id,attempt_id)
        if not self._native or attempt.status!='paid' or attempt.purpose!='checkout':
            raise FinancialOperationsDisabled('Se requiere un checkout autorizado y sus coordinadores.')
        await self.purchase.recover(user_id,attempt_id)
        return await self.delivery.deliver(user_id,attempt_id)

    async def dispatch_paid(self, user_id, attempt_id):
        """Reanuda solo un checkout autorizado. No significa entrega confirmada.

        La exclusión mutua, preflight, compra y entrega siguen perteneciendo al
        despachador y coordinadores existentes. No hay escritura financiera aquí.
        """
        attempt = self._attempt(user_id, attempt_id)
        if attempt.status != 'paid' or attempt.purpose != 'checkout':
            return
        with self.database.connect() as connection:
            eligible = connection.execute(
                "SELECT 1 FROM purchase_jobs j JOIN payment_receipts r ON r.attempt_id=j.attempt_id "
                "WHERE j.attempt_id=? AND j.user_id=? AND r.source='simulation'",
                (attempt_id, user_id)).fetchone()
        if eligible:
            return await self.dispatch(user_id, attempt_id)
