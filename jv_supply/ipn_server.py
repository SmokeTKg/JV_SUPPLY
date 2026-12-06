"""Receptor ASGI de ensayo persistente, separado de Telegram y sin efectos financieros.

No carga .env ni crea bases al importar. La inicialización se solicita por CLI;
solo admite una base marcada de staging, nunca la SQLite comercial del bot.
"""

import argparse
import asyncio
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
import logging
import os
from pathlib import Path
import sqlite3
import time
import uuid

from .db.database import Database
from .nowpayments import IPN_PATH, NowPaymentsConfig, NowPaymentsError
from .nowpayments_flow import IpnApplication, persist_ipn, prepare_ipn_schema, validate_ipn_schema


STAGING_FILENAME='nowpayments-ipn-staging.sqlite3'
GUARD_SQL="""CREATE TABLE ipn_receiver_guard (
 id INTEGER PRIMARY KEY CHECK(id=1),
 mode TEXT NOT NULL CHECK(mode='staging_only_no_finance'),
 version INTEGER NOT NULL CHECK(version=1)
)"""


def staging_path(value):
    path=Path(value)
    if (not value or not path.is_absolute() or path.name!=STAGING_FILENAME
            or path.resolve()!=path.absolute()):
        raise NowPaymentsError('dedicated_staging_database_required')
    return path


def _readonly(path):
    return sqlite3.connect(path.resolve().as_uri()+'?mode=ro',uri=True,timeout=0.5)


def check_staging(path, *, schema=False):
    """Lectura; no crea un archivo si el destino falta."""
    with closing(_readonly(path)) as connection:
        rows=connection.execute('SELECT id,mode,version FROM ipn_receiver_guard').fetchall()
        if rows!=[(1,'staging_only_no_finance',1)]:
            raise NowPaymentsError('unmarked_staging_database')
        for table in ('nowpayments_requests','nowpayments_inbox','nowpayments_queue','nowpayments_audit'):
            connection.execute('SELECT 1 FROM '+table+' LIMIT 1').fetchone()
        if schema:
            validate_ipn_schema(connection)


class InboxDatabase(Database):
    """Mismos repositorios/transacciones, espera SQLite acotada para el receptor."""
    @contextmanager
    def connect(self):
        # mode=rw exige que el archivo exista: una desaparición no crea una base vacía.
        connection=sqlite3.connect(self.path.resolve().as_uri()+'?mode=rw',uri=True,timeout=0.5)
        try:
            connection.row_factory=sqlite3.Row
            connection.execute('PRAGMA foreign_keys=ON')
            connection.execute('PRAGMA synchronous=FULL')
            with connection:
                yield connection
        finally:
            connection.close()


def initialize_staging(path):
    path=staging_path(str(path))
    path.parent.mkdir(parents=True,exist_ok=True,mode=0o700)
    # Reserva exclusiva: no inicializar, migrar ni sustituir un archivo existente.
    descriptor=os.open(path,os.O_CREAT|os.O_EXCL|os.O_WRONLY,0o600)
    os.close(descriptor)
    database=InboxDatabase(path)
    database.initialize()
    prepare_ipn_schema(database)
    with database.connect() as connection:
        connection.execute(GUARD_SQL)
        connection.execute("INSERT INTO ipn_receiver_guard VALUES(1,'staging_only_no_finance',1)")
    check_staging(path)
    return database


@dataclass(frozen=True)
class ReceiverSettings:
    path: Path
    payments: NowPaymentsConfig
    enabled: bool=False

    def __post_init__(self):
        staging_path(str(self.path))
        if type(self.enabled) is not bool or not isinstance(self.payments,NowPaymentsConfig):
            raise NowPaymentsError('invalid_receiver_settings')
        if self.enabled and not self.payments.ipn_secret.strip():
            raise NowPaymentsError('ipn_secret_required')

    @classmethod
    def from_environment(cls,environ):
        value=environ.get('NOWPAYMENTS_IPN_RECEIVE_ENABLED','false').strip().lower()
        if value not in ('true','false'):
            raise NowPaymentsError('invalid_receive_flag')
        payments=NowPaymentsConfig.from_environment(environ)
        if value=='true' and not payments.ipn_secret.strip():
            raise NowPaymentsError('ipn_secret_required')
        return cls(staging_path(environ.get('DATABASE_PATH','')),payments,value=='true')


class ReceiverInbox:
    def __init__(self,settings,*,clock=time.time):
        self.settings,self.clock=settings,clock
        self.database=InboxDatabase(staging_path(str(settings.path)))
        check_staging(self.database.path,schema=True)
        self.wake=asyncio.Event()

    def ingest(self,body,signature):
        if not self.settings.enabled:
            raise NowPaymentsError('ipn_reception_disabled')
        # Sin API key, cliente HTTP, RPC, Wallet, compra ni entrega.
        return persist_ipn(self.database,self.settings.payments.ipn_secret,body,signature,int(self.clock()))


