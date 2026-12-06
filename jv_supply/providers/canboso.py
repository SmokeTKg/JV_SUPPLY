"""Catálogo Buyer API 2.2.0, según el contrato OpenAPI aportado."""

import logging
import json
import asyncio
import re
import time
from datetime import datetime
from decimal import Decimal, localcontext
from dataclasses import replace

import httpx

from ..catalog import Product
from ..money import Money
from .base import ProviderError, ProviderRateLimited
from .transport import ReadOnlyTransport, retry_after_seconds
from ..wallet import FinancialOperationsDisabled


logger = logging.getLogger(__name__)
PRODUCTS_URL = "https://canboso.com/api/v2/telegram-buyer/products"
BALANCE_URL = "https://canboso.com/api/v2/telegram-buyer/balance"
ORDERS_URL = "https://canboso.com/api/v2/telegram-buyer/orders"
PURCHASE_URL = "https://canboso.com/api/v2/telegram-buyer/purchase"
PRODUCT_TYPES = {"account", "slot", "upgrade_account"}


class CanbosoPreflightError(ProviderError):
    """Motivo seguro de retencion; no contiene respuestas ni claves del proveedor."""
    def __init__(self,code):
        if code not in ('invalid_context','catalog_invalid','catalog_ambiguous','product_unavailable',
                'stock_unverified','stock_insufficient','cost_changed','requirements_unverified',
                'quantity_quote_unverified'):
            raise ValueError('Motivo de validacion Canboso desconocido.')
        self.code=code
        super().__init__('canboso_preflight_'+code)


class CanbosoPurchaseUncertain(ProviderError):
    """Conserva solo una referencia utilizable, sin secretos en la excepcion."""
    def __init__(self,order_id=None):
        self.order_id=(order_id if isinstance(order_id,str) and 1<=len(order_id)<=128
            and all(ord(c)>=32 for c in order_id) else None)
        super().__init__('canboso_purchase_requires_review')


def parse_purchase_response(payload,request):
    """PurchaseResponse aportado por el propietario; estados terminales no verificados.

    No convierte VND a USD ni entrega credenciales por success/autoCompleted.
    La evidencia privada se conserva separada del contenido entregable.
    """
    from ..fulfillment import FulfillmentRequest, FulfillmentResult
    order=payload.get('order') if isinstance(payload,dict) else None
    reference=order.get('orderCode') if isinstance(order,dict) else None
    error=CanbosoPurchaseUncertain(reference)
    if (not isinstance(request,FulfillmentRequest) or request.provider_id!='canboso'
            or type(request.quantity) is not int or request.quantity<1
            or not isinstance(payload,dict) or payload.get('success') is not True
            or 'lang' not in payload or (payload['lang'] is not None and not isinstance(payload['lang'],str))
            or not isinstance(order,dict) or error.order_id is None):
        raise error
    payment=payload.get('payment')
    if not isinstance(payment,dict):
        raise error
    try:
        for name in ('status','productName','productType'):
            if name not in order or (order[name] is not None and (not isinstance(order[name],str) or not order[name])):
                raise error
        for name in ('quantity','bonusQuantity','finalQuantity'):
            if name not in order or (order[name] is not None and (type(order[name]) is not int or order[name]<0)):
                raise error
        if ((order['quantity'] is not None and order['quantity']!=request.quantity)
                or (order['finalQuantity'] is not None and order['finalQuantity']<1)):
            raise error
        # productId es opcional en el esquema aportado: ausencia no prueba
        # identidad para recuperar; presencia contradictoria siempre se rechaza.
        if order.get('productId') is not None and order['productId']!=request.external_id:
            raise error
        if order['productType'] is not None and (order['productType'] not in PRODUCT_TYPES or
                (request.delivery_format is not None and order['productType']!=request.delivery_format)):
            raise error
        for name in ('fulfillmentStatus','customerEmail'):
            if order.get(name) is not None and not isinstance(order[name],str):
                raise error
        if order.get('slotMonths') is not None and (type(order['slotMonths']) is not int or order['slotMonths']<1):
            raise error
        if order.get('autoCompleted') is not None and type(order['autoCompleted']) is not bool:
            raise error
        numeric=('amount','originalAmount','discountPercent','discountAmount','balance')
        if any(name not in payment for name in numeric):
            raise error
        numbers={name:number(payment[name]) if payment[name] is not None else None for name in numeric}
        for name in ('amountText','originalAmountText','discountAmountText','balanceText'):
            if name not in payment or (payment[name] is not None and not isinstance(payment[name],str)):
                raise error
        cost=Money(numbers['amount'],payment.get('currency'))
        # Comparacion en la moneda original; ninguna conversion implicita.
        if cost!=request.maximum_cost:
            raise error
        delivery=payload.get('delivery')
        if delivery is not None:
            if not isinstance(delivery,dict) or not isinstance(delivery.get('accounts'),list):
                raise error
            for account in delivery['accounts']:
                if not isinstance(account,dict):
                    raise error
                for name in ('user','password'):
                    if not isinstance(account.get(name),str) or not account[name]:
                        raise error
                for name in ('verifyEmail','expiryText','otherInfo'):
                    if account.get(name) is not None and not isinstance(account[name],str):
                        raise error
    except (ValueError,TypeError,ArithmeticError):
        raise error from None
    # Los enums de status/fulfillmentStatus no estan disponibles. Preservar
    # orderCode permite al motor existente retener el pedido sin otro POST.
    order_fields=('orderCode','status','productId','productName','productType','quantity','bonusQuantity','finalQuantity',
        'slotMonths','customerEmail','fulfillmentStatus','autoCompleted')
    payment_fields=('amount','amountText','originalAmount','originalAmountText','discountPercent','discountAmount',
        'discountAmountText','currency','balance','balanceText')
    account_fields=('user','password','verifyEmail','expiryText','otherInfo')
    evidence={'success':True,'lang':payload['lang'],'order':{k:order[k] for k in order_fields if k in order},
        'payment':{k:payment[k] for k in payment_fields if k in payment}|numbers,
        'delivery':({'accounts':[{k:a[k] for k in account_fields if k in a} for a in delivery['accounts']]} if delivery is not None else None)}
    return FulfillmentResult('canboso',request.external_id,reference,request.quantity,'processing',
        provider_evidence=evidence)


