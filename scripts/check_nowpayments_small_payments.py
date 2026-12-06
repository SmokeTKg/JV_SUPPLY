"""Diagnóstico independiente: fixtures por defecto; GET reales solo con --live-readonly.

No importa el bot, no lee .env, no abre SQLite y no persiste respuestas.
"""

import argparse
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation, localcontext
from email.utils import parsedate_to_datetime
import json
import os
import re
import sys
import time

import httpx


BASE_URL = 'https://api.nowpayments.io/v1'
API_KEY_VARIABLE = 'NOWPAYMENTS_API_KEY'
ASSET = 'usdtbsc'
PRICES = tuple(Decimal(value) for value in ('0.77', '1.00', '2.00', '3.00', '5.00', '10.00'))
ALLOWED_PATHS = frozenset(('/currencies', '/full-currencies', '/merchant/coins', '/min-amount', '/estimate'))
MAX_RESPONSE_BYTES = 131072
# El catalogo detallado es mucho mayor que una estimacion. Limite exclusivo de
# esta lectura publica; se cuentan bytes descomprimidos y nunca se guarda el cuerpo.
MAX_CURRENCY_RESPONSE_BYTES = 8 * 1024 * 1024
MAX_REQUESTS = 22  # Diez lecturas, alternativa opcional y como máximo un reintento por lectura.
MAX_RETRY_WAIT = 10
NET_UNVERIFIED = 'INGRESO NETO NO VERIFICABLE CON CONSULTAS GET'
PENDING = 'PENDIENTE DE VERIFICACIÓN'
NOT_VIABLE = 'NO VIABLE SEGÚN DATOS VERIFICADOS'
VIABLE = 'VIABLE SEGÚN DATOS VERIFICADOS'
# Referencia documental, no tarifa contratada ni cálculo del neto de una cuenta.
PUBLIC_COSTS = 'Referencia pública: 1% variable sin conversión; tarifa de cuenta NO VERIFICADA'
UNKNOWN_COSTS = 'Red/procesamiento/liquidación/retiro y tarifa efectiva de cuenta'
SAFE_PROVIDER_CODES = frozenset(('INVALID_API_KEY', 'INVALID_CURRENCY', 'CURRENCY_NOT_FOUND',
    'CURRENCY_UNAVAILABLE', 'TEMPORARILY_UNAVAILABLE', 'NOT_FOUND', 'RATE_LIMIT',
    'TOO_MANY_REQUESTS', 'INVALID_REQUEST_PARAMS'))
ERRORS = {
    'missing_key': 'Falta NOWPAYMENTS_API_KEY en el entorno local. No comparta la clave.',
    'invalid_key': 'La clave local tiene un formato no admisible; no se hizo la consulta.',
    'unauthorized': 'HTTP 401: clave rechazada. Revise la configuración local.',
    'forbidden': 'HTTP 403: acceso denegado; revise permisos, restricciones de IP o región.',
    'rate_limit': 'HTTP 429: consulta pausada por límite del proveedor.',
    'timeout': 'Timeout: no hay datos verificables para esta consulta.',
    'network': 'Error de conexión: no hay datos verificables para esta consulta.',
    'api_error': 'Error HTTP del proveedor; no se utiliza su respuesta como estimación.',
    'redirect': 'Redirección rechazada; la clave no se envía a otro destino.',
    'invalid_response': 'Respuesta incompleta o contradictoria; resultado desconocido.',
    'response_too_large': 'Respuesta demasiado grande; lectura descartada.',
    'request_not_allowed': 'Consulta fuera de la lista GET permitida: bloqueada.',
    'request_budget': 'Se alcanzó el límite local de consultas.',
    'not_queried': 'Sin consulta: diagnóstico detenido de forma segura.',
}


class DiagnosticError(Exception):
    def __init__(self, code, *, stop=False, retry_after=None):
        self.code, self.stop, self.retry_after = code, stop, retry_after
        super().__init__(ERRORS[code])


def exact_decimal(value):
    """El JSON se analiza con Decimal; nunca reparar un float ya redondeado."""
    if type(value) not in (str, int, Decimal):
        raise DiagnosticError('invalid_response')
    if isinstance(value, str) and (len(value) > 100 or not re.fullmatch(r'\d+(?:\.\d+)?(?:[eE][+-]?\d+)?', value)):
        raise DiagnosticError('invalid_response')
    try:
        number = Decimal(value)
    except (InvalidOperation, ValueError):
        raise DiagnosticError('invalid_response') from None
    if (not number.is_finite() or number <= 0 or len(number.as_tuple().digits) > 78
            or not -36 <= number.as_tuple().exponent <= 36 or number >= Decimal('1e36')):
        raise DiagnosticError('invalid_response')
    return number


