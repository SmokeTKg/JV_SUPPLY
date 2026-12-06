"""Contrato oficial /v1/orders del OpenAPI Bite Store capturado en el proyecto.

No reintenta POST. Archivos/productos manuales se retienen para revision.
No utiliza el cliente de catalogo ni modifica su control de cuota.
"""

import asyncio
from decimal import Decimal
import json
import re
import time

import httpx

from ..fulfillment import parse_bite_delivery
from ..money import Money
from ..wallet import FinancialOperationsDisabled


AUTOMATIC_DELIVERY_TYPES=frozenset(('automatic','text'))
# Codigos del OpenAPI 1.7.0 capturado. 429/5xx no prueban que no hubo compra.
POST_REJECTIONS={401:'authentication_failed',402:'insufficient_balance',403:'purchase_forbidden',
    404:'product_unavailable',409:'stock_insufficient',422:'invalid_request'}


def require_automatic_bite_product(item,quantity):
    """deliveryType del catalogo NO identifica el formato de deliveredKeys.

    Solo datos ya verificados por el adaptador; ningun permiso de cuenta se
    deduce de estos metadatos. Archivos/manuales/desconocidos no se cobran.
    """
    product=item.product
    if (item.provider_id!='bite_store' or product.product_type not in AUTOMATIC_DELIVERY_TYPES
            or product.purchase_requirements not in (None,{})
            or type(quantity) is not int or quantity<1
            or product.quoted_quantity!=Decimal(quantity)
            or product.market_current is not True or product.available is not True
            or not isinstance(product.stock,Decimal) or not product.stock.is_finite() or product.stock<quantity
            or product.cost.currency!='USD' or product.cost.amount<=0
            or item.sale_price.currency!='USD' or item.sale_price.amount<=0):
        raise ValueError('product_not_eligible_for_automatic_purchase')


class PurchaseUncertain(Exception):
    def __init__(self,order_id=None):
        self.order_id=order_id if isinstance(order_id,str) and re.fullmatch(r'[0-9]{1,32}',order_id) else None
        super().__init__('provider_purchase_uncertain')


class PurchaseRejected(Exception):
    """Rechazo POST documentado, distinto de una compra de resultado incierto."""
    def __init__(self,code,http_status):
        if POST_REJECTIONS.get(http_status)!=code:
            raise ValueError('unknown_purchase_rejection')
        self.code,self.http_status=code,http_status
        super().__init__('supplier_'+code)


def _unique_fields(pairs):
    result={}
    for key,value in pairs:
        if key in result:
            raise ValueError('duplicate_supplier_field')
        result[key]=value
    return result


