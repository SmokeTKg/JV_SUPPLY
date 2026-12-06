"""Conexion administrativa real, con fixtures aislados existentes y sin red."""

import sqlite3
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from tests import test_stars as fixtures
from jv_supply.config import Settings
from jv_supply.stars_telegram import StarsTelegram


class SupplierOrderCommandsTests(unittest.IsolatedAsyncioTestCase):
    # Reutilizar preparacion comprobada; no heredar ni volver a ejecutar sus 68 tests.
    setUp=fixtures.StarsTests.setUp
    http=fixtures.StarsTests.http
    gateway=fixtures.StarsTests.gateway
    invoice=fixtures.StarsTests.invoice
    payment=fixtures.StarsTests.payment
    approve=fixtures.StarsTests.approve
    paid=fixtures.StarsTests.paid
    supplier_wait_worker=fixtures.StarsTests.supplier_wait_worker
    waiting_supplier_order=fixtures.StarsTests.waiting_supplier_order
    supplier_rows=fixtures.StarsTests.supplier_rows

    def bridge(self):
        return StarsTelegram(Settings(admin_ids=frozenset((999,))),
            SimpleNamespace(orders=self.worker.orders),self.bot,{})

    def update(self,actor=999,chat='private'):
        message=SimpleNamespace(chat=SimpleNamespace(id=actor,type=chat),forward_origin=None,reply_text=AsyncMock())
        return SimpleNamespace(effective_user=SimpleNamespace(id=actor,is_bot=False),effective_message=message)

    async def test_registration_has_one_private_listing_and_one_resume_without_activation(self):
        bridge=self.bridge()
        handlers=[]
        bridge.register(SimpleNamespace(add_handler=handlers.append))
        for name,callback in (('supplierorders',bridge.supplier_orders_command),('resumeorder',bridge.resume_command)):
            matching=[h for h in handlers if name in getattr(h,'commands',())]
            self.assertEqual(len(matching),1)
            self.assertEqual(matching[0].callback,callback)
            self.assertIn('PRIVATE',str(matching[0].filters).upper())
        self.assertIsNone(bridge.service)
        self.assertIsNone(bridge.worker)
        self.assertIsNone(bridge.task)
        self.assertEqual(self.calls,[])
        self.bot.send_message.assert_not_awaited()

    async def test_disabled_commercial_bridge_lists_wait_and_private_notice_without_writes(self):
        attempt=await self.waiting_supplier_order()
        before=self.supplier_rows('supplier_topup_waits'),self.supplier_rows('supplier_topup_notices')
        bridge=self.bridge()
        update=self.update()
        with patch.object(self.purchase,'fulfill',new=AsyncMock(side_effect=AssertionError('No purchase'))) as purchase:
            await bridge.supplier_orders_command(update,SimpleNamespace(args=[]))
            purchase.assert_not_awaited()
        text=update.effective_message.reply_text.await_args.args[0]
        for expected in (attempt.id,'Bite Store','awaiting_supplier_topup','Coste aceptado: 0.50 USD',
                'Saldo observado: 0 USD','Faltante observado: 0.50 USD','Aviso privado: sent',
                'Origen: stars_test','/resumeorder '+attempt.id):
            self.assertIn(expected,text)
        self.assertNotIn('SYNTHETIC-UNIT',text)
        self.assertNotIn('synthetic-bite-key',text)
        self.assertEqual(before,(self.supplier_rows('supplier_topup_waits'),self.supplier_rows('supplier_topup_notices')))
        self.assertIsNone(bridge.task)
        self.assertIsNone(bridge.service)
        self.assertEqual(self.calls,[])

    async def test_non_admin_and_group_never_read_orders(self):
        bridge=self.bridge()
        with patch.object(bridge.handlers.orders,'supplier_pending',side_effect=AssertionError('No read')) as reader:
            for actor,chat in ((202,'private'),(999,'group')):
                await bridge.supplier_orders_command(self.update(actor,chat),SimpleNamespace(args=[]))
            reader.assert_not_called()

    async def test_readonly_repository_requires_admin_before_opening_connection(self):
        with patch('sqlite3.connect',side_effect=AssertionError('No database access')) as connect:
            with self.assertRaises(PermissionError):
                self.worker.orders.supplier_pending(202,frozenset((999,)))
            connect.assert_not_called()

    async def test_repository_uses_readonly_uri_and_closes_connection(self):
        original=sqlite3.connect
        opened=[]
        def readonly(*args,**kwargs):
            self.assertTrue(args[0].endswith('?mode=ro'))
            self.assertIs(kwargs['uri'],True)
            connection=original(*args,**kwargs)
            opened.append(connection)
            return connection
        with patch('sqlite3.connect',side_effect=readonly):
            report=self.worker.orders.supplier_pending(999,frozenset((999,)))
        self.assertTrue(report['schema_ready'])
        self.assertFalse(report['waits_ready'])
        self.assertEqual(report['rows'],[])
        self.assertEqual(len(opened),1)
        with self.assertRaises(sqlite3.ProgrammingError):
            opened[0].execute('SELECT 1')

    async def test_unpaid_order_and_missing_optional_migration_are_not_reported_as_paid(self):
        await self.invoice()
        update=self.update()
        await self.bridge().supplier_orders_command(update,SimpleNamespace(args=[]))
        text=update.effective_message.reply_text.await_args.args[0]
        self.assertIn('Sin pedidos pendientes',text)
        self.assertIn('extension pendiente',text)
        with self.db.connect() as c:
            self.assertIsNone(c.execute("SELECT 1 FROM sqlite_master WHERE name='supplier_topup_waits'").fetchone())
        self.assertEqual(self.calls,[])

    async def test_pending_list_is_bounded_and_deterministically_paginated(self):
        attempts=[await self.paid('page-'+str(i)) for i in range(6)]
        first=self.worker.orders.supplier_pending(999,frozenset((999,)),page=1)
        second=self.worker.orders.supplier_pending(999,frozenset((999,)),page=2)
        self.assertEqual(len(first['rows']),5)
        self.assertTrue(first['more'])
        self.assertEqual(len(second['rows']),1)
        self.assertFalse(second['more'])
        ids=[r['attempt_id'] for r in first['rows']+second['rows']]
        self.assertEqual(set(ids),{a.id for a in attempts})
        self.assertEqual(len(set(ids)),6)

    async def test_existing_resume_stays_disabled_after_readonly_listing(self):
        attempt=await self.waiting_supplier_order()
        bridge=self.bridge()
        update=self.update()
        await bridge.supplier_orders_command(update,SimpleNamespace(args=[]))
        with patch.object(self.worker.orders,'request_supplier_resume',side_effect=AssertionError('No resume')) as resume:
            await bridge.resume_command(update,SimpleNamespace(args=[attempt.id]))
            resume.assert_not_called()
        self.assertEqual(self.supplier_rows('supplier_topup_waits')[0]['state'],'awaiting_supplier_topup')
        self.assertEqual(self.calls,[])

    async def test_canboso_keeps_own_identity_and_never_routes_to_bite(self):
        from tests.complete_demo_support import CompleteDemo
        from jv_supply.stars_schema import install_supplier_topups
        runtime=CompleteDemo(enabled=True)
        self.addCleanup(runtime.close)
        install_supplier_topups(runtime.database)
        update=await runtime.select('canboso')
        await runtime.quantity('1')
        await runtime.choose(update,'USDT (BEP20)')
        reference=runtime.fixture.session(101).attempt_id
        runtime.state(reference,'finished',ipn=True)
        self.assertEqual((await runtime.check(101,reference)).status,'paid')
        runtime.purchase.manual_supplier_topup=True
        runtime.purchase.adapters.pop('canboso')
        await runtime.purchase.fulfill(101,reference)
        bridge=StarsTelegram(Settings(admin_ids=frozenset((999,))),runtime.handlers,self.bot,{})
        command=self.update()
        await bridge.supplier_orders_command(command,SimpleNamespace(args=[]))
        text=command.effective_message.reply_text.await_args.args[0]
        self.assertIn('Canboso',text)
        self.assertIn('Compra Canboso bloqueada',text)
        self.assertIn('contract_unverified',text)
        self.assertIn('Origen: simulation',text)
        self.assertNotIn('Bite Store',text)
        self.assertEqual(runtime.supplier_calls,[])

    async def test_invalid_pages_and_read_errors_do_not_reveal_exceptions(self):
        bridge=self.bridge()
        for args in (['0'],['1001'],['-1'],['1','2']):
            update=self.update()
            await bridge.supplier_orders_command(update,SimpleNamespace(args=args))
            self.assertIn('Uso:',update.effective_message.reply_text.await_args.args[0])
        with patch.object(bridge.handlers.orders,'supplier_pending',side_effect=RuntimeError('secret-never-log')):
            update=self.update()
            await bridge.supplier_orders_command(update,SimpleNamespace(args=[]))
            self.assertNotIn('secret-never-log',update.effective_message.reply_text.await_args.args[0])
        self.assertEqual(self.calls,[])
