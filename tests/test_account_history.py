"""Cuenta, pedidos y entregas propios; todos los registros se crean en SQLite temporal."""

import tempfile
import sqlite3
import unittest
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from jv_supply.bot import BotHandlers
from jv_supply.config import Settings
from jv_supply.db.database import Database, SCHEMA_VERSION
from jv_supply.preferences import UserPreferences
from tests.test_catalog import button_callback


class AccountHistoryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.database = Database(Path(self.temp.name)/"account.sqlite3")
        self.database.initialize()
        self.handlers = BotHandlers(Settings(),self.database)
        self.handlers.users.register(101,"Mi nombre",None)
        self.handlers.users.register(202,"Another buyer","another")
        with self.database.connect() as connection:
            connection.execute("INSERT INTO providers(id,name) VALUES('canboso','Canboso')")
            connection.execute("INSERT INTO products(id,provider_id,external_id,name,original_cost,currency) VALUES(1,'canboso','original','🧩 MiXeD / 30 DÍAS','10','USD')")

    def order(self, order_id=1, *, user_id=101, status="completed", quantity=None, delivery=None, refunded=0):
        with self.database.connect() as connection:
            connection.execute("INSERT INTO orders(id,user_id,product_id,idempotency_key,status,original_cost,sale_price,commission,net_profit,currency,price_source,created_at) "
                               "VALUES(?,?,1,?,?,'10','13.00','0','3','USD','global','2026-01-02T03:04:05Z')",
                               (order_id,user_id,f"test-{order_id}",status))
            if quantity is not None or delivery is not None or refunded:
                connection.execute("INSERT INTO order_details(order_id,quantity,delivery_content,refunded) VALUES(?,?,?,?)",(order_id,quantity,delivery,refunded))

    def movement(self, key, amount, kind, *, order_id=None, currency="USD"):
        with self.database.connect() as connection:
            connection.execute("INSERT INTO wallet_movements(user_id,currency,amount,kind,idempotency_key,order_id) VALUES(101,?,?,?,?,?)",(currency,amount,kind,key,order_id))

    async def test_account_shows_real_balances_and_keeps_order_totals_in_history(self):
        self.order()
        self.order(2,status="pending")
        self.movement("credit","50","credit")
        self.movement("debit","-13","debit",order_id=1)
        self.movement("refund","5","refund",order_id=1)
        self.movement("lempiras","100","credit",currency="HNL")
        screen = await self.handlers.account.render("menu:account",101)
        for text in ("Mi nombre","ID de usuario: 101","Sin nombre de usuario","42.00 USD"):
            self.assertIn(text,screen.text)
        self.assertNotIn('HNL',screen.text)
        self.assertIn('100.00 HNL',[str(value) for value in self.handlers.wallet.balances(101)])
        self.assertNotIn("referidos",screen.text)
        self.assertNotIn("puntos",screen.text)
        self.assertNotIn("another",screen.text)
        history = await self.handlers.account.render('menu:orders',101)
        self.assertIn('Pedidos totales: 2',history.text)
        self.assertIn('Total gastado: 8.00 USD',history.text)

    async def test_registration_date_and_account_data_survive_profile_updates_and_restart(self):
        before = self.handlers.users.profile(101)["created_at"]
        self.handlers.users.register(101,"Nombre actualizado","jv_test")
        reopened = BotHandlers(Settings(),Database(self.database.path))
        self.assertEqual(reopened.users.profile(101)["created_at"],before)
        card = await reopened.account.render("menu:account",101,"en")
        self.assertIn("Joined:",card.text)
        self.assertIn("@jv_test",card.text)
        self.assertIn("Total Balance: 0.00 USD",card.text)
        self.assertNotIn('UTC',card.text)
        self.assertEqual(reopened.users.profile(101)['created_at'],before)

    async def test_account_compact_spanish_layout_has_real_fields_in_requested_order(self):
        self.handlers.users.register(101,'<Nombre & real>','jv_test')
        with self.database.connect() as connection:
            connection.execute("UPDATE users SET created_at='2026-01-02T03:04:05Z' WHERE telegram_id=101")
        self.movement('visual-credit','7.50','credit')
        screen=await self.handlers.account.render('menu:account',101)
        self.assertEqual(screen.text,'\n'.join([
            '👤 Mi Cuenta','━━━━━━━━━━━━━━━━━━','','👤 Nombre: <Nombre & real>',
            '🆔 ID de usuario: 101','🔗 Usuario: @jv_test','📅 Se unió: 02 Ene 2026',
            '💰 Total Balance: 7.50 USD']))
        self.assertIsNone(screen.html_text)  # Los nombres se envían como texto literal.
        self.assertEqual(screen.text.count('\n\n'),1)
        self.assertEqual([[button.callback_data for button in row] for row in screen.markup.inline_keyboard],
                         [['menu:home']])
        self.assertEqual(screen.markup.inline_keyboard[0][0].text,'⬅️ Volver')
        for label in ('Puntos','Referidos','Pedidos realizados','Total gastado'):
            self.assertNotIn(label,screen.text)
        self.assertNotIn('Información',str(screen.markup))
        self.assertNotIn('UTC',screen.text)
        with self.database.connect() as connection:
            self.assertEqual(connection.execute('SELECT created_at FROM users WHERE telegram_id=101').fetchone()[0],
                             '2026-01-02T03:04:05Z')

    async def test_account_preserves_long_name_full_telegram_id_and_missing_username(self):
        user_id=2**63-1
        name='🧩'*200
        self.handlers.users.register(user_id,name,None)
        # El trigger wallet_for_new_user crea el contenedor al registrar al usuario;
        # mostrar cero no debe modificarlo ni crear movimientos u operaciones.
        tables=('wallets','wallet_movements','wallet_operations','wallet_audit')
        with self.database.connect() as connection:
            wallet=connection.execute('SELECT user_id,currency FROM wallets WHERE user_id=?',(user_id,)).fetchall()
            self.assertEqual([tuple(row) for row in wallet],[(user_id,'USD')])
            before={table:[tuple(row) for row in connection.execute('SELECT * FROM '+table+' ORDER BY rowid')]
                    for table in tables}
        screen=await self.handlers.account.render('menu:account',user_id)
        self.assertIn('👤 Nombre: '+name,screen.text)
        self.assertIn('🆔 ID de usuario: '+str(user_id),screen.text)
        self.assertIn('🔗 Usuario: Sin nombre de usuario',screen.text)
        self.assertIn('💰 Total Balance: 0.00 USD',screen.text)
        self.assertNotIn('@None',screen.text)
        self.assertEqual(len(screen.text.splitlines()),8)
        with self.database.connect() as connection:
            self.assertEqual(connection.execute('SELECT COUNT(*) FROM wallet_movements WHERE user_id=?',(user_id,)).fetchone()[0],0)
            self.assertEqual(connection.execute('SELECT COUNT(*) FROM wallet_operations WHERE user_id=?',(user_id,)).fetchone()[0],0)
            after={table:[tuple(row) for row in connection.execute('SELECT * FROM '+table+' ORDER BY rowid')]
                   for table in tables}
            self.assertEqual(after,before)

    async def test_account_rendering_keeps_wallet_entries_unchanged_and_shows_only_usd(self):
        self.movement('visual-usd','8.25','credit')
        self.movement('visual-hnl','10','credit',currency='HNL')
        with self.database.connect() as connection:
            before=[tuple(row) for row in connection.execute('SELECT * FROM wallet_movements ORDER BY id')]
        for language in ('es','en'):
            screen=await self.handlers.account.render('menu:account',101,language)
            self.assertIn('Total Balance: 8.25 USD',screen.text)
            self.assertNotIn('HNL',screen.text)
            self.assertEqual(screen.text.count('Total Balance:'),1)
            self.assertEqual(len(screen.text.splitlines()),8)
            self.assertEqual(button_callback(screen,'⬅️ Volver' if language=='es' else '⬅️ Back'),'menu:home')
            self.assertEqual(sum(len(row) for row in screen.markup.inline_keyboard),1)
        with self.database.connect() as connection:
            self.assertEqual([tuple(row) for row in connection.execute('SELECT * FROM wallet_movements ORDER BY id')],before)

    async def test_balance_retains_topup_entry_and_topups_remain_disabled(self):
        self.movement("credit","7.50","credit")
        screen = await self.handlers.account.render("menu:balance",101)
        self.assertIn("7.50 USD",screen.text)
        history = await self.handlers.wallet_view.render(button_callback(screen,"Historial de movimientos"),101)
        self.assertEqual(button_callback(history,"Recargar saldo"),"menu:topup")
        update = SimpleNamespace(effective_user=SimpleNamespace(id=101))
        self.assertIn("todavía no están disponibles",await self.handlers._page("menu:topup",update))

    async def test_empty_history_is_clear_and_links_to_store(self):
        for language, text in (("es","Aún no tienes pedidos"),("en","You have no orders yet")):
            screen = await self.handlers.account.render("menu:orders",101,language)
            self.assertIn(text,screen.text)
            self.assertTrue(any(button.callback_data=="menu:shop" for row in screen.markup.inline_keyboard for button in row))

    async def test_order_history_paginates_and_displays_only_owned_records(self):
        for index in range(1,13):
            self.order(index,quantity=2)
        self.order(13,user_id=202)
        screen = await self.handlers.account.render("orders:list:all:1",101)
        self.assertIn("Pedidos totales: 12",screen.text)
        self.assertIn("Página 2 de 3",screen.text)
        buttons = [button for row in screen.markup.inline_keyboard for button in row if button.callback_data.startswith("orders:show:")]
        self.assertEqual([button.text for button in buttons],[f"Pedido #{index}" for index in (7,6,5,4,3)])
        for text in ("Cantidad: 2","13.00 USD","2026-01-02 03:04 UTC","Completado","🧩 MiXeD / 30 DÍAS"):
            self.assertIn(text,screen.text)

    async def test_all_order_states_have_correct_filters_without_hiding_failed_orders(self):
        for index,status in enumerate(("draft","pending","processing","completed","failed","cancelled"),1):
            self.order(index,status=status)
        self.order(7,refunded=1)
        for mode,ids in (("all",[7,6,5,4,3]),("done",[4]),("pending",[3,2,1]),("refund",[7]),("cancel",[6])):
            with self.subTest(mode=mode):
                screen = await self.handlers.account.render(f"orders:list:{mode}:0",101)
                actual = [int(button.callback_data.split(":")[2]) for row in screen.markup.inline_keyboard for button in row if button.callback_data.startswith("orders:show:")]
                self.assertEqual(actual,ids)

    async def test_order_details_do_not_invent_quantity_for_legacy_orders(self):
        self.order()
        screen = await self.handlers.account.render("orders:show:1:all:0",101)
        self.assertIn("Cantidad: No registrada",screen.text)
        self.assertNotIn("Ver entrega",[button.text for row in screen.markup.inline_keyboard for button in row])
        self.assertEqual(button_callback(screen,"Volver a pedidos"),"orders:list:all:0")

    async def test_quantity_metadata_rejects_non_positive_and_fractional_units(self):
        self.order()
        for value in (0,-1,1.5):
            with self.subTest(quantity=value), self.assertRaises(sqlite3.IntegrityError), self.database.connect() as connection:
                connection.execute("INSERT INTO order_details(order_id,quantity) VALUES(1,?)",(value,))
        with self.database.connect() as connection:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM order_details").fetchone()[0],0)

    async def test_delivery_is_private_owned_and_never_leaks_in_history_or_other_buyers_details(self):
        self.order(delivery="PRIVATE-TEST-DELIVERY",quantity=1)
        listing = await self.handlers.account.render("menu:orders",101)
        self.assertNotIn("PRIVATE-TEST-DELIVERY",listing.text)
        detail = await self.handlers.account.render("orders:show:1:all:0",101)
        delivery = await self.handlers.account.render(button_callback(detail,"Ver entrega"),101)
        self.assertIn("PRIVATE-TEST-DELIVERY",delivery.text)
        for callback in ("orders:show:1:all:0","orders:delivery:1:all:0:0"):
            blocked = await self.handlers.account.render(callback,202)
            self.assertNotIn("PRIVATE-TEST-DELIVERY",blocked.text)
            self.assertIn("no está disponible",blocked.text)

    async def test_delivery_sections_preserve_all_content_and_fit_telegram(self):
        from jv_supply.catalog_ui import text_size
        content = ("  PRIVATE-TEST 🔐\r\n\n- Clave sintética.\n"*400)
        self.order(delivery=content)
        callback = "orders:delivery:1:all:0:0"
        chunks = []
        while callback:
            screen = await self.handlers.account.render(callback,101,"en")
            self.assertLessEqual(text_size(screen.text),4096)
            chunks.append(screen.text.split("\n\n",1)[1])
            callback = next((button.callback_data for row in screen.markup.inline_keyboard for button in row if button.text=="Next"),None)
        self.assertEqual("".join(chunks),content)

    async def test_pending_cancelled_failed_or_refunded_delivery_cannot_be_read(self):
        for index,status in enumerate(("pending","cancelled","failed"),1):
            self.order(index,status=status,delivery="PRIVATE-TEST")
        self.order(4,delivery="PRIVATE-TEST",refunded=1)
        for index in range(1,5):
            screen = await self.handlers.account.render(f"orders:delivery:{index}:all:0:0",101)
            self.assertNotIn("PRIVATE-TEST",screen.text)
            self.assertIn("no está disponible",screen.text)

    async def test_complete_ledger_refund_is_detected_without_rewriting_legacy_order(self):
        self.order(delivery="PRIVATE-TEST")
        self.movement("paid","-13","debit",order_id=1)
        self.movement("returned","13","refund",order_id=1)
        self.assertEqual(self.handlers.orders.detail(101,1)["status"],"refunded")
        self.assertEqual(self.handlers.orders.spent(101)[0].amount,Decimal(0))
        self.assertIsNone(self.handlers.orders.delivery(101,1))
        with self.database.connect() as connection:
            self.assertEqual(connection.execute("SELECT status FROM orders").fetchone()[0],"completed")

    async def test_large_order_ids_and_forged_callbacks_are_controlled(self):
        self.order(2**60)
        screen = await self.handlers.account.render(f"orders:show:{2**60}:all:0",101)
        self.assertIn(f"Pedido #{2**60}",screen.text)
        for data in ("orders:show:-1:all:0","orders:show:1:wrong:0","orders:list:all:-1","orders:delivery:1:all:0:99999999"):
            with self.subTest(data=data):
                invalid = await self.handlers.account.render(data,101)
                self.assertIn("no está disponible",invalid.text)

    async def test_group_callbacks_cannot_expose_account_orders_or_delivery(self):
        self.order(delivery="PRIVATE-TEST")
        for data in ("menu:account","menu:orders","orders:delivery:1:all:0:0"):
            message = SimpleNamespace(reply_text=AsyncMock(),photo=())
            query = SimpleNamespace(data=data,answer=AsyncMock(),edit_message_text=AsyncMock(),message=message)
            update = SimpleNamespace(callback_query=query,effective_message=message,effective_user=SimpleNamespace(id=101,first_name="Cliente",username=None),effective_chat=SimpleNamespace(type="group",id=-1))
            await self.handlers.callback(update,None)
            query.edit_message_text.assert_not_awaited()
            message.reply_text.assert_not_awaited()

    async def test_history_views_do_not_create_orders_or_movements(self):
        self.order()
        with self.database.connect() as connection:
            before = [tuple(row) for row in connection.execute("SELECT * FROM orders")]
        for data in ("menu:account","menu:orders","orders:list:done:0","orders:show:1:all:0"):
            await self.handlers.account.render(data,101)
        with self.database.connect() as connection:
            self.assertEqual([tuple(row) for row in connection.execute("SELECT * FROM orders")],before)
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM wallet_movements").fetchone()[0],0)

    async def test_migration_from_six_is_additive_idempotent_and_preserves_business_rows(self):
        self.order()
        self.movement("credit","50","credit")
        self.handlers.notifications.register_start(101,101)
        self.handlers.notifications.set_enabled(101,False)
        from tests.test_restock_store import verified
        restock = self.handlers.restock.store
        token = restock.claim_poll(1000,60)
        restock.record(token,(verified(stock="0"),),1000)
        token = restock.claim_poll(1060,60)
        restock.record(token,(verified(stock="3"),),1060)
        with self.database.connect() as connection:
            before = {table:[tuple(row) for row in connection.execute(f"SELECT * FROM {table}")] for table in
                      ("users","orders","wallet_movements","products","restock_events","restock_inventory","restock_sync","operational_chats","notification_preferences")}
            connection.execute("DROP TABLE order_details")
            connection.execute("DROP TABLE user_ui_settings")
            connection.execute("PRAGMA user_version=6")
        self.database.initialize()
        self.database.initialize()
        with self.database.connect() as connection:
            self.assertEqual(connection.execute("PRAGMA user_version").fetchone()[0],SCHEMA_VERSION)
            for table,rows in before.items():
                self.assertEqual([tuple(row) for row in connection.execute(f"SELECT * FROM {table}")],rows)
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM order_details").fetchone()[0],0)
        self.assertEqual(UserPreferences(self.database).language(101),"es")

    async def test_failed_storefront_migration_rolls_back_without_locking_sqlite(self):
        with self.database.connect() as connection:
            connection.execute("DROP TABLE order_details")
            connection.execute("DROP TABLE user_ui_settings")
            connection.execute("PRAGMA user_version=6")
        original = Path.read_text
        def script(path,*args,**kwargs):
            content = original(path,*args,**kwargs)
            return content+"\nINVALID SQL;" if path.name=="storefront.sql" else content
        with patch.object(Path,"read_text",new=script), self.assertRaises(sqlite3.OperationalError):
            self.database.initialize()
        with self.database.connect() as connection:
            self.assertEqual(connection.execute("PRAGMA user_version").fetchone()[0],6)
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM users").fetchone()[0],2)
            self.assertIsNone(connection.execute("SELECT name FROM sqlite_master WHERE name='user_ui_settings'").fetchone())
        self.database.initialize()
