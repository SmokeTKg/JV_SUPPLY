"""Arranque y diagnósticos del monitor, con SQLite temporal y APIs simuladas."""

import asyncio
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from telegram.error import RetryAfter, TimedOut

from jv_supply.bot import build_application
from jv_supply.catalog_service import CatalogService
from jv_supply.config import Settings
from jv_supply.db.database import Database
from jv_supply.notifications_delivery import NotificationDispatcher
from jv_supply.notifications_store import NotificationStore
from jv_supply.providers.base import ProviderError, ProviderRateLimited, ProviderRegistry
from jv_supply.restock import RestockService
from jv_supply.restock_store import RestockStore
from jv_supply.security import JsonFormatter
from jv_supply.users import UserRepository
from tests.test_canboso import FAKE_KEY
from tests.test_catalog import FakeProvider
from tests.test_restock_store import verified


class RestockDiagnosticTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.database = Database(Path(self.temp.name) / "diagnostics.sqlite3")
        self.database.initialize()
        self.now = [1000.0]
        self.settings = Settings(canboso_api_key=FAKE_KEY, restock_enabled=True, restock_private_enabled=True)
        self.store = RestockStore(self.database, "canboso", "diagnostic-test")
        self.notifications = NotificationStore(self.store, self.settings, clock=lambda: self.now[0])
        self.users = UserRepository(self.database)
        self.users.register(101, "DO-NOT-LOG-CLIENT", None)
        self.notifications.register_start(101, 101)
        self.bot = SimpleNamespace(send_message=AsyncMock(return_value=SimpleNamespace(message_id=77)),
                                   send_photo=AsyncMock())
        self.image = AsyncMock(return_value=None)
        async def sleep(seconds):
            self.now[0] += seconds
        self.dispatcher = NotificationDispatcher(self.notifications, self.bot, self.image,
                                                 clock=lambda: self.now[0], sleep=sleep)
        self.provider = FakeProvider(())
        self.pricing = CatalogService(ProviderRegistry(()), self.database)
        self.service = self.new_service()

    def new_service(self):
        return RestockService(self.settings, self.store, self.provider, self.pricing,
                              announcer=self.dispatcher, clock=lambda: self.now[0])

    async def tick(self, products):
        self.provider.products.return_value = products
        result = await self.service.run_once()
        self.now[0] += 60
        return result

    async def test_first_cycle_logs_verified_count_and_no_historical_announcements(self):
        with self.assertLogs("jv_supply", level="DEBUG") as logs:
            await self.tick(tuple(verified(index, "5") for index in range(123)))
        text = "\n".join(logs.output)
        for expected in ("[RESTOCK] Consulta completada | Productos: 123",
                         "[RESTOCK] Productos nuevos: 0 | Reposiciones: 0",
                         "[RESTOCK] Destinatarios elegibles: 1", "[RESTOCK] Mensajes enviados: 0"):
            self.assertIn(expected, text)
        self.bot.send_message.assert_not_awaited()
        self.assertNotIn("DO-NOT-LOG-CLIENT", text)
        self.assertNotIn(FAKE_KEY, text)

    async def test_success_logs_count_confirmed_messages_per_cycle_not_cumulatively(self):
        await self.tick((verified(stock="5"),))
        for stock in ("35", "40"):
            with self.assertLogs("jv_supply", level="INFO") as logs:
                await self.tick((verified(stock=stock),))
            text = "\n".join(logs.output)
            self.assertIn("Productos nuevos: 0 | Reposiciones: 1", text)
            self.assertIn("Entrega confirmada por Telegram", text)
            self.assertIn("Mensajes enviados: 1", text)
            self.assertNotIn("Mensajes enviados: 2", text)
        self.assertEqual(self.bot.send_message.await_count, 2)

    async def test_new_products_have_their_own_diagnostic_count(self):
        await self.tick((verified(),))
        with self.assertLogs("jv_supply", level="INFO") as logs:
            await self.tick((verified(), verified(999, "3")))
        self.assertIn("Productos nuevos: 1 | Reposiciones: 0", "\n".join(logs.output))
        self.assertIn("NUEVO PRODUCTO", self.bot.send_message.call_args.kwargs["text"])

    async def test_api_429_logs_retry_after_and_preserves_wait_after_restart(self):
        self.provider.products.side_effect = ProviderRateLimited(180)
        with self.assertLogs("jv_supply", level="WARNING") as logs:
            self.assertFalse(await self.service.run_once())
        self.assertIn("Canboso limitado (429) | Reintento en: 180 s", "\n".join(logs.output))
        self.service = self.new_service()
        self.now[0] = 1179
        self.assertFalse(await self.service.run_once())
        self.provider.products.assert_awaited_once()
        self.assertEqual(self.store.status()["sync"]["next_poll"], 1180)

    async def test_query_errors_never_log_exception_bodies_or_sensitive_values(self):
        secret = "PRIVATE-RESPONSE-BODY " + FAKE_KEY
        for error in (ProviderError(secret), RuntimeError(secret)):
            self.provider.products.side_effect = error
            with self.assertLogs("jv_supply", level="WARNING") as logs:
                self.assertFalse(await self.service.run_once())
            text = "\n".join(logs.output)
            self.assertIn("Reintento en: 60 s", text)
            self.assertNotIn(secret, text)
            self.assertNotIn(FAKE_KEY, text)
            self.assertNotIn("Consulta completada", text)
            self.now[0] += 60
        self.bot.send_message.assert_not_awaited()

    async def test_unverified_data_is_reported_without_success_or_publication(self):
        with self.assertLogs("jv_supply", level="WARNING") as logs:
            self.assertFalse(await self.tick((replace(verified(stock="99"), market_current=False),)))
        text = "\n".join(logs.output)
        self.assertIn("Respuesta no verificable o inválida | Sin anuncios", text)
        self.assertNotIn("Consulta completada", text)
        self.bot.send_message.assert_not_awaited()

    async def test_telegram_429_is_reported_as_retry_and_not_as_sent(self):
        await self.tick((verified(),))
        self.bot.send_message.side_effect = RetryAfter(180)
        with self.assertLogs("jv_supply", level="DEBUG") as logs:
            await self.tick((verified(stock="3"),))
        text = "\n".join(logs.output)
        self.assertIn("Telegram limitado (429) | Reintento en: 180 s", text)
        self.assertIn("Mensajes enviados: 0", text)
        self.assertIn("Reintentos: 1", text)
        self.assertNotIn("Entrega confirmada", text)

    async def test_ambiguous_delivery_is_not_reported_as_sent_or_resent_after_restart(self):
        await self.tick((verified(),))
        self.bot.send_message.side_effect = TimedOut("PRIVATE-ERROR " + FAKE_KEY)
        with self.assertLogs("jv_supply", level="DEBUG") as logs:
            await self.tick((verified(stock="3"),))
        text = "\n".join(logs.output)
        self.assertIn("Entrega sin confirmar", text)
        self.assertIn("Mensajes enviados: 0", text)
        self.assertIn("Sin confirmar: 1", text)
        self.assertNotIn(FAKE_KEY, text)
        self.service = self.new_service()
        await self.tick((verified(stock="3"),))
        self.bot.send_message.assert_awaited_once()

    async def test_successful_delivery_and_repeated_inventory_do_not_duplicate_on_restart(self):
        await self.tick((verified(),))
        await self.tick((verified(stock="3"),))
        self.store = RestockStore(Database(self.database.path), "canboso", "diagnostic-test")
        self.service = self.new_service()
        with self.assertLogs("jv_supply", level="DEBUG") as logs:
            await self.tick((verified(stock="3"),))
        self.assertIn("Reposiciones: 0", "\n".join(logs.output))
        self.assertIn("Mensajes enviados: 0", "\n".join(logs.output))
        self.bot.send_message.assert_awaited_once()

    async def test_eligible_count_excludes_silenced_blocked_and_later_registrations(self):
        for user_id in (202, 303, 404):
            self.users.register(user_id, "DO-NOT-LOG-CLIENT", None)
            self.notifications.register_start(user_id, user_id)
        self.notifications.set_enabled(202, False)
        with self.database.connect() as connection:
            connection.execute("UPDATE operational_chats SET enabled=0,blocked=1 WHERE user_id=303")
            connection.execute("UPDATE operational_chats SET enabled_at=1001 WHERE user_id=404")
        with self.assertLogs("jv_supply", level="DEBUG") as logs:
            await self.tick((verified(),))
        self.assertIn("Destinatarios elegibles: 1", "\n".join(logs.output))

    async def test_start_is_idempotent_and_logs_only_one_monitor(self):
        self.service._run = AsyncMock(side_effect=asyncio.Event().wait)
        try:
            with self.assertLogs("jv_supply", level="INFO") as logs:
                await self.service.start()
                task = self.service.task
                await self.service.start()
                self.assertIs(self.service.task, task)
                await asyncio.sleep(0)
                await self.service.stop()
            self.assertEqual(sum("Monitor iniciado" in line for line in logs.output), 1)
            self.assertEqual(sum("Monitor detenido" in line for line in logs.output), 1)
        finally:
            await self.service.stop()

    async def test_missing_provider_never_claims_that_monitor_started(self):
        self.service.provider = None
        with self.assertLogs("jv_supply", level="ERROR") as logs:
            await self.service.start()
        self.assertIsNone(self.service.task)
        self.assertIn("Proveedor no configurado", "\n".join(logs.output))
        self.assertNotIn("Monitor iniciado", "\n".join(logs.output))

    async def test_disabled_monitor_does_not_start_or_query(self):
        self.service.settings = replace(self.settings, restock_enabled=False)
        with self.assertLogs("jv_supply", level="INFO") as logs:
            await self.service.start()
        self.assertIn("Monitor desactivado", "\n".join(logs.output))
        self.assertIsNone(self.service.task)
        self.provider.products.assert_not_awaited()

    async def test_monitor_loop_logs_and_waits_sixty_seconds_after_success(self):
        self.provider.products.return_value = (verified(),)
        with patch("jv_supply.restock.asyncio.sleep", new=AsyncMock(side_effect=asyncio.CancelledError)) as sleep:
            with self.assertLogs("jv_supply", level="DEBUG") as logs, self.assertRaises(asyncio.CancelledError):
                await self.service._run()
        sleep.assert_awaited_once_with(60)
        self.assertIn("Próxima consulta en: 60 s", "\n".join(logs.output))

    async def test_application_hook_starts_real_worker_without_second_polling(self):
        app = build_application(replace(self.settings, token="123456:" + "A" * 35), self.database, ProviderRegistry(()))
        worker = app.bot_data["restock"]
        worker.provider = self.provider
        worker.clock = lambda: self.now[0]
        worker.announcer = None  # Baseline sin destinatarios ni conexión a Telegram.
        self.provider.products.return_value = (verified(),)
        sleeping = asyncio.Event()
        async def idle(seconds):
            # Espera a que también termine store.status(): ninguna conexión
            # SQLite queda en un hilo al limpiar el directorio en Windows.
            self.assertEqual(seconds, 60)
            sleeping.set()
            await asyncio.Event().wait()
        try:
            with patch("telegram.ext.Updater.start_polling", new=AsyncMock()) as polling:
                with self.assertLogs("jv_supply", level="DEBUG") as logs, patch("jv_supply.restock.asyncio.sleep", new=idle):
                    await app.post_init(app)
                    task = worker.task
                    await app.post_init(app)
                    await asyncio.wait_for(sleeping.wait(), timeout=10)
                    self.assertIs(worker.task, task)
                    await app.post_stop(app)
                    await app.post_shutdown(app)
                polling.assert_not_awaited()
            self.assertEqual(sum("Monitor iniciado" in line for line in logs.output), 1)
            self.assertTrue(any("Consulta completada | Productos: 1" in line for line in logs.output))
        finally:
            await app.post_shutdown(app)

    async def test_json_terminal_formatter_retains_safe_diagnostic_prefix(self):
        import json
        import logging
        record = logging.LogRecord("jv_supply.restock", logging.INFO, __file__, 0,
                                   "[RESTOCK] Productos nuevos: %d | Reposiciones: %d", (0, 1), None)
        payload = json.loads(JsonFormatter((FAKE_KEY,)).format(record))
        self.assertEqual(payload["message"], "[RESTOCK] Productos nuevos: 0 | Reposiciones: 1")
        self.assertNotIn(FAKE_KEY, str(payload))

    async def test_idle_queries_do_not_flood_info_logs(self):
        with self.assertNoLogs("jv_supply", level="INFO"):
            await self.tick((verified(),))
            await self.tick((verified(),))

    async def test_read_only_diagnostic_reports_success_without_new_alerts(self):
        await self.tick((verified(),))
        diagnostic=await self.service.diagnostics()
        self.assertEqual(diagnostic['last_outcome'],'success')
        self.assertEqual(diagnostic['new_events'],0)
        self.assertEqual(diagnostic['query_products'],1)
        self.assertGreaterEqual(diagnostic['query_seconds'],0)
        self.assertEqual(diagnostic['state']['inventory']['latest_verified_at'],1000)
        text=await self.service.status_text()
        self.assertIn('exitosa; avisos nuevos: 0',text)
        self.assertIn('Productos de última consulta: 1',text)

    async def test_diagnostic_distinguishes_stopped_delayed_and_recovered_monitor(self):
        self.assertEqual((await self.service.diagnostics())['health'],'stopped')
        self.service.task=asyncio.create_task(asyncio.Event().wait())
        try:
            self.provider.products.return_value=(verified(),)
            await self.service.run_once()
            self.assertEqual((await self.service.diagnostics())['health'],'waiting')
            self.now[0]=1200
            self.assertEqual((await self.service.diagnostics())['health'],'overdue')
            await self.service.run_once()
            self.assertEqual((await self.service.diagnostics())['health'],'waiting')
            self.assertEqual(self.provider.products.await_count,2)
        finally:
            await self.service.stop()

    async def test_failed_worker_is_visible_without_exception_body_or_credentials(self):
        secret='PRIVATE-WORKER '+FAKE_KEY
        async def fail():
            raise RuntimeError(secret)
        self.service.task=asyncio.create_task(fail())
        with self.assertRaises(RuntimeError):
            await self.service.task
        diagnostic=await self.service.diagnostics()
        self.assertEqual(diagnostic['health'],'failed')
        self.assertEqual(diagnostic['task_error'],'RuntimeError')
        text=await self.service.status_text()
        self.assertIn('Salud del monitor: fallido',text)
        self.assertIn('RuntimeError',text)
        self.assertNotIn(secret,text)
        self.assertNotIn(FAKE_KEY,text)
        self.service.task=None

    async def test_diagnostic_reports_rate_limit_and_recovery_without_claiming_success(self):
        self.service.task=asyncio.create_task(asyncio.Event().wait())
        try:
            self.provider.products.side_effect=ProviderRateLimited(180)
            self.assertFalse(await self.service.run_once())
            diagnostic=await self.service.diagnostics()
            self.assertEqual(diagnostic['last_outcome'],'api_429')
            self.assertEqual(diagnostic['health'],'waiting')
            self.assertIsNone(diagnostic['query_products'])
            self.assertIsNone(diagnostic['new_events'])
            self.assertEqual(diagnostic['state']['sync']['next_poll'],1180)
            self.provider.products.side_effect=None
            self.provider.products.return_value=(verified(),)
            self.now[0]=1180
            self.assertTrue(await self.service.run_once())
            self.assertEqual((await self.service.diagnostics())['last_outcome'],'success')
        finally:
            await self.service.stop()

    async def test_diagnostic_detects_in_progress_and_overdue_query_without_extra_requests(self):
        entered,release=asyncio.Event(),asyncio.Event()
        async def query():
            entered.set()
            await release.wait()
            return (verified(),)
        self.provider.products.side_effect=query
        self.service.task=asyncio.create_task(self.service.run_once())
        task=self.service.task
        try:
            await asyncio.wait_for(entered.wait(),5)
            self.assertEqual((await self.service.diagnostics())['health'],'querying')
            self.now[0]=1086
            self.assertEqual((await self.service.diagnostics())['health'],'overdue')
            self.provider.products.assert_awaited_once()
            release.set()
            self.assertTrue(await asyncio.wait_for(task,5))
            self.assertIsNone(self.service._query_started_at)
            self.assertEqual((await self.service.diagnostics())['last_outcome'],'success')
        finally:
            release.set()
            await self.service.stop()

    async def test_diagnostic_does_not_change_inventory_queue_or_query_providers(self):
        await self.tick((verified(),))
        tables=('restock_sync','restock_inventory','restock_events','notification_deliveries','wallet_movements','orders')
        with self.database.connect() as connection:
            before={name:[tuple(row) for row in connection.execute('SELECT * FROM '+name)] for name in tables}
        calls=self.provider.products.await_count
        for _ in range(3):
            await self.service.diagnostics()
            await self.service.status_text()
        with self.database.connect() as connection:
            after={name:[tuple(row) for row in connection.execute('SELECT * FROM '+name)] for name in tables}
        self.assertEqual(before,after)
        self.assertEqual(self.provider.products.await_count,calls)
        self.bot.send_message.assert_not_awaited()
