"""Transporte oficial operativo, desactivado por defecto y separado del DEMO.

No importa el bot, crea bases, carga .env ni habilita movimientos contables.
Reutiliza límites, Decimal, parseo y saneamiento del cliente existente.
"""

import asyncio
from dataclasses import dataclass, field
import hashlib
import re

import httpx

from .nowpayments import NowPaymentsConfig, NowPaymentsError, PaymentCreationClient, decimal_value
from .wallet import FinancialOperationsDisabled


@dataclass(frozen=True)
class LiveGatewayOptions:
    api_key: str = field(default='', repr=False)
    polling_enabled: bool = False
    creation_enabled: bool = False
    poll_seconds: int = 60
    settlement_enabled: bool = False
    channel_approved: bool = False

    def __post_init__(self):
        if any(type(flag) is not bool for flag in (self.polling_enabled,self.creation_enabled,self.settlement_enabled,self.channel_approved)):
            raise ValueError('invalid_gateway_flag')
        if type(self.poll_seconds) is not int or not 60 <= self.poll_seconds <= 3600:
            raise ValueError('invalid_poll_interval')
        if self.creation_enabled and not self.polling_enabled:
            raise ValueError('creation_requires_status_recovery')
        if self.settlement_enabled and not (self.polling_enabled and self.channel_approved):
            raise ValueError('settlement_requires_polling_and_approved_channel')

    @classmethod
    def from_environment(cls, environment):
        def flag(name):
            value = environment.get(name, 'false').strip().lower()
            if value not in ('true', 'false'):
                raise ValueError('invalid_gateway_flag')
            return value == 'true'
        polling = flag('JV_NOWPAYMENTS_POLLING_ENABLED')
        creating = flag('JV_NOWPAYMENTS_CREATION_ENABLED')
        interval = environment.get('JV_NOWPAYMENTS_POLL_SECONDS', '60')
        if not isinstance(interval, str) or not re.fullmatch(r'[0-9]{2,4}', interval):
            raise ValueError('invalid_poll_interval')
        return cls(environment.get('NOWPAYMENTS_API_KEY', '') if polling or creating else '',
                   polling, creating, int(interval),flag('JV_NOWPAYMENTS_SETTLEMENT_ENABLED'),
                   flag('JV_NOWPAYMENTS_CHANNEL_APPROVED'))


class LiveNowPaymentsClient(PaymentCreationClient):
    """HTTP real solo tras opt-in explícito. Sin payout/auth/invoice ni IPN URL.

    testing=True solo acepta MockTransport y etiqueta el origen como test. Ese
    origen debe coincidir con el scope persistente del worker, nunca live.
    """

    def __init__(self, options=None, *, testing=False, transport=None, sleep=asyncio.sleep):
        self.options = options or LiveGatewayOptions()
        if type(testing) is not bool:
            raise ValueError('invalid_testing_flag')
        self.testing = testing
        # No se relajan los flags de NowPaymentsConfig ni authorize() del DEMO.
        # Esta clase gobierna exclusivamente su propio transporte read/create.
        super().__init__(NowPaymentsConfig(api_key=self.options.api_key),
                         transport=transport, simulation=False, sleep=sleep)

    @property
    def origin(self):
        return 'test' if self.testing else 'live'

    @property
    def account_fingerprint(self):
        return hashlib.sha256(self.options.api_key.encode()).hexdigest()

    def authorize(self):
        if not self.options.polling_enabled:
            raise FinancialOperationsDisabled('NOWPayments real desactivado.')
        if self.testing:
            if not isinstance(self.transport, httpx.MockTransport):
                raise FinancialOperationsDisabled('Pruebas requieren HTTP en memoria.')
        elif self.transport is not None:
            raise FinancialOperationsDisabled('Transporte inyectado no permitido en modo live.')
        if not isinstance(self.options.api_key, str) or not re.fullmatch(r'[\x21-\x7e]{8,512}', self.options.api_key):
            raise NowPaymentsError('missing_or_invalid_api_key')

    async def _request(self, method, path, *, params=None, payload=None):
        if method == 'POST' and not self.options.creation_enabled:
            raise FinancialOperationsDisabled('Creación real de pagos desactivada.')
        if method == 'POST' and path == '/payment' and payload is not None:
            # El contrato oficial exige un número JSON. canonical_json conserva
            # Decimal sin pasar por float; el cliente DEMO histórico no cambia.
            payload = dict(payload, price_amount=decimal_value(payload.get('price_amount')))
        return await super()._request(method, path, params=params, payload=payload)