class BitePurchase:
    def __init__(self,api_key='',*,enabled=False,contract_approved=False,testing=False,transport=None):
        self.key,self.enabled,self.contract_approved=api_key,enabled,contract_approved
        self.testing,self.transport=testing,transport
        self.lock,self.pause=asyncio.Lock(),0.0

    @classmethod
    def from_settings(cls,settings,*,enabled=False,contract_approved=False,testing=False,transport=None):
        """Credencial existente; no lee .env ni activa capacidades por su cuenta."""
        return cls(settings.bite_store_api_key,enabled=enabled,contract_approved=contract_approved,
            testing=testing,transport=transport)

    def authorize(self):
        if self.enabled is not True or self.contract_approved is not True:
            raise FinancialOperationsDisabled('Bite purchase disabled')
        if (type(self.testing) is not bool or (self.testing and not isinstance(self.transport,httpx.MockTransport))
                or (not self.testing and self.transport is not None)):
            raise FinancialOperationsDisabled('Bite transport origin mismatch')
        if not isinstance(self.key,str) or not re.fullmatch(r'[\x21-\x7e]{8,512}',self.key):
            raise ValueError('bite_purchase_key_missing')

    async def _request(self,method,path,*,payload=None,key=None):
        self.authorize()
        if not ((method=='POST' and path=='/v1/orders') or
                (method=='GET' and (path=='/v1/balance' or re.fullmatch(r'/v1/orders/[0-9]{1,32}',path)))):
            raise ValueError('bite_purchase_endpoint_forbidden')
        async with self.lock:
            remaining=self.pause-time.monotonic()
            if remaining>120:
                raise PurchaseUncertain()
            if remaining>0:
                await asyncio.sleep(remaining)
            # Politica conservadora propia; la cuota comercial requiere verificarla.
            self.pause=time.monotonic()+2.1
            headers={'x-api-key':self.key}
            if key:
                headers['Idempotency-Key']=key
            try:
                async with httpx.AsyncClient(transport=self.transport,trust_env=False,timeout=10,follow_redirects=False) as client:
                    async with client.stream(method,'https://reseller.bite-store.com'+path,json=payload,headers=headers) as response:
                        if response.status_code==429:
                            from .transport import retry_after_seconds
                            self.pause=time.monotonic()+retry_after_seconds(response.headers.get('Retry-After'))
                        if method=='POST' and response.status_code in POST_REJECTIONS:
                            raise PurchaseRejected(POST_REJECTIONS[response.status_code],response.status_code)
                        if response.status_code!=200:
                            raise PurchaseUncertain()
                        body=bytearray()
                        async for chunk in response.aiter_bytes(chunk_size=8192):
                            body.extend(chunk)
                            if len(body)>262144:
                                raise PurchaseUncertain()
                        data=json.loads(bytes(body),parse_float=Decimal,object_pairs_hook=_unique_fields,
                            parse_constant=lambda value: (_ for _ in ()).throw(ValueError('invalid_supplier_number')))
                        if not isinstance(data,dict):
                            raise PurchaseUncertain()
                        return data
            except (httpx.HTTPError,ValueError,UnicodeError):
                raise PurchaseUncertain() from None

    def _parse(self,data,request):
        if request.delivery_format not in AUTOMATIC_DELIVERY_TYPES:
            raise PurchaseUncertain()
        identifier=data.get('orderId')
        if type(identifier) not in (str,int) or not re.fullmatch(r'[0-9]{1,32}',str(identifier)):
            raise PurchaseUncertain()
        try:
            # automatic/text describen el modo de entrega, no email_password,
            # license, etc. Conservar cada cadena integra sin inventar su formato.
            return parse_bite_delivery(data,request)
        except (ValueError,TypeError):
            identifier=data.get('orderId')
            raise PurchaseUncertain(str(identifier) if type(identifier) in (int,str) else None) from None

    def _validate_request(self,request):
        if (request.provider_id!='bite_store' or request.maximum_cost.currency!='USD' or request.maximum_cost.amount<=0
                or type(request.quantity) is not int
                or request.quantity<1 or request.delivery_format not in AUTOMATIC_DELIVERY_TYPES
                or not isinstance(request.external_id,str) or not 1<=len(request.external_id)<=128
                or any(ord(c)<32 for c in request.external_id)
                or not isinstance(request.idempotency_key,str) or not re.fullmatch(r'checkout:[a-f0-9]{32}',request.idempotency_key)):
            raise ValueError('bite_purchase_context_invalid')

    async def fulfill(self,request):
        self.authorize()
        self._validate_request(request)
        data=await self._request('POST','/v1/orders',payload={'productId':request.external_id,'quantity':request.quantity},key=request.idempotency_key)
        return self._parse(data,request)

    async def balance_document(self):
        """GET autenticado del saldo; no crea pedidos ni cambia fondos."""
        return await self._request('GET','/v1/balance')

    async def available_balance(self):
        """balance/currency verificados en Swagger por el propietario.

        balance es USD; points y pointsPerDollar no son fondos monetarios.
        Cero es un saldo conocido. Datos invalidos son desconocidos, sin redondeo.
        """
        data=await self.balance_document()
        if not isinstance(data,dict) or data.get('currency')!='USD':
            return None
        value=data.get('balance')
        if type(value) not in (int,Decimal):  # Excluir bool, float y cadenas.
            return None
        amount=Decimal(value)
        if not amount.is_finite() or amount<0:
            return None
        try:
            return Money(amount,'USD')
        except (ValueError,ArithmeticError):
            return None

    async def recover(self,request,order_id):
        # Recuperacion por referencia conocida; nunca vuelve a comprar.
        self.authorize()
        self._validate_request(request)
        if not isinstance(order_id,str) or not re.fullmatch(r'[0-9]{1,32}',order_id):
            raise ValueError('provider_reference_required')
        try:
            data=await self._request('GET','/v1/orders/'+order_id)
        except PurchaseUncertain:
            # El fallo de lectura no borra la referencia ya conocida ni permite
            # deducir que el POST original fue rechazado.
            raise PurchaseUncertain(order_id) from None
        if str(data.get('orderId'))!=order_id:
            raise PurchaseUncertain(order_id)
        return self._parse(data,request)
