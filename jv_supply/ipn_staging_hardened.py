"""Controles de admisión del ensayo; NO constituyen aislamiento Windows.

Reutiliza receptor, firma y persistencia existentes. Sin worker financiero,
cliente externo, migración nueva o registro en el arranque del bot.
"""

import asyncio
from collections import deque
from contextlib import AbstractContextManager
from dataclasses import dataclass
import secrets
import threading
import time

from .ipn_local_staging import LocalStaging, fixture_payload
from .ipn_server import ReceiverApplication, ReceiverInbox, ReceiverSettings
from .nowpayments import IPN_PATH, IpnVerifier, NowPaymentsConfig, NowPaymentsError


@dataclass(frozen=True)
class StagingLimits:
    body_bytes: int = 4096
    session_seconds: int = 900
    total_requests: int = 120
    requests_per_minute: int = 20
    burst: int = 5
    distinct_events: int = 1

    def __post_init__(self):
        bounds = ((self.body_bytes, 1, 4096), (self.session_seconds, 1, 900),
                  (self.total_requests, 1, 120), (self.requests_per_minute, 1, 20),
                  (self.burst, 1, 5), (self.distinct_events, 1, 1))
        if any(type(value) is not int or not low <= value <= high for value, low, high in bounds):
            raise ValueError('staging_limits_invalid')


class Admission:
    def __init__(self, limits, clock=time.monotonic):
        self.limits, self.clock = limits, clock
        self.started = clock()
        self.total = 0
        self.minute = deque()
        self.second = deque()
        self.lock = threading.Lock()

    def expired(self):
        return self.clock() - self.started >= self.limits.session_seconds

    def admit(self):
        with self.lock:
            now = self.clock()
            if self.expired():
                return 410
            while self.minute and self.minute[0] <= now - 60:
                self.minute.popleft()
            while self.second and self.second[0] <= now - 1:
                self.second.popleft()
            if (self.total >= self.limits.total_requests
                    or len(self.minute) >= self.limits.requests_per_minute
                    or len(self.second) >= self.limits.burst):
                return 429
            self.total += 1
            self.minute.append(now)
            self.second.append(now)
            return None


class BoundedInbox:
    def __init__(self, inbox, admission):
        self.inbox, self.admission = inbox, admission
        self.settings, self.database, self.wake = inbox.settings, inbox.database, inbox.wake
        self._accepted = set()
        self._lock = threading.Lock()

    def ingest(self, body, signature):
        # Validar antes de escribir: ni extras, ni variantes de contexto ni nonce
        # pueden crear filas de revisión/auditoría ilimitadas en este ensayo.
        data, digest = IpnVerifier(self.settings.payments.ipn_secret).verify(body, signature)
        if data != fixture_payload():
            raise NowPaymentsError('staging_fixture_only')
        with self._lock:
            if self.admission.expired():
                raise NowPaymentsError('staging_session_expired')
            if digest not in self._accepted and len(self._accepted) >= self.admission.limits.distinct_events:
                raise NowPaymentsError('staging_event_budget_exhausted')
            result = self.inbox.ingest(body, signature)
            self._accepted.add(digest)
            return result


class BoundedReceiver:
    def __init__(self, inbox):
        self.inbox, self.receiver = inbox, ReceiverApplication(inbox)

    @staticmethod
    async def respond(send, status):
        headers = [(b'content-type', b'text/plain'), (b'cache-control', b'no-store')]
        if status == 429:
            headers.append((b'retry-after', b'60'))
        await send({'type': 'http.response.start', 'status': status, 'headers': headers})
        await send({'type': 'http.response.body', 'body': b'STAGING_NOT_ACCEPTED'})

    async def __call__(self, scope, receive, send):
        if scope.get('type') != 'http':
            return await self.receiver(scope, receive, send)
        status = self.inbox.admission.admit()
        if status:
            return await self.respond(send, status)
        if scope.get('method') == 'POST' and scope.get('path') == IPN_PATH:
            body = bytearray()
            processing = False
            try:
                async with asyncio.timeout(2):
                    while True:
                        message = await receive()
                        if message.get('type') != 'http.request' or not isinstance(message.get('body', b''), bytes):
                            return await self.respond(send, 400)
                        body.extend(message.get('body', b''))
                        if len(body) > self.inbox.admission.limits.body_bytes:
                            return await self.respond(send, 413)
                        if not message.get('more_body', False):
                            break

                    async def cached():
                        return {'type': 'http.request', 'body': bytes(body), 'more_body': False}
                    processing = True
                    return await self.receiver(scope, cached, send)
            except TimeoutError:
                # Un hilo SQLite puede terminar después de cancelarse el await.
                # Nunca fingir rechazo seguro ni ACK ante un commit incierto.
                return await self.respond(send, 503 if processing else 408)
        return await self.receiver(scope, receive, send)


class HardenedStaging(AbstractContextManager):
    """Una sesión nueva y efímera. El lanzador debe imponer el aislamiento OS."""

    def __init__(self, *, limits=None, clock=time.monotonic):
        self.limits, self.clock = limits or StagingLimits(), clock

    def __enter__(self):
        self.runtime = LocalStaging()
        runtime = self.runtime.__enter__()
        try:
            self.database = runtime.database
            self.secret = secrets.token_hex(32)  # Nunca entorno comercial ni salida de terminal.
            self.admission = Admission(self.limits, self.clock)
            settings = ReceiverSettings(self.database.path, NowPaymentsConfig(ipn_secret=self.secret), True)
            self.inbox = BoundedInbox(ReceiverInbox(settings), self.admission)
            self.app = BoundedReceiver(self.inbox)
            return self
        except BaseException:
            self.runtime.__exit__(None, None, None)
            raise

    def __exit__(self, *args):
        self.secret = None
        return self.runtime.__exit__(*args)
