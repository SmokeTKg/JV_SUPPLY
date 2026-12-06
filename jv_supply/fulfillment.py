"""Una sola entrega sobre orders/order_details; transportes reales ausentes.

Los 13 formatos de Bite Store se obtienen de la copia oficial de /docs del
proyecto. El contenido sensible se preserva literalmente y nunca se registra.
"""

import tempfile
from dataclasses import dataclass, field
from decimal import Decimal, localcontext
from pathlib import Path
from typing import Protocol
import asyncio
import logging
import time

from .money import Money
from .security import require_admin
from .wallet import FinancialOperationsDisabled, user_id_value


BITE_DELIVERY_FORMATS = {
    'email_password': ('Email', 'Password'),
    'email_password_2fa': ('Email', 'Password', '2FA'),
    'email_password_token_client': ('Email', 'Password', 'Refresh Token', 'Client ID'),
    'email_password_recovery': ('Email', 'Password', 'Recovery'),
    'email_password_cookies': ('Email', 'Password', 'Cookie'),
    'username_password': ('Username', 'Password'),
    'redeem_link': ('Link',), 'coupon': ('Code',), 'license': ('Key',),
    'phone': ('Phone',), 'cookies': ('Cookie',), 'api_token': ('Token',), 'raw_text': ('Content',),
}
# Nombres internos de presentacion; no se atribuyen estos IDs a la API del proveedor.


@dataclass(frozen=True)
class FulfillmentRequest:
    provider_id: str
    external_id: str
    quantity: int
    idempotency_key: str
    maximum_cost: Money
    delivery_format: str | None = None
    customer_data: dict | None = field(default=None,repr=False,compare=False)


@dataclass(frozen=True)
class FulfillmentResult:
    provider_id: str
    external_id: str
    provider_order_id: str
    quantity: int
    status: str
    units: tuple[str, ...] = field(default=(), repr=False)
    format_label: str | None = None
    # Evidencia interna confidencial; nunca se renderiza como entrega ni en repr.
    provider_evidence: dict | None = field(default=None,repr=False,compare=False)


def parse_bite_delivery(payload, request, *, format_id=None):
    """deliveredKeys contiene una cadena original por unidad, para los 13 formatos.

    No se divide por ':' o '|': claves/cookies pueden contener esos caracteres.
    Los productos manuales/archivos quedan pendientes hasta un adaptador aprobado.
    """
    if (format_id is not None and format_id not in BITE_DELIVERY_FORMATS) or not isinstance(payload, dict) or payload.get('ok') is not True:
        raise ValueError('Entrega Bite Store no verificable.')
    order_id, status = payload.get('orderId'), payload.get('status')
    if not isinstance(order_id, (str, int)) or isinstance(order_id, bool) or not str(order_id):
        raise ValueError('Referencia de proveedor invalida.')
    amount = payload.get('amount')
    if type(amount) is int:
        amount = Decimal(amount)
    if not isinstance(amount, Decimal) or not amount.is_finite() or amount != request.maximum_cost.amount:
        raise ValueError('Coste del proveedor no coincide con la autorizacion.')
    if status in ('pending','processing') or payload.get('deliveredFileRef'):
        return FulfillmentResult('bite_store', request.external_id, str(order_id), request.quantity, 'processing')
    units = payload.get('deliveredKeys')
    if (status != 'delivered' or not isinstance(units, list) or len(units) != request.quantity
            or any(not isinstance(unit, str) or not unit for unit in units)):
        raise ValueError('Entrega incompleta; requiere revision.')
    label = ' + '.join(BITE_DELIVERY_FORMATS[format_id]) if format_id else None
    return FulfillmentResult('bite_store', request.external_id, str(order_id), request.quantity, 'completed', tuple(units), label)


def canboso_delivery(request, provider_order_id, original_units, *, format_label=None):
    """Frontera del adaptador: conserva cadenas autenticas ya extraidas del contrato.

    No inventa campos JSON ni endpoints de compra de Canboso. El transporte real
    debera normalizar su respuesta oficial antes de utilizar esta frontera.
    """
    if (not isinstance(provider_order_id, str) or not provider_order_id
            or not isinstance(original_units, tuple) or len(original_units) != request.quantity
            or any(not isinstance(unit, str) or not unit for unit in original_units)):
        raise ValueError('Entrega Canboso incompleta; requiere revision.')
    return FulfillmentResult('canboso', request.external_id, provider_order_id, request.quantity, 'completed', original_units, format_label)


