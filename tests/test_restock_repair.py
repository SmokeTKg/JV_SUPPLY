"""Reparación acotada: SQLite temporal, proveedores y Telegram simulados."""

import asyncio
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx
from telegram.error import Forbidden, NetworkError, RetryAfter, TimedOut

from jv_supply.catalog_service import CatalogService
from jv_supply.config import Settings
from jv_supply.db.database import Database
from jv_supply.notifications_delivery import NotificationDispatcher
from jv_supply.notifications_store import LIVE_EVENT_WINDOW_SECONDS, NotificationStore
from jv_supply.providers.base import ProviderRateLimited, ProviderRegistry
from jv_supply.providers.rate_limit import FreshProducts
from jv_supply.restock import RestockService
from jv_supply.restock_store import RestockStore
from jv_supply.users import UserRepository
from tests.test_restock_store import verified


PROVIDERS = ('canboso', 'bite_store')


class RestockRepairTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.database = Database(Path(self.temp.name)/'repair.sqlite3')
        self.database.initialize()
        self.now = [1000.0]
        self.settings = Settings(canboso_api_key='synthetic', bite_store_api_key='synthetic',
                                 restock_enabled=True, restock_private_enabled=True)
        users = UserRepository(self.database)
        for user in (101, 202):
            users.register(user, 'DO-NOT-LOG-CLIENT', None)
        self.pricing = CatalogService(ProviderRegistry(()), self.database)
        self.bot = SimpleNamespace(send_message=AsyncMock(return_value=SimpleNamespace(message_id=77)),
                                   send_photo=AsyncMock())
        self.image = AsyncMock(return_value=None)

    async def sleep(self, seconds):
        self.now[0] += seconds

    def bundle(self, provider='canboso'):
        store = RestockStore(self.database, provider, 'repair')
        queue = NotificationStore(store, self.settings, clock=lambda: self.now[0])
        queue.register_start(101, 101)
        raw = SimpleNamespace(provider_id=provider, products=AsyncMock(return_value=(verified(),)))
        dispatcher = NotificationDispatcher(queue, self.bot, self.image,
            clock=lambda: self.now[0], sleep=self.sleep)
        service = RestockService(self.settings, store, raw, self.pricing,
            announcer=dispatcher, clock=lambda: self.now[0])
        return SimpleNamespace(store=store, queue=queue, raw=raw, dispatcher=dispatcher, service=service)

    async def tick(self, fixture, products, seconds=60):
        self.now[0] += seconds
        fixture.raw.products.return_value = products
        return await fixture.service.run_once()

    def rows(self, table):
        with self.database.connect() as connection:
            return [dict(row) for row in connection.execute('SELECT * FROM '+table+' ORDER BY rowid')]

    def assert_no_finance(self):
        for table in ('orders','wallet_movements','payment_attempts','purchase_jobs'):
            self.assertEqual(self.rows(table), [])

    async def test_subsecond_slot_skew_waits_without_skipping_a_minute_or_starting_early(self):
        for provider in PROVIDERS:
            with self.subTest(provider=provider):
                now = [1000.0]
                starts, waits = [], []
                async def request():
                    starts.append(now[0])
                    return (verified(),)
                async def sleep(seconds):
                    waits.append(seconds)
                    now[0] += seconds
                reader = FreshProducts(SimpleNamespace(provider_id=provider, products=request),
                    min_interval=60, wait_for_slot=False, clock=lambda: now[0], sleep=sleep)
                await reader.products()
                now[0] = 1059.99
                await reader.products()
                self.assertEqual(starts, [1000.0,1060.0])
                self.assertAlmostEqual(waits[0],0.01)

    async def test_full_local_quota_still_blocks_without_http_or_busy_retry(self):
        now = [1000.0]
        raw = SimpleNamespace(provider_id='bite_store', products=AsyncMock(return_value=(verified(),)))
        reader = FreshProducts(raw, min_interval=60, wait_for_slot=False, clock=lambda: now[0], sleep=AsyncMock())
        await reader.products()
        now[0] = 1059
        with self.assertRaises(ProviderRateLimited) as error:
            await reader.products()
        self.assertTrue(error.exception.local)
        self.assertEqual(error.exception.retry_after,1)
        raw.products.assert_awaited_once()
        reader.sleep.assert_not_awaited()

    async def test_remote_retry_after_has_no_subsecond_exception(self):
        now = [1000.0]
        raw = SimpleNamespace(provider_id='bite_store', products=AsyncMock(side_effect=ProviderRateLimited(180)))
        reader = FreshProducts(raw, min_interval=60, wait_for_slot=False, clock=lambda: now[0], sleep=AsyncMock())
        with self.assertRaises(ProviderRateLimited):
            await reader.products()
        now[0] = 1179.99
        with self.assertRaises(ProviderRateLimited) as error:
            await reader.products()
        self.assertFalse(error.exception.local)
        raw.products.assert_awaited_once()
        reader.sleep.assert_not_awaited()

    async def test_concurrent_readers_share_the_scan_after_slot_skew(self):
        now = [1000.0]
        entered, release = asyncio.Event(), asyncio.Event()
        calls = []
        async def request():
            calls.append(now[0])
            if len(calls) == 2:
                entered.set()
                await release.wait()
            return (verified(),)
        async def sleep(seconds):
            now[0] += seconds
        reader = FreshProducts(SimpleNamespace(provider_id='bite_store',products=request),
            min_interval=60,wait_for_slot=False,clock=lambda:now[0],sleep=sleep)
        await reader.products()
        now[0] = 1059.99
        first = asyncio.create_task(reader.products())
        second = None
        try:
            await asyncio.wait_for(entered.wait(),5)
            second = asyncio.create_task(reader.products())
            await asyncio.sleep(0)  # Permitir que se registre como lector concurrente.
            release.set()
            await asyncio.gather(first,second)
        finally:
            release.set()
            await asyncio.gather(*(task for task in (first,second) if task),return_exceptions=True)
        self.assertEqual(calls,[1000.0,1060.0])
        self.assertEqual(reader.coalesced_reads,1)

    async def test_both_providers_update_catalog_and_deliver_distinct_events_once(self):
        for provider in PROVIDERS:
            with self.subTest(provider=provider):
                f = self.bundle(provider)
                before = self.bot.send_message.await_count
                self.assertTrue(await f.service.run_once())
                self.assertEqual(self.bot.send_message.await_count,before)
                await self.tick(f,(verified(stock='5'),))
                await self.tick(f,(verified(stock='8'),))
                await self.tick(f,(verified(stock='3'),))
                await self.tick(f,(verified(stock='3'),))
                self.assertEqual(self.bot.send_message.await_count-before,2)
                self.assertEqual(f.store.status()['events'],{'sent':2})
                self.assertEqual(f.store.stored_product(self.rows('restock_inventory')[-1]['product_key']).stock.to_eng_string(),'3')
                with self.database.connect() as connection:
                    cached = connection.execute('SELECT products_json FROM provider_catalog_cache WHERE provider_id=? AND scope=?',
                        f.store.identity).fetchone()[0]
                self.assertEqual(json.loads(json.loads(cached)[0])['stock'],'3')
                self.assert_no_finance()

    async def test_private_successive_notices_use_persistent_three_second_spacing(self):
        f = self.bundle()
        f.raw.products.return_value = (verified(),verified(1))
        await f.service.run_once()
        await self.tick(f,(verified(stock='5'),verified(1,'5')))
        batches = self.rows('restock_batches')
        self.assertEqual(len(batches),2)
        self.assertGreaterEqual(batches[1]['created_at']-batches[0]['created_at'],3)
        self.assertLess(batches[1]['created_at']-batches[0]['created_at'],60)
        restarted = NotificationStore(RestockStore(Database(self.database.path),'canboso','repair'),self.settings,
                                     clock=lambda:self.now[0])
        self.assertEqual(restarted.global_due(),batches[-1]['created_at']+3)
        self.assertEqual(restarted.statistics()['deliveries'],{'sent':2})

    async def test_two_genuine_restocks_keep_separate_events_and_no_repeat_on_restart(self):
        for provider in PROVIDERS:
            f = self.bundle(provider)
            await f.service.run_once()
            for stock in ('5','0','7'):
                await self.tick(f,(verified(stock=stock),))
            before = self.bot.send_message.await_count
            restarted = self.bundle(provider)
            await self.tick(restarted,(verified(stock='7'),))
            self.assertEqual(self.bot.send_message.await_count,before)
            with self.database.connect() as connection:
                events = connection.execute('SELECT id,kind,status FROM restock_events WHERE provider_id=? AND scope=?',
                    f.store.identity).fetchall()
            self.assertEqual(len(events),2)
            self.assertEqual(len({row['id'] for row in events}),2)
            self.assertTrue(all(row['kind']=='restocked' and row['status']=='sent' for row in events))

    async def prepare_old_and_new(self, provider):
        f = self.bundle(provider)
        f.raw.products.return_value = (verified(),verified(1))
        await f.service.run_once()
        f.service.announcer = None
        await self.tick(f,(verified(stock='5'),verified(1)))
        f.queue.prepare(self.now[0])
        old = f.queue.ready()[0]['delivery_id']
        f.service.announcer = f.dispatcher
        await self.tick(f,(verified(stock='5'),verified(1,'7')),seconds=2400)
        return f,old

    async def test_old_backlog_is_held_without_blocking_a_fresh_restock_for_both_providers(self):
        for provider in PROVIDERS:
            before = self.bot.send_message.await_count
            f,old = await self.prepare_old_and_new(provider)
            self.assertEqual(self.bot.send_message.await_count-before,1)
            row = next(row for row in self.rows('notification_deliveries') if row['id']==old)
            self.assertEqual((row['status'],row['attempts'],row['message_id']),('pending',0,None))
            self.assertIsNone(f.queue.claim(old,self.now[0]))
            self.assertEqual(f.queue.statistics()['held_queue_depth'],1)
            self.assertIn('Producto 1',self.bot.send_message.call_args.kwargs['text'])

    async def test_restart_keeps_held_and_confirmed_rows_unchanged(self):
        f,old = await self.prepare_old_and_new('canboso')
        before = self.rows('notification_deliveries')
        f.queue = NotificationStore(RestockStore(Database(self.database.path),'canboso','repair'),self.settings,
                                   clock=lambda:self.now[0])
        f.queue.prepare(self.now[0])
        self.assertEqual(before,self.rows('notification_deliveries'))
        self.assertIsNone(f.queue.claim(old,self.now[0]))
        self.assertEqual(f.queue.statistics()['held_queue_depth'],1)

    async def test_held_event_uses_existing_expiry_without_erasing_history(self):
        f,old = await self.prepare_old_and_new('canboso')
        self.now[0] += 1201
        await self.tick(f,(verified(stock='5'),verified(1,'7')))
        row = next(row for row in self.rows('notification_deliveries') if row['id']==old)
        self.assertEqual((row['status'],row['attempts']),('suppressed',0))
        self.assertEqual(len(self.rows('restock_events')),2)
        self.assertEqual(self.bot.send_message.await_count,1)

    async def test_age_boundary_and_future_events_are_not_automatically_claimed(self):
        f = self.bundle()
        await f.service.run_once()
        f.service.announcer = None
        await self.tick(f,(verified(stock='5'),))
        f.queue.prepare(self.now[0])
        delivery = f.queue.ready()[0]['delivery_id']
        created = self.rows('restock_events')[0]['created_at']
        self.assertIsNone(f.queue.claim(delivery,created-1))
        self.assertIsNone(f.queue.claim(delivery,created+LIVE_EVENT_WINDOW_SECONDS))
        self.assertEqual(f.queue.statistics()['deliveries'],{'pending':1})

    async def test_telegram_retry_after_survives_restart_and_does_not_duplicate(self):
        for provider in PROVIDERS:
            f = self.bundle(provider)
            self.bot.send_message.side_effect = RetryAfter(120)
            await f.service.run_once()
            await self.tick(f,(verified(stock='5'),))
            before = self.bot.send_message.await_count
            self.assertEqual(f.queue.statistics()['deliveries'],{'retry':1})
            await self.tick(f,(verified(stock='5'),))
            self.assertEqual(self.bot.send_message.await_count,before)
            self.bot.send_message.side_effect = None
            restarted = self.bundle(provider)
            await self.tick(restarted,(verified(stock='5'),))
            self.assertEqual(restarted.queue.statistics()['deliveries'],{'sent':1})
            self.assertEqual(self.bot.send_message.await_count,before+1)
            self.assert_no_finance()

    async def test_definite_connection_error_retries_after_backoff_not_immediately(self):
        f = self.bundle()
        async def disconnected(**kwargs):
            raise NetworkError('synthetic') from httpx.ConnectError('DO-NOT-LOG')
        self.bot.send_message.side_effect = disconnected
        await f.service.run_once()
        await self.tick(f,(verified(stock='5'),))
        self.assertEqual(f.queue.statistics()['deliveries'],{'retry':1})
        self.assertEqual(f.queue.statistics()['delivery_retry_seconds'],60)
        self.bot.send_message.side_effect = None
        await self.tick(f,(verified(stock='5'),))
        self.assertEqual(self.bot.send_message.await_count,2)
        self.assertEqual(f.queue.statistics()['deliveries'],{'sent':1})

    async def test_five_uncertain_synthetic_deliveries_survive_restart_and_new_delivery(self):
        f = self.bundle()
        baseline = tuple(verified(i) for i in range(6))
        f.raw.products.return_value = baseline
        await f.service.run_once()
        self.bot.send_message.side_effect = TimedOut('DO-NOT-LOG')
        await self.tick(f,tuple(verified(i,'5') for i in range(5))+(verified(5),))
        uncertain = [row for row in self.rows('notification_deliveries') if row['status']=='uncertain']
        self.assertEqual(len(uncertain),5)
        self.bot.send_message.side_effect = None
        restarted = self.bundle()
        await self.tick(restarted,tuple(verified(i,'5') for i in range(6)))
        self.assertEqual(restarted.queue.statistics()['deliveries'],{'uncertain':5,'sent':1})
        self.assertEqual(uncertain,[row for row in self.rows('notification_deliveries') if row['status']=='uncertain'])
        self.assertEqual(self.bot.send_message.await_count,6)

    async def test_blocked_recipient_does_not_delay_other_user_or_reappear_on_retry(self):
        f = self.bundle()
        f.queue.register_start(202,202)
        async def send(**kwargs):
            if kwargs['chat_id']==101:
                raise Forbidden('DO-NOT-LOG')
            return SimpleNamespace(message_id=77)
        self.bot.send_message.side_effect = send
        await f.service.run_once()
        await self.tick(f,(verified(stock='5'),))
        await self.tick(f,(verified(stock='7'),))
        self.assertTrue(f.queue.chat(101)['blocked'])
        self.assertEqual(sum(call.kwargs['chat_id']==101 for call in self.bot.send_message.call_args_list),1)
        self.assertEqual(f.queue.statistics()['deliveries'],{'failed':1,'sent':2})

    async def test_transient_sqlite_ack_failure_retries_storage_without_resending(self):
        f = self.bundle()
        await f.service.run_once()
        original = f.queue.finish
        calls = []
        def finish(*args,**kwargs):
            calls.append(1)
            if len(calls)==1:
                raise sqlite3.OperationalError('database is locked')
            return original(*args,**kwargs)
        with patch.object(f.queue,'finish',side_effect=finish),patch('jv_supply.restock_io.asyncio.sleep',new=AsyncMock()):
            await self.tick(f,(verified(stock='5'),))
        self.assertEqual(len(calls),2)
        self.bot.send_message.assert_awaited_once()
        self.assertEqual(f.queue.statistics()['deliveries'],{'sent':1})

    async def test_queue_diagnostics_are_read_only_and_include_held_age_ack_and_sync(self):
        f,_ = await self.prepare_old_and_new('canboso')
        before = {table:self.rows(table) for table in ('restock_sync','restock_events','notification_deliveries','restock_batches')}
        state = f.queue.statistics()
        self.assertEqual(state['queue_depth'],1)
        self.assertEqual(state['held_queue_depth'],1)
        self.assertGreaterEqual(state['oldest_pending_age_seconds'],2400)
        self.assertIsNotNone(state['last_sync_at'])
        self.assertIsNotNone(state['last_confirmed_attempt_at'])
        self.assertIsNone(state['delivery_retry_seconds'])
        for language in ('es','en'):
            self.assertNotIn('DO-NOT-LOG',f.queue.status_text(language))
            section = await f.service.status_text(language)+'\n\n'+f.queue.status_text(language)
            self.assertLess(len('Proveedor: canboso\n'+section+'\n\nProveedor: bite_store\n'+section),4096)
        self.assertEqual(before,{table:self.rows(table) for table in before})
        self.assert_no_finance()

    async def test_stock_becoming_zero_prevents_a_queued_notice_for_both_providers(self):
        for provider in PROVIDERS:
            f = self.bundle(provider)
            await f.service.run_once()
            f.service.announcer = None
            await self.tick(f,(verified(stock='5'),))
            f.queue.prepare(self.now[0])
            f.service.announcer = f.dispatcher
            await self.tick(f,(verified(stock='0'),))
            self.assertEqual(f.queue.statistics()['deliveries'],{'suppressed':1})
        self.bot.send_message.assert_not_awaited()

    async def test_provider_429_keeps_known_stock_and_other_provider_continues(self):
        one,two = self.bundle('canboso'),self.bundle('bite_store')
        await one.service.run_once()
        await two.service.run_once()
        one.raw.products.side_effect = ProviderRateLimited(180)
        self.now[0] += 60
        self.assertFalse(await one.service.run_once())
        two.raw.products.return_value = (verified(stock='7'),)
        self.assertTrue(await two.service.run_once())
        self.assertEqual(one.store.status()['sync']['last_error'],'api_429')
        self.assertEqual(two.queue.statistics()['deliveries'],{'sent':1})
        self.assertEqual(one.store.status()['inventory']['products'],1)

    async def test_slow_telegram_does_not_block_following_inventory_commit(self):
        for provider in PROVIDERS:
            f = self.bundle(provider)
            await f.service.run_once()
            entered,release = asyncio.Event(),asyncio.Event()
            async def send(**kwargs):
                entered.set()
                await release.wait()
                return SimpleNamespace(message_id=77)
            self.bot.send_message.side_effect = send
            f.service.delivery_task = asyncio.create_task(f.service._deliver())
            try:
                await self.tick(f,(verified(stock='5'),))
                await asyncio.wait_for(entered.wait(),5)
                self.assertTrue(await asyncio.wait_for(self.tick(f,(verified(stock='9'),)),5))
                self.assertEqual(f.service.metrics['cycles'],3)
                self.assertEqual(f.queue.statistics()['deliveries'].get('sending'),1)
            finally:
                release.set()
                await f.service.stop()
            self.assert_no_finance()
