"""Servidor local de ensayo: base propia, fixture fijo y ningún worker financiero.

No se importa desde el bot. No admite ruta SQLite, secretos, host o configuración
comercial por argumentos/entorno. El secreto publicado es deliberadamente ficticio.
"""

import argparse
import importlib
import logging
import os
from pathlib import Path
import socket
import sys
import tempfile
import time

from .ipn_server import (STAGING_FILENAME, ReceiverApplication, ReceiverInbox,
                         ReceiverSettings, initialize_staging)
from .nowpayments import NowPaymentsConfig
from .users import UserRepository


HOST = '127.0.0.1'
PORT = 8765
SYNTHETIC_SECRET = 'synthetic-local-ipn-not-for-production'
ATTEMPT_ID = 'e' * 32
PAYMENT_ID = '87650001'
SYNTHETIC_USER = 900000001
SYNTHETIC_ADDRESS = '0x' + '1' * 40


def fixture_payload():
    """Datos sin valor financiero. Nunca son instrucciones de pago."""
    return {'actually_paid': '0.77', 'network': 'bsc', 'order_id': ATTEMPT_ID,
            'outcome_amount': '0.77', 'outcome_currency': 'usdtbsc',
            'pay_address': SYNTHETIC_ADDRESS, 'pay_amount': '0.77',
            'pay_currency': 'usdtbsc', 'payin_hash': '0x' + '2' * 64,
            'payment_id': PAYMENT_ID, 'payment_status': 'finished',
            'price_amount': '0.77', 'price_currency': 'usd'}


class LocalStaging:
    """Solo admite un TemporaryDirectory nuevo propio; nunca una base existente."""

    def __enter__(self):
        self._temporary = tempfile.TemporaryDirectory(prefix='jv-ipn-local-')
        try:
            self.root = Path(self._temporary.name).resolve()
            project = Path(__file__).resolve().parent.parent
            if (self.root.is_relative_to(project)
                    or not self.root.is_relative_to(Path(tempfile.gettempdir()).resolve())
                    or not self.root.name.startswith('jv-ipn-local-')):
                raise RuntimeError('staging_temp_directory_not_isolated')
            self.database = initialize_staging(self.root / STAGING_FILENAME)
            self._seed_fixture()
            self.settings = ReceiverSettings(self.database.path,
                NowPaymentsConfig(ipn_secret=SYNTHETIC_SECRET), True)
            self.inbox = ReceiverInbox(self.settings)
            self.app = ReceiverApplication(self.inbox)
            return self
        except BaseException:
            self._temporary.cleanup()
            raise

    def _seed_fixture(self):
        # Solo datos sintéticos del ensayo recién creado. No usar reconciliador,
        # clientes HTTP, WalletPayments, proveedores o fixtures del bot comercial.
        now = int(time.time())
        UserRepository(self.database).register(SYNTHETIC_USER, 'STAGING LOCAL SYNTHETIC', None)
        with self.database.connect() as connection:
            connection.execute('BEGIN IMMEDIATE')
            connection.execute(
                'INSERT INTO payment_attempts(id,user_id,method,purpose,context_key,amount_minor,scale,'
                'currency,idempotency_key,created_at,expires_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)',
                (ATTEMPT_ID, SYNTHETIC_USER, 'usdt_bep20', 'checkout', 'local-staging-only',
                 77, 2, 'USD', 'local-staging-only', now, now + 600))
            connection.execute(
                "INSERT INTO nowpayments_requests(attempt_id,state,minimum_units,fees_json,quote_expires_at) "
                "VALUES(?,'creating','0','{}',?)", (ATTEMPT_ID, now + 600))
            connection.execute(
                "UPDATE nowpayments_requests SET state='created',payment_id=?,recipient=?,amount_units=?,"
                "provider_status='waiting' WHERE attempt_id=?",
                (PAYMENT_ID, SYNTHETIC_ADDRESS, '770000000000000000', ATTEMPT_ID))
            connection.execute(
                "INSERT INTO nowpayments_queue(attempt_id,state,next_check) VALUES(?,'pending',?)",
                (ATTEMPT_ID, now))

    def __exit__(self, *unused):
        # Es exclusivamente el temporal que creó este objeto, nunca una ruta CLI.
        self._temporary.cleanup()