def build_purchase_request(key,request,product):
    """Buyer 2.2.0 aportado: solo campos aplicables, nunca datos inventados."""
    from ..fulfillment import FulfillmentRequest
    if (not isinstance(key,str) or not key or any(ord(c)<33 or ord(c)>126 for c in key)
            or not isinstance(request,FulfillmentRequest) or request.provider_id!='canboso'
            or not isinstance(product,Product) or product.external_id!=request.external_id
            or type(request.quantity) is not int or request.quantity<1
            or not isinstance(request.external_id,str) or not 1<=len(request.external_id)<=128
            or any(ord(c)<32 for c in request.external_id)
            or not isinstance(request.maximum_cost,Money) or request.maximum_cost.amount<=0
            or not isinstance(request.idempotency_key,str) or not re.fullmatch(r'checkout:[a-f0-9]{32}',request.idempotency_key)):
        raise CanbosoPreflightError('invalid_context')
    data=request.customer_data
    if data is None:
        data={}
    if not isinstance(data,dict) or set(data)-{'customer_email','customer_accounts','slot_months'}:
        raise CanbosoPreflightError('requirements_unverified')
    requirements=product.purchase_requirements or {}
    if not isinstance(requirements,dict):
        raise CanbosoPreflightError('requirements_unverified')
    body={'key':key,'product_id':product.external_id,'quantity':request.quantity}
    kind=product.product_type
    if kind=='account':
        if data or requirements:
            raise CanbosoPreflightError('requirements_unverified')
    elif kind=='upgrade_account':
        accounts=data.get('customer_accounts')
        if (requirements or set(data)!={'customer_accounts'} or not isinstance(accounts,list)
                or len(accounts)!=request.quantity or any(not isinstance(v,str) or not v or v!=v.strip()
                    or any(ord(c)<32 for c in v) for v in accounts) or len(set(accounts))!=len(accounts)):
            raise CanbosoPreflightError('requirements_unverified')
        body['customer_accounts']=list(accounts)
    elif kind=='slot' and product.external_id=='slot_chatgpt_business':
        months=requirements.get('allowedMonths')
        email=data.get('customer_email')
        if (request.quantity!=1 or set(requirements)!={'allowedMonths'} or set(data)!={'customer_email','slot_months'}
                or not isinstance(months,list) or not months or any(type(m) is not int or m<1 for m in months)
                or type(data.get('slot_months')) is not int or data['slot_months'] not in months
                or not isinstance(email,str) or not re.fullmatch(r'[^\s@]+@[^\s@]+\.[^\s@]+',email)):
            raise CanbosoPreflightError('requirements_unverified')
        body.update(customer_email=email,slot_months=data['slot_months'])
    elif kind=='slot':
        # Solo el subconjunto sin condiciones adicionales del catalogo y con
        # correo real aportado. No copiar meses de otro tipo de producto.
        email=data.get('customer_email')
        if requirements or set(data)!={'customer_email'} or not isinstance(email,str) or not re.fullmatch(r'[^\s@]+@[^\s@]+\.[^\s@]+',email):
            raise CanbosoPreflightError('requirements_unverified')
        body['customer_email']=email
    else:
        # No se describieron las reglas condicionales de los otros slot.
        raise CanbosoPreflightError('requirements_unverified')
    return body