def _reject_json_constant(value):
    raise ValueError('JSON no finito')


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('Campo JSON duplicado')
        result[key] = value
    return result


def currency_available(payload, *, merchant=False):
    key = 'selectedCurrencies' if merchant else 'currencies'
    values = payload.get(key)
    if not isinstance(values, list) or any(
            not isinstance(value, str) or not re.fullmatch(r'[A-Za-z0-9]{1,32}', value) for value in values):
        raise DiagnosticError('invalid_response')
    return ASSET in {value.lower() for value in values}


def full_currency_available(payload):
    """Esquema detallado documentado por el SDK oficial: code + enable booleano.

    No sustituir enable ausente por True ni usar la selección de la cuenta.
    """
    values = payload.get('currencies')
    if (not isinstance(values, list) or not values or payload.get('has_more') is True
            or payload.get('next') is not None):
        raise DiagnosticError('invalid_response')
    matches = []
    for value in values:
        if (not isinstance(value, dict) or not isinstance(value.get('code'), str)
                or not re.fullmatch(r'[A-Za-z0-9]{1,32}', value['code'])):
            raise DiagnosticError('invalid_response')
        if value['code'].lower() == ASSET:
            matches.append(value)
    if not matches:
        return False
    if len(matches) != 1 or type(matches[0].get('enable')) is not bool:
        raise DiagnosticError('invalid_response')
    network = matches[0].get('network')
    if network is not None and (not isinstance(network, str) or network.lower() not in ('bsc', 'bep20', 'bnb smart chain')):
        raise DiagnosticError('invalid_response')
    return matches[0]['enable']


def _check_currency_echo(payload, expected):
    for key, value in expected.items():
        if key in payload and (not isinstance(payload[key], str) or payload[key].lower() != value):
            raise DiagnosticError('invalid_response')


@dataclass(frozen=True)
class Snapshot:
    value: Decimal | None = None
    queried_at: str = ''
    error: str = ''
    fiat_equivalent: Decimal | None = None


@dataclass
class HttpObservation:
    path: str
    queried_at: str
    status: int | None = None
    reason: str = ''
    body_kind: str = 'NO INSPECCIONADO'
    provider_code: str = 'NO EXPUESTO'


@dataclass
class Report:
    live: bool
    started_at: str
    available: bool | None = None
    merchant_enabled: bool | None = None
    minimum: Snapshot = field(default_factory=Snapshot)
    fixed_minimum: Snapshot = field(default_factory=Snapshot)
    estimates: dict = field(default_factory=dict)
    issues: list = field(default_factory=list)
    requests: int = 0
    http_observations: list = field(default_factory=list)
    availability_source: str = ''


