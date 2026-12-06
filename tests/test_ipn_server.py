"""ASGI sin sockets, SQLite temporal e IPN/consultas de proveedor sintéticos."""

import asyncio
from contextlib import closing
import hashlib
import hmac
import json
from pathlib import Path
import sqlite3
import tempfile
import threading
import unittest
from unittest.mock import AsyncMock, patch

from jv_supply.ipn_server import (GUARD_SQL, STAGING_FILENAME, InboxDatabase, ReceiverApplication,
    ReceiverInbox, ReceiverSettings, check_staging, create_app, initialize_staging, snapshot, staging_path)
from jv_supply.nowpayments import IPN_PATH, MAX_BODY, NowPaymentsConfig, NowPaymentsError
from jv_supply.nowpayments_flow import DemoNowPaymentsFlow
from jv_supply.db.database import SchemaCompatibilityError
from jv_supply.payments import PaymentAttempts, PaymentReconciliation
from jv_supply.wallet import FinancialOperationsDisabled, WalletRepository
from tests.complete_demo_support import CompleteDemo


class IpnServerTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.runtime=CompleteDemo(enabled=True)
        self.addCleanup(self.runtime.close)
        update=await self.runtime.select()
        await self.runtime.quantity('1')
        await self.runtime.choose(update,'USDT (BEP20)')
        self.attempt_id=self.runtime.fixture.session().attempt_id
        # TEMP puede contener un alias 8.3 en Windows. Canonicalizar únicamente
        # el directorio privado que acaba de crear el fixture, antes de validarlo.
        self.path=self.runtime.database.path.parent.resolve()/STAGING_FILENAME
        # Clonar exclusivamente el fixture temporal, jamás la SQLite comercial.
        with self.runtime.database.connect() as source,closing(sqlite3.connect(self.path)) as target:
            source.backup(target)
            target.execute(GUARD_SQL)
            target.execute("INSERT INTO ipn_receiver_guard VALUES(1,'staging_only_no_finance',1)")
            target.commit()
        self.settings=ReceiverSettings(self.path,NowPaymentsConfig(ipn_secret='synthetic-complete-demo-ipn'),True)
        self.inbox=ReceiverInbox(self.settings,clock=lambda:self.runtime._epoch[0])
        self.app=ReceiverApplication(self.inbox)

    def signed(self,value=None):
        value=self.runtime.payment(self.attempt_id) if value is None else value
        body=json.dumps(value,separators=(',',':')).encode()
        signature=hmac.new(b'synthetic-complete-demo-ipn',json.dumps(value,sort_keys=True,separators=(',',':')).encode(),hashlib.sha512).hexdigest()
        return body,signature

    async def invoke(self,*,method='POST',path=IPN_PATH,body=None,headers=None,receive=None,app=None):
        default,signature=self.signed()
        body=default if body is None else body
        headers=headers if headers is not None else [(b'content-type',b'application/json'),(b'x-nowpayments-sig',signature.encode())]
        receive=receive or AsyncMock(return_value={'type':'http.request','body':body,'more_body':False})
        messages=[]
        async def send(message):
            messages.append(message)
        await (app or self.app)({'type':'http','method':method,'path':path,'headers':headers},receive,send)
        return messages[0]['status'],messages[1]['body']

    def rows(self,table):
        if table not in ('nowpayments_inbox','nowpayments_queue','nowpayments_audit',
                         'payment_attempts','payment_receipts','payment_credits','purchase_jobs','wallet_movements'):
            raise ValueError('Test table not allowed')
        with self.inbox.database.connect() as connection:
            return [dict(row) for row in connection.execute('SELECT * FROM '+table)]

    def no_finance(self):
        self.assertTrue(all(r['status']!='paid' for r in self.rows('payment_attempts')))
        for table in ('payment_receipts','payment_credits','purchase_jobs','wallet_movements'):
            self.assertEqual(self.rows(table),[],table)
        self.assertEqual(self.runtime.supplier_calls,[])
        self.assertEqual(self.runtime.sent,[])

    async def test_health_is_readonly_and_reports_staging_without_external_clients(self):
        with patch('httpx.AsyncClient',side_effect=AssertionError('No external HTTP')):
            self.assertEqual(await self.invoke(method='GET',path='/healthz'),(200,b'READY_STAGING'))
        self.assertEqual(self.rows('nowpayments_inbox'),[])
        self.no_finance()

    async def test_receiver_disabled_by_default_and_never_reads_request(self):
        settings=ReceiverSettings.from_environment({'DATABASE_PATH':str(self.path)})
        self.assertFalse(settings.enabled)
        app=ReceiverApplication(ReceiverInbox(settings))
        receive=AsyncMock(side_effect=AssertionError('Disabled endpoint must not consume body'))
        self.assertEqual(await self.invoke(app=app,receive=receive),(503,b'DISABLED'))
        receive.assert_not_awaited()
        self.assertEqual(await self.invoke(app=app,method='GET',path='/healthz'),(200,b'DISABLED'))
        self.no_finance()

    async def test_signed_post_commits_inbox_queue_before_ack_without_api_or_finance(self):
        calls=len(self.runtime.http_calls)
        self.assertEqual((await self.invoke())[0],200)
        self.assertEqual(len(self.rows('nowpayments_inbox')),1)
        self.assertEqual(self.rows('nowpayments_queue')[0]['generation'],1)
        self.assertTrue(self.inbox.wake.is_set())
        self.assertEqual(len(self.runtime.http_calls),calls)
        self.no_finance()

    async def test_invalid_or_duplicate_signature_headers_are_rejected(self):
        for signatures in ([b'0'*128],[b'bad'],[b'0'*128,b'1'*128],[]):
            with self.subTest(signatures=len(signatures)):
                headers=[(b'content-type',b'application/json')]+[(b'x-nowpayments-sig',s) for s in signatures]
                self.assertEqual((await self.invoke(headers=headers))[0],400)
        self.assertEqual(self.rows('nowpayments_inbox'),[])
        self.no_finance()

    async def test_duplicate_event_has_one_inbox_row_and_one_queue_generation(self):
        for _ in range(3):
            self.assertEqual((await self.invoke())[0],200)
        self.assertEqual(len(self.rows('nowpayments_inbox')),1)
        self.assertEqual(self.rows('nowpayments_queue')[0]['generation'],1)
        self.assertEqual(sum(r['reason']=='ipn_accepted' for r in self.rows('nowpayments_audit')),1)
        self.no_finance()

    async def test_out_of_order_events_do_not_approve_or_rewind_payment(self):
        for status in ('finished','waiting','confirmed'):
            self.runtime.state(self.attempt_id,status)
            self.assertEqual((await self.invoke())[0],200)
        self.assertEqual({r['provider_status'] for r in self.rows('nowpayments_inbox')},{'finished','waiting','confirmed'})
        self.assertEqual(len(self.rows('nowpayments_inbox')),3)
        self.assertEqual(self.rows('nowpayments_queue')[0]['state'],'pending')
        self.no_finance()

    async def test_partial_and_pending_statuses_remain_evidence_only(self):
        for status in ('partially_paid','waiting','confirming','confirmed','failed','expired'):
            self.runtime.state(self.attempt_id,status)
            self.assertEqual((await self.invoke())[0],200)
            self.no_finance()
        self.assertEqual(len(self.rows('nowpayments_inbox')),6)

    async def test_finished_valid_ipn_does_not_call_coordinator_or_credit(self):
        self.runtime.state(self.attempt_id,'finished')
        with patch.object(DemoNowPaymentsFlow,'check',side_effect=AssertionError('Webhook must not reconcile')):
            self.assertEqual((await self.invoke())[0],200)
        self.assertEqual(self.rows('nowpayments_inbox')[0]['provider_status'],'finished')
        self.no_finance()

    async def test_wrong_asset_or_network_is_not_accepted_as_a_payment(self):
        value=self.runtime.payment(self.attempt_id)
        for key,bad in (('pay_currency','usdttrc20'),('network','solana')):
            old=value.get(key)
            value[key]=bad
            self.assertEqual((await self.invoke())[0],400)
            if old is None:
                value.pop(key)
            else:
                value[key]=old
        self.assertEqual(self.rows('nowpayments_inbox'),[])
        self.no_finance()

    async def test_authenticated_order_conflict_is_persisted_for_review(self):
        original=dict(self.runtime.payment(self.attempt_id))
        # Alterar solo el payload firmado: el runtime localiza el pago original
        # por order_id y debe conservar intacta su asociación con attempt_id.
        wrong_order='a'*32 if original['order_id']!='a'*32 else 'b'*32
        conflict={**original,'order_id':wrong_order}
        body,signature=self.signed(conflict)
        headers=[(b'content-type',b'application/json'),(b'x-nowpayments-sig',signature.encode())]
        self.assertEqual((await self.invoke(body=body,headers=headers))[0],200)
        self.assertIn('ipn_context_conflict',[r['reason'] for r in self.rows('nowpayments_audit')])
        with self.inbox.database.connect() as connection:
            request=connection.execute('SELECT state,state_reason,payment_id FROM nowpayments_requests WHERE attempt_id=?',
                                       (self.attempt_id,)).fetchone()
        self.assertEqual(tuple(request),('review','ipn_context_conflict',original['payment_id']))
        self.assertEqual(self.runtime.payment(self.attempt_id),original)
        self.assertEqual(self.rows('nowpayments_queue')[0]['generation'],0)
        self.assertEqual(self.rows('nowpayments_inbox'),[])
        self.no_finance()

    async def test_unassigned_payment_id_is_rejected_without_creating_attempt(self):
        self.runtime.payment(self.attempt_id)['payment_id']='999999'
        self.assertEqual((await self.invoke())[0],400)
        self.assertEqual(len(self.rows('payment_attempts')),1)
        self.assertEqual(self.rows('nowpayments_inbox'),[])
        self.no_finance()

    async def test_database_error_returns_retryable_failure_and_sanitized_log(self):
        with patch.object(self.inbox.database,'connect',side_effect=sqlite3.OperationalError('PRIVATE-secret-body')):
            with self.assertLogs('jv_supply.nowpayments_flow',level='WARNING') as logs:
                status,body=await self.invoke()
        self.assertEqual(status,503)
        self.assertNotIn(b'PRIVATE',body)
        self.assertNotIn('PRIVATE',repr(logs.output))
        self.assertEqual(self.rows('nowpayments_inbox'),[])
        self.no_finance()

    async def test_error_before_commit_rolls_back_inbox_and_queue_increment(self):
        with self.inbox.database.connect() as connection:
            connection.execute("CREATE TRIGGER synthetic_ipn_failure BEFORE INSERT ON nowpayments_audit WHEN NEW.reason='ipn_accepted' BEGIN SELECT RAISE(ABORT,'synthetic'); END")
        self.assertEqual((await self.invoke())[0],503)
        self.assertEqual(self.rows('nowpayments_inbox'),[])
        self.assertEqual(self.rows('nowpayments_queue')[0]['generation'],0)
        self.no_finance()

    async def test_real_sqlite_write_lock_is_retryable_and_recovers_without_loss(self):
        with self.inbox.database.connect() as blocker:
            blocker.execute('BEGIN IMMEDIATE')
            self.assertEqual((await self.invoke())[0],503)
        self.assertEqual(self.rows('nowpayments_inbox'),[])
        self.assertEqual((await self.invoke())[0],200)
        self.assertEqual(len(self.rows('nowpayments_inbox')),1)
        self.no_finance()

    async def test_missing_persistent_queue_does_not_acknowledge_or_lose_event(self):
        with self.inbox.database.connect() as connection:
            connection.execute('DELETE FROM nowpayments_queue')  # Solo este fixture temporal.
        self.assertEqual((await self.invoke())[0],503)
        self.assertEqual(self.rows('nowpayments_inbox'),[])
        self.no_finance()

    async def test_restart_retains_deduplication_and_pending_queue(self):
        await self.invoke()
        self.inbox=ReceiverInbox(self.settings,clock=lambda:self.runtime._epoch[0])
        self.app=ReceiverApplication(self.inbox)
        self.assertFalse(self.inbox.wake.is_set())
        self.assertEqual((await self.invoke())[0],200)
        self.assertEqual(len(self.rows('nowpayments_inbox')),1)
        self.assertEqual(self.rows('nowpayments_queue')[0]['generation'],1)
        self.no_finance()

    async def test_coordinator_outage_does_not_block_ack_and_later_mock_query_recovers(self):
        self.runtime.state(self.attempt_id,'finished')
        await asyncio.wait_for(self.invoke(),2)
        self.no_finance()  # No hay coordinador ejecutándose en el receptor.
        self.app=ReceiverApplication(ReceiverInbox(self.settings))
        store=PaymentAttempts(self.inbox.database,clock=lambda:self.runtime._epoch[0])
        wallet=WalletRepository(self.inbox.database,frozenset((999,)))
        engine=PaymentReconciliation(store,wallet,simulation=True,actor_id=999)
        worker=DemoNowPaymentsFlow(engine,self.runtime.client,self.runtime.chain,simulation_finance=True)
        worker.prepare_demo()
        calls=len(self.runtime.http_calls)
        await worker.process_pending()
        await worker.process_pending()
        self.assertGreater(len(self.runtime.http_calls),calls)
        self.assertEqual(store.get(101,self.attempt_id).status,'paid')  # Solo conciliador simulado y DB temporal.
        self.assertEqual(len(self.rows('payment_receipts')),1)
        self.assertEqual(len(self.rows('purchase_jobs')),1)
        self.assertEqual(self.rows('payment_credits'),[])
        self.assertEqual(self.rows('wallet_movements'),[])
        self.assertEqual(self.runtime.supplier_calls,[])
        self.assertEqual(self.runtime.sent,[])
        self.runtime.state(self.attempt_id,'waiting')
        self.assertEqual((await self.invoke())[0],200)
        self.assertEqual(self.rows('nowpayments_queue')[0]['state'],'done')
        self.assertEqual(store.get(101,self.attempt_id).status,'paid')
        self.assertEqual(len(self.rows('payment_receipts')),1)

    async def test_backup_restores_pending_events_and_duplicate_protection(self):
        await self.invoke()
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        restored=Path(temp.name).resolve()/STAGING_FILENAME
        snapshot(self.path,restored)
        app=ReceiverApplication(ReceiverInbox(ReceiverSettings(restored,self.settings.payments,True)))
        self.assertEqual((await self.invoke(app=app))[0],200)
        with app.inbox.database.connect() as connection:
            self.assertEqual(connection.execute('SELECT count(*) FROM nowpayments_inbox').fetchone()[0],1)
            self.assertEqual(tuple(connection.execute('SELECT state,generation FROM nowpayments_queue').fetchone()),('pending',1))
        self.no_finance()

    async def test_request_limits_json_encoding_headers_and_methods(self):
        _,signature=self.signed()
        signed=[(b'content-type',b'application/json'),(b'x-nowpayments-sig',signature.encode())]
        cases=[({'method':'GET'},405),({'path':'/other'},404),
               ({'body':b'x'*(MAX_BODY+1)},413),
               ({'headers':signed+[(b'content-length',str(MAX_BODY+1).encode())]},413),
               ({'headers':signed+[(b'content-encoding',b'gzip')]},415),
               ({'headers':signed+[(b'content-length',b'3')]},400),
               ({'headers':[(b'content-type',b'text/plain')]},415),
               ({'body':b'{broken'},400)]
        for options,expected in cases:
            with self.subTest(options=list(options)):
                self.assertEqual((await self.invoke(**options))[0],expected)
        self.assertEqual(self.rows('nowpayments_inbox'),[])
        self.no_finance()

    async def test_slow_body_is_bounded_without_starting_ingestion(self):
        release=asyncio.Event()
        async def blocked():
            await release.wait()
        self.app.ipn.response_timeout=0.01
        with patch.object(self.inbox,'ingest',side_effect=AssertionError('No ingestion before complete body')):
            status,_=await self.invoke(receive=blocked)
        self.assertEqual(status,408)
        self.no_finance()

    async def test_timeout_during_commit_can_be_retried_without_duplicate(self):
        original=self.inbox.ingest
        entered=threading.Event()
        release=threading.Event()
        completed=threading.Event()
        def delayed(body,signature):
            try:
                entered.set()
                if not release.wait(5):
                    raise TimeoutError('synthetic')
                return original(body,signature)
            finally:
                completed.set()
        deadline=asyncio.timeout(None)
        task=None
        try:
            with patch.object(self.inbox,'ingest',side_effect=delayed),patch(
                    'jv_supply.nowpayments_flow.asyncio.timeout',return_value=deadline):
                task=asyncio.create_task(self.invoke())
                self.assertTrue(await asyncio.to_thread(entered.wait,5))
                deadline.reschedule(asyncio.get_running_loop().time()-1)
                self.assertEqual((await task)[0],503)
        finally:
            release.set()
            if task and not task.done():
                await task
            self.assertTrue(await asyncio.to_thread(completed.wait,5))
        self.app=ReceiverApplication(self.inbox)
        self.assertEqual((await self.invoke())[0],200)
        self.assertEqual(len(self.rows('nowpayments_inbox')),1)
        self.assertEqual(self.rows('nowpayments_queue')[0]['generation'],1)
        self.no_finance()

    async def test_lifespan_has_no_background_financial_worker(self):
        messages=[]
        receive=AsyncMock(side_effect=[{'type':'lifespan.startup'},{'type':'lifespan.shutdown'}])
        async def send(message):
            messages.append(message['type'])
        await self.app({'type':'lifespan'},receive,send)
        self.assertEqual(messages,['lifespan.startup.complete','lifespan.shutdown.complete'])
        self.no_finance()

    async def test_health_failure_is_sanitized(self):
        with patch('jv_supply.ipn_server.check_staging',side_effect=sqlite3.OperationalError('PRIVATE')):
            status,body=await self.invoke(path='/healthz',method='GET')
        self.assertEqual((status,body),(503,b'UNAVAILABLE'))

    async def test_factory_reuses_only_explicit_environment_and_never_loads_dotenv(self):
        env={'DATABASE_PATH':str(self.path),'NOWPAYMENTS_IPN_RECEIVE_ENABLED':'true',
             'NOWPAYMENTS_IPN_SECRET':'synthetic-complete-demo-ipn'}
        with patch.dict('os.environ',env,clear=True),patch('dotenv.load_dotenv',side_effect=AssertionError('No .env')):
            app=create_app()
        self.assertEqual((await self.invoke(app=app))[0],200)
        self.no_finance()