def parse_order_history(payload):
    """Maximo diez filas. Null no significa cero, ausencia ni entrega."""
    if not isinstance(payload,dict) or payload.get('success') is not True or not isinstance(payload.get('orders'),list) or len(payload['orders'])>10:
        raise ProviderError('canboso_history_invalid')
    rows=[]
    try:
        for item in payload['orders']:
            if not isinstance(item,dict):
                raise ValueError('invalid_item')
            row={}
            for name in ('orderCode','productName','status'):
                value=item.get(name)
                if value is not None and not isinstance(value,str):
                    raise ValueError('invalid_text')
                row[name]=value
            row['quantity']=number(item['quantity']) if item.get('quantity') is not None else None
            payment=item.get('payment')
            if payment is not None and not isinstance(payment,dict):
                raise ValueError('invalid_payment')
            row['payment']={name:number(payment[name]) if payment and payment.get(name) is not None else None
                for name in ('amountVnd','amountUsd')}
            for name in ('createdAt','paidAt','deliveredAt'):
                value=item.get(name)
                if value is not None:
                    if not isinstance(value,str) or datetime.fromisoformat(value.replace('Z','+00:00')).tzinfo is None:
                        raise ValueError('invalid_date')
                row[name]=value
            rows.append(row)
    except (ValueError,TypeError,ArithmeticError):
        raise ProviderError('canboso_history_invalid') from None
    return tuple(rows)


def _unique_catalog_fields(pairs):
    fields={}
    for name,value in pairs:
        if name in fields:
            raise ValueError('Campo de catalogo duplicado.')
        fields[name]=value
    return fields


def number(value: object) -> Decimal:
    if type(value) is int:
        value = Decimal(value)
    if not isinstance(value, Decimal) or not value.is_finite() or value < 0:
        raise ValueError("Número de producto inválido.")
    return value


def optional_text(data: dict, key: str) -> str | None:
    value = data.get(key)
    if value is not None and not isinstance(value, str):
        raise ValueError("Texto de producto inválido.")
    return value


def parse_product(data: object) -> Product:
    if not isinstance(data, dict):
        raise ValueError("Producto inválido.")
    external_id, name = data.get("productId"), data.get("name")
    product_type = data.get("productType")
    if not isinstance(external_id, str) or not isinstance(name, str) or not isinstance(product_type, str):
        raise ValueError("Identificación de producto inválida.")
    if product_type not in PRODUCT_TYPES:
        raise ValueError("Tipo de producto inválido.")
    price, availability, promotions = data.get("price"), data.get("availability"), data.get("promotions")
    if not isinstance(price, dict) or not isinstance(availability, dict) or not isinstance(promotions, list):
        raise ValueError("Estructura de producto inválida.")
    currency = price.get("currency")
    if not isinstance(currency, str):
        raise ValueError("Moneda de producto inválida.")
    stock = number(availability["available"]) if availability.get("available") is not None else None
    sold = number(availability["sold"]) if "sold" in availability else None
    requirements = data.get("purchaseRequirements")
    if requirements is not None and not isinstance(requirements, dict):
        raise ValueError("Requisitos de producto inválidos.")
    return Product(
        external_id=external_id, name=name, category=product_type,
        cost=Money(number(price.get("amount")), currency),
        description=optional_text(data, "description") or "",
        available=stock > 0 if stock is not None else None,
        stock=stock, sold=sold, product_type=product_type,
        image_url=optional_text(data, "image"), emoji=optional_text(data, "emoji"),
        promotions=tuple(promotions), purchase_requirements=requirements,
        price_text=optional_text(price, "text"),
    )