class FulfillmentAdapter(Protocol):
    async def fulfill(self, request: FulfillmentRequest) -> FulfillmentResult: ...


def review_supplier_failure(orders,user_id,attempt_id,error,result=None):
    """Mismo registro de auditoria para los coordinadores existentes."""
    from .providers.bite_purchase import PurchaseRejected, PurchaseUncertain
    from .providers.canboso import CanbosoPurchaseUncertain
    reason=('supplier_'+error.code if isinstance(error,PurchaseRejected) else
        'supplier_interrupted' if isinstance(error,asyncio.CancelledError) else 'supplier_uncertain')
    known=error.order_id if isinstance(error,(PurchaseUncertain,CanbosoPurchaseUncertain)) else None
    if known is None and isinstance(result,FulfillmentResult):
        known=result.provider_order_id
    orders._review_checkout_job(user_id,attempt_id,reason=reason,provider_order_id=known)


async def supplier_balance_ready(orders,user_id,attempt_id,adapter,*,waiting=False,admin_ids=frozenset(),now=None):
    """Comprobacion previa al claim; None nunca se interpreta como saldo cero/suficiente."""
    from .providers.bite_purchase import BitePurchase
    from .providers.canboso import CanbosoPurchase
    row=await asyncio.to_thread(orders._supplier_quote,user_id,attempt_id)
    if row is None:
        return None
    balance=None
    reason='contract_unverified'
    if isinstance(adapter,(BitePurchase,CanbosoPurchase)):
        try:
            adapter.authorize()
            balance=await adapter.available_balance()
            reason='balance_unknown'
        except Exception:
            reason='balance_unknown'
        if not isinstance(balance,Money) or balance.currency!=row['currency'] or balance.amount<0:
            balance=None
        with localcontext() as context:
            context.prec=40
            cost=Decimal(row['unit_cost'])*row['quantity']
        if balance is not None and balance.amount>=cost:
            return balance
        if balance is not None:
            reason='insufficient_balance'
    if waiting:
        await asyncio.to_thread(orders._wait_supplier_topup,user_id,attempt_id,balance,reason,admin_ids,
            int(time.time()) if now is None else int(now))
    elif orders.stars is not None:
        with orders.database.connect() as connection:
            connection.execute("UPDATE stars_checkouts SET hold_reason='supplier_funds_unverified' WHERE attempt_id=? AND hold_reason IS NULL",(attempt_id,))
    return None


async def send_supplier_wait_notices(orders,send_private,admin_ids,*,clock=time.time):
    """Remitente privado existente + outbox del pedido. Inciertos no se reenvian."""
    for _ in range(10):
        row=await asyncio.to_thread(orders._claim_supplier_notice,admin_ids,int(clock()))
        if row is None:
            return
        if row['role']=='customer':
            text=('Pedido #'+row['attempt_id']+'\nPago verificado. Estamos esperando la provision o validacion del proveedor. '
                'No vuelvas a pagar. La entrega aun no esta confirmada.\nEstado: awaiting_supplier_topup')
        else:
            with localcontext() as context:
                context.prec=40
                cost=Decimal(row['unit_cost'])*row['quantity']
                missing=max(Decimal(0),cost-Decimal(row['balance_amount'])) if row['balance_amount'] is not None else None
            text=('Pedido #'+row['attempt_id']+'\nProveedor: '+{'bite_store':'Bite Store','canboso':'Canboso'}[row['provider_id']]
                +'\nProducto: '+row['product_name']+'\nCantidad: '+str(row['quantity'])
                +'\nCoste estimado: '+format(cost,'f')+' '+row['currency']
                +'\nSaldo disponible: '+(row['balance_amount']+' '+row['balance_currency'] if missing is not None else 'NO VERIFICADO')
                +'\nFaltante: '+(format(missing,'f')+' '+row['currency'] if missing is not None else 'NO CALCULABLE')
                +'\nEstado: awaiting_supplier_topup\nMotivo: '+row['reason']
                +'\nTras la recarga/validacion: /resumeorder '+row['attempt_id'])
        try:
            message_id=await send_private(row['chat_id'],text)
        except BaseException as error:
            await asyncio.to_thread(orders._finish_supplier_notice,row)
            logging.getLogger(__name__).warning('supplier_wait_notice_uncertain')
            if not isinstance(error,Exception):
                raise
        else:
            await asyncio.to_thread(orders._finish_supplier_notice,row,message_id)


