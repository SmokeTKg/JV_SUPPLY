"""Inventario/cola: HTTP y Telegram simulados, SQLite exclusivamente temporal."""

import asyncio
import sqlite3
import tempfile
import threading
import unittest
from contextlib import contextmanager
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import httpx
from telegram.error import RetryAfter, TimedOut

from jv_supply.catalog_service import CatalogService, product_key
from jv_supply.config import Settings
from jv_supply.db.database import Database, SCHEMA_VERSION
from jv_supply.notifications_delivery import NotificationDispatcher
from jv_supply.notifications_store import NotificationStore
from jv_supply.providers.base import ProviderError, ProviderRateLimited, ProviderRegistry
from jv_supply.providers.bite_store import BiteStoreProvider
from jv_supply.providers.canboso import CanbosoProvider
from jv_supply.providers.persistent_cache import PersistentCatalogProvider, PublicCatalogCache
from jv_supply.providers.rate_limit import FreshProducts
from jv_supply.purchase_conversation import confirmed_maximum
from jv_supply.restock import RestockService
from jv_supply.restock_io import storage_call
from jv_supply.restock_store import RestockStore, SEND_INTERVAL_SECONDS, SEND_LEASE_SECONDS
from jv_supply.users import UserRepository
from tests import test_bite_store as bite
from tests import test_canboso as canboso
from tests.test_restock_store import verified


PROVIDERS = ('canboso','bite_store')


class InventoryReliabilityTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.database = Database(Path(self.temp.name)/'temporary.sqlite3')
        self.database.initialize()
        self.now = [1000.0]
        self.settings = Settings(canboso_api_key='synthetic',bite_store_api_key='synthetic',restock_enabled=True,
            restock_channel_enabled=True,restock_channel_id='-1001234567890')
        self.pricing = CatalogService(ProviderRegistry(()),self.database)
        self.bot = SimpleNamespace(send_message=AsyncMock(return_value=SimpleNamespace(message_id=77)),send_photo=AsyncMock())
        self.image = AsyncMock(return_value=None)
        self.users = UserRepository(self.database)
        for user in (101,202,303):
            self.users.register(user,'Usuario sintético',None)

    def bundle(self, provider='canboso', *, settings=None, scope='reliability'):
        settings = settings or self.settings
        store = RestockStore(self.database,provider,scope)
        queue = NotificationStore(store,settings,clock=lambda:self.now[0])
        raw = SimpleNamespace(provider_id=provider,products=AsyncMock(return_value=(verified(),)))
        async def sleep(seconds):
            self.now[0] += seconds
        dispatcher = NotificationDispatcher(queue,self.bot,self.image,clock=lambda:self.now[0],sleep=sleep)
        service = RestockService(settings,store,raw,self.pricing,announcer=dispatcher,clock=lambda:self.now[0])
        return store,queue,raw,service

    def write(self, store, products, at):
        token = store.claim_poll(at,60)
        self.assertIsNotNone(token)
        return store.record(token,products,at)

    def rows(self, table):
        with self.database.connect() as connection:
            return [dict(row) for row in connection.execute('SELECT * FROM '+table+' ORDER BY rowid')]

    async def test_catalog_counters_distinguish_historical_absence_and_reappearance_per_provider(self):
        for provider,total in (('canboso',3),('bite_store',4)):
            with self.subTest(provider=provider):
                store,_,_,service=self.bundle(provider)
                self.write(store,tuple(verified(i,'5') for i in range(total)),1000)
                current=(verified(0,'7'),verified(1,'0'))
                self.write(store,current,1060)
                self.now[0]=1060
                before={table:self.rows(table) for table in ('restock_inventory','restock_events','provider_catalog_cache')}
                counts=store.catalog_counts(1060)
                self.assertEqual((counts['registered'],counts['received'],counts['present'],counts['absent'],counts['new']),
                                 (total,2,2,total-2,0))
                self.assertEqual((counts['available'],counts['exhausted'],counts['unknown'],counts['known_stock_differences']),
                                 (1,1,0,0))
                self.assertTrue(counts['fresh'])
                self.assertEqual(counts['coverage'],'not_recorded')
                text=await service.status_text()
                self.assertIn(f'Productos registrados localmente: {total}',text)
                self.assertIn(f'Históricos/ausentes: {total-2}',text)
                self.assertIn('Cobertura API: no registrada',text)
                self.assertEqual(before,{table:self.rows(table) for table in before})
                historical=store.stored_product(product_key(provider,'2'))
                self.assertEqual(historical.stock,Decimal('5'))
                self.assertFalse(historical.market_current)
                self.assertEqual(confirmed_maximum(historical),0)
                restored=current+tuple(verified(i,'5') for i in range(2,total))
                events_before=store.status()['events']
                self.write(store,restored,1120)
                self.assertEqual(store.catalog_counts(1120)['absent'],0)
                self.assertEqual(store.catalog_counts(1120)['registered'],total)
                self.assertEqual(store.status()['events'],events_before)
        self.bot.send_message.assert_not_awaited()

    async def test_unknown_snapshot_stock_is_not_counted_as_zero_or_available(self):
        for provider in PROVIDERS:
            with self.subTest(provider=provider):
                store,_,raw,_=self.bundle(provider)
                self.write(store,(verified(stock='9'),),1000)
                self.write(store,(verified(stock=None),),1060)
                counts=store.catalog_counts(1060)
                self.assertEqual((counts['available'],counts['exhausted'],counts['unknown']),(0,0,1))
                self.assertEqual(counts['known_stock_differences'],0)
                self.assertEqual(store.stored_product(product_key(provider,'0')).stock,Decimal('9'))
                cache=PublicCatalogCache(self.database,provider,store.scope)
                product=(await PersistentCatalogProvider(raw,cache,clock=lambda:1060).products())[0]
                self.assertIsNone(product.stock)
                self.assertEqual(confirmed_maximum(product),0)
                raw.products.assert_not_awaited()

    async def test_catalog_counters_mark_expired_or_failed_photographs_as_unverified(self):
        store,_,_,service=self.bundle()
        self.write(store,(verified(stock='5'),),1000)
        self.assertTrue(store.catalog_counts(1000)['fresh'])
        self.assertFalse(store.catalog_counts(1060)['fresh'])
        token=store.claim_poll(1060,60)
        store.fail_poll(token,1060,180,'api_429')
        counts=store.catalog_counts(1061)
        self.assertFalse(counts['fresh'])
        self.assertEqual((counts['received'],counts['available'],counts['absent']),(1,1,0))
        self.now[0]=1061
        self.assertIn('Fotografía: sin verificar/desactualizada',await service.status_text())

    async def test_catalog_counters_do_not_invent_zero_for_missing_or_invalid_snapshots(self):
        store,_,_,_=self.bundle()
        counts=store.catalog_counts(1000)
        self.assertEqual(counts['registered'],0)
        self.assertIsNone(counts['received'])
        self.assertIsNone(counts['absent'])
        self.assertFalse(counts['fresh'])
        with self.database.connect() as connection:
            connection.execute('INSERT INTO provider_catalog_cache VALUES(?,?,?,?)',(*store.identity,1000,'invalid'))
        counts=store.catalog_counts(1000)
        self.assertEqual(counts['coverage'],'unverified')
        self.assertIsNone(counts['available'])
        self.assertIsNone(counts['received'])

    async def test_possibly_received_timeout_is_not_resent_and_later_notices_still_complete(self):
        for provider in PROVIDERS:
            with self.subTest(provider=provider):
                store,queue,raw,service=self.bundle(provider,scope='uncertain-audit')
                self.assertTrue(await service.run_once())
                self.now[0]+=60
                raw.products.return_value=(verified(stock='5'),)
                possibly_received=[]
                async def ambiguous(**kwargs):
                    possibly_received.append(kwargs['text'])
                    raise TimedOut('SYNTHETIC-PRIVATE-DETAIL')
                self.bot.send_message.reset_mock()
                self.bot.send_message.side_effect=ambiguous
                self.assertTrue(await service.run_once())
                self.assertEqual(len(possibly_received),1)
                uncertain=next(row for row in self.rows('notification_deliveries') if row['event_id'] in
                    {event['id'] for event in self.rows('restock_events') if event['provider_id']==provider})
                self.assertEqual((uncertain['status'],uncertain['attempts'],uncertain['last_error'],uncertain['message_id']),
                                 ('uncertain',1,'delivery_unknown',None))
                restarted_store=RestockStore(Database(self.database.path),provider,store.scope)
                restarted_queue=NotificationStore(restarted_store,self.settings,clock=lambda:self.now[0])
                restarted=RestockService(self.settings,restarted_store,raw,self.pricing,
                    announcer=NotificationDispatcher(restarted_queue,self.bot,self.image,clock=lambda:self.now[0],sleep=service.announcer.sleep),
                    clock=lambda:self.now[0])
                for _ in range(2):
                    self.now[0]+=60
                    self.assertTrue(await restarted.run_once())
                self.bot.send_message.assert_awaited_once()
                self.assertEqual(restarted_queue.ready(),[])
                self.assertIsNone(restarted_queue.claim(uncertain['id'],self.now[0]))
                self.bot.send_message.side_effect=None
                self.now[0]+=60
                raw.products.return_value=(verified(stock='7'),)
                self.assertTrue(await restarted.run_once())
                self.assertEqual(self.bot.send_message.await_count,2)
                self.assertEqual(restarted_queue.statistics()['deliveries'],{'sent':1,'uncertain':1})
                self.assertIn('Envíos sin confirmar: 1',await restarted.status_text())
                self.assertIn('Entregas sin confirmar: 1',restarted_queue.status_text())
                terminal={row['id']:row for row in self.rows('notification_deliveries') if row['event_id'] in
                    {event['id'] for event in self.rows('restock_events') if event['provider_id']==provider}}
                self.assertEqual(terminal[uncertain['id']],uncertain)
                confirmed=next(row for row in terminal.values() if row['status']=='sent')
                self.assertEqual(confirmed['message_id'],77)
                restarted_queue.finish(confirmed['batch_id'],'retry',retry_at=self.now[0]+60)
                self.now[0]+=60
                self.assertTrue(await restarted.run_once())
                self.assertEqual(self.bot.send_message.await_count,2)
                self.assertTrue(all(next(row for row in self.rows('notification_deliveries') if row['id']==key)==value
                                    for key,value in terminal.items()))
                self.assertNotIn('SYNTHETIC-PRIVATE-DETAIL',await restarted.status_text())
                self.now[0]+=60

    async def test_interrupted_send_is_persisted_uncertain_and_restart_does_not_repeat_it(self):
        for provider in PROVIDERS:
            with self.subTest(provider=provider):
                store,queue,raw,service=self.bundle(provider,scope='interrupted-audit')
                await service.run_once()
                self.now[0]+=60
                raw.products.return_value=(verified(stock='5'),)
                entered,release=asyncio.Event(),asyncio.Event()
                async def interrupted(**kwargs):
                    entered.set()
                    await release.wait()
                    return SimpleNamespace(message_id=999)
                self.bot.send_message.reset_mock()
                self.bot.send_message.side_effect=interrupted
                task=asyncio.create_task(service.run_once())
                try:
                    await asyncio.wait_for(entered.wait(),5)
                    self.assertEqual(queue.statistics()['deliveries'],{'sending':1})
                    task.cancel()
                    with self.assertRaises(asyncio.CancelledError):
                        await task
                finally:
                    release.set()
                    if not task.done():
                        task.cancel()
                    await asyncio.gather(task,return_exceptions=True)
                self.assertEqual(queue.statistics()['deliveries'],{'uncertain':1})
                delivery=next(row for row in self.rows('notification_deliveries') if row['event_id'] in
                    {event['id'] for event in self.rows('restock_events') if event['provider_id']==provider})
                self.assertEqual((delivery['last_error'],delivery['attempts'],delivery['message_id']),('interrupted',1,None))
                restarted=RestockService(self.settings,RestockStore(Database(self.database.path),provider,store.scope),raw,
                                        self.pricing,announcer=service.announcer,clock=lambda:self.now[0])
                self.now[0]+=60
                await restarted.run_once()
                self.bot.send_message.assert_awaited_once()
                self.assertEqual(queue.ready(),[])
                self.assertEqual(next(row for row in self.rows('notification_deliveries') if row['id']==delivery['id']),delivery)
                self.now[0]+=60

    def expired_log_fixture(self, provider, count=3):
        store,queue,raw,service=self.bundle(provider,scope='expired-logs')
        self.write(store,tuple(verified(i) for i in range(count+1)),1000)
        old=tuple(verified(i,'5') for i in range(count))+(verified(count),)
        self.write(store,old,1060)
        queue.prepare(1060)
        ids={event['id'] for event in store.pending(old)}
        products=old[:-1]+(verified(count,'2'),)
        self.write(store,products,5000)
        return SimpleNamespace(store=store,queue=queue,raw=raw,service=service,products=products,expired_ids=ids)

    async def test_historical_expiry_logs_one_summary_per_provider_and_individual_debug_ids(self):
        fixtures=[self.expired_log_fixture('canboso',25),self.expired_log_fixture('bite_store',18)]
        with self.assertLogs('jv_supply.restock_store',level='DEBUG') as logs:
            results=await asyncio.gather(*(storage_call(f.store.pending,f.products,now=5000,verified_at=5000) for f in fixtures))
        summaries=[record.getMessage() for record in logs.records if record.levelname=='INFO']
        self.assertCountEqual(summaries,['[RESTOCK] Canboso | 25 avisos caducados descartados',
                                         '[RESTOCK] Bite Store | 18 avisos caducados descartados'])
        diagnostics=[record for record in logs.records if record.levelname=='DEBUG']
        self.assertEqual(len(diagnostics),43)
        self.assertEqual({record.args[1] for record in diagnostics},set.union(*(f.expired_ids for f in fixtures)))
        self.assertTrue(all('Motivo: event_expired' in record.getMessage() for record in diagnostics))
        for f,events in zip(fixtures,results):
            self.assertEqual(len(events),1)  # El evento reciente no se agrupa ni se descarta.
            self.assertNotIn(events[0]['id'],f.expired_ids)
            f.queue.prepare(5000)
            self.assertEqual(f.store.status()['events'],{'pending':1,'suppressed':len(f.expired_ids)})
            self.assertEqual(f.queue.statistics()['deliveries'],{'pending':1,'suppressed':len(f.expired_ids)})
        self.bot.send_message.assert_not_awaited()
        self.bot.send_photo.assert_not_awaited()

    async def test_expiry_is_not_reprocessed_in_next_cycle_or_after_restart(self):
        for provider in PROVIDERS:
            with self.subTest(provider=provider):
                f=self.expired_log_fixture(provider)
                with self.assertLogs('jv_supply.restock_store',level='INFO') as logs:
                    f.store.pending(f.products,now=5000,verified_at=5000)
                self.assertEqual(len(logs.records),1)
                f.queue.prepare(5000)
                before={row['id']:row for row in self.rows('restock_events') if row['provider_id']==provider}
                restarted=RestockStore(Database(self.database.path),provider,f.store.scope)
                with self.assertNoLogs('jv_supply.restock_store',level='INFO'):
                    current=f.store.pending(f.products,now=5001,verified_at=5000)
                    recovered=restarted.pending(f.products,now=5002,verified_at=5000)
                self.assertEqual([event['id'] for event in current],[event['id'] for event in recovered])
                after={row['id']:row for row in self.rows('restock_events') if row['provider_id']==provider}
                self.assertEqual(after,before)
                self.assertTrue(all(after[event_id]['status']=='suppressed' for event_id in f.expired_ids))

    async def test_new_restock_after_historical_expiry_sends_only_valid_events(self):
        f=self.expired_log_fixture('canboso',1)
        f.store.pending(f.products,now=5000,verified_at=5000)
        f.queue.prepare(5000)
        self.now[0]=5060
        f.raw.products.return_value=(verified(stock='7'),f.products[1])
        self.assertTrue(await f.service.run_once())
        self.assertEqual(self.bot.send_message.await_count,2)
        events={row['id']:row for row in self.rows('restock_events')}
        self.assertTrue(all(events[event_id]['status']=='suppressed' for event_id in f.expired_ids))
        self.assertEqual(sum(event['status']=='sent' for event in events.values()),2)
        self.assertEqual(f.queue.statistics()['deliveries'],{'sent':2,'suppressed':1})
        self.assertEqual(sum('Producto 0\n' in call.kwargs['text'] and '➕ Añadidas: 2' in call.kwargs['text']
                             for call in self.bot.send_message.call_args_list),1)

    async def test_expiry_preserves_confirmed_and_uncertain_delivery_rows(self):
        store,queue,_,_=self.bundle()
        self.write(store,tuple(verified(i) for i in range(3)),1000)
        products=tuple(verified(i,'5') for i in range(3))
        self.write(store,products,1060)
        queue.prepare(1060)
        ready=queue.ready()
        sent=queue.claim(ready[0]['delivery_id'],1060)
        self.assertIsNotNone(sent)
        queue.finish(sent,'sent',message_id=77)
        uncertain=queue.claim(ready[1]['delivery_id'],1060+SEND_INTERVAL_SECONDS)
        self.assertIsNotNone(uncertain)
        queue.finish(uncertain,'uncertain',code='delivery_unknown')
        terminal={row['id']:row for row in self.rows('notification_deliveries') if row['status'] in ('sent','uncertain')}
        self.write(store,products,5000)
        with self.assertLogs('jv_supply.restock_store',level='INFO') as logs:
            self.assertEqual(store.pending(products,now=5000,verified_at=5000),[])
        self.assertEqual([record.getMessage() for record in logs.records],['[RESTOCK] Canboso | 1 avisos caducados descartados'])
        queue.prepare(5000)
        self.assertEqual(queue.statistics()['deliveries'],{'sent':1,'uncertain':1,'suppressed':1})
        self.assertEqual({row['id']:row for row in self.rows('notification_deliveries') if row['id'] in terminal},terminal)
        self.assertEqual(queue.ready(),[])
        self.assertIsNone(queue.claim(ready[0]['delivery_id'],5000))
        self.assertIsNone(queue.claim(ready[1]['delivery_id'],5000))
        self.bot.send_message.assert_not_awaited()

    async def test_rolled_back_expiry_does_not_log_uncommitted_suppression(self):
        f=self.expired_log_fixture('canboso')
        connect=self.database.connect
        @contextmanager
        def fail_commit():
            with connect() as connection:
                yield connection
                raise sqlite3.OperationalError('database is locked')
        with self.assertNoLogs('jv_supply.restock_store',level='INFO'):
            with patch.object(self.database,'connect',side_effect=fail_commit):
                with self.assertRaises(sqlite3.OperationalError):
                    f.store.pending(f.products,now=5000,verified_at=5000)
        self.assertEqual(f.store.status()['events'],{'pending':4})
        with self.assertLogs('jv_supply.restock_store',level='INFO') as logs:
            selected=f.store.pending(f.products,now=5000,verified_at=5000)
        self.assertEqual(len(selected),1)
        self.assertEqual([record.getMessage() for record in logs.records],['[RESTOCK] Canboso | 3 avisos caducados descartados'])

    async def test_both_documented_provider_adapters_detect_real_stock_transitions_with_mock_http(self):
        for provider in PROVIDERS:
            with self.subTest(provider=provider):
                store,queue,raw,service = self.bundle(provider)
                calls=[]
                def respond(request):
                    calls.append(request)
                    self.assertEqual(request.method,'GET')
                    stock = 0 if len(calls)==1 else 5
                    if provider=='canboso':
                        data=canboso.product_payload()
                        data['availability']['available']=stock
                        return httpx.Response(200,json=canboso.envelope([data]))
                    data=bite.raw_product()
                    data.update(stock=stock,inStock=stock>0)
                    return httpx.Response(200,json=bite.page([data]))
                async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
                    service.provider = (CanbosoProvider('synthetic',client=client) if provider=='canboso'
                                        else BiteStoreProvider('synthetic',client=client,clock=lambda:self.now[0]))
                    self.assertTrue(await service.run_once())
                    self.now[0]+=60
                    self.assertTrue(await service.run_once())
                    self.now[0]+=60
                    self.assertTrue(await service.run_once())
                self.assertEqual(len(calls),3)
                events=[row for row in self.rows('restock_events') if row['provider_id']==provider]
                self.assertEqual([(row['kind'],row['status']) for row in events],[('restocked','sent')])
                self.assertEqual(queue.statistics()['deliveries'],{'sent':1})
                self.assertEqual(service.metrics['cycles'],3)
                self.assertGreaterEqual(service.metrics['api_seconds'],0)
                self.now[0]+=60
        self.assertEqual(self.bot.send_message.await_count,2)
        self.assertEqual(self.rows('orders'),[])
        self.assertEqual(self.rows('wallet_movements'),[])

    async def test_partial_snapshots_do_not_remove_missing_products_or_invent_restock(self):
        for provider in PROVIDERS:
            store,_,_,_=self.bundle(provider)
            self.write(store,(verified(0,'5'),verified(1,'8')),1000)
            self.write(store,(verified(0,'5'),),1060)
            self.write(store,(verified(0,'5'),verified(1,'8')),1120)
            self.assertEqual(store.status()['events'],{})
            self.assertEqual(store.status()['inventory']['products'],2)
            self.assertEqual(store.stored_product(product_key(provider,'1')).stock,Decimal('8'))

    async def test_delayed_catalog_cache_write_cannot_replace_a_newer_snapshot(self):
        for provider in PROVIDERS:
            with self.subTest(provider=provider):
                cache=PublicCatalogCache(self.database,provider,'cache-order')
                cache.save((verified(stock='9'),),1060)
                cache.save((verified(stock='2'),),1000)
                saved=PublicCatalogCache(Database(self.database.path),provider,'cache-order').load()
                self.assertEqual(saved[0],1060)
                self.assertEqual(saved[1][0].stock,Decimal('9'))

    async def test_monitor_commit_keeps_a_newer_navigation_cache_without_losing_inventory_event(self):
        for provider in PROVIDERS:
            with self.subTest(provider=provider):
                store,queue,_,_=self.bundle(provider)
                baseline_at=self.now[0]
                monitor_at=baseline_at+60
                navigation_at=monitor_at+1
                refreshed_at=monitor_at+60
                self.write(store,(verified(),),baseline_at)
                cache=PublicCatalogCache(self.database,provider,store.scope)
                cache.save((verified(stock='9'),),navigation_at)
                self.write(store,(verified(stock='5'),),monitor_at)
                self.assertEqual(cache.load()[0],navigation_at)
                self.assertEqual(cache.load()[1][0].stock,Decimal('9'))
                self.assertEqual(store.stored_product(product_key(provider,'0')).stock,Decimal('5'))
                self.assertEqual(store.status()['events'],{'pending':1})
                queue.prepare(navigation_at)
                delivery=queue.ready()[0]['delivery_id']
                self.assertIsNone(queue.claim(delivery,navigation_at,verified_at=monitor_at))
                self.write(store,(verified(stock='9'),),refreshed_at)
                self.assertIsNotNone(queue.claim(delivery,refreshed_at,verified_at=refreshed_at))
                self.now[0]=refreshed_at+SEND_INTERVAL_SECONDS

    async def test_delayed_navigation_response_returns_concurrently_verified_monitor_snapshot(self):
        for provider in PROVIDERS:
            with self.subTest(provider=provider):
                self.now[0]=1000
                store,_,raw,_=self.bundle(provider,scope='delayed-read')
                cache=PublicCatalogCache(self.database,provider,store.scope)
                async def response():
                    self.write(store,(verified(stock='9'),),1001)
                    self.now[0]=1002
                    return (verified(stock='2'),)
                raw.products.side_effect=response
                view=PersistentCatalogProvider(raw,cache,clock=lambda:self.now[0])
                result=await view.products()
                self.assertEqual(result[0].stock,Decimal('9'))
                self.assertTrue(result[0].market_current)
                self.assertEqual(cache.load()[0],1001)
                self.assertEqual(store.status()['events'],{})
                raw.products.assert_awaited_once()

    async def test_delayed_success_does_not_hide_a_later_provider_failure(self):
        store,_,raw,_=self.bundle()
        cache=PublicCatalogCache(self.database,'canboso',store.scope)
        async def response():
            token=store.claim_poll(1001,60)
            store.fail_poll(token,1001,180,'api_429')
            self.now[0]=1002
            return (verified(stock='2'),)
        raw.products.side_effect=response
        result=await PersistentCatalogProvider(raw,cache,clock=lambda:self.now[0]).products()
        self.assertFalse(result[0].market_current)
        self.assertEqual(result[0].stock,Decimal('2'))
        self.assertEqual(confirmed_maximum(result[0]),0)
        self.assertEqual(cache.retry_at(),1181)

    async def test_initial_empty_snapshot_does_not_announce_entire_catalog_when_it_appears(self):
        for provider in PROVIDERS:
            store,_,_,_=self.bundle(provider)
            self.write(store,(),1000)
            self.assertFalse(store.status()['sync']['initialized'])
            self.assertEqual(self.write(store,tuple(verified(i,'5') for i in range(40)),1060),0)
            self.assertTrue(store.status()['sync']['initialized'])
            self.assertEqual(store.status()['events'],{})

    async def test_new_positive_increase_and_confirmed_exhaustion_remain_distinct(self):
        for provider in PROVIDERS:
            store,_,_,_=self.bundle(provider)
            self.write(store,(verified(),),1000)
            self.write(store,(verified(stock='5'),verified(1,'3')),1060)
            self.write(store,(verified(stock='7'),verified(1,'3')),1120)
            self.write(store,(verified(stock='0'),verified(1,'3')),1180)
            rows=[row for row in self.rows('restock_events') if row['provider_id']==provider]
            self.assertEqual([row['kind'] for row in rows],['restocked','new','increase'])
            self.assertEqual([row['kind'] for row in store.pending((verified(stock='0'),verified(1,'3')),now=1180)],['new'])

    async def test_same_external_id_is_kept_separate_by_provider(self):
        ids=[]
        for provider in PROVIDERS:
            store,_,_,_=self.bundle(provider)
            self.write(store,(verified(),),1000)
            self.write(store,(verified(stock='5'),),1060)
            ids.append(store.pending((verified(stock='5'),))[0]['id'])
        self.assertNotEqual(*ids)
        self.assertEqual(len(self.rows('restock_inventory')),2)

    async def test_concurrent_monitor_claims_have_one_winner_for_each_provider(self):
        for provider in PROVIDERS:
            store,_,_,_=self.bundle(provider)
            tokens=await asyncio.gather(*(storage_call(store.claim_poll,1000,60) for _ in range(8)))
            self.assertEqual(sum(token is not None for token in tokens),1)
            token=next(value for value in tokens if value is not None)
            self.assertEqual(store.record(token,(verified(),),1000),0)
            self.assertIsNone(store.record(token,(verified(stock='99'),),1000))
            self.assertEqual(store.status()['events'],{})

    async def test_superseded_sync_after_restart_cannot_commit_out_of_order(self):
        for provider in PROVIDERS:
            store,_,_,_=self.bundle(provider)
            old=store.claim_poll(1000,60)
            restarted=RestockStore(Database(self.database.path),provider,store.scope)
            new=restarted.claim_poll(1060,60)
            self.assertIsNone(store.record(old,(verified(stock='99'),),1061))
            restarted.record(new,(verified(stock='4'),),1061)
            self.assertEqual(restarted.stored_product(product_key(provider,'0')).stock,Decimal('4'))
            self.assertEqual(restarted.status()['events'],{})

    async def test_expired_events_and_deliveries_are_suppressed_without_erasing_history(self):
        for provider in PROVIDERS:
            store,queue,_,_=self.bundle(provider)
            self.write(store,(verified(),),1000)
            self.write(store,(verified(stock='5'),),1060)
            queue.prepare(1060)
            self.write(store,(verified(stock='5'),),5000)
            queue.prepare(5000)
            self.assertEqual(queue.ready(),[])
            self.assertEqual(store.status()['events'],{'suppressed':1})
            rows=[row for row in self.rows('notification_deliveries') if row['event_id'] in
                  {event['id'] for event in self.rows('restock_events') if event['provider_id']==provider}]
            self.assertEqual([(row['status'],row['last_error']) for row in rows],[('suppressed','event_expired')])
            self.assertEqual(store.stored_product(product_key(provider,'0')).stock,Decimal('5'))

    async def test_old_event_expires_but_new_restock_is_not_suppressed(self):
        store,queue,_,_=self.bundle()
        self.write(store,(verified(),),1000)
        self.write(store,(verified(stock='5'),),1060)
        queue.prepare(1060)
        self.write(store,(verified(stock='0'),),5000)
        self.write(store,(verified(stock='7'),),5060)
        queue.prepare(5060)
        self.assertEqual([row['stock'] for row in store.pending((verified(stock='7'),),now=5060)],['7'])
        self.assertEqual(len(queue.ready()),1)

    async def test_expiry_during_send_preserves_acknowledgement_and_suppresses_only_queued_users(self):
        settings=replace(self.settings,restock_private_enabled=True,restock_channel_enabled=False,restock_event_max_age=60)
        store,queue,_,_=self.bundle(settings=settings)
        queue.register_start(101,101)
        queue.register_start(202,202)
        self.write(store,(verified(),),1000)
        self.write(store,(verified(stock='5'),),1060)
        queue.prepare(1060)
        batch=queue.claim(queue.ready()[0]['delivery_id'],1060)
        self.assertEqual(store.pending((verified(stock='5'),),now=1120,max_age=60),[])
        queue.prepare(1120)
        self.assertEqual(queue.statistics()['deliveries'],{'sending':1,'suppressed':1})
        queue.finish(batch,'sent',message_id=77)
        self.assertEqual(queue.statistics()['deliveries'],{'sent':1,'suppressed':1})
        self.assertEqual(queue.ready(),[])

    async def test_legacy_batch_acknowledgement_cannot_be_rolled_back_to_retry(self):
        store,_,_,_=self.bundle()
        self.write(store,(verified(),),1000)
        self.write(store,(verified(stock='5'),),1060)
        event=store.pending((verified(stock='5'),))[0]
        batch=store.claim_batch((event['id'],),'@synthetic',1060)
        store.finish_batch(batch,'sent',message_id=77)
        store.finish_batch(batch,'retry',retry_at=1180)
        self.assertEqual(store.status()['events'],{'sent':1})
        self.assertEqual(self.rows('restock_batches')[0]['status'],'sent')
        self.assertEqual(store.pending((verified(stock='5'),)),[])

    async def test_preparing_audience_and_claiming_concurrently_never_duplicates_delivery(self):
        store,queue,_,_=self.bundle()
        self.write(store,(verified(),),1000)
        self.write(store,(verified(stock='3'),),1060)
        await asyncio.gather(*(storage_call(queue.prepare,1060) for _ in range(6)))
        rows=queue.ready()
        self.assertEqual(len(rows),1)
        claims=await asyncio.gather(*(storage_call(queue.claim,rows[0]['delivery_id'],1060) for _ in range(6)))
        self.assertEqual(sum(claim is not None for claim in claims),1)
        self.assertEqual(len(self.rows('restock_batches')),1)

    async def test_claim_rechecks_zero_unknown_missing_failed_and_superseded_snapshots(self):
        for case in ('zero','unknown','missing','failed','superseded'):
            store,queue,_,_=self.bundle(scope=case)
            self.write(store,(verified(),),1000)
            self.write(store,(verified(stock='5'),),1060)
            queue.prepare(1060)
            delivery=queue.ready()[0]['delivery_id']
            if case=='failed':
                token=store.claim_poll(1120,60)
                store.fail_poll(token,1120,60,'api_error')
            else:
                products=() if case=='missing' else (verified(stock={'zero':'0','unknown':None,'superseded':'5'}[case]),)
                self.write(store,products,1120)
            self.assertIsNone(queue.claim(delivery,1120,verified_at=1060))
        self.assertEqual(self.rows('restock_batches'),[])

    async def test_restart_during_send_becomes_uncertain_only_after_lease_and_is_not_resent(self):
        for provider in PROVIDERS:
            with self.subTest(provider=provider):
                store,queue,_,_=self.bundle(provider)
                baseline_at=self.now[0]
                sent_at=baseline_at+60
                self.write(store,(verified(),),baseline_at)
                self.write(store,(verified(stock='5'),),sent_at)
                self.now[0]=sent_at
                queue.prepare(self.now[0])
                delivery_id=queue.ready()[0]['delivery_id']
                self.assertEqual(queue.statistics()['deliveries'],{'pending':1})
                batch=queue.claim(delivery_id,self.now[0])
                self.assertIsNotNone(batch,'El escenario de reinicio requiere una reserva adquirida.')
                # Otra conexión debe observar el commit antes de simular la caída.
                with Database(self.database.path).connect() as connection:
                    saved=connection.execute('SELECT status,batch_id,attempts FROM notification_deliveries WHERE id=?',
                                             (delivery_id,)).fetchone()
                    self.assertEqual(tuple(saved),('sending',batch,1))
                    self.assertEqual(connection.execute('SELECT status FROM restock_batches WHERE id=?',
                                                        (batch,)).fetchone()[0],'sending')
                restarted=NotificationStore(RestockStore(Database(self.database.path),provider,store.scope),self.settings,
                                            clock=lambda:self.now[0])
                self.now[0]=sent_at+SEND_LEASE_SECONDS-1
                restarted.prepare(self.now[0])
                self.assertEqual(restarted.statistics()['deliveries'],{'sending':1})
                self.assertEqual(restarted.ready(),[])
                self.assertIsNone(restarted.claim(delivery_id,self.now[0]))
                self.now[0]=sent_at+SEND_LEASE_SECONDS
                restarted.prepare(self.now[0])
                self.assertEqual(restarted.statistics()['deliveries'],{'uncertain':1})
                self.assertEqual(restarted.ready(),[])
                self.now[0]+=1
                restarted.prepare(self.now[0])
                self.assertEqual(restarted.statistics()['deliveries'],{'uncertain':1})
                self.assertIsNone(restarted.claim(delivery_id,self.now[0]))
                self.assertEqual(next(row for row in self.rows('restock_batches') if row['id']==batch)['error_code'],'interrupted')
                # El proveedor siguiente comparte la puerta global; no rebobinar el reloj.
        self.bot.send_message.assert_not_awaited()
        self.bot.send_photo.assert_not_awaited()

    async def test_provider_leases_share_persistent_global_send_interval(self):
        queues=[]
        for provider in PROVIDERS:
            store,queue,_,_=self.bundle(provider)
            self.write(store,(verified(),),1000)
            self.write(store,(verified(stock='5'),),1060)
            queue.prepare(1060)
            queues.append((store,queue,queue.ready()[0]['delivery_id']))
        _,first,first_id=queues[0]
        store,second,second_id=queues[1]
        batch=first.claim(first_id,1060)
        self.assertIsNotNone(batch)
        due=1060+SEND_INTERVAL_SECONDS
        self.assertEqual(second.global_due(),due)
        self.assertIsNone(second.claim(second_id,1060))
        self.assertEqual(second.statistics()['deliveries'],{'pending':1})
        first.finish(batch,'uncertain',code='interrupted')
        restarted=NotificationStore(RestockStore(Database(self.database.path),store.provider_id,store.scope),self.settings,
                                   clock=lambda:self.now[0])
        self.assertEqual(restarted.global_due(),due)
        self.assertIsNone(restarted.claim(second_id,due-0.001))
        self.assertIsNotNone(restarted.claim(second_id,due))
        self.assertEqual(restarted.statistics()['deliveries'],{'sending':1})
        self.assertEqual(len(self.rows('restock_batches')),2)
        self.bot.send_message.assert_not_awaited()
        self.bot.send_photo.assert_not_awaited()

    async def test_pending_recipient_recovers_without_repeating_confirmed_recipient(self):
        settings=replace(self.settings,restock_channel_enabled=False,restock_private_enabled=True)
        store,queue,_,_=self.bundle(settings=settings)
        queue.register_start(101,101)
        queue.register_start(202,202)
        self.write(store,(verified(),),1000)
        self.write(store,(verified(stock='5'),),1060)
        queue.prepare(1060)
        row=queue.ready()[0]
        batch=queue.claim(row['delivery_id'],1060)
        queue.finish(batch,'sent',message_id=123)
        restarted=NotificationStore(RestockStore(Database(self.database.path),'canboso',store.scope),settings)
        restarted.prepare(1120)
        self.assertEqual([row['recipient_id'] for row in restarted.ready()],['202'])
        restarted.finish(batch,'sent',message_id=123)
        self.assertEqual(restarted.statistics()['deliveries'],{'pending':1,'sent':1})

    async def test_retry_after_and_failed_inventory_remain_effective_after_restart(self):
        for provider in PROVIDERS:
            store,_,raw,service=self.bundle(provider)
            self.assertTrue(await service.run_once())
            self.now[0]+=60
            raw.products.side_effect=ProviderRateLimited(180)
            self.assertFalse(await service.run_once())
            deadline=store.status()['sync']['next_poll']
            restarted=RestockService(self.settings,RestockStore(Database(self.database.path),provider,store.scope),raw,self.pricing,
                clock=lambda:self.now[0])
            self.now[0]=deadline-1
            self.assertFalse(await restarted.run_once())
            self.assertEqual(raw.products.await_count,2)
            raw.products.side_effect=None
            self.now[0]=deadline
            self.assertTrue(await restarted.run_once())
            self.now[0]+=60

    async def test_cache_freshness_is_invalidated_by_monitor_failure_without_inventing_zero(self):
        for provider in PROVIDERS:
            store,_,raw,_=self.bundle(provider)
            self.write(store,(verified(stock='7'),),1000)
            token=store.claim_poll(1060,60)
            store.fail_poll(token,1060,300,'api_429')
            self.now[0]=1061
            cached=PersistentCatalogProvider(raw,PublicCatalogCache(self.database,provider,store.scope),clock=lambda:self.now[0])
            saved=(await cached.products())[0]
            self.assertEqual(saved.stock,Decimal('7'))
            self.assertFalse(saved.market_current)
            self.assertEqual(confirmed_maximum(saved),0)
            raw.products.assert_not_awaited()

    async def test_failure_invalidates_even_a_young_cache_and_success_restores_stock_gate(self):
        store,_,raw,_=self.bundle()
        self.write(store,(verified(stock='7'),),1000)
        token=store.claim_poll(1060,60)
        # Otra lectura de catálogo más reciente que la base, sin cambiar inventario.
        cache=PublicCatalogCache(self.database,'canboso',store.scope)
        cache.save((verified(stock='7'),),1059)
        store.fail_poll(token,1060,60,'api_error')
        self.now[0]=1061
        provider=PersistentCatalogProvider(raw,cache,clock=lambda:self.now[0])
        self.assertEqual(confirmed_maximum((await provider.products())[0]),0)
        raw.products.assert_not_awaited()
        self.write(store,(verified(stock='4'),),1120)
        self.now[0]=1120
        self.assertEqual(confirmed_maximum((await provider.products())[0]),4)
        raw.products.assert_not_awaited()

    async def test_provider_timeout_preserves_last_success_and_inventory_for_both_providers(self):
        for provider in PROVIDERS:
            store,_,raw,service=self.bundle(provider)
            raw.products.return_value=(verified(stock='9'),)
            self.assertTrue(await service.run_once())
            success=store.status()['sync']['last_success']
            self.now[0]+=60
            raw.products.side_effect=TimeoutError('private response must not be logged')
            self.assertFalse(await service.run_once())
            self.assertEqual(store.status()['sync']['last_success'],success)
            self.assertEqual(store.stored_product(product_key(provider,'0')).stock,Decimal('9'))
            self.assertIsNone(service._latest)
            self.bot.send_message.assert_not_awaited()
            self.now[0]+=60

    async def test_repeated_errors_back_off_with_jitter_and_success_resets(self):
        store,_,raw,service=self.bundle()
        raw.products.side_effect=ProviderError('private')
        delays=[]
        with patch('jv_supply.restock.random.uniform',return_value=1.1):
            for _ in range(4):
                self.assertFalse(await service.run_once())
                deadline=store.status()['sync']['next_poll']
                delays.append(deadline-self.now[0])
                self.now[0]=deadline
        self.assertEqual(delays[:2],[60,60])
        self.assertGreaterEqual(delays[2],120)
        self.assertGreater(delays[3],delays[2])
        raw.products.side_effect=None
        self.assertTrue(await service.run_once())
        self.assertEqual(service._failures,0)

    async def test_background_slow_send_does_not_block_next_inventory_query(self):
        for provider in PROVIDERS:
            with self.subTest(provider=provider):
                store,queue,raw,service=self.bundle(provider)
                entered,release,idle=asyncio.Event(),asyncio.Event(),asyncio.Event()
                baseline_entered,baseline_release=threading.Event(),threading.Event()
                original_pending=store.pending
                def delayed_baseline(products,**kwargs):
                    if products[0].stock==0:
                        baseline_entered.set()
                        if not baseline_release.wait(5):
                            raise TimeoutError('La prueba no liberó la lectura de referencia.')
                    return original_pending(products,**kwargs)
                async def slow(**kwargs):
                    entered.set()
                    await release.wait()
                    return SimpleNamespace(message_id=77)
                self.bot.send_message.side_effect=slow
                service._run=AsyncMock(side_effect=idle.wait)
                with patch.object(store,'pending',side_effect=delayed_baseline):
                    try:
                        await service.start()
                        self.assertTrue(await service.run_once())
                        self.assertTrue(await asyncio.to_thread(baseline_entered.wait,5))
                        self.now[0]+=60
                        raw.products.return_value=(verified(stock='5'),)
                        self.assertTrue(await asyncio.wait_for(service.run_once(),5))
                        # El consumidor antiguo continúa DESPUÉS del nuevo commit.
                        baseline_release.set()
                        await asyncio.wait_for(entered.wait(),5)
                        self.assertEqual(queue.statistics()['deliveries'],{'sending':1})
                        self.assertFalse(release.is_set())
                        self.now[0]+=60
                        raw.products.return_value=(verified(stock='8'),)
                        self.assertTrue(await asyncio.wait_for(service.run_once(),5))
                        self.assertEqual(raw.products.await_count,3)
                        self.assertEqual(store.stored_product(product_key(provider,'0')).stock,Decimal('8'))
                        self.assertEqual(queue.statistics()['deliveries'],{'sending':1})
                        self.assertEqual(store.status()['events'],{'pending':2})
                        self.assertFalse(release.is_set())
                    finally:
                        baseline_release.set()
                        release.set()
                        await service.stop()
                self.assertIsNone(service.task)
                self.assertIsNone(service.delivery_task)

    async def test_stale_snapshot_cannot_suppress_a_new_restock_before_claim(self):
        for provider in PROVIDERS:
            with self.subTest(provider=provider):
                store,_,_,_=self.bundle(provider)
                baseline=(verified(),)
                current=(verified(stock='5'),)
                self.write(store,baseline,1000)
                self.write(store,current,1060)
                self.assertEqual(store.pending(baseline,now=1060,verified_at=1000),[])
                self.assertEqual(store.status()['events'],{'pending':1})
                events=store.pending(current,now=1060,verified_at=1060)
                self.assertEqual([(event['kind'],event['stock']) for event in events],[('restocked','5')])
                self.assertEqual(store.status()['events'],{'pending':1})
        self.bot.send_message.assert_not_awaited()

    async def test_concurrent_delivery_allows_other_users_past_slow_recipient_without_burst(self):
        settings=replace(self.settings,restock_channel_enabled=False,restock_private_enabled=True)
        store,queue,_,_=self.bundle(settings=settings)
        for user in (101,202,303):
            queue.register_start(user,user)
        self.write(store,(verified(),),1000)
        self.write(store,(verified(stock='5'),),1060)
        self.now[0]=1060
        queue.prepare(1060)
        entered,second,third,release=(asyncio.Event() for _ in range(4))
        done=[]
        async def send(**kwargs):
            user=kwargs['chat_id']
            if user==101:
                entered.set()
                await release.wait()
            done.append(user)
            if user==202:
                second.set()
            if user==303:
                third.set()
                release.set()
            return SimpleNamespace(message_id=user)
        self.bot.send_message.side_effect=send
        steps=[]
        async def sleep(seconds):
            event=(entered,second,third)[len(steps)]
            steps.append(seconds)
            await asyncio.wait_for(event.wait(),5)
            self.now[0]+=seconds
        dispatcher=NotificationDispatcher(queue,self.bot,self.image,concurrency=3,clock=lambda:self.now[0],sleep=sleep)
        items=await self.pricing.price_products('canboso',(verified(stock='5'),))
        await asyncio.wait_for(dispatcher.publish(store.pending((verified(stock='5'),)),items,1060),10)
        self.assertEqual(done,[202,303,101])
        self.assertEqual(queue.statistics()['deliveries'],{'sent':3})
        batches=self.rows('restock_batches')
        self.assertTrue(all(b['created_at']-a['created_at']>=3 for a,b in zip(batches,batches[1:])))

    async def test_image_failure_falls_back_to_one_text_notification_and_keeps_correct_button(self):
        store,_,raw,service=self.bundle('bite_store')
        self.image.side_effect=ValueError('private image path')
        await service.run_once()
        self.now[0]+=60
        raw.products.return_value=(verified(stock='5'),)
        await service.run_once()
        self.bot.send_message.assert_awaited_once()
        self.bot.send_photo.assert_not_awaited()
        button=self.bot.send_message.call_args.kwargs['reply_markup'].inline_keyboard[0][0]
        self.assertEqual(button.url,'https://t.me/JVSupplyBot?start=restock_'+product_key('bite_store','0'))
        self.assertEqual(store.status()['events'],{'sent':1})

    async def test_telegram_retry_after_does_not_create_an_extra_receipt_or_duplicate(self):
        store,queue,raw,service=self.bundle()
        await service.run_once()
        self.now[0]+=60
        raw.products.return_value=(verified(stock='5'),)
        self.bot.send_message.side_effect=[RetryAfter(180),SimpleNamespace(message_id=3)]
        await service.run_once()
        self.assertEqual(queue.statistics()['deliveries'],{'retry':1})
        self.now[0]+=60
        await service.run_once()
        self.assertEqual(self.bot.send_message.await_count,1)
        self.now[0]+=120
        await service.run_once()
        self.assertEqual(self.bot.send_message.await_count,2)
        self.assertEqual(queue.statistics()['deliveries'],{'sent':1})
        self.assertEqual(len(self.rows('notification_deliveries')),1)
        self.assertEqual(self.rows('payment_receipts'),[])

    async def test_uncertain_telegram_delivery_does_not_retry_after_restart(self):
        store,queue,raw,service=self.bundle()
        await service.run_once()
        self.now[0]+=60
        raw.products.return_value=(verified(stock='5'),)
        self.bot.send_message.side_effect=TimedOut()
        await service.run_once()
        restarted=RestockService(self.settings,store,raw,self.pricing,announcer=service.announcer,clock=lambda:self.now[0])
        self.now[0]+=60
        await restarted.run_once()
        self.bot.send_message.assert_awaited_once()
        self.assertEqual(queue.statistics()['deliveries'],{'uncertain':1})

    async def test_busy_acknowledgement_retries_only_sqlite_and_reports_latency(self):
        store,queue,raw,service=self.bundle()
        await service.run_once()
        self.now[0]+=60
        raw.products.return_value=(verified(stock='5'),)
        original=queue.finish
        calls=[]
        def finish(*args,**kwargs):
            calls.append(args[0])
            if len(calls)<=2:
                raise sqlite3.OperationalError('database is locked')
            return original(*args,**kwargs)
        async def send(**kwargs):
            self.now[0]+=2
            return SimpleNamespace(message_id=77)
        self.bot.send_message.side_effect=send
        with patch.object(queue,'finish',side_effect=finish):
            await service.run_once()
        self.bot.send_message.assert_awaited_once()
        self.assertEqual(len(calls),3)
        self.assertEqual(len(set(calls)),1)
        state=queue.statistics()
        self.assertEqual(state['deliveries'],{'sent':1})
        self.assertEqual(state['attempts'],1)
        self.assertEqual(state['last_latency_seconds'],2)
        self.assertIn('2.000 s',queue.status_text())

    async def test_repeated_snapshots_many_users_and_both_providers_keep_one_delivery_each(self):
        for provider in PROVIDERS:
            settings=replace(self.settings,restock_channel_enabled=False,restock_private_enabled=True)
            store,queue,raw,service=self.bundle(provider,settings=settings)
            for user in range(1001,1021):
                self.users.register(user,'Cliente sintético',None)
                queue.register_start(user,user)
            raw.products.return_value=(verified(),verified(1))
            await service.run_once()
            raw.products.return_value=(verified(stock='5'),verified(1,'5'))
            for _ in range(6):
                self.now[0]+=60
                before=self.bot.send_message.await_count
                await service.run_once()
                self.assertLessEqual(self.bot.send_message.await_count-before,10)
            self.assertEqual(queue.statistics()['deliveries'],{'sent':40})
            self.assertEqual(store.status()['events'],{'sent':2})
        self.assertEqual(len(self.rows('notification_deliveries')),80)
        self.assertEqual(self.rows('orders'),[])
        self.assertEqual(self.rows('wallet_movements'),[])

    async def test_no_schema_change_is_needed_and_financial_tables_remain_empty(self):
        with self.database.connect() as connection:
            self.assertEqual(connection.execute('PRAGMA user_version').fetchone()[0],SCHEMA_VERSION)
            self.assertEqual(connection.execute('PRAGMA foreign_key_check').fetchall(),[])
        for table in ('orders','wallet_movements','payment_attempts','purchase_jobs'):
            self.assertEqual(self.rows(table),[])

    async def test_event_age_setting_is_bounded_without_affecting_financial_switches(self):
        for age in (0,59,86401,True):
            with self.assertRaises(ValueError):
                replace(self.settings,restock_event_max_age=age).validate_restock()
        replace(self.settings,restock_event_max_age=120).validate_restock()
        self.assertEqual(self.settings.payment_verification_mode,'disabled')