class ReceiverApplication:
    def __init__(self,inbox):
        self.inbox=inbox
        self.ipn=IpnApplication(inbox)

    async def __call__(self,scope,receive,send):
        if scope.get('type')=='lifespan':
            while True:
                message=await receive()
                if message['type']=='lifespan.startup':
                    await send({'type':'lifespan.startup.complete'})
                elif message['type']=='lifespan.shutdown':
                    await send({'type':'lifespan.shutdown.complete'})
                    return
        if scope.get('type')!='http':
            return
        status,body=None,b''
        if scope.get('path')=='/healthz':
            status,body=405,b'Not accepted'
            if scope.get('method')=='GET':
                try:
                    async with asyncio.timeout(1):
                        await asyncio.to_thread(check_staging,self.inbox.database.path)
                    status=200
                    body=b'READY_STAGING' if self.inbox.settings.enabled else b'DISABLED'
                except Exception:
                    status,body=503,b'UNAVAILABLE'
                    logging.getLogger(__name__).warning('ipn_health_unavailable')
        elif scope.get('path')==IPN_PATH and not self.inbox.settings.enabled:
            status,body=503,b'DISABLED'
        if status is None:
            await self.ipn(scope,receive,send)
            return
        await send({'type':'http.response.start','status':status,'headers':[
            (b'content-type',b'text/plain'),(b'cache-control',b'no-store')]})
        await send({'type':'http.response.body','body':body})


def create_app():
    """Factory Uvicorn. No sockets, inicialización ni workers financieros aquí."""
    try:
        return ReceiverApplication(ReceiverInbox(ReceiverSettings.from_environment(os.environ)))
    except Exception:
        raise RuntimeError('ipn_receiver_configuration_or_staging_unavailable') from None


def snapshot(source,destination):
    """Copia online consistente de SQLite, incluyendo WAL, sin sobrescribir."""
    source,destination=Path(source),Path(destination)
    check_staging(source,schema=True)
    if destination.resolve()==source.resolve() or destination.is_symlink():
        raise NowPaymentsError('invalid_snapshot_destination')
    descriptor=os.open(destination,os.O_CREAT|os.O_EXCL|os.O_WRONLY,0o600)
    os.close(descriptor)
    deadline=time.monotonic()+30
    def progress(status,remaining,total):
        if time.monotonic()>deadline:
            raise TimeoutError('staging_backup_timeout')
    with closing(_readonly(source)) as origin,closing(sqlite3.connect(destination)) as target:
        origin.backup(target,pages=64,progress=progress,sleep=0.01)
        if target.execute('PRAGMA integrity_check').fetchone()[0]!='ok':
            raise NowPaymentsError('invalid_staging_backup')
    check_staging(destination,schema=True)


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('operation',choices=('init-staging','check','status','backup','restore-staging'))
    destinations=parser.add_mutually_exclusive_group()
    destinations.add_argument('--destination',help='Archivo nuevo de respaldo; el directorio debe existir.')
    destinations.add_argument('--directory',help='Directorio existente de respaldos; nombre único automático.')
    parser.add_argument('--backup',help='Respaldo de staging para restaurar a un destino nuevo.')
    args=parser.parse_args(argv)
    try:
        settings=ReceiverSettings.from_environment(os.environ)
        if args.operation=='init-staging':
            initialize_staging(settings.path)
        elif args.operation=='check':
            check_staging(settings.path,schema=True)
        elif args.operation=='status':
            check_staging(settings.path,schema=True)
            with closing(_readonly(settings.path)) as connection:
                counts=dict(connection.execute('SELECT state,count(*) FROM nowpayments_queue GROUP BY state').fetchall())
                oldest=connection.execute("SELECT min(next_check) FROM nowpayments_queue WHERE state='pending'").fetchone()[0]
            print('IPN STAGING: cola='+str(counts)+'; atraso_pendiente_segundos='+str(max(0,int(time.time())-oldest) if oldest else 0))
            print('Conciliador comercial: NO INSTALADO. La recepción no confirma pagos.')
        elif args.operation=='backup':
            destination=args.destination
            if args.directory:
                destination=Path(args.directory)/('ipn-'+datetime.now(UTC).strftime('%Y%m%dT%H%M%SZ')+'-'+uuid.uuid4().hex[:8]+'.sqlite3')
            if not destination:
                raise NowPaymentsError('backup_destination_required')
            snapshot(settings.path,Path(destination))
        elif args.operation=='restore-staging':
            if not args.backup:
                raise NowPaymentsError('backup_required')
            snapshot(Path(args.backup),settings.path)  # O_EXCL: el servicio debe apuntar a un archivo nuevo.
    except Exception:
        print('IPN STAGING: ERROR. Revisar configuración, permisos y estado; no se sobrescriben archivos.')
        return 1
    print('IPN STAGING: OK. Sin operaciones financieras.')
    return 0


if __name__=='__main__':
    raise SystemExit(main())
