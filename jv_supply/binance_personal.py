"""Historial Pay personal de solo lectura; nunca autoriza liquidación comercial.

El historial no documenta estado final ni referencia comercial: nunca produce un
VerifiedReceipt. Reutiliza las condiciones, claims y recibos existentes.
"""

from contextlib import closing
from dataclasses import dataclass, field, replace
from decimal import Decimal, localcontext
from enum import Enum
import hashlib
import hmac
import json
import math
import os
import re
import time
from urllib.parse import urlencode

import httpx

from .payment_verification import EvidenceRejected, SettlementTerms
from .wallet import FinancialOperationsDisabled


PAY_HISTORY_URL = "https://api.binance.com/sapi/v1/pay/transactions"
ACCOUNT_IDENTITY_URL = "https://api.binance.com/api/v3/account"
MAX_RESPONSE_BYTES = 1_000_000
PAYMENT_TYPES = frozenset(("C2C", "PAY"))


class PersonalPayError(Exception):
    """Solo códigos internos. Nunca conservar response, request, claves o mensajes API."""

    def __init__(self, code, *, connected=False, retry_after=None):
        super().__init__(code)
        self.code, self.connected, self.retry_after = code, connected, retry_after


@dataclass(frozen=True)
class PersonalPayConfig:
    api_key: str = field(default="", repr=False)
    api_secret: str = field(default="", repr=False)
    account_uid: str = field(default="", repr=False)

    @classmethod
    def from_environment(cls, environ=None):
        source = os.environ if environ is None else environ
        return cls(*(source.get(name, "").strip() for name in
                     ("BINANCE_PERSONAL_API_KEY", "BINANCE_PERSONAL_API_SECRET", "BINANCE_PERSONAL_ACCOUNT_UID")))

    def require_credentials(self):
        if not self.api_key or not self.api_secret:
            raise PersonalPayError("missing_credentials")
        if any(not isinstance(value, str) or not 1 <= len(value) <= 512
               or any(ord(char) < 33 or ord(char) > 126 for char in value)
               for value in (self.api_key, self.api_secret)):
            raise PersonalPayError("invalid_credentials")
        if self.account_uid and not re.fullmatch(r"[1-9][0-9]{0,31}", self.account_uid):
            raise PersonalPayError("invalid_account_uid")


def hmac_signature(secret, query):
    return hmac.new(secret.encode("utf-8"), query.encode("ascii"), hashlib.sha256).hexdigest()


@dataclass(frozen=True)
class PersonalPayTrade:
    transaction_id: str = field(repr=False)
    timestamp_ms: int = field(repr=False)
    amount: Decimal = field(repr=False)
    asset: str = field(repr=False)
    order_type: str = field(repr=False)
    recipient_uid: str | None = field(repr=False)
    payer_uid: str | None = field(repr=False)
    recipient_field_state: str = field(default="unknown", repr=False)


@dataclass(frozen=True)
class PersonalPayHistory:
    trades: tuple[PersonalPayTrade, ...] = field(repr=False)
    potentially_truncated: bool = False
    incomplete_records: int = 0
    incomplete_incoming: int = 0
    unknown_directions: int = 0
    authenticated_context: object | None = field(default=None, repr=False, compare=False)

    @property
    def record_count(self):
        return len(self.trades) + self.incomplete_records

    @property
    def incoming_count(self):
        return sum(trade.amount > 0 for trade in self.trades) + self.incomplete_incoming


def _uid(info):
    value = info.get("binanceId") if isinstance(info, dict) else None
    return value if isinstance(value, str) and re.fullmatch(r"[1-9][0-9]{0,31}", value) else None


def _recipient_fields(info):
    if info is None:
        return "receiver_info_missing"
    if not isinstance(info, dict):
        return "receiver_info_invalid"
    if "binanceId" not in info:
        return "pay_id_only" if "accountId" in info else "uid_missing"
    return "uid_present" if _uid(info) is not None else "uid_unusable"


@dataclass(frozen=True)
class PersonalPayAccountIdentity:
    uid: str = field(repr=False)
    authenticated_context: object = field(repr=False, compare=False)


def parse_account_identity(payload, context):
    # /api/v3/account documenta uid entero; no reutilizar accountId ni permisos.
    uid = payload.get("uid") if isinstance(payload, dict) else None
    if type(uid) is not int or not 0 < uid < 2**63 or context is None:
        raise PersonalPayError("identity_unavailable", connected=True)
    # Descartar balances, comisiones y demás información de la cuenta.
    return PersonalPayAccountIdentity(str(uid), context)


def _amount(value):
    if isinstance(value, str) and re.fullmatch(r"-?(?:0|[1-9][0-9]{0,29})(?:\.[0-9]{1,8})?", value):
        return Decimal(value)
    return None


