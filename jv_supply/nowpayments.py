"""Frontera NOWPayments aislada; ninguna operación comercial real habilitada."""

import asyncio
from dataclasses import dataclass, field
from decimal import Decimal, localcontext
import hashlib
import hmac
import json
import re
import time
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
import math
from urllib.parse import urlsplit

import httpx

from .bep20 import receive_address
from .wallet import FinancialOperationsDisabled


ASSET = 'usdtbsc'
IPN_PATH = '/payments/nowpayments/ipn'
MAX_BODY = 65536
MAX_CURRENCY_BODY = 8 * 1024 * 1024  # Solo GET /full-currencies; nunca pagos ni IPN.
STATUSES = frozenset(('waiting', 'confirming', 'confirmed', 'sending', 'finished',
                      'partially_paid', 'expired', 'failed', 'refunded'))


class NowPaymentsError(ValueError):
    def __init__(self, code, *, retry_after=60, http_status=None):
        self.code, self.retry_after, self.http_status = code, retry_after, http_status
        super().__init__(code)  # Solo códigos internos; nunca Request/cuerpo/secretos.


def decimal_value(value, *, zero=False):
    if type(value) not in (str, int, Decimal):
        raise NowPaymentsError('invalid_decimal')
    try:
        result = Decimal(value)
    except Exception:
        raise NowPaymentsError('invalid_decimal') from None
    if (not result.is_finite() or result < 0 or (not zero and result == 0)
            or len(result.as_tuple().digits) > 78 or not -36 <= result.as_tuple().exponent <= 36
            or result >= Decimal('1e36')):
        raise NowPaymentsError('invalid_decimal')
    return result


def token_units(value):
    with localcontext() as context:
        context.prec = 100
        scaled = decimal_value(value).scaleb(18)
        if scaled != scaled.to_integral_value() or scaled >= 2**256:
            raise NowPaymentsError('invalid_units')
        return int(scaled)


def _pairs(values):
    result = {}
    for key, value in values:
        if key in result:
            raise NowPaymentsError('duplicate_json_key')
        result[key] = value
    return result


def parse_json(body):
    if not isinstance(body, bytes) or not 0 < len(body) <= MAX_BODY:
        raise NowPaymentsError('invalid_body')
    try:
        data = json.loads(body, parse_float=Decimal, object_pairs_hook=_pairs,
                          parse_constant=lambda value: (_ for _ in ()).throw(ValueError()))
    except (ValueError, UnicodeError, RecursionError):
        raise NowPaymentsError('invalid_json') from None
    if not isinstance(data, dict):
        raise NowPaymentsError('invalid_json')
    return data


def _parse_currency_listing(body):
    """Catalogo publico acotado; conservar solo code/enable/network."""
    if not isinstance(body,bytes) or not 0 < len(body) <= MAX_CURRENCY_BODY:
        raise NowPaymentsError('invalid_body')
    try:
        data=json.loads(body,parse_float=Decimal,object_pairs_hook=_pairs,
            parse_constant=lambda value: (_ for _ in ()).throw(ValueError()))
    except (ValueError,UnicodeError,RecursionError):
        raise NowPaymentsError('invalid_json') from None
    if isinstance(data,list):
        data={'currencies':data}
    if (not isinstance(data,dict) or data.get('status') is False or data.get('success') is False
            or data.get('has_more') is True or data.get('next') is not None):
        raise NowPaymentsError('currency_unknown')
    values=data.get('currencies')
    if (not isinstance(values,list) or not values or any(not isinstance(value,dict)
            or not isinstance(value.get('code'),str) or not re.fullmatch(r'[A-Za-z0-9]{1,32}',value['code']) for value in values)):
        raise NowPaymentsError('currency_unknown')
    return {'currencies':[{key:value[key] for key in ('code','enable','network') if key in value} for value in values]}