class CanbosoProvider:
    provider_id = "canboso"

    def __init__(self, api_key: str, *, timeout: float = 15,
                 client: httpx.AsyncClient | None = None) -> None:
        if not api_key or any(ord(char) < 33 or ord(char) > 126 for char in api_key):
            raise ValueError("Configure una CANBOSO_API_KEY válida.")
        self._api_key = api_key
        self._timeout = timeout
        self._client = client
        self._owns_client = client is None
        if not 0 < timeout <= 120:
            raise ValueError("El timeout debe estar entre 0 y 120 segundos.")

    async def catalog_document(self) -> str:
        if self._client is None:
            self._client = httpx.AsyncClient(trust_env=False)
        transport = ReadOnlyTransport(self._client, self._timeout)
        return await transport.get_document(PRODUCTS_URL, params={"key": self._api_key})

    async def _private_document(self,url):
        """GET privado explicito; sin filtros, formato de historial o saldo supuestos."""
        if url not in (BALANCE_URL,ORDERS_URL):
            raise ProviderError('canboso_read_endpoint_not_allowed')
        if self._client is None:
            self._client=httpx.AsyncClient(trust_env=False)
        try:
            text=await ReadOnlyTransport(self._client,self._timeout).get_document(url,params={'key':self._api_key})
            payload=json.loads(text,parse_float=Decimal,object_pairs_hook=_unique_catalog_fields,
                parse_constant=lambda value: (_ for _ in ()).throw(ValueError('invalid_number')))
            if not isinstance(payload,(dict,list)):
                raise ValueError('invalid_document')
            return payload
        except (ValueError,TypeError,ArithmeticError):
            raise ProviderError('canboso_private_response_invalid') from None

    async def balance_document(self):
        return await self._private_document(BALANCE_URL)

    async def orders_document(self):
        """OrderHistoryResponse confidencial; no implica entrega recuperada.

        Documento bruto; CanbosoPurchase.orders valida las diez filas del contrato.
        No se supone paginacion ni presencia de credenciales.
        """
        return await self._private_document(ORDERS_URL)

    async def products(self) -> tuple[Product, ...]:
        payload = json.loads(await self.catalog_document(), parse_float=Decimal)
        if not isinstance(payload, dict) or payload.get("success") is not True or not isinstance(payload.get("products"), list):
            raise ProviderError("Canboso no devolvió un catálogo válido.")
        products = []
        seen = set()
        skipped = 0
        for data in payload["products"]:
            try:
                product = parse_product(data)
                if product.external_id in seen:
                    raise ValueError("Identificador duplicado.")
            except (ValueError, ArithmeticError, TypeError):
                skipped += 1
                continue
            seen.add(product.external_id)
            products.append(replace(product, market_current=True))
        if skipped:
            logger.warning("Se omitieron %d productos inválidos del catálogo Canboso.", skipped)
        if payload["products"] and not products:
            raise ProviderError("Canboso no devolvió productos con precio y moneda válidos.")
        return tuple(products)

    async def preflight_purchase(self, request) -> Product:
        """Consulta fresca de stock/coste; NO es permiso ni cotizacion de compra.

        Reutiliza exclusivamente el contrato GET /products ya verificado. No
        habilita POST. CanbosoPurchase implementa el puerto comercial separado.
        Tampoco reutiliza la cache ni escribe en inventario, pedidos o saldos.
        """
        from ..fulfillment import FulfillmentRequest
        if (not isinstance(request,FulfillmentRequest) or request.provider_id!='canboso'
                or not isinstance(request.external_id,str) or not 1<=len(request.external_id)<=128
                or any(ord(c)<32 for c in request.external_id)
                or type(request.quantity) is not int or request.quantity<1
                or not isinstance(request.maximum_cost,Money) or request.maximum_cost.amount<=0):
            raise CanbosoPreflightError('invalid_context')
        # El catalogo existente no acredita el precio final por cantidad del POST.
        if request.quantity!=1:
            raise CanbosoPreflightError('quantity_quote_unverified')
        try:
            payload=json.loads(await self.catalog_document(),parse_float=Decimal,
                object_pairs_hook=_unique_catalog_fields,
                parse_constant=lambda value: (_ for _ in ()).throw(ValueError('Numero invalido.')))
            if (not isinstance(payload,dict) or payload.get('success') is not True
                    or not isinstance(payload.get('products'),list)):
                raise ValueError('Catalogo no verificable.')
            # products() conserva su filtrado historico para restock. Antes de
            # comprar no se oculta un ID duplicado, ni siquiera si una copia es
            # invalida: la asociacion de ese producto seria ambigua.
            matches=[value for value in payload['products'] if isinstance(value,dict)
                and value.get('productId')==request.external_id]
            if not matches:
                raise CanbosoPreflightError('product_unavailable')
            if len(matches)!=1:
                raise CanbosoPreflightError('catalog_ambiguous')
            product=replace(parse_product(matches[0]),market_current=True)
        except (ValueError,TypeError,KeyError,ArithmeticError):
            raise CanbosoPreflightError('catalog_invalid') from None
        if product.stock is None:
            raise CanbosoPreflightError('stock_unverified')
        if product.available is not True or product.stock<request.quantity:
            raise CanbosoPreflightError('stock_insufficient')
        if product.cost!=request.maximum_cost:
            raise CanbosoPreflightError('cost_changed')
        if product.product_type!='account' or product.purchase_requirements not in (None,{}):
            # slot/upgrade requieren modelos de datos de cliente no recuperados.
            raise CanbosoPreflightError('requirements_unverified')
        return product

    async def aclose(self) -> None:
        if self._owns_client and self._client is not None:
            await self._client.aclose()
            self._client = None