def _parse_trade(item):
    if not isinstance(item, dict):
        raise PersonalPayError("invalid_response", connected=True)
    reference, stamp, amount, asset, kind = (item.get(key) for key in
                                            ("transactionId", "transactionTime", "amount", "currency", "orderType"))
    amount = _amount(amount)
    if (not isinstance(reference, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", reference)
            or type(stamp) is not int or not 0 < stamp < 2**63 or amount is None
            or not isinstance(asset, str) or not re.fullmatch(r"[A-Z0-9]{1,12}", asset)
            or not isinstance(kind, str) or not re.fullmatch(r"[A-Z0-9_]{1,32}", kind)):
        raise PersonalPayError("invalid_response", connected=True)
    return PersonalPayTrade(reference, stamp, amount, asset, kind,
                            _uid(item.get("receiverInfo")), _uid(item.get("payerInfo")),
                            _recipient_fields(item.get("receiverInfo")))


def parse_pay_history(payload, *, limit=100, allow_incomplete=False):
    if not isinstance(payload, dict) or payload.get("code") != "000000" or payload.get("success") is not True:
        raise PersonalPayError("api_error", connected=True)
    data = payload.get("data")
    if not isinstance(data, list) or len(data) > limit:
        raise PersonalPayError("invalid_response", connected=True)
    trades = []
    incomplete, positive_incomplete, unknown = 0, 0, 0
    for item in data:
        try:
            trades.append(_parse_trade(item))
        except PersonalPayError:
            if allow_incomplete is not True:
                raise
            # Diagnóstico agregado, sin conservar el registro incompleto ni sus IDs.
            incomplete += 1
            amount = _amount(item.get("amount")) if isinstance(item, dict) else None
            unknown += amount is None
            positive_incomplete += amount is not None and amount > 0
    # Descartar nombres, correo, teléfono, wallet details y cualquier campo no documentado.
    return PersonalPayHistory(tuple(trades), len(data) == limit, incomplete, positive_incomplete, unknown)


def _api_error(status, payload, retry_after):
    code = payload.get("code") if isinstance(payload, dict) else None
    if not isinstance(code, (int, str)) or isinstance(code, bool):
        code = None
    if isinstance(code, str) and re.fullmatch(r"-[0-9]{1,8}", code):
        code = int(code)
    category = {401: "authentication", 403: "ip_or_waf", 451: "region", 429: "rate_limit", 418: "rate_limit"}.get(status)
    if category is None:
        category = {-1021: "clock", -1022: "signature", -2014: "authentication", -2015: "key_ip_permissions",
                    -1002: "permissions", -1003: "rate_limit"}.get(code, "api_error")
    delay = int(retry_after) if isinstance(retry_after, str) and re.fullmatch(r"[0-9]{1,6}", retry_after) else None
    return PersonalPayError(category, connected=True, retry_after=delay)


class PersonalPayHistoryClient:
    """Un historial y, solo si se solicita, una identidad. Sin reintentos."""

    def __init__(self, config, *, transport=None, clock=time.time):
        self._config, self._transport, self.clock = config, transport, clock
        self._queried = False
        self._identity_queried = False
        self._context = object()

    @property
    def config(self):
        return self._config

    async def history(self, *, authorized=False, days=90, limit=100):
        if authorized is not True:
            raise PersonalPayError("diagnostic_disabled")
        self.config.require_credentials()
        if type(days) is not int or not 1 <= days <= 90 or type(limit) is not int or not 1 <= limit <= 100:
            raise PersonalPayError("invalid_window")
        if self._queried:
            raise PersonalPayError("already_queried")
        self._queried = True
        stamp = int(self.clock() * 1000)
        parameters = (('startTime', stamp - days * 86_400_000), ('endTime', stamp),
                      ('limit', limit), ('recvWindow', 5000), ('timestamp', stamp))
        payload = await self._read(PAY_HISTORY_URL, parameters)
        history = parse_pay_history(payload, limit=limit, allow_incomplete=True)
        return replace(history, authenticated_context=self._context)

    async def account_identity(self, *, authorized=False):
        if authorized is not True:
            raise PersonalPayError("diagnostic_disabled")
        self.config.require_credentials()
        if self._identity_queried:
            raise PersonalPayError("already_queried")
        self._identity_queried = True
        parameters = (("omitZeroBalances", "true"), ("recvWindow", 5000), ("timestamp", int(self.clock() * 1000)))
        return parse_account_identity(await self._read(ACCOUNT_IDENTITY_URL, parameters), self._context)

    async def _read(self, endpoint, parameters):
        if endpoint not in (PAY_HISTORY_URL, ACCOUNT_IDENTITY_URL):
            raise PersonalPayError("invalid_endpoint")
        query = urlencode(parameters)
        signature = hmac_signature(self.config.api_secret, query)
        transport = self._transport if self._transport is not None else httpx.AsyncHTTPTransport(retries=0)
        try:
            async with httpx.AsyncClient(transport=transport, timeout=httpx.Timeout(10, connect=5),
                                         follow_redirects=False, trust_env=False) as client:
                async with client.stream("GET", endpoint + "?" + query + "&signature=" + signature,
                                         headers={"X-MBX-APIKEY": self.config.api_key}) as response:
                    content = bytearray()
                    async for chunk in response.aiter_bytes():
                        if len(content) + len(chunk) > MAX_RESPONSE_BYTES:
                            raise PersonalPayError("response_too_large", connected=True)
                        content.extend(chunk)
                    try:
                        payload = json.loads(content, parse_float=Decimal)
                    except (ValueError, UnicodeError):
                        payload = None
                    if (response.status_code != 200 or not isinstance(payload, dict)
                            or ("code" in payload and payload["code"] not in ("000000", 0))):
                        raise _api_error(response.status_code, payload, response.headers.get("Retry-After"))
                    return payload
        except httpx.HTTPError:
            raise PersonalPayError("connection") from None


@dataclass(frozen=True)
class PersonalPayUsage:
    transaction_id: str = field(repr=False)
    claim_owners: frozenset[tuple[int, str]] = field(repr=False)
    already_used: bool
    bound_terms: SettlementTerms | None = field(default=None, repr=False)

    @classmethod
    def read(cls, connection, transaction_id):
        """Solo SELECT sobre las tablas actuales; usar una instantánea del servidor."""
        with closing(connection.execute("SELECT user_id,attempt_id FROM payment_claims WHERE client_reference=?",
                                        (transaction_id,))) as cursor:
            owners = frozenset((row[0], row[1]) for row in cursor.fetchall())
        with closing(connection.execute("SELECT 1 FROM payment_receipts WHERE method='binance_pay' AND transaction_key=? LIMIT 1",
                                        (transaction_id,))) as cursor:
            used = cursor.fetchone() is not None
        terms = None
        if len(owners) == 1:
            owner, reference = next(iter(owners))
            with closing(connection.execute("SELECT b.method,b.reference,b.asset,b.network,b.recipient,b.token_contract,b.amount_units,b.decimals "
                                            "FROM payment_bindings b JOIN payment_attempts p ON p.id=b.attempt_id "
                                            "WHERE p.id=? AND p.user_id=?", (reference, owner))) as cursor:
                row = cursor.fetchone()
            if row:
                terms = SettlementTerms(*row[:6], int(row[6]), row[7])
        return cls(transaction_id, owners, used, terms)


@dataclass(frozen=True)
class PersonalPayAssessment:
    basic_checks_passed: bool
    reason: str

    @property
    def can_confirm(self):
        # No se puede habilitar mediante configuración, un status inventado o el ID del cliente.
        return False


@dataclass(frozen=True)
class PersonalPayReviewPlan:
    reason: str
    basic_checks_passed: bool = False
    existing_purchase_job: bool = False

    @property
    def can_confirm(self):
        return False

    @property
    def can_enqueue(self):
        return False


def _check_trade_fields(trade, amount, asset, recipient, created_at, now, expires_at=None, *, recipient_by_context=False):
    """Mismo cotejo Decimal/temporal para el verificador y la interfaz desacoplada."""
    if trade.order_type not in PAYMENT_TYPES:
        raise EvidenceRejected("unsupported_transfer_type")
    if not isinstance(trade.amount, Decimal) or not trade.amount.is_finite() or trade.amount <= 0:
        raise EvidenceRejected("not_incoming")
    if ((trade.recipient_uid != recipient and not (trade.recipient_uid is None and recipient_by_context))
            or trade.payer_uid == recipient):
        raise EvidenceRejected("recipient_or_direction_mismatch")
    if trade.asset != asset:
        raise EvidenceRejected("asset_mismatch")
    if trade.amount != amount:
        raise EvidenceRejected("amount_mismatch")
    if (type(trade.timestamp_ms) is not int or trade.timestamp_ms < created_at * 1000
            or (expires_at is not None and trade.timestamp_ms >= expires_at * 1000)
            or trade.timestamp_ms > int(now * 1000)):
        raise EvidenceRejected("transaction_outside_attempt")


def personal_candidate_hash(trade, scope):
    """Huella estable de campos documentados, tras autenticar historial/propietario.

    No es firma Binance ni prueba de identidad del comprador o estado definitivo.
    """
    with localcontext() as context:
        context.prec = 60
        amount = format(trade.amount.normalize(), 'f')
    fields = (scope, trade.transaction_id, trade.timestamp_ms, amount, trade.asset,
              trade.order_type, trade.recipient_uid, trade.payer_uid, trade.recipient_field_state)
    return hashlib.sha256(json.dumps(fields, separators=(',', ':'), ensure_ascii=True).encode('ascii')).hexdigest()


class PersonalPayHistoryVerifier:
    method = "binance_pay"

    def __init__(self, account_uid, *, clock=time.time):
        self.account_uid, self.clock = account_uid, clock

    def assess(self, attempt, terms, transaction_id, history, usage, *, identity=None):
        """Compara evidencia de lectura; nunca confirma, reserva, acredita ni compra."""
        if not isinstance(self.account_uid, str) or not re.fullmatch(r"[1-9][0-9]{0,31}", self.account_uid):
            raise EvidenceRejected("personal_account_not_configured")
        if (not isinstance(terms, SettlementTerms) or attempt.method != self.method or terms.method != self.method
                or terms.reference != attempt.id or terms.network != "binance_pay" or terms.token_contract
                or terms.recipient != self.account_uid):
            raise EvidenceRejected("binding_mismatch")
        now = self.clock()
        if attempt.status not in ("pending", "verifying") or not attempt.created_at <= now < attempt.expires_at:
            raise EvidenceRejected("attempt_unavailable")
        if (not isinstance(transaction_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", transaction_id)
                or not isinstance(usage, PersonalPayUsage) or usage.transaction_id != transaction_id
                or usage.claim_owners != frozenset(((attempt.user_id, attempt.id),))):
            raise EvidenceRejected("claim_missing_or_ambiguous")
        if usage.already_used is not False:
            raise EvidenceRejected("duplicate_transaction")
        if usage.bound_terms != terms:
            raise EvidenceRejected("unbound_settlement_terms")
        if not isinstance(history, PersonalPayHistory):
            raise EvidenceRejected("history_unavailable")
        if history.incomplete_records or history.potentially_truncated:
            raise EvidenceRejected("history_incomplete_or_truncated")
        if identity is not None:
            identity_state = _identity_state(history, self.account_uid, identity)
            if identity_state != "matched":
                raise EvidenceRejected("authenticated_account_not_matched")
        matches = [trade for trade in history.trades if trade.transaction_id == transaction_id]
        if not matches:
            return PersonalPayAssessment(False, "not_found_in_query_window")
        if len(matches) != 1:
            raise EvidenceRejected("ambiguous_transaction")
        trade = matches[0]
        with localcontext() as context:
            context.prec = 100
            expected = Decimal(terms.amount_units).scaleb(-terms.decimals)
        _check_trade_fields(trade, expected, terms.asset, self.account_uid, attempt.created_at, now, attempt.expires_at)
        return PersonalPayAssessment(True, "missing_final_status_and_order_reference")

    def plan(self, connection, user_id, attempt_id, history, *, identity=None):
        """Puente de lectura con intentos/trabajos actuales; no liquida ni encola.

        La conexión debe pertenecer al servidor y mantener una misma instantánea.
        No usar PaymentAttempts.get(): puede caducar intentos y escribir auditoría.
        """
        from .payments import _attempt
        if not connection.in_transaction:
            raise EvidenceRejected("review_snapshot_required")
        if (type(user_id) is not int or not 0 < user_id < 2**63 or not isinstance(attempt_id, str)
                or not re.fullmatch(r"[a-f0-9]{32}", attempt_id)):
            raise EvidenceRejected("invalid_review_scope")
        with closing(connection.execute("SELECT * FROM payment_attempts WHERE id=? AND user_id=?",
                                        (attempt_id, user_id))) as cursor:
            row = cursor.fetchone()
            attempt = _attempt(dict(zip((column[0] for column in cursor.description), row))) if row else None
        if attempt is None:
            raise EvidenceRejected("attempt_not_owned")
        with closing(connection.execute("SELECT 1 FROM purchase_jobs WHERE attempt_id=? AND user_id=?",
                                        (attempt_id, user_id))) as cursor:
            existing_job = cursor.fetchone() is not None
        if existing_job:
            return PersonalPayReviewPlan("purchase_job_already_exists", existing_purchase_job=True)
        with closing(connection.execute("SELECT client_reference FROM payment_claims WHERE attempt_id=? AND user_id=?",
                                        (attempt_id, user_id))) as cursor:
            claim = cursor.fetchone()
        if claim is None:
            return PersonalPayReviewPlan("claim_missing")
        usage = PersonalPayUsage.read(connection, claim[0])
        if usage.claim_owners != frozenset(((user_id, attempt_id),)):
            return PersonalPayReviewPlan("claim_missing_or_ambiguous")
        if usage.bound_terms is None:
            return PersonalPayReviewPlan("unbound_settlement_terms")
        try:
            assessment = self.assess(attempt, usage.bound_terms, claim[0], history, usage, identity=identity)
        except EvidenceRejected as error:
            return PersonalPayReviewPlan(str(error))
        return PersonalPayReviewPlan(assessment.reason, assessment.basic_checks_passed)

    async def verify(self, attempt, terms=None, *, notification=None):
        # Compatible con la interfaz existente; deliberadamente incapaz de liquidar.
        raise FinancialOperationsDisabled("Historial personal: confirmación comercial desactivada.")


@dataclass(frozen=True)
class PersonalPayDiagnostic:
    connected: bool = False
    access: bool = False
    incoming: str = "SIN DATOS"
    fields: str = "INSUFICIENTES"
    observations: str = "Diagnóstico desactivado. Usa --run para una consulta de solo lectura."
    case: str = ""

    def render(self):
        return "\n".join(("CONEXIÓN: " + ("OK" if self.connected else "ERROR"),
                          "ACCESO AL HISTORIAL PAY: " + ("SÍ" if self.access else "NO"),
                          "TRANSFERENCIAS ENTRANTES IDENTIFICABLES: " + self.incoming,
                          "CAMPOS PARA CONCILIACIÓN: " + self.fields,
                          "OBSERVACIONES: " + ("CASO " + self.case + ": " if self.case else "") + self.observations))


def _identity_state(history, account_uid, identity):
    if identity is None:
        return "not_checked"
    if (not isinstance(identity, PersonalPayAccountIdentity) or history.authenticated_context is None
            or identity.authenticated_context is not history.authenticated_context
            or not isinstance(identity.uid, str) or not re.fullmatch(r"[1-9][0-9]{0,31}", identity.uid)):
        return "unverifiable"
    if not account_uid:
        return "expected_uid_missing"
    return "matched" if identity.uid == account_uid else "mismatch"


def _recipient_notes(trades):
    states = {trade.recipient_field_state for trade in trades if trade.recipient_uid is None}
    notes = {
        "receiver_info_missing": "receiverInfo ausente.",
        "receiver_info_invalid": "receiverInfo tiene formato no admitido.",
        "pay_id_only": "Solo hay accountId (Pay ID); no equivale al UID.",
        "uid_missing": "receiverInfo no incluye binanceId.",
        "uid_unusable": "binanceId está presente con formato no documentado; no se utiliza.",
        "unknown": "No hay un campo de UID receptor utilizable.",
    }
    return " ".join(text for state, text in notes.items() if state in states)


def diagnose_history(history, account_uid, *, identity=None, identity_error=None):
    incoming = "SÍ" if history.incoming_count else ("SIN DATOS" if not history.record_count or history.unknown_directions else "NO")
    identity_state = _identity_state(history, account_uid, identity)
    if identity_error is not None:
        failure = diagnose_error(identity_error)
        return PersonalPayDiagnostic(True, True, incoming, case="E",
                                     observations="Historial Pay accesible; consulta de identidad fallida. " + failure.observations)
    supported = [trade for trade in history.trades if trade.amount > 0 and trade.order_type in PAYMENT_TYPES]
    if identity_state in ("mismatch", "unverifiable"):
        case, observation = "D", "La identidad de la cuenta no coincide o procede de otro contexto. No se acepta la operación."
    elif history.record_count == 0:
        case, observation = "C", "Historial vacío; no hay registros para demostrar un receptor. No demuestra verificación completa."
    elif history.incomplete_records:
        case, observation = "D", "Registros incompletos; no permiten verificar de forma inequívoca una transacción."
    elif history.potentially_truncated:
        case, observation = "D", "La consulta puede estar truncada; no representa todo el historial."
    elif len({trade.transaction_id for trade in history.trades}) != len(history.trades):
        case, observation = "D", "Identificadores repetidos; registro ambiguo."
    elif not supported:
        case = "D"
        observation = ("Hay ingresos de tipos distintos de C2C/PAY; no son pagos admitidos."
                       if history.incoming_count else "No hay ingresos entre los registros evaluados; no existe pago entrante válido para cotejar.")
    else:
        explicit = [trade for trade in supported if trade.recipient_uid is not None]
        matched = [trade for trade in explicit if trade.recipient_uid == account_uid and trade.payer_uid != account_uid]
        if explicit and not account_uid:
            case, observation = "C", "Existe UID receptor por campo oficial, pero falta el UID esperado para contrastarlo."
        elif matched and history.authenticated_context is None:
            case, observation = "C", "Campos de receptor presentes, pero falta un contexto autenticado verificable del historial."
        elif matched:
            case, observation = "A", "Receptor demostrado por receiverInfo.binanceId coincidente con el UID configurado."
        elif explicit:
            case = "D"
            observation = ("UID receptor distinto de la cuenta configurada; no se acepta como pago."
                           if not any(trade.recipient_uid == account_uid for trade in explicit)
                           else "UID pagador y receptor coinciden: posibles autopagos, no pagos admitidos.")
        else:
            case = "B" if history.authenticated_context is not None else "C"
            observation = ("Ingreso observado en el historial autenticado; receptor no demostrado de forma independiente."
                           if case == "B" else "Falta información del receptor y no hay contexto autenticado verificable del historial.")
            observation += " " + _recipient_notes(supported)
    identity_notes = {
        "not_checked": "Cuenta consultada: identidad no contrastada por endpoint adicional.",
        "matched": "Cuenta consultada: identidad autenticada y coincidente con el UID configurado.",
        "expected_uid_missing": "Cuenta consultada: identidad obtenida sin UID esperado para contrastar.",
        "mismatch": "Cuenta consultada: UID distinto del configurado.",
        "unverifiable": "Identidad no verificable en el mismo contexto autenticado.",
    }
    observation += " " + identity_notes[identity_state] + " Confirmación comercial bloqueada: faltan estado final y asociación autenticada al comprador/pedido."
    return PersonalPayDiagnostic(True, True, incoming, observations=observation, case=case)


def diagnose_error(error):
    observations = {
        "missing_credentials": "Faltan credenciales personales en el entorno local.",
        "invalid_credentials": "Formato de credenciales no admitido; solo se preparó autenticación HMAC.",
        "invalid_account_uid": "BINANCE_PERSONAL_ACCOUNT_UID debe ser el UID numérico, no el Pay ID.",
        "authentication": "La API rechazó la autenticación. Revisar la clave local sin compartirla.",
        "key_ip_permissions": "Binance no distingue aquí entre clave, IP y permisos. Revisar USER_DATA y acceso de lectura.",
        "permissions": "Acceso no autorizado. Revisar permisos de lectura; no habilitar trading, retiros ni transferencias.",
        "ip_or_waf": "Acceso bloqueado; revisar IP autorizada o restricciones WAF. No se reintenta.",
        "region": "Acceso restringido por región o elegibilidad. No se intenta eludir la restricción.",
        "clock": "Timestamp rechazado. Sincronizar el reloj local; no se realiza otra consulta.",
        "signature": "Firma rechazada. Revisar el tipo de clave HMAC y el secreto local.",
        "connection": "No se pudo completar la conexión HTTPS; no se reintenta automáticamente.",
        "rate_limit": "Límite de consultas alcanzado. Detener consultas y respetar Retry-After.",
        "invalid_response": "Respuesta incompleta o incompatible; no se considera evidencia suficiente.",
        "response_too_large": "Respuesta fuera del límite de tamaño; lectura interrumpida sin guardar datos.",
        "diagnostic_disabled": "Diagnóstico desactivado. Usa --run para una consulta de solo lectura.",
        "already_queried": "Ya se realizó la única consulta permitida en esta instancia.",
        "identity_unavailable": "La respuesta oficial no proporciona un UID de cuenta utilizable; no se inventa ni se deriva del Pay ID.",
    }
    observation = observations.get(error.code, "La API no devolvió un historial utilizable; no se confirma ningún pago.")
    if error.code == "rate_limit" and error.retry_after is not None:
        observation += f" Esperar al menos {error.retry_after} segundos."
    return PersonalPayDiagnostic(connected=error.connected, observations=observation,
                                 case="" if error.code == "diagnostic_disabled" else "E")


class PersonalPayMatchStatus(str, Enum):
    MATCH_VERIFICABLE = "MATCH_VERIFICABLE"
    NO_COINCIDE = "NO_COINCIDE"
    AMBIGUO = "AMBIGUO"
    INFORMACION_INSUFICIENTE = "INFORMACION_INSUFICIENTE"
    YA_UTILIZADO = "YA_UTILIZADO"
    ERROR_API = "ERROR_API"


class IdentifierRelation(str, Enum):
    DEMOSTRADA = "DEMOSTRADA"
    NO_DEMOSTRADA = "NO_DEMOSTRADA"
    CONTRADICHA = "CONTRADICHA"


@dataclass(frozen=True)
class PersonalPayIdComparison:
    relation: IdentifierRelation = IdentifierRelation.NO_DEMOSTRADA
    literal_match: bool | None = None
    reason: str = "official_equivalence_not_documented"
    ambiguous: bool = False


def _valid_reference(value):
    return isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,128}", value) is not None


def compare_personal_pay_ids(buyer_order_id, history, *, historical_transaction_id=None):
    """Igualdad literal observada; no demuestra equivalencia semántica entre tipos.

    historical_transaction_id selecciona una operación ya conocida por el operador.
    CONTRADICHA se limita a la igualdad literal de ese par, no a todas las operaciones.
    """
    if not _valid_reference(buyer_order_id) or (historical_transaction_id is not None and not _valid_reference(historical_transaction_id)):
        return PersonalPayIdComparison(reason="invalid_identifier")
    if not isinstance(history, PersonalPayHistory) or history.authenticated_context is None:
        return PersonalPayIdComparison(reason="authenticated_history_missing")
    if any(not isinstance(trade, PersonalPayTrade) for trade in history.trades):
        return PersonalPayIdComparison(reason="invalid_history_record")
    if history.incomplete_records or history.potentially_truncated:
        return PersonalPayIdComparison(reason="history_incomplete_or_truncated")
    reference = buyer_order_id if historical_transaction_id is None else historical_transaction_id
    matches = [trade for trade in history.trades if trade.transaction_id == reference]
    if len(matches) > 1:
        return PersonalPayIdComparison(reason="ambiguous_transaction", ambiguous=True)
    if not matches:
        return PersonalPayIdComparison(literal_match=False, reason="identifier_not_observed_in_window")
    if buyer_order_id != matches[0].transaction_id:
        return PersonalPayIdComparison(IdentifierRelation.CONTRADICHA, False, "selected_literal_pair_differs")
    # No hay contrato oficial que convierta este resultado en equivalencia Order ID/transactionId.
    return PersonalPayIdComparison(literal_match=True, reason="literal_equality_observed_not_semantic_proof")


@dataclass(frozen=True)
class PersonalPayMatchResult:
    status: PersonalPayMatchStatus
    reason: str
    literal_match: bool | None = None
    blockers: tuple[str, ...] = ()

    @property
    def can_confirm(self):
        return False

    @property
    def can_enqueue(self):
        return False


def check_personal_pay_reference(buyer_reference, expected_amount, expected_currency, order_id, buyer_id,
                                 attempt_created_at, *, history=None, account_uid="", identity=None,
                                 attempt=None, usage=None, identifier_kind="receipt_order_id", api_error=None, now=None):
    """Cotejo independiente, sin IO ni aprobación. order_id es payment_attempts.id.

    Los seis argumentos describen la expectativa; history/identity y la instantánea
    attempt/usage deben venir del servidor. No se construyen pedidos ni se reservan IDs.
    MATCH_VERIFICABLE queda reservado: el contrato personal actual carece de las
    pruebas finales y de comprador/pedido necesarias para emitirlo legítimamente.
    """
    status = PersonalPayMatchStatus
    if api_error is not None:
        return PersonalPayMatchResult(status.ERROR_API, "official_read_failed")
    if (not _valid_reference(buyer_reference) or not _valid_reference(order_id)
            or type(buyer_id) is not int or not 0 < buyer_id < 2**63
            or type(attempt_created_at) is not int or attempt_created_at <= 0
            or not isinstance(expected_amount, Decimal) or not expected_amount.is_finite() or expected_amount <= 0
            or not isinstance(expected_currency, str) or not re.fullmatch(r"[A-Z0-9]{1,12}", expected_currency)):
        return PersonalPayMatchResult(status.NO_COINCIDE, "invalid_expected_values")
    if identifier_kind not in ("receipt_order_id", "api_transaction_id"):
        return PersonalPayMatchResult(status.NO_COINCIDE, "different_identifier_namespace")
    if usage is not None and (not isinstance(usage, PersonalPayUsage)
                              or not isinstance(usage.claim_owners, frozenset) or type(usage.already_used) is not bool):
        return PersonalPayMatchResult(status.INFORMACION_INSUFICIENTE, "invalid_server_usage_context")
    if isinstance(usage, PersonalPayUsage) and usage.transaction_id == buyer_reference:
        if usage.already_used:
            return PersonalPayMatchResult(status.YA_UTILIZADO, "duplicate_transaction")
        if len(usage.claim_owners) > 1:
            return PersonalPayMatchResult(status.AMBIGUO, "claim_missing_or_ambiguous")
    comparison = compare_personal_pay_ids(buyer_reference, history)
    if comparison.ambiguous:
        return PersonalPayMatchResult(status.AMBIGUO, comparison.reason)
    if not comparison.literal_match:
        negative = status.NO_COINCIDE if (identifier_kind == "api_transaction_id"
                                         and comparison.reason == "identifier_not_observed_in_window") else status.INFORMACION_INSUFICIENTE
        return PersonalPayMatchResult(negative, comparison.reason, comparison.literal_match)
    trade = next(trade for trade in history.trades if trade.transaction_id == buyer_reference)
    if trade.recipient_uid is None or not isinstance(account_uid, str) or not re.fullmatch(r"[1-9][0-9]{0,31}", account_uid):
        return PersonalPayMatchResult(status.INFORMACION_INSUFICIENTE, "recipient_not_independently_demonstrated", True)
    current = time.time() if now is None else now
    if type(current) not in (int, float) or not 0 < current < 2**53 or not math.isfinite(current):
        return PersonalPayMatchResult(status.INFORMACION_INSUFICIENTE, "invalid_review_time", True)
    try:
        _check_trade_fields(trade, expected_amount, expected_currency, account_uid, attempt_created_at, current)
    except EvidenceRejected as error:
        return PersonalPayMatchResult(status.NO_COINCIDE, str(error), True)
    identity_state = _identity_state(history, account_uid, identity)
    if identity_state != "matched":
        outcome = status.NO_COINCIDE if identity_state == "mismatch" else status.INFORMACION_INSUFICIENTE
        return PersonalPayMatchResult(outcome, "authenticated_account_not_matched", True)
    from .payments import PaymentAttempt
    if (not isinstance(attempt, PaymentAttempt) or not isinstance(usage, PersonalPayUsage)
            or not isinstance(usage.bound_terms, SettlementTerms)):
        return PersonalPayMatchResult(status.INFORMACION_INSUFICIENTE, "server_order_context_missing", True)
    if attempt.method != "binance_pay" or attempt.purpose != "checkout":
        return PersonalPayMatchResult(status.NO_COINCIDE, "not_a_binance_checkout_attempt", True)
    if (attempt.id != order_id or attempt.user_id != buyer_id or attempt.created_at != attempt_created_at
            or usage.transaction_id != buyer_reference):
        return PersonalPayMatchResult(status.NO_COINCIDE, "order_or_buyer_context_mismatch", True)
    with localcontext() as context:
        context.prec = 100
        bound_amount = Decimal(usage.bound_terms.amount_units).scaleb(-usage.bound_terms.decimals)
    if bound_amount != expected_amount or usage.bound_terms.asset != expected_currency:
        return PersonalPayMatchResult(status.NO_COINCIDE, "settlement_expectation_mismatch", True)
    if usage.claim_owners != frozenset(((buyer_id, order_id),)):
        return PersonalPayMatchResult(status.INFORMACION_INSUFICIENTE, "server_claim_not_bound", True)
    try:
        PersonalPayHistoryVerifier(account_uid, clock=lambda: current).assess(
            attempt, usage.bound_terms, buyer_reference, history, usage, identity=identity)
    except EvidenceRejected as error:
        outcomes = {"duplicate_transaction": status.YA_UTILIZADO, "ambiguous_transaction": status.AMBIGUO,
                    "claim_missing_or_ambiguous": status.AMBIGUO, "attempt_unavailable": status.NO_COINCIDE,
                    "binding_mismatch": status.NO_COINCIDE, "transaction_outside_attempt": status.NO_COINCIDE}
        return PersonalPayMatchResult(outcomes.get(str(error), status.INFORMACION_INSUFICIENTE), str(error), True)
    blockers = ("final_status_not_documented", "authenticated_buyer_order_binding_missing")
    if identifier_kind == "receipt_order_id":
        blockers = ("receipt_order_id_equivalence_not_documented",) + blockers
    return PersonalPayMatchResult(status.INFORMACION_INSUFICIENTE, "official_commercial_evidence_missing", True, blockers)


@dataclass(frozen=True)
class PersonalPayIdDiagnostic:
    comparison: PersonalPayIdComparison
    synthetic: bool = False
    status: PersonalPayMatchStatus = PersonalPayMatchStatus.INFORMACION_INSUFICIENTE
    observations: str = ""

    def render(self):
        literal = "SIN DATOS" if self.comparison.literal_match is None else ("SÍ" if self.comparison.literal_match else "NO")
        return "\n".join(("MODO: " + ("SINTÉTICO SIN RED" if self.synthetic else "HISTÓRICO SOLO LECTURA"),
                          "EQUIVALENCIA ORDER ID / transactionId (SOLO ESTE PAR): " + self.comparison.relation.value,
                          "COINCIDENCIA LITERAL OBSERVADA: " + literal,
                          "RESULTADO: " + self.status.value,
                          "OBSERVACIONES: " + self.observations))


@dataclass(frozen=True)
class PersonalPayPrecisionDiagnostic:
    incoming_usdt_records: int = 0
    observed_decimal_places: int = 0
    complete: bool = False
    represented_decimal_places: int = 0
    above_two_count: int = 0
    six_places_count: int = 0
    at_least_six_count: int = 0
    represented_six_or_more_count: int = 0
    significant_distribution: tuple[int, ...] = (0,) * 9
    incomplete_records: int = 0
    history_error: bool = False
    failure_note: str = ''

    @property
    def can_confirm(self):
        return False

    @property
    def can_enqueue(self):
        return False

    def render(self):
        observed = str(self.observed_decimal_places)+' decimales significativos' if self.incoming_usdt_records else 'SIN DATOS'
        distribution = ', '.join(str(places)+':'+str(count) for places, count in enumerate(self.significant_distribution))
        return '\n'.join((
                          'PRECISIÓN DE ENTRADA COMPROBADA: seis decimales en pantalla, según evidencia visual comunicada por el propietario.',
                          'PRECISIÓN DE TRANSFERENCIA COMPLETADA: NO COMPROBADA; conservación respecto al envío NO DEMOSTRADA.',
                          'LECTURA DEL HISTORIAL: '+('ERROR' if self.history_error else 'OK'),
                          'PRECISIÓN DOCUMENTADA DEL HISTORIAL: HASTA 8 DECIMALES',
                          'INGRESOS USDT EVALUABLES: '+str(self.incoming_usdt_records),
                          'PRECISIÓN OBSERVADA EN HISTORIAL: '+observed,
                          'MÁXIMO DE DECIMALES EN LA REPRESENTACIÓN RECIBIDA: '+str(self.represented_decimal_places),
                          'INGRESOS CON MÁS DE DOS DECIMALES SIGNIFICATIVOS: '+str(self.above_two_count),
                          'INGRESOS CON EXACTAMENTE SEIS DECIMALES SIGNIFICATIVOS: '+str(self.six_places_count),
                          'INGRESOS CON SEIS O MÁS DECIMALES SIGNIFICATIVOS: '+str(self.at_least_six_count),
                          'INGRESOS CON SEIS A OCHO DECIMALES REPRESENTADOS: '+str(self.represented_six_or_more_count),
                          'DISTRIBUCIÓN OBSERVADA (decimales:cantidad): '+distribution,
                          'PARSEO LOCAL EXACTO SIN FLOAT NI REDONDEO: '+('SÍ, en registros válidos' if self.incoming_usdt_records else 'SIN DATOS'),
                          'REDONDEO PREVIO EN BINANCE: NO DETERMINABLE SOLO CON EL HISTORIAL.',
                          'REGISTROS INCOMPLETOS: '+str(self.incomplete_records),
                          'HISTORIAL COMPLETO EN LA VENTANA: '+('SÍ' if self.complete else 'NO'),
                          'ATRIBUCIÓN DEL PAGO AL PEDIDO: PENDIENTE',
                          'ACTIVACIÓN COMERCIAL: BLOQUEADA. No se confirma ningún pago.'
                          + (' '+self.failure_note if self.failure_note else '')))


def diagnose_pay_precision(history):
    """Agregados sin importes/identificadores; no prueba transferencia ni atribución.

    La evidencia de entrada del proyecto procede del propietario, no del historial.
    Contar dígitos del Decimal evita redondear incluso con contextos reducidos.
    """
    if history.authenticated_context is None:
        raise PersonalPayError('unauthenticated_history')
    trades = [trade for trade in history.trades if trade.amount > 0 and trade.asset == 'USDT' and trade.order_type in PAYMENT_TYPES]
    significant_counts = [0] * 9
    represented_max, represented_six = 0, 0
    for trade in trades:
        value = trade.amount.as_tuple()
        represented = max(0, -value.exponent)
        trailing = 0
        for digit in reversed(value.digits):
            if digit != 0 or trailing >= represented:
                break
            trailing += 1
        significant = represented - trailing
        significant_counts[significant] += 1
        represented_max = max(represented_max, represented)
        represented_six += represented >= 6
    places = max((index for index, count in enumerate(significant_counts) if count), default=0)
    return PersonalPayPrecisionDiagnostic(len(trades), places, not history.incomplete_records and not history.potentially_truncated,
        represented_decimal_places=represented_max, above_two_count=sum(significant_counts[3:]),
        six_places_count=significant_counts[6], at_least_six_count=sum(significant_counts[6:]),
        represented_six_or_more_count=represented_six, significant_distribution=tuple(significant_counts),
        incomplete_records=history.incomplete_records)