class ReadOnlyClient:
    """No tiene método genérico de envío ni admite otro host, ruta o verbo."""

    def __init__(self, key, *, transport=None, clock=None, monotonic=time.monotonic, sleep=time.sleep):
        self._key = key
        self.clock = clock or (lambda: datetime.now(UTC))
        self.monotonic, self.sleep = monotonic, sleep
        self.requests, self._last_started = 0, None
        self.observations = []
        self._http = httpx.Client(transport=transport, timeout=httpx.Timeout(5.0),
                                  follow_redirects=False, trust_env=False)

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self._http.close()

    def timestamp(self):
        return self.clock().astimezone(UTC).isoformat(timespec='seconds')

    def _retry_after(self, response):
        value = response.headers.get('Retry-After', '')
        if re.fullmatch(r'\d{1,9}', value):
            return int(value)
        try:
            deadline = parsedate_to_datetime(value)
            if deadline.tzinfo is not None:
                return max(0, int((deadline - self.clock()).total_seconds()) + 1)
        except (TypeError, ValueError, OverflowError):
            pass
        return None

    @staticmethod
    def _allowed(path, params):
        if path not in ALLOWED_PATHS:
            return False
        if path in ('/currencies', '/full-currencies', '/merchant/coins'):
            return not params
        if path == '/min-amount':
            return params in (
                dict(currency_from=ASSET, currency_to=ASSET, fiat_equivalent='usd', is_fixed_rate='false'),
                dict(currency_from=ASSET, currency_to=ASSET, fiat_equivalent='usd', is_fixed_rate='true'))
        return (set(params) == {'amount', 'currency_from', 'currency_to'}
                and params['currency_from'] == 'usd' and params['currency_to'] == ASSET
                and params['amount'] in {format(value, '.2f') for value in PRICES})

    @staticmethod
    def _error_summary(response, observation):
        """Solo estructura y códigos de lista cerrada; nunca texto libre del servidor."""
        content = bytearray()
        for chunk in response.iter_bytes(chunk_size=512):
            content.extend(chunk)
            if len(content) > 4096:
                observation.body_kind = 'CUERPO OMITIDO POR TAMAÑO'
                return
        if not content:
            observation.body_kind = 'VACÍO'
            return
        try:
            payload = json.loads(content, parse_float=Decimal, parse_int=Decimal,
                                 parse_constant=_reject_json_constant, object_pairs_hook=_unique_object)
        except (ValueError, UnicodeError, InvalidOperation, RecursionError):
            observation.body_kind = 'TEXTO/JSON INVÁLIDO OMITIDO'
            return
        observation.body_kind = 'JSON OMITIDO'
        if (isinstance(payload, dict) and isinstance(payload.get('code'), str)
                and payload['code'] in SAFE_PROVIDER_CODES):
            observation.provider_code = payload['code']

    def get(self, path, params=None):
        params = {} if params is None else params
        if not self._allowed(path, params):
            raise DiagnosticError('request_not_allowed', stop=True)
        for retry in range(2):
            if self.requests >= MAX_REQUESTS:
                raise DiagnosticError('request_budget', stop=True)
            if self._last_started is not None:
                delay = 1.0 - (self.monotonic() - self._last_started)
                if delay > 0:
                    self.sleep(delay)
            self._last_started = self.monotonic()
            self.requests += 1
            observation = HttpObservation(path, self.timestamp())
            self.observations.append(observation)
            try:
                with self._http.stream('GET', BASE_URL + path, params=params,
                                       headers={'x-api-key': self._key, 'Accept': 'application/json'}) as response:
                    status = response.status_code
                    observation.status = status
                    if status != 200:
                        try:
                            self._error_summary(response, observation)
                        except (httpx.HTTPError, OSError):
                            observation.body_kind = 'NO LEGIBLE; CUERPO OMITIDO'
                    if status in (401, 403):
                        raise DiagnosticError('unauthorized' if status == 401 else 'forbidden', stop=True)
                    if 300 <= status < 400:
                        raise DiagnosticError('redirect', stop=True)
                    if status == 429 or 500 <= status < 600:
                        observation.reason = 'rate_limit' if status == 429 else 'api_error'
                        after = self._retry_after(response)
                        wait = after if after is not None else (60 if status == 429 else 1)
                        if retry == 0 and wait <= MAX_RETRY_WAIT:
                            self.sleep(max(1, wait))
                            continue
                        raise DiagnosticError('rate_limit' if status == 429 else 'api_error',
                                              stop=(status == 429 or path != '/currencies' or after is not None),
                                              retry_after=wait)
                    if status != 200:
                        after = self._retry_after(response)
                        raise DiagnosticError('api_error', stop=after is not None, retry_after=after)
                    content = bytearray()
                    limit = MAX_CURRENCY_RESPONSE_BYTES if path == '/full-currencies' else MAX_RESPONSE_BYTES
                    for chunk in response.iter_bytes(chunk_size=8192):
                        content.extend(chunk)
                        if len(content) > limit:
                            # No confundir un catalogo demasiado grande con una
                            # clave rechazada ni impedir otras lecturas independientes.
                            raise DiagnosticError('response_too_large', stop=path not in ('/currencies','/full-currencies'))
                    try:
                        payload = json.loads(content, parse_float=Decimal, parse_int=Decimal,
                                             parse_constant=_reject_json_constant, object_pairs_hook=_unique_object)
                    except (ValueError, UnicodeError, RecursionError, InvalidOperation):
                        raise DiagnosticError('invalid_response') from None
                    if path == '/full-currencies' and isinstance(payload, list):
                        payload = {'currencies': payload}
                    if not isinstance(payload, dict):
                        raise DiagnosticError('invalid_response')
                    observation.body_kind = 'JSON VÁLIDO'
                    if payload.get('status') is False or payload.get('success') is False:
                        raise DiagnosticError('api_error')
                    if path == '/full-currencies' and isinstance(payload.get('currencies'), list):
                        # Solo metadatos para identificar USDTBSC. No conservar
                        # logos, URLs, textos arbitrarios ni otros detalles del catalogo.
                        payload = {key: payload[key] for key in ('currencies','has_more','next') if key in payload}
                        payload['currencies'] = [
                            {key: value[key] for key in ('code','enable','network') if key in value}
                            if isinstance(value, dict) else value for value in payload['currencies']]
                    return payload
            except DiagnosticError as error:
                observation.reason = error.code
                raise
            except (httpx.HTTPError, OSError) as error:
                code = 'timeout' if isinstance(error, httpx.TimeoutException) else 'network'
                observation.reason = code
                if retry == 0:
                    self.sleep(1)
                    continue
                raise DiagnosticError(code, stop=True) from None
        raise DiagnosticError('api_error', stop=True)