class CanbosoPurchase(CanbosoProvider):
    """Puerto de compra del coordinador existente; sin activar el catalogo.

    No hay idempotencia POST documentada. El job SQLite es la reserva duradera;
    esta instancia ademas impide repetir el mismo intento durante su vida.
    """
    def __init__(self,api_key,*,enabled=False,contract_approved=False,testing=False,transport=None,timeout=15):
        super().__init__(api_key,timeout=timeout)
        self.enabled,self.contract_approved=enabled,contract_approved
        self.testing,self.transport=testing,transport
        self._request_lock,self._purchase_lock=asyncio.Lock(),asyncio.Lock()
        self._paused_until=0.0
        self._submitted={}

    @classmethod
    def from_settings(cls,settings,*,enabled=False,contract_approved=False,testing=False,transport=None):
        return cls(settings.canboso_api_key,enabled=enabled,contract_approved=contract_approved,
            testing=testing,transport=transport,timeout=settings.canboso_timeout)

    def authorize(self):
        if self.enabled is not True or self.contract_approved is not True:
            raise FinancialOperationsDisabled('Canboso purchase disabled')
        if (type(self.testing) is not bool or (self.testing and not isinstance(self.transport,httpx.MockTransport))
                or (not self.testing and self.transport is not None)):
            raise FinancialOperationsDisabled('Canboso transport origin mismatch')

    async def _request_document(self,method,url,*,body=None):
        self.authorize()
        if not ((method=='GET' and url in (PRODUCTS_URL,BALANCE_URL,ORDERS_URL)) or (method=='POST' and url==PURCHASE_URL)):
            raise ProviderError('canboso_endpoint_not_allowed')
        async with self._request_lock:
            remaining=self._paused_until-time.monotonic()
            if remaining>0:
                raise ProviderRateLimited(remaining)
            if self._client is None:
                self._client=httpx.AsyncClient(transport=self.transport,trust_env=False,follow_redirects=False)
            try:
                async with self._client.stream(method,url,params={'key':self._api_key} if method=='GET' else None,
                        json=body,timeout=httpx.Timeout(self._timeout,connect=min(5,self._timeout))) as response:
                    if response.status_code==429:
                        delay=retry_after_seconds(response.headers.get('Retry-After'))
                        self._paused_until=time.monotonic()+delay
                        if method=='GET':
                            raise ProviderRateLimited(delay)
                    if response.status_code!=200:
                        if method=='POST':
                            raise CanbosoPurchaseUncertain()
                        raise ProviderError('canboso_read_failed')
                    content=bytearray()
                    async for chunk in response.aiter_bytes(chunk_size=8192):
                        content.extend(chunk)
                        if len(content)>262144:
                            raise ValueError('oversized_document')
                    return bytes(content).decode('utf-8')
            except (httpx.HTTPError,ValueError,UnicodeError):
                if method=='POST':
                    raise CanbosoPurchaseUncertain() from None
                raise ProviderError('canboso_read_unavailable') from None

    @staticmethod
    def _decode(text):
        try:
            return json.loads(text,parse_float=Decimal,object_pairs_hook=_unique_catalog_fields,
                parse_constant=lambda value: (_ for _ in ()).throw(ValueError('invalid_number')))
        except (ValueError,TypeError,UnicodeError):
            raise CanbosoPurchaseUncertain() from None

    async def catalog_document(self):
        return await self._request_document('GET',PRODUCTS_URL)

    async def _private_document(self,url):
        return self._decode(await self._request_document('GET',url))

    async def available_balance(self):
        # BalanceResponse no fue aportado. payment.balance es el saldo POSTERIOR
        # a la compra y no sustituye la comprobacion previa del saldo disponible.
        await self.balance_document()
        return None

    async def orders(self):
        return parse_order_history(await self.orders_document())

    async def fulfill(self,request):
        self.authorize()
        from ..fulfillment import FulfillmentRequest
        if (not isinstance(request,FulfillmentRequest) or request.provider_id!='canboso'
                or not isinstance(request.idempotency_key,str) or not re.fullmatch(r'checkout:[a-f0-9]{32}',request.idempotency_key)
                or type(request.quantity) is not int or request.quantity<1):
            raise CanbosoPreflightError('invalid_context')
        async with self._purchase_lock:
            if request.idempotency_key in self._submitted:
                raise CanbosoPurchaseUncertain(self._submitted[request.idempotency_key])
            payload=self._decode(await self.catalog_document())
            if not isinstance(payload,dict) or payload.get('success') is not True or not isinstance(payload.get('products'),list):
                raise CanbosoPreflightError('catalog_invalid')
            matches=[p for p in payload['products'] if isinstance(p,dict) and p.get('productId')==request.external_id]
            if len(matches)!=1:
                raise CanbosoPreflightError('catalog_ambiguous' if matches else 'product_unavailable')
            try:
                product=replace(parse_product(matches[0]),market_current=True)
            except (ValueError,TypeError,ArithmeticError):
                raise CanbosoPreflightError('catalog_invalid') from None
            body=build_purchase_request(self._api_key,request,product)
            if product.stock is None:
                raise CanbosoPreflightError('stock_unverified')
            if not product.available or product.stock<request.quantity:
                raise CanbosoPreflightError('stock_insufficient')
            # El catalogo aun no verifica cotizaciones por cantidad. Construir
            # quantity>1 es valido; despacharlo exige verificar esa cotizacion.
            if request.quantity!=1:
                raise CanbosoPreflightError('quantity_quote_unverified')
            if product.cost!=request.maximum_cost or (request.delivery_format is not None and request.delivery_format!=product.product_type):
                raise CanbosoPreflightError('cost_changed')
            balance=await self.available_balance()
            if not isinstance(balance,Money) or balance.currency!=product.cost.currency or balance.amount<request.maximum_cost.amount:
                raise FinancialOperationsDisabled('Canboso supplier funds unverified or insufficient')
            # Desde este punto cualquier interrupcion deja resultado incierto.
            self._submitted[request.idempotency_key]=None
            raw=self._decode(await self._request_document('POST',PURCHASE_URL,body=body))
            order=raw.get('order') if isinstance(raw,dict) else None
            reference=CanbosoPurchaseUncertain(order.get('orderCode') if isinstance(order,dict) else None).order_id
            self._submitted[request.idempotency_key]=reference
            return parse_purchase_response(raw,request)

    async def recover(self,request,reference):
        """Solo GET, a partir de un orderCode ya persistido por el coordinador."""
        self.authorize()
        from ..fulfillment import FulfillmentResult
        if request.provider_id!='canboso' or CanbosoPurchaseUncertain(reference).order_id is None:
            raise CanbosoPurchaseUncertain()
        matches=[row for row in await self.orders() if row['orderCode']==reference]
        if len(matches)!=1:
            # Un historial de maximo diez elementos no demuestra inexistencia.
            raise CanbosoPurchaseUncertain(reference)
        row=matches[0]
        field={'USD':'amountUsd','VND':'amountVnd'}.get(request.maximum_cost.currency)
        if (row['quantity']!=request.quantity or field is None or row['payment'][field] is None
                or row['payment'][field]!=request.maximum_cost.amount):
            raise CanbosoPurchaseUncertain(reference)
        # deliveredAt y status no son credenciales ni enums terminales verificados.
        return FulfillmentResult('canboso',request.external_id,reference,request.quantity,'processing',
            provider_evidence={'history':row,'credentials_available':False})