class IpnDeploymentConfigurationTests(unittest.TestCase):
    def directory(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        return Path(temp.name).resolve()

    def test_canonical_temporary_fixture_is_authorized_without_touching_adjacent_database(self):
        directory=self.directory()
        self.assertTrue(directory.is_relative_to(Path(tempfile.gettempdir()).resolve()))
        path=directory/STAGING_FILENAME
        adjacent=directory/'jv_supply.sqlite3'
        with closing(sqlite3.connect(adjacent)) as connection:
            connection.execute('CREATE TABLE financial_history(id INTEGER PRIMARY KEY, amount TEXT)')
            connection.execute("INSERT INTO financial_history VALUES(1,'123.45')")
            connection.commit()
        original=adjacent.read_bytes()
        self.assertEqual(staging_path(str(path)),path)
        initialize_staging(path)
        receiver=ReceiverInbox(ReceiverSettings(path,NowPaymentsConfig()))
        self.assertEqual(receiver.database.path,path)
        check_staging(path,schema=True)
        with self.assertRaises(NowPaymentsError):
            ReceiverSettings(adjacent,NowPaymentsConfig())
        self.assertEqual(adjacent.read_bytes(),original)

    def test_staging_validation_still_rejects_redirected_or_noncanonical_paths(self):
        directory=self.directory()
        path=directory/STAGING_FILENAME
        # Simula el resultado de seguir un enlace: no autorizar el destino por
        # canonicalizar indiscriminadamente cualquier ruta recibida del entorno.
        redirected=self.directory()/STAGING_FILENAME
        with patch('jv_supply.ipn_server.Path.resolve',return_value=redirected):
            with self.assertRaises(NowPaymentsError):
                staging_path(str(path))
        nested=directory/'nested'
        nested.mkdir()
        with self.assertRaises(NowPaymentsError):
            staging_path(str(nested/'..'/STAGING_FILENAME))
        self.assertFalse(path.exists())
        self.assertFalse(redirected.exists())

    def test_initialization_is_explicit_and_never_overwrites_existing_database(self):
        path=self.directory()/STAGING_FILENAME
        initialize_staging(path)
        check_staging(path)
        before=path.read_bytes()
        with self.assertRaises(FileExistsError):
            initialize_staging(path)
        self.assertEqual(path.read_bytes(),before)

    def test_commercial_filename_relative_path_and_unmarked_file_are_rejected(self):
        directory=self.directory()
        for value in ('data/jv_supply.sqlite3',str(directory/'jv_supply.sqlite3')):
            with self.assertRaises(NowPaymentsError):
                ReceiverSettings.from_environment({'DATABASE_PATH':value})
        path=directory/STAGING_FILENAME
        with self.assertRaises(sqlite3.OperationalError):
            with InboxDatabase(path).connect():
                self.fail('Una base ausente no debe crearse durante recepción.')
        self.assertFalse(path.exists())
        with closing(sqlite3.connect(path)) as connection:
            connection.execute('CREATE TABLE financial_history(id INTEGER)')
            connection.commit()
        before=path.read_bytes()
        with self.assertRaises(sqlite3.Error):
            ReceiverInbox(ReceiverSettings(path,NowPaymentsConfig()))
        self.assertEqual(path.read_bytes(),before)

    def test_all_real_flags_remain_independent_and_cannot_start_server(self):
        for flag in ('CREATE','CREDIT','PURCHASE','DELIVERY','OUTGOING'):
            with self.subTest(flag=flag),self.assertRaises(FinancialOperationsDisabled):
                ReceiverSettings.from_environment({'DATABASE_PATH':str(self.directory()/STAGING_FILENAME),
                    'NOWPAYMENTS_REAL_'+flag+'_ENABLED':'true'})

    def test_incompatible_staging_schema_is_rejected_without_rewriting_history(self):
        path=self.directory()/STAGING_FILENAME
        database=initialize_staging(path)
        with database.connect() as connection:
            connection.execute('ALTER TABLE nowpayments_inbox ADD COLUMN incompatible TEXT')
        with self.assertRaises(SchemaCompatibilityError):
            ReceiverInbox(ReceiverSettings(path,NowPaymentsConfig()))
        with self.assertRaises(SchemaCompatibilityError):
            check_staging(path,schema=True)
        with database.connect() as connection:
            self.assertIn('incompatible',[r[1] for r in connection.execute('PRAGMA table_info(nowpayments_inbox)')])

    def test_receive_flag_secret_and_callback_alias_validation(self):
        env={'DATABASE_PATH':str(self.directory()/STAGING_FILENAME)}
        with self.assertRaises(NowPaymentsError):
            ReceiverSettings.from_environment({**env,'NOWPAYMENTS_IPN_RECEIVE_ENABLED':'maybe'})
        with self.assertRaises(NowPaymentsError):
            ReceiverSettings.from_environment({**env,'NOWPAYMENTS_IPN_RECEIVE_ENABLED':'true'})
        # Dominio .invalid solo como vector de validación: no es configuración de despliegue.
        url='https://fixture.invalid'+IPN_PATH
        config=ReceiverSettings.from_environment({**env,'NOWPAYMENTS_IPN_CALLBACK_URL':url})
        self.assertEqual(config.payments.ipn_url,url)
        with self.assertRaises(NowPaymentsError):
            ReceiverSettings.from_environment({**env,'NOWPAYMENTS_IPN_CALLBACK_URL':url,
                'NOWPAYMENTS_IPN_URL':'https://other.invalid'+IPN_PATH})
        config=ReceiverSettings.from_environment({**env,'NOWPAYMENTS_API_KEY':'PRIVATEKEY','NOWPAYMENTS_IPN_SECRET':'PRIVATESECRET'})
        self.assertNotIn('PRIVATE',repr(config))

    def test_backup_and_restore_use_consistent_sqlite_snapshot_without_overwrite(self):
        path=self.directory()/STAGING_FILENAME
        database=initialize_staging(path)
        with database.connect() as connection:
            connection.execute("INSERT INTO users(telegram_id,first_name) VALUES(101,'Synthetic')")
        backup=self.directory()/'snapshot.sqlite3'
        snapshot(path,backup)
        restored=self.directory()/STAGING_FILENAME
        snapshot(backup,restored)
        check_staging(restored)
        with closing(sqlite3.connect(restored)) as connection:
            self.assertEqual(connection.execute('SELECT first_name FROM users WHERE telegram_id=101').fetchone()[0],'Synthetic')
            self.assertEqual(connection.execute('PRAGMA integrity_check').fetchone()[0],'ok')
        with self.assertRaises(FileExistsError):
            snapshot(path,backup)

    def test_deployment_templates_keep_local_binding_separate_service_and_disabled_flags(self):
        root=Path(__file__).resolve().parents[1]/'deploy'/'ipn'
        service=(root/'jv-supply-ipn.service').read_text(encoding='utf-8')
        self.assertIn('--host 127.0.0.1',service)
        self.assertIn('--workers 1',service)
        self.assertIn('--no-access-log',service)
        self.assertIn('Restart=on-failure',service)
        self.assertNotIn('python -m jv_supply\n',service)
        env=(root/'receiver.env.example').read_text(encoding='utf-8')
        for line in env.splitlines():
            if line.startswith('NOWPAYMENTS_') and line.split('=')[0].endswith('_ENABLED'):
                self.assertEqual(line.split('=')[1],'false')
        caddy=(root/'Caddyfile.example').read_text(encoding='utf-8')
        self.assertIn('{$JV_IPN_DOMAIN}',caddy)
        self.assertIn(IPN_PATH,caddy)
        self.assertNotIn('tls internal',caddy)
        self.assertIn('request delete',caddy)


if __name__=='__main__':
    unittest.main()