def canonical_json(value, depth=0):
    """Orden recursivo y representación JSON compatible para el dominio admitido.

    No float financiero. Números con >15 cifras/enteros fuera del rango seguro de
    JavaScript se rechazan; requieren validar otro vector oficial antes de ampliar.
    """
    if depth > 20:
        raise NowPaymentsError('json_depth')
    if value is None or type(value) in (bool, str):
        return json.dumps(value, ensure_ascii=False, separators=(',', ':'))
    if type(value) is int:
        if abs(value) > 2**53-1:
            raise NowPaymentsError('unsafe_json_number')
        return str(value)
    if isinstance(value, Decimal):
        if not value.is_finite():
            raise NowPaymentsError('unsafe_json_number')
        with localcontext() as context:
            context.prec = 100
            number = value.normalize()
        if len(number.as_tuple().digits) > 15 or number.copy_abs() > Decimal(2**53-1):
            raise NowPaymentsError('unsafe_json_number')
        if number == 0:
            return '0'
        if number.copy_abs() >= Decimal('0.000001'):
            return format(number, 'f')
        digits = ''.join(str(digit) for digit in number.as_tuple().digits)
        mantissa = digits[0] + ('.'+digits[1:] if len(digits)>1 else '')
        return ('-' if number < 0 else '') + mantissa + 'e' + str(number.adjusted())
    if isinstance(value, list):
        return '[' + ','.join(canonical_json(item, depth+1) for item in value) + ']'
    if isinstance(value, dict) and all(isinstance(key,str) and re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]{0,63}', key) for key in value):
        return '{' + ','.join(json.dumps(key)+':'+canonical_json(value[key], depth+1) for key in sorted(value)) + '}'
    raise NowPaymentsError('unsupported_json')


class IpnVerifier:
    def __init__(self, secret):
        self._secret = secret

    def verify(self, body, signature):
        if (not isinstance(self._secret, str) or not self._secret.strip()
                or not isinstance(signature, str) or not re.fullmatch(r'[a-fA-F0-9]{128}', signature)):
            raise NowPaymentsError('unauthenticated_ipn')
        data = parse_json(body)
        try:
            canonical = canonical_json(data).encode('utf-8')
        except (UnicodeError, RecursionError):
            raise NowPaymentsError('unsupported_json') from None
        expected = hmac.new(self._secret.strip().encode(), canonical, hashlib.sha512).hexdigest()
        if not hmac.compare_digest(expected, signature.lower()):
            raise NowPaymentsError('unauthenticated_ipn')
        return data, hashlib.sha256(canonical).hexdigest()


@dataclass(frozen=True)
class NowPaymentsConfig:
    api_key: str = field(default='', repr=False)
    ipn_secret: str = field(default='', repr=False)
    base_url: str = 'https://api.nowpayments.io/v1'
    ipn_url: str = ''
    real_create: bool = False
    real_credit: bool = False
    real_purchase: bool = False
    real_delivery: bool = False
    real_outgoing: bool = False

    def __post_init__(self):
        if self.base_url != 'https://api.nowpayments.io/v1':
            raise NowPaymentsError('unapproved_api_origin')
        if self.ipn_url:
            url = urlsplit(self.ipn_url)
            if (url.scheme != 'https' or not url.hostname or url.username or url.password
                    or url.fragment or url.query or url.port not in (None, 443)
                    or url.path != IPN_PATH):
                raise NowPaymentsError('invalid_ipn_url')
        if any(value is not False for value in (self.real_create, self.real_credit,
                self.real_purchase, self.real_delivery, self.real_outgoing)):
            raise FinancialOperationsDisabled('Cada operación real permanece bloqueada en esta fase.')

    @classmethod
    def from_environment(cls, environ):
        flags = {}
        for name, variable in (('real_create','NOWPAYMENTS_REAL_CREATE_ENABLED'),
                ('real_credit','NOWPAYMENTS_REAL_CREDIT_ENABLED'), ('real_purchase','NOWPAYMENTS_REAL_PURCHASE_ENABLED'),
                ('real_delivery','NOWPAYMENTS_REAL_DELIVERY_ENABLED'), ('real_outgoing','NOWPAYMENTS_REAL_OUTGOING_ENABLED')):
            value = environ.get(variable, 'false').lower()
            if value not in ('true','false'):
                raise NowPaymentsError('invalid_feature_flag')
            flags[name] = value == 'true'
        callback=environ.get('NOWPAYMENTS_IPN_CALLBACK_URL','').strip()
        legacy=environ.get('NOWPAYMENTS_IPN_URL','').strip()
        if callback and legacy and callback!=legacy:
            raise NowPaymentsError('conflicting_ipn_urls')
        return cls(environ.get('NOWPAYMENTS_API_KEY',''), environ.get('NOWPAYMENTS_IPN_SECRET',''),
                   environ.get('NOWPAYMENTS_API_BASE_URL','https://api.nowpayments.io/v1'),
                   callback or legacy, **flags)