def simulated_transport():
    """Importes ficticios: no usa el mínimo observado previamente ni paridad USD/USDT."""
    def respond(request):
        path, params = request.url.path, request.url.params
        if path == '/v1/currencies':
            return httpx.Response(200, json={'currencies': ['usdtbsc', 'btc']})
        if path == '/v1/merchant/coins':
            return httpx.Response(200, json={'selectedCurrencies': ['USDTBSC']})
        if path == '/v1/full-currencies':
            return httpx.Response(200, json={'currencies': [{'code': ASSET, 'enable': True, 'network': 'bsc'}]})
        if path == '/v1/min-amount':
            minimum = '0.20000000' if params['is_fixed_rate'] == 'true' else '0.10000000'
            return httpx.Response(200, json={'currency_from': ASSET, 'currency_to': ASSET,
                                           'min_amount': minimum, 'fiat_equivalent': minimum})
        with localcontext() as context:
            context.prec = 78
            estimate = Decimal(params['amount']) * Decimal('0.998')
        return httpx.Response(200, json={'currency_from': 'usd', 'currency_to': ASSET,
                                       'amount_from': params['amount'], 'estimated_amount': str(estimate)})
    return httpx.MockTransport(respond)


def diagnose(*, live=False, environ=None, transport=None, clock=None, monotonic=time.monotonic, sleep=time.sleep):
    clock = clock or (lambda: datetime.now(UTC))
    report = Report(live, clock().astimezone(UTC).isoformat(timespec='seconds'))
    if live:
        key = (os.environ if environ is None else environ).get(API_KEY_VARIABLE, '')
        if not key:
            report.issues.append(('configuration', 'missing_key', None))
            return report
        if not isinstance(key, str) or not 8 <= len(key) <= 512 or not re.fullmatch(r'[\x21-\x7e]+', key):
            report.issues.append(('configuration', 'invalid_key', None))
            return report
    else:
        key, transport = 'synthetic-diagnostic-key', simulated_transport()
        # En simulación ni se espera tiempo real ni se consulta el entorno privado.
        sleep = lambda seconds: None
    with ReadOnlyClient(key, transport=transport, clock=clock, monotonic=monotonic, sleep=sleep) as client:
        stopped = False

        def read(path, parser, params=None):
            nonlocal stopped
            if stopped:
                return None
            try:
                return parser(client.get(path, params))
            except DiagnosticError as error:
                report.issues.append((path, error.code, error.retry_after))
                if client.observations and client.observations[-1].path == path:
                    client.observations[-1].reason = error.code
                stopped = stopped or error.stop
                return None

        report.available = read('/currencies', currency_available)
        if report.available is not None:
            report.availability_source = '/currencies'
        elif not stopped:
            report.available = read('/full-currencies', full_currency_available)
            if report.available is not None:
                report.availability_source = '/full-currencies'
        report.merchant_enabled = read('/merchant/coins', lambda data: currency_available(data, merchant=True))
        if report.available is not False and report.merchant_enabled is not False:
            def minimum(data):
                _check_currency_echo(data, {'currency_from': ASSET, 'currency_to': ASSET})
                equivalent = data.get('fiat_equivalent')
                return Snapshot(exact_decimal(data.get('min_amount')), client.timestamp(),
                                fiat_equivalent=exact_decimal(equivalent) if equivalent is not None else None)

            for fixed, attribute in ((False, 'minimum'), (True, 'fixed_minimum')):
                result = read('/min-amount', minimum, dict(currency_from=ASSET, currency_to=ASSET,
                              fiat_equivalent='usd', is_fixed_rate=str(fixed).lower()))
                if result is not None:
                    setattr(report, attribute, result)
            for price in PRICES:
                def estimate(data, price=price):
                    _check_currency_echo(data, {'currency_from': 'usd', 'currency_to': ASSET})
                    if (data.get('currency_from') != 'usd' or data.get('currency_to') != ASSET
                            or exact_decimal(data.get('amount_from')) != price):
                        raise DiagnosticError('invalid_response')
                    return Snapshot(exact_decimal(data.get('estimated_amount')), client.timestamp())
                result = read('/estimate', estimate,
                              dict(amount=format(price, '.2f'), currency_from='usd', currency_to=ASSET))
                report.estimates[price] = result or Snapshot(error='not_queried' if stopped else 'invalid_response')
        report.requests = client.requests
        report.http_observations = client.observations
    return report