class FulfillmentCoordinator:
    """Simulacion autorizada. Nunca invocada por callbacks o IDs del cliente."""

    def __init__(self, orders, adapters=None, *, simulation=False, actor_id=None, admin_ids=frozenset(),manual_supplier_topup=False):
        self.orders, self.adapters = orders, adapters or {}
        self.simulation, self.actor_id, self.admin_ids = simulation, actor_id, admin_ids
        if type(manual_supplier_topup) is not bool:
            raise ValueError('invalid_supplier_topup_flag')
        self.manual_supplier_topup=manual_supplier_topup

    def _authorize(self,user_id):
        if self.simulation is not True or not self.orders.database.path.resolve().is_relative_to(Path(tempfile.gettempdir()).resolve()):
            raise FinancialOperationsDisabled('Las compras y entregas reales siguen desactivadas.')
        user_id_value(user_id)
        user_id_value(self.actor_id)
        require_admin(self.actor_id, self.admin_ids)

    async def fulfill(self, user_id, attempt_id):
        self._authorize(user_id)
        from .providers.canboso import CanbosoPurchase
        from .providers.bite_purchase import BitePurchase
        canboso=self.adapters.get('canboso')
        if isinstance(canboso,CanbosoPurchase):
            quote=await asyncio.to_thread(self.orders._supplier_quote,user_id,attempt_id)
            if quote and quote['provider_id']=='canboso':
                if canboso.testing is not True:
                    raise FinancialOperationsDisabled('Un pago simulado no autoriza un cliente real.')
                canboso.authorize()
                await asyncio.to_thread(self.orders.require_canboso_evidence)
        balance=None
        if self.manual_supplier_topup:
            row=await asyncio.to_thread(self.orders._supplier_quote,user_id,attempt_id)
            if row is None:
                return None
            adapter=self.adapters.get(row['provider_id'])
            from .providers.bite_purchase import BitePurchase
            if isinstance(adapter,(BitePurchase,CanbosoPurchase)) and adapter.testing is not True:
                raise FinancialOperationsDisabled('Un pago simulado no autoriza un cliente real.')
            balance=await supplier_balance_ready(self.orders,user_id,attempt_id,adapter,waiting=True,admin_ids=self.admin_ids)
            if balance is None:
                return None
        order, request, claimed = self.orders._prepare_paid_checkout(user_id, attempt_id,supplier_balance=balance)
        if not claimed:
            return order
        adapter = self.adapters.get(request.provider_id)
        from .providers.bite_purchase import BitePurchase
        if isinstance(adapter,(BitePurchase,CanbosoPurchase)) and adapter.testing is not True:
            # Un recibo simulation nunca habilita HTTP comercial, aun si alguien
            # inyecta un cliente real con sus flags de compra activados.
            self.orders._review_checkout_job(user_id,attempt_id)
            raise FinancialOperationsDisabled('Un pago simulado no autoriza compras reales.')
        if adapter is None:
            # Pedido queda en processing para revision. Nunca se compra otra vez.
            self.orders._review_checkout_job(user_id, attempt_id)
            return order
        try:
            result = await adapter.fulfill(request)
        except BaseException as error:
            # Un timeout puede ocultar una compra realizada: sin reintento ciego,
            # sin excepciones del proveedor o credenciales en logs.
            from .providers.canboso import CanbosoPurchaseUncertain
            if isinstance(adapter,(BitePurchase,CanbosoPurchase)) or isinstance(error,CanbosoPurchaseUncertain):
                review_supplier_failure(self.orders,user_id,attempt_id,error)
            else:
                self.orders._review_checkout_job(user_id, attempt_id)
            if not isinstance(error,Exception):
                raise
            return self.orders.detail(user_id, order['id'])
        try:
            return self.orders._complete_paid_checkout(user_id, attempt_id, result)
        except Exception as error:
            from .providers.canboso import CanbosoPurchaseUncertain
            if isinstance(adapter,(BitePurchase,CanbosoPurchase)) or isinstance(error,CanbosoPurchaseUncertain):
                review_supplier_failure(self.orders,user_id,attempt_id,error,result)
            else:
                self.orders._review_checkout_job(user_id, attempt_id)
            raise

    async def recover(self,user_id,attempt_id):
        """Recupera exclusivamente una referencia ya persistida; no ejecuta POST.

        Canboso solo consulta orderCode; su historial no contiene credenciales.
        El permiso de simulacion nunca habilita un cliente HTTP comercial.
        """
        self._authorize(user_id)
        request,reference=await asyncio.to_thread(self.orders._recoverable_checkout,user_id,attempt_id)
        from .providers.bite_purchase import BitePurchase
        from .providers.canboso import CanbosoPurchase
        adapter=self.adapters.get(request.provider_id)
        if (not ((request.provider_id=='bite_store' and isinstance(adapter,BitePurchase))
                or (request.provider_id=='canboso' and isinstance(adapter,CanbosoPurchase))) or adapter.testing is not True):
            raise FinancialOperationsDisabled('supplier_recovery_not_available')
        if isinstance(adapter,CanbosoPurchase):
            await asyncio.to_thread(self.orders.require_canboso_evidence)
        result=await adapter.recover(request,reference)
        return await asyncio.to_thread(self.orders._complete_paid_checkout,user_id,attempt_id,result)