@dataclass(frozen=True)
class PaymentSnapshot:
    payment_id: str
    order_id: str
    status: str
    price_amount: Decimal
    pay_amount: Decimal
    recipient: str = field(repr=False)
    actually_paid: Decimal | None = None
    net_amount: Decimal | None = None
    txid: str | None = field(default=None, repr=False)
    multiple_deposits: bool = False

    @classmethod
    def parse(cls, data):
        payment_id = data.get('payment_id')
        if type(payment_id) is int:
            payment_id = str(payment_id)
        order_id = data.get('order_id')
        if (not isinstance(payment_id,str) or not re.fullmatch(r'[0-9]{1,32}',payment_id)
                or not isinstance(order_id,str) or not re.fullmatch(r'[a-f0-9]{32}',order_id)
                or data.get('price_currency') != 'usd' or data.get('pay_currency') != ASSET
                or data.get('outcome_currency') not in (None, ASSET)
                or data.get('network') not in (None,'bsc','BSC','BEP20')):
            raise NowPaymentsError('payment_context_mismatch')
        try:
            recipient = receive_address(data.get('pay_address'))
        except (ValueError, TypeError):
            raise NowPaymentsError('invalid_destination') from None
        status = data.get('payment_status')
        if not isinstance(status,str):
            raise NowPaymentsError('invalid_status')
        if status=='finished' and data.get('outcome_currency')!=ASSET:
            raise NowPaymentsError('unverified_settlement_asset')
        txid = data.get('payin_hash')
        if txid=='':
            txid=None
        if txid is not None and (not isinstance(txid,str) or not re.fullmatch(r'0x[a-fA-F0-9]{64}',txid)):
            raise NowPaymentsError('invalid_transaction')
        return cls(payment_id, order_id, status if status in STATUSES else 'review',
                   decimal_value(data.get('price_amount')), decimal_value(data.get('pay_amount')), recipient,
                   decimal_value(data['actually_paid'],zero=True) if data.get('actually_paid') is not None else None,
                   decimal_value(data['outcome_amount'],zero=True) if data.get('outcome_amount') is not None else None,
                   txid.lower() if txid else None,
                   data.get('parent_payment_id') not in (None,'',0,'0') or bool(data.get('payment_extra_ids')))