def _number(value):
    return format(value, 'f') if value is not None else 'DESCONOCIDO'


def _availability(value):
    return 'SÍ' if value is True else ('NO' if value is False else 'DESCONOCIDO')


def comparison(report, price):
    snapshot = report.estimates.get(price, Snapshot())
    if report.available is False or report.merchant_enabled is False:
        return 'NO DISPONIBLE'
    if snapshot.value is None or report.minimum.value is None:
        return 'DESCONOCIDO'
    if snapshot.value <= report.minimum.value:
        return 'NO SUPERA MÍNIMO'
    if report.available is not True or report.merchant_enabled is not True:
        return 'DISPONIBILIDAD NO VERIFICADA'
    return 'SUPERA MÍNIMO VARIABLE; VIABILIDAD PENDIENTE'


def minimum_passed(report, price):
    snapshot = report.estimates.get(price, Snapshot())
    if snapshot.value is None or report.minimum.value is None:
        return 'NO VERIFICADO'
    return 'SÍ' if snapshot.value > report.minimum.value else 'NO'


def commercial_result(report, price):
    """GET no verifica costos netos ni admisión comercial: no hay salida positiva.

    Una incompatibilidad técnica explícita sí descarta esta modalidad/instantánea.
    La igualdad con el mínimo conserva pendiente: no prueba rechazo operativo.
    """
    if report.available is False or report.merchant_enabled is False:
        return NOT_VIABLE
    snapshot = report.estimates.get(price, Snapshot())
    if snapshot.value is not None and report.minimum.value is not None and snapshot.value < report.minimum.value:
        return NOT_VIABLE
    return PENDING