class PrivateDeliverySender(Protocol):
    async def send_private(self, user_id: int, screen) -> int: ...


class DeliveryCoordinator:
    """Salida persistente sin transporte Telegram real, apagada por defecto.

    Un envio de resultado incierto requiere revision: no se duplica tras reiniciar.
    """

    def __init__(self, orders, sender=None, *, simulation=False, actor_id=None, admin_ids=frozenset()):
        self.orders, self.sender = orders, sender
        self.simulation, self.actor_id, self.admin_ids = simulation, actor_id, admin_ids

    async def notify_supplier_waits(self):
        from .catalog_ui import CatalogScreen
        from telegram import InlineKeyboardMarkup
        if self.simulation is not True or self.sender is None or not self.orders.database.path.resolve().is_relative_to(Path(tempfile.gettempdir()).resolve()):
            raise FinancialOperationsDisabled('Avisos comerciales desactivados.')
        require_admin(self.actor_id,self.admin_ids)
        async def send(user_id,text):
            return await self.sender.send_private(user_id,CatalogScreen(text,InlineKeyboardMarkup([])))
        await send_supplier_wait_notices(self.orders,send,self.admin_ids)

    async def deliver(self, user_id, attempt_id, language='es'):
        from .payment_ui import delivery_card
        if (self.simulation is not True or self.sender is None
                or not self.orders.database.path.resolve().is_relative_to(Path(tempfile.gettempdir()).resolve())):
            raise FinancialOperationsDisabled('Las entregas reales siguen desactivadas.')
        user_id_value(user_id)
        user_id_value(self.actor_id)
        require_admin(self.actor_id, self.admin_ids)
        job = self.orders._claim_private_delivery(user_id, attempt_id)
        if job is None:
            return False
        order = self.orders.detail(user_id, job['order_id'])
        content = self.orders.delivery(user_id, job['order_id'])
        if order is None or content is None:
            self.orders._finish_private_delivery(user_id, attempt_id)
            return False
        order['delivery_format'] = job['delivery_format']
        try:
            message_id = await self.sender.send_private(user_id, delivery_card(order, content, language))
        except Exception:
            self.orders._finish_private_delivery(user_id, attempt_id)
            return False
        self.orders._finish_private_delivery(user_id, attempt_id, message_id)
        return type(message_id) is int and message_id>0