class StagingAuditGuard:
    """Defensa adicional del hijo; no sustituye aislamiento de usuario Windows.

    Solo se instala en el CLI, no al importar ni en el proceso de unittest.
    Se permiten conexiones loopback para los mecanismos internos de asyncio.
    """

    def __init__(self, database):
        self.path = database.path.resolve()
        self.root = self.path.parent
        self.uris = {self.path.as_uri() + '?mode=rw', self.path.as_uri() + '?mode=ro'}

    def __call__(self, event, args):
        if event == 'sqlite3.connect':
            value = os.fsdecode(args[0])
            if (value != ':memory:' and value not in self.uris
                    and (value.startswith('file:') or Path(value).resolve() != self.path)):
                raise PermissionError('staging_foreign_sqlite_forbidden')
        elif event == 'open' and isinstance(args[0], (str, bytes, os.PathLike)):
            path = Path(os.fsdecode(args[0]))
            name = path.name.lower()
            if name == '.env' or name.startswith('.env.'):
                raise PermissionError('staging_dotenv_forbidden')
            if ('.sqlite' in name or name.endswith('.db') or '.db-' in name):
                if not path.resolve().is_relative_to(self.root):
                    raise PermissionError('staging_foreign_database_file_forbidden')
        elif event == 'socket.connect':
            address = args[1]
            if not isinstance(address, tuple) or address[0] not in (HOST, '::1'):
                raise PermissionError('staging_external_network_forbidden')
        elif event == 'socket.getaddrinfo':
            if args[0] not in (None, HOST, '::1'):
                raise PermissionError('staging_external_dns_forbidden')
        elif event == 'socket.bind':
            address = args[1]
            if not isinstance(address, tuple) or address[0] not in (HOST, '::1'):
                raise PermissionError('staging_non_loopback_bind_forbidden')


class SafeStagingLog(logging.Handler):
    def emit(self, record):
        # No mensajes, argumentos, cuerpos, firmas ni tracebacks de terceros.
        if record.levelno >= logging.WARNING:
            sys.stderr.write('IPN STAGING: incidencia interna; nivel=' + record.levelname + '\n')


def load_server():
    return importlib.import_module('uvicorn')


def server_config(uvicorn, app):
    return uvicorn.Config(app, host=HOST, port=PORT, workers=1,
        loop='asyncio', http='h11', ws='none', lifespan='on',
        proxy_headers=False, access_log=False, log_config=None,
        log_level='warning', server_header=False, date_header=False,
        limit_concurrency=8, timeout_keep_alive=5, timeout_graceful_shutdown=5)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--check', action='store_true', help='Solo comprobar dependencia; no servidor ni base.')
    options = parser.parse_args(argv)
    try:
        uvicorn = load_server()
    except ImportError:
        print('IPN STAGING: falta el extra ipn-server. No se instaló ningún paquete.')
        return 2
    if options.check:
        print('IPN STAGING: dependencia disponible. No se abrió puerto ni base.')
        return 0
    # Logs de este proceso independiente exclusivamente, no del bot existente.
    logging.getLogger().handlers[:] = [SafeStagingLog()]
    logging.getLogger().setLevel(logging.WARNING)
    for name in ('uvicorn', 'uvicorn.error', 'uvicorn.access'):
        logging.getLogger(name).handlers.clear()
        logging.getLogger(name).propagate = True
    try:
        with LocalStaging() as runtime:
            sys.addaudithook(StagingAuditGuard(runtime.database))
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
                if hasattr(socket, 'SO_EXCLUSIVEADDRUSE'):
                    listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
                listener.bind((HOST, PORT))  # Puerto ocupado: fallar, nunca matar o sustituir procesos.
                listener.listen(32)
                listener.setblocking(False)
                config = server_config(uvicorn, runtime.app)
                print('IPN STAGING: solo ensayo en http://127.0.0.1:8765; Ctrl+C para detener.')
                print('Sin efectos financieros. Ningún túnel iniciado.', flush=True)
                uvicorn.Server(config).run(sockets=[listener])
        return 0
    except KeyboardInterrupt:
        return 0
    except OSError:
        print('IPN STAGING: no se pudo usar el puerto local o el temporal. No se detuvo ningún proceso ajeno.')
        return 2
    except Exception:
        print('IPN STAGING: inicio o ejecución no disponibles; revisar pruebas y dependencias. Sin traceback sensible.')
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