def render(report):
    authentication = ('SÍ' if report.merchant_enabled is not None else
                      'NO' if any(value.path=='/merchant/coins' and value.status in (401,403)
                                  for value in report.http_observations) else 'NO VERIFICADA')
    lines = [
        'NOWPayments | Diagnóstico de pagos pequeños USDT BSC (BEP20)',
        'MODO: GET REALES DE SOLO LECTURA' if report.live else 'MODO: SIMULADO — DATOS FICTICIOS; NO SON COTIZACIONES',
        'Inicio UTC: ' + report.started_at,
        'Moneda solicitada: USDTBSC | BNB Smart Chain (BEP20)',
        'API Key aceptada en GET /merchant/coins: ' + authentication + (' (SIMULADO)' if not report.live else ''),
        'Estado integral del servicio global: NO VERIFICADO (no se consulta /status).',
        'Consultas con respuesta HTTP 200 y JSON válido: ' + str(sum(
            observation.status == 200 and observation.body_kind == 'JSON VÁLIDO'
            for observation in report.http_observations)),
        'Disponibilidad general en lista: ' + _availability(report.available),
        'Fuente de disponibilidad global: ' + (report.availability_source or 'NO VERIFICADA'),
        'Habilitada en la cuenta: ' + _availability(report.merchant_enabled),
        'Sin conversión: par solicitado usdtbsc → usdtbsc; liquidación real NO VERIFICADA.',
        'Par con mínimo variable evaluable: ' + ('SÍ' if report.minimum.value is not None else 'NO VERIFICADO'),
        'Mínimo variable USDT BSC: ' + _number(report.minimum.value) + ' | Consulta UTC: ' + (report.minimum.queried_at or 'SIN CONSULTA VÁLIDA'),
        'Mínimo fijo USDT BSC: ' + _number(report.fixed_minimum.value) + ' | Consulta UTC: ' + (report.fixed_minimum.queried_at or 'SIN CONSULTA VÁLIDA'),
        'Equivalente USD del mínimo variable: ' + _number(report.minimum.fiat_equivalent),
        'Equivalente USD del mínimo fijo: ' + _number(report.fixed_minimum.fiat_equivalent),
        'Tasa fija: mínimo separado; /estimate NO aporta aquí una cotización fija verificable.',
        '',
        '| PRECIO USD | MÍNIMO VARIABLE SUPERADO | MONEDA HABILITADA | DISPONIBILIDAD GLOBAL | CANTIDAD ESTIMADA USDTBSC | COSTOS CONOCIDOS | COSTOS DESCONOCIDOS | RESULTADO |',
        '| --- | --- | --- | --- | --- | --- | --- | --- |',
    ]
    for price in PRICES:
        snapshot = report.estimates.get(price, Snapshot())
        lines.append('| ' + ' | '.join((format(price, '.2f'), minimum_passed(report, price),
                      _availability(report.merchant_enabled), _availability(report.available), _number(snapshot.value),
                      PUBLIC_COSTS, UNKNOWN_COSTS, commercial_result(report, price))) + ' |')
    for price in PRICES:
        snapshot = report.estimates.get(price, Snapshot())
        lines.append('Estimación ' + format(price, '.2f') + ' USD | Consulta UTC: '
                     + (snapshot.queried_at or 'SIN CONSULTA VÁLIDA') + ' | ' + comparison(report, price))
    for observation in report.http_observations:
        lines.append('GET ' + observation.path + ' | HTTP ' + (str(observation.status) if observation.status is not None else 'SIN RESPUESTA')
                     + ' | UTC: ' + observation.queried_at + ' | ' + (observation.reason or 'consulta completada')
                     + ' | Cuerpo: ' + observation.body_kind + ' | Código proveedor: ' + observation.provider_code)
    for path, code, retry_after in report.issues:
        lines.append('Observación [' + path + ']: ' + ERRORS[code])
        if retry_after is not None:
            lines.append('Pausa requerida en segundos: ' + str(retry_after) + '. No relanzar antes de cumplirla.')
    lines.extend((
        'Lecturas HTTP realizadas: ' + str(report.requests) + (' (simuladas)' if not report.live else ''),
        'Ingreso neto y desglose de comisiones: No disponible mediante estas consultas.',
        'Estimación /estimate: orientativa; no es mínimo, importe final de pago ni ingreso neto.',
        'Mínimo /min-amount: umbral dinámico del par y modalidad consultados; no fija el precio final.',
        'Importe final de pago: NO DISPONIBLE; este diagnóstico no crea solicitudes de cobro.',
        NET_UNVERIFIED,
        'Neto para cada precio: NO VERIFICADO. Comisión efectiva, red y retiros no se deducen de /estimate.',
        'Tarifa pública referencial (documentación 03-11-2026): 1% variable mono-moneda; 1.5% fija, más red. No es tarifa contratada.',
        'Estimaciones variables: sin importe exigible ni vigencia garantizada; mínimo y estimación no son una fotografía atómica.',
        'Superar el mínimo no prueba aprobación comercial, recepción de fondos ni viabilidad económica neta.',
        'No se crean pagos, facturas, IPN, créditos, compras o entregas. No se lee ni escribe SQLite o .env.',
        'Clave solo en el entorno local: NOWPAYMENTS_API_KEY. Nunca la comparta por chat.',
    ))
    return '\n'.join(lines)


def main(arguments=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--live-readonly', action='store_true', help='Autoriza únicamente los endpoints GET permitidos, incluida la alternativa documentada.')
    options = parser.parse_args(arguments)
    try:
        report = diagnose(live=options.live_readonly)
        output = render(report)
        if options.live_readonly:
            key = os.environ.get(API_KEY_VARIABLE, '')
            if key:
                output = output.replace(key, '[OCULTO]')
        print(output)
        return 2 if report.issues else 0
    except KeyboardInterrupt:
        print('Diagnóstico interrumpido. No se crean operaciones financieras.')
        return 130
    except Exception:
        # No imprimir traceback, Request, cabeceras ni cuerpo: podrían contener la clave.
        print('Error local del diagnóstico. No se muestran detalles sensibles ni se autorizan operaciones.')
        return 2


if __name__ == '__main__':
    sys.exit(main())