class InventoryIoTests(unittest.IsolatedAsyncioTestCase):
    async def test_concurrent_catalog_and_monitor_reads_share_one_successful_query(self):
        for provider in PROVIDERS:
            entered,release=asyncio.Event(),asyncio.Event()
            async def request():
                entered.set()
                await release.wait()
                return (verified(stock='5'),)
            raw=SimpleNamespace(provider_id=provider,products=AsyncMock(side_effect=request))
            reader=FreshProducts(raw,clock=lambda:1000)
            tasks=[asyncio.create_task(reader.products()) for _ in range(50)]
            await entered.wait()
            await asyncio.sleep(0)
            release.set()
            products=await asyncio.gather(*tasks)
            raw.products.assert_awaited_once()
            self.assertEqual(reader.coalesced_reads,49)
            self.assertTrue(all(values[0].stock==Decimal('5') for values in products))

    async def test_concurrent_429_does_not_issue_fifty_requests_or_bypass_retry_after(self):
        raw=SimpleNamespace(provider_id='bite_store',products=AsyncMock(side_effect=ProviderRateLimited(180)))
        reader=FreshProducts(raw,clock=lambda:1000)
        errors=await asyncio.gather(*(reader.products() for _ in range(50)),return_exceptions=True)
        raw.products.assert_awaited_once()
        self.assertTrue(all(isinstance(error,ProviderRateLimited) for error in errors))
        self.assertTrue(all(error.retry_after==180 for error in errors))

    async def test_provider_gates_do_not_share_cooldown_between_canboso_and_bite(self):
        failed=FreshProducts(SimpleNamespace(provider_id='canboso',products=AsyncMock(side_effect=ProviderRateLimited(180))),clock=lambda:1000)
        healthy=FreshProducts(SimpleNamespace(provider_id='bite_store',products=AsyncMock(return_value=(verified(stock='5'),))),clock=lambda:1000)
        results=await asyncio.gather(failed.products(),healthy.products(),return_exceptions=True)
        self.assertIsInstance(results[0],ProviderRateLimited)
        self.assertEqual(results[1][0].stock,Decimal('5'))

    async def test_transient_sqlite_busy_retries_storage_without_repeating_external_send(self):
        operation=Mock(side_effect=[sqlite3.OperationalError('database is locked'),sqlite3.OperationalError('database is busy'),'committed'])
        with patch('jv_supply.restock_io.asyncio.sleep',new=AsyncMock()) as sleep:
            self.assertEqual(await storage_call(operation),'committed')
        self.assertEqual(operation.call_count,3)
        self.assertEqual([call.args[0] for call in sleep.call_args_list],[0.05,0.1])

    async def test_nontransient_sqlite_error_is_not_hidden_or_retried(self):
        operation=Mock(side_effect=sqlite3.OperationalError('no such table: synthetic'))
        with self.assertRaises(sqlite3.OperationalError):
            await storage_call(operation)
        operation.assert_called_once()

    async def test_storage_cancellation_waits_for_thread_to_close_before_returning(self):
        entered,release,closed=threading.Event(),threading.Event(),threading.Event()
        def operation():
            entered.set()
            try:
                release.wait(5)
            finally:
                closed.set()
        task=asyncio.create_task(storage_call(operation))
        try:
            self.assertTrue(await asyncio.to_thread(entered.wait,5))
            task.cancel()
            await asyncio.sleep(0)
            self.assertFalse(task.done())
            release.set()
            with self.assertRaises(asyncio.CancelledError):
                await task
            self.assertTrue(closed.is_set())
        finally:
            release.set()
            await asyncio.gather(task,return_exceptions=True)