class ReadOnlyNowPayments:
    """Por defecto solo mocks. quotes_only permite dos GET reales sin pagos/estado."""
    def __init__(self, config, *, transport=None, simulation=False, sleep=asyncio.sleep, quotes_only=False):
        if type(quotes_only) is not bool:
            raise ValueError('invalid_quotes_flag')
        self.config, self.transport, self.simulation, self.sleep = config, transport, simulation, sleep
        self.quotes_only=quotes_only
        self._lock, self._last = asyncio.Lock(), 0.0
        self._paused_until=0.0

    def authorize(self):
        if self.quotes_only:
            if ((self.simulation is True and isinstance(self.transport,httpx.MockTransport))
                    or (self.simulation is False and self.transport is None)):
                return  # Solo dos GET, restringidos antes de construir el cliente HTTP.
            raise FinancialOperationsDisabled('Transporte de estimaciones no autorizado.')
        # No transporte operativo en esta fase; ni siquiera GET comercial implícito.
        if self.simulation is not True or not isinstance(self.transport,httpx.MockTransport):
            raise FinancialOperationsDisabled('Cliente NOWPayments disponible solo con HTTP simulado explícito.')

    async def _request(self, method, path, *, params=None, payload=None):
        self.authorize()
        if self.quotes_only and (method!='GET' or path not in ('/estimate','/min-amount') or payload is not None):
            raise NowPaymentsError('endpoint_not_allowed')
        allowed_get = ('/currencies','/full-currencies','/merchant/coins','/min-amount','/estimate')
        if not ((method == 'GET' and (path in allowed_get or re.fullmatch(r'/payment/[0-9]{1,32}',path)))
                or (method == 'POST' and path == '/payment' and isinstance(self, PaymentCreationClient))):
            raise NowPaymentsError('endpoint_not_allowed')
        if not isinstance(self.config.api_key,str) or not re.fullmatch(r'[\x21-\x7e]{8,512}',self.config.api_key):
            raise NowPaymentsError('missing_or_invalid_api_key')
        # No reintento de POST: un timeout puede ocultar una creación consumada.
        async with self._lock:
            if time.monotonic()<self._paused_until:
                raise NowPaymentsError('rate_limited',retry_after=math.ceil(self._paused_until-time.monotonic()))
            delay = 1 - (time.monotonic()-self._last)
            if delay > 0:
                await self.sleep(delay)
            self._last = time.monotonic()
            try:
                async with httpx.AsyncClient(transport=self.transport,timeout=5,follow_redirects=False,trust_env=False) as client:
                    async with client.stream(method,self.config.base_url+path,params=params,
                            content=canonical_json(payload).encode() if payload is not None else None,
                            headers={'x-api-key':self.config.api_key,'Content-Type':'application/json'}) as response:
                        if response.status_code not in ((200,201) if method=='POST' else (200,)):
                            after = response.headers.get('Retry-After','')
                            pause = int(after) if re.fullmatch(r'[0-9]{1,9}',after) else 60
                            if after and not re.fullmatch(r'[0-9]{1,9}',after):
                                try:
                                    deadline=parsedate_to_datetime(after)
                                    if deadline.tzinfo is not None:
                                        pause=max(1,math.ceil((deadline-datetime.now(UTC)).total_seconds()))
                                except (ValueError,TypeError,OverflowError):
                                    pass
                            limited=response.status_code==429 or bool(after)
                            if limited:
                                self._paused_until=time.monotonic()+max(1,pause)
                            raise NowPaymentsError('rate_limited' if limited else 'api_unavailable',retry_after=pause,http_status=response.status_code)
                        body = bytearray()
                        detailed=method=='GET' and path=='/full-currencies'
                        limit=MAX_CURRENCY_BODY if detailed else MAX_BODY
                        async for chunk in response.aiter_bytes(chunk_size=8192):
                            body.extend(chunk)
                            if len(body)>limit:
                                raise NowPaymentsError('response_too_large')
                        return _parse_currency_listing(bytes(body)) if detailed else parse_json(bytes(body))
            except httpx.HTTPError:
                raise NowPaymentsError('connection_uncertain') from None

    async def available(self):
        try:
            data = await self._request('GET','/currencies')
            values=data.get('currencies')
            if not isinstance(values,list) or any(not isinstance(value,str) for value in values):
                raise NowPaymentsError('currency_unknown')
            globally_available=ASSET in {value.lower() for value in values}
        except NowPaymentsError as error:
            if error.code=='rate_limited' or error.http_status in (401,403) or error.code=='connection_uncertain':
                raise
            data=await self._request('GET','/full-currencies')
            values=data.get('currencies')
            if not isinstance(values,list) or not values or any(not isinstance(value,dict) for value in values):
                raise NowPaymentsError('currency_unknown')
            matches=[value for value in values if isinstance(value.get('code'),str) and value['code'].lower()==ASSET]
            if len(matches)>1 or (matches and type(matches[0].get('enable')) is not bool):
                raise NowPaymentsError('currency_unknown')
            if matches and matches[0].get('network') is not None:
                network=matches[0]['network']
                if not isinstance(network,str) or network.lower() not in ('bsc','bep20','bnb smart chain'):
                    raise NowPaymentsError('currency_unknown')
            globally_available=bool(matches and matches[0]['enable'])
        selected = await self._request('GET','/merchant/coins')
        account = selected.get('selectedCurrencies')
        if not isinstance(account,list) or any(not isinstance(v,str) for v in account):
            raise NowPaymentsError('currency_unknown')
        return globally_available and ASSET in {v.lower() for v in account}

    async def minimum(self):
        data = await self._request('GET','/min-amount',params={'currency_from':ASSET,'currency_to':ASSET,
            'fiat_equivalent':'usd','is_fixed_rate':'false'})
        if data.get('currency_from',ASSET)!=ASSET or data.get('currency_to',ASSET)!=ASSET:
            raise NowPaymentsError('minimum_currency_mismatch')
        return decimal_value(data.get('min_amount'))

    async def estimate(self, amount):
        data = await self._request('GET','/estimate',params={'amount':str(decimal_value(amount)),
            'currency_from':'usd','currency_to':ASSET})
        if (data.get('currency_from')!='usd' or data.get('currency_to')!=ASSET
                or decimal_value(data.get('amount_from'))!=amount):
            raise NowPaymentsError('estimate_mismatch')
        return decimal_value(data.get('estimated_amount'))

    async def query(self, payment_id):
        if not isinstance(payment_id,str) or not re.fullmatch(r'[0-9]{1,32}',payment_id):
            raise NowPaymentsError('invalid_payment_id')
        data = PaymentSnapshot.parse(await self._request('GET','/payment/'+payment_id))
        if data.payment_id != payment_id:
            raise NowPaymentsError('payment_id_mismatch')
        return data


class PaymentCreationClient(ReadOnlyNowPayments):
    async def create(self, attempt):
        self.authorize()
        if attempt.method!='usdt_bep20' or attempt.amount.currency!='USD' or attempt.status!='pending':
            raise NowPaymentsError('attempt_mismatch')
        payload = {'price_amount':str(attempt.amount.amount),'price_currency':'usd','pay_currency':ASSET,
                   'order_id':attempt.id,'is_fixed_rate':False,'is_fee_paid_by_user':False}
        if self.config.ipn_url:
            payload['ipn_callback_url'] = self.config.ipn_url
        return PaymentSnapshot.parse(await self._request('POST','/payment',payload=payload))
