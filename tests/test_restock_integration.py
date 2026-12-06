"""Configuración y rutas de restock sin iniciar polling ni contactar servicios."""

import tempfile
import re
import unittest
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from urllib.parse import parse_qs, urlsplit

from jv_supply.bot import BotHandlers, build_application
from jv_supply.catalog_service import product_key
from jv_supply.config import Settings
from jv_supply.db.database import Database
from jv_supply.extraction.documents import account_scope
from jv_supply.providers.base import ProviderRegistry
from jv_supply.restock_store import RestockStore
from jv_supply.restock import announcement
from jv_supply.security import require_admin
from tests.test_canboso import FAKE_KEY
from tests.test_catalog import FakeProvider
from tests.test_restock_store import verified
from tests.test_quoted_products_preview import QuoteReader
from tests.ui_assertions import require_callback, legacy_details_callback, visible_html


class RestockIntegrationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.database = Database(Path(self.temp.name) / "integration.sqlite3")
        self.database.initialize()
        self.settings = Settings(admin_ids=frozenset({123}), canboso_api_key=FAKE_KEY)
        self.originals = tuple(verified(index, "1") for index in range(123))
        provider = FakeProvider(self.originals)
        provider.provider_id = "canboso"
        self.registry = ProviderRegistry((provider,))
        self.handlers = BotHandlers(self.settings, self.database, self.registry)
        self.message = SimpleNamespace(reply_text=AsyncMock(), reply_photo=AsyncMock(), photo=())
        self.query = SimpleNamespace(data="menu:home", answer=AsyncMock(), message=self.message,
                                     edit_message_text=AsyncMock(), edit_message_media=AsyncMock())
        self.update = SimpleNamespace(effective_user=SimpleNamespace(id=123, first_name="Cliente", username=None),
                                      effective_chat=SimpleNamespace(type="private"), effective_message=self.message, callback_query=self.query)

    async def test_status_is_admin_only_and_shows_persisted_state(self) -> None:
        await self.handlers.restock_status(self.update, None)
        text = self.message.reply_text.call_args.args[0]
        self.assertIn("Restock automático: desactivado", text)
        self.assertIn("Eventos detectados: 0", text)
        self.assertIn("Última consulta exitosa: Sin consultas", text)
        self.assertNotIn(FAKE_KEY, text)
        self.update.effective_user.id = 999
        await self.handlers.restock_status(self.update, None)
        self.assertEqual(self.message.reply_text.call_args.args[0], "Acceso reservado a administradores autorizados.")

    async def test_status_is_not_exposed_in_groups(self) -> None:
        self.update.effective_chat.type = "group"
        await self.handlers.restock_status(self.update, None)
        self.message.reply_text.assert_not_awaited()

    async def test_status_authorized_admin_uses_the_central_admin_policy(self):
        with patch('jv_supply.bot.require_admin',wraps=require_admin) as authorize:
            await self.handlers.restock_status(self.update,None)
        authorize.assert_called_once_with(123,self.handlers.admin.admin_ids)
        self.assertEqual(self.handlers.admin.admin_ids,self.settings.admin_ids)
        self.message.reply_text.assert_awaited_once()
        self.assertIn('Restock automático:',self.message.reply_text.call_args.args[0])

    async def test_status_rejects_unlisted_user_before_reading_monitor_state(self):
        self.update.effective_user.id=999
        self.update.effective_user.username='propietario'
        self.update.effective_chat.id=999
        with patch('jv_supply.bot.require_admin',wraps=require_admin) as authorize:
            with patch.object(self.handlers.restock,'status_text',new=AsyncMock(side_effect=AssertionError('Sin acceso'))):
                await self.handlers.notifications_status(self.update,None)
        authorize.assert_called_once_with(999,self.handlers.admin.admin_ids)
        self.message.reply_text.assert_awaited_once_with('Acceso reservado a administradores autorizados.')

    async def test_empty_admin_configuration_does_not_infer_owner_or_register_user(self):
        self.handlers=BotHandlers(replace(self.settings,admin_ids=frozenset()),self.database,self.registry)
        with patch.object(self.handlers.users,'register',side_effect=AssertionError('No registrar')):
            with patch.object(self.handlers.restock,'status_text',new=AsyncMock(side_effect=AssertionError('Sin acceso'))):
                await self.handlers.restock_status(self.update,None)
        self.message.reply_text.assert_awaited_once_with('Acceso reservado a administradores autorizados.')
        with self.database.connect() as connection:
            self.assertEqual(connection.execute('SELECT COUNT(*) FROM users').fetchone()[0],0)

    async def test_status_command_does_not_register_users_or_create_wallets(self):
        with self.database.connect() as connection:
            before={name:[tuple(row) for row in connection.execute('SELECT * FROM '+name)]
                    for name in ('users','wallets','restock_sync','restock_events')}
        with patch.object(self.handlers.users,'register',side_effect=AssertionError('Diagnóstico de solo lectura')):
            await self.handlers.restock_status(self.update,None)
        self.message.reply_text.assert_awaited_once()
        with self.database.connect() as connection:
            after={name:[tuple(row) for row in connection.execute('SELECT * FROM '+name)] for name in before}
        self.assertEqual(after,before)

    async def test_existing_product_deep_link_keeps_original_catalog_position(self) -> None:
        key = product_key("canboso", self.originals[64].external_id)
        await self.handlers.start(self.update, SimpleNamespace(args=[f"restock_{key}"]))
        self.assertTrue(visible_html(self.message.reply_text.call_args.args[0]).startswith(self.originals[64].name+"\n\n"))
        screen = await self.handlers._catalog_screen("catalog:show:"+key)
        self.assertEqual((screen.position,screen.total),(65,123))
        markup = self.message.reply_text.call_args.kwargs["reply_markup"]
        self.assertEqual(markup.to_dict(), {"remove_keyboard": True})

    async def test_new_product_link_and_details_work_without_inserting_into_123_products(self) -> None:
        store = RestockStore(self.database, "canboso", account_scope(FAKE_KEY))
        new = verified(999, "8")
        token = store.claim_poll(1000, 60)
        store.record(token, (new,), 1000)
        key = product_key("canboso", new.external_id)
        await self.handlers.start(self.update, SimpleNamespace(args=[f"restock_{key}"]))
        text = self.message.reply_text.call_args.args[0]
        self.assertIn(new.name, text)
        self.assertIn("Stock: Por confirmar", text)
        self.assertNotIn("Estado:", text)
        markup = self.message.reply_text.call_args.kwargs["reply_markup"]
        self.assertEqual(markup.to_dict(), {"remove_keyboard": True})
        # Los detalles de la navegación normal continúan disponibles fuera del checkout.
        normal = await self.handlers._catalog_screen("notice:show:"+key)
        self.query.data = legacy_details_callback(normal)
        await self.handlers.callback(self.update, None)
        detail_text = visible_html(self.query.edit_message_text.call_args.kwargs["text"])
        self.assertTrue(detail_text.startswith(new.name + "\n\n"))
        self.assertEqual(re.sub(r"\s", "", detail_text[len(new.name + "\n\n"):]), re.sub(r"\s", "", new.description))
        detail = self.query.edit_message_text.call_args.kwargs["reply_markup"]
        self.assertEqual([len(row) for row in detail.inline_keyboard], [1])
        self.assertEqual([button.text for row in detail.inline_keyboard for button in row], ["⬅️ Volver a ficha"])
        self.query.data = require_callback(detail, text="⬅️ Volver a ficha")
        self.assertEqual(self.query.data, "notice:show:" + key)
        await self.handlers.callback(self.update, None)
        restored = self.message.reply_text.call_args
        self.assertEqual(restored.args[0], normal.html_text if normal.html_text is not None else normal.text)
        self.assertEqual(restored.kwargs["reply_markup"].to_dict(), {"remove_keyboard": True})
        await self.handlers.shop_command(self.update, None)
        listing = self.message.reply_text.call_args.args[0]
        self.assertIn("JV Supply | Productos", listing)
        self.assertIn("✅ Disponibles", listing)
        self.assertEqual(self.query.edit_message_text.await_count, 1)
        self.assertEqual(self.message.reply_text.await_count, 3)
        self.query.edit_message_media.assert_not_awaited()
        items, _ = await self.handlers.catalog.service.items()
        self.assertEqual(tuple(item.product for item in items), self.originals)
        self.message.reply_photo.assert_not_awaited()
        with self.database.connect() as connection:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM orders").fetchone()[0], 0)
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM wallet_movements").fetchone()[0], 0)

    async def test_unknown_deep_link_is_safe(self) -> None:
        await self.handlers.start(self.update, SimpleNamespace(args=["restock_" + "a" * 24]))
        self.assertIn("ya no está disponible", self.message.reply_text.call_args.args[0])
        self.assertNotIn(FAKE_KEY, self.message.reply_text.call_args.args[0])

    async def test_disabled_application_does_not_start_worker_or_second_polling(self) -> None:
        settings = Settings(token="123456:" + "A" * 35)
        app = build_application(settings, self.database, self.registry)
        with patch("telegram.ext.Updater.start_polling", new=AsyncMock()) as polling:
            await app.post_init(app)
            self.assertIsNone(app.bot_data["restock"].task)
            await app.post_stop(app)
            await app.post_shutdown(app)
            polling.assert_not_awaited()
        commands = [command for handler in app.handlers[0] if hasattr(handler, "commands") for command in handler.commands]
        self.assertIn("restock_status", commands)

    async def test_enabled_lifecycle_uses_existing_application_hooks(self) -> None:
        settings = Settings(token="123456:" + "A" * 35, canboso_api_key=FAKE_KEY,
                            restock_enabled=True, restock_channel_id="@test_channel")
        app = build_application(settings, self.database, self.registry)
        worker = app.bot_data["restock"]
        worker.start, worker.stop = AsyncMock(), AsyncMock()
        await app.post_init(app)
        worker.start.assert_awaited_once()
        await app.post_stop(app)
        await app.post_shutdown(app)
        self.assertEqual(worker.stop.await_count, 2)

    async def test_ver_producto_button_opens_exact_product_in_jv_supply_bot(self) -> None:
        original = self.originals[64]
        updated = replace(original, stock=Decimal("35"))
        store = self.handlers.restock.store
        token = store.claim_poll(1000, 60)
        store.record(token, (original,), 1000)
        token = store.claim_poll(1060, 60)
        store.record(token, (updated,), 1060)
        event = store.pending((updated,))[0]
        item = (await self.handlers.catalog.service.price_products("canboso", (updated,)))[0]
        key = product_key("canboso", original.external_id)
        self.assertEqual(item.key, key)
        self.assertEqual(item.sale_price.amount, original.cost.amount * Decimal("1.30"))
        self.assertEqual(item.sale_price.currency, original.cost.currency)
        # El proveedor simulado confirma el mismo inventario que originó el evento.
        self.registry.get("canboso").products.return_value = tuple(
            updated if product.external_id == original.external_id else product for product in self.originals)

        def commercial_snapshot():
            with self.database.connect() as connection:
                return {table: [tuple(row) for row in connection.execute(f"SELECT * FROM {table} ORDER BY rowid")]
                        for table in ("products", "orders", "wallet_movements", "restock_inventory", "restock_events",
                                      "restock_sync", "restock_batches", "notification_deliveries")}

        before = commercial_snapshot()
        for private in (False, True):
            for index, method in enumerate(("Wallet", "USDT (BEP20)")):
                with self.subTest(private=private, method=method):
                    _, markup = announcement(item, event, private_chat=private)
                    button = markup.inline_keyboard[0][0]
                    self.assertEqual(button.text, "Buy Now")
                    source_id = 100 + int(private)*100 + index*20
                    card = SimpleNamespace(message_id=source_id+1, photo=(), document=None)
                    source = SimpleNamespace(message_id=source_id, photo=(), reply_text=AsyncMock(return_value=card),
                                             reply_photo=AsyncMock())
                    query = SimpleNamespace(data=button.callback_data, message=source, answer=AsyncMock(),
                                            edit_message_text=AsyncMock(), edit_message_media=AsyncMock())
                    update = SimpleNamespace(effective_user=self.update.effective_user,
                                             effective_chat=SimpleNamespace(id=123, type="private"),
                                             effective_message=source, callback_query=query if private else None)
                    if private:
                        self.assertIsNone(button.url)
                        self.assertEqual(button.callback_data, "catalog:show:"+key)
                        with patch.object(self.handlers, "start", new=AsyncMock()) as start:
                            await self.handlers.callback(update, None)
                            start.assert_not_awaited()
                    else:
                        url = urlsplit(button.url)
                        self.assertEqual((url.scheme, url.netloc, url.path), ("https", "t.me", "/JVSupplyBot"))
                        args = parse_qs(url.query)["start"]
                        self.assertEqual(args, ["restock_"+key])
                        await self.handlers.start(update, SimpleNamespace(args=args))

                    source.reply_text.assert_awaited_once()
                    sent = source.reply_text.call_args
                    self.assertEqual(sent.kwargs["parse_mode"], "HTML")
                    visible = visible_html(sent.args[0])
                    self.assertTrue(visible.startswith(original.name+"\n\n"))
                    self.assertIn(f"Precio: ${item.sale_price}", visible)
                    self.assertIn("Stock: 35", visible)
                    self.assertTrue(visible.endswith("Introduce la cantidad que deseas comprar (1–35):"))
                    reader = QuoteReader()
                    reader.feed(sent.args[0])
                    self.assertEqual("".join(reader.quoted), original.description)
                    self.assertEqual(sent.kwargs["reply_markup"].to_dict(), {"remove_keyboard": True})
                    session = self.handlers.purchases.get((123, 123))
                    self.assertIsNotNone(session)
                    self.assertEqual((session.product_key, session.provider_id, session.original_id),
                                     (key, "canboso", original.external_id))
                    self.assertEqual((session.stage, session.anchor.message_id), ("quantity", card.message_id))
                    query.edit_message_text.assert_not_awaited()
                    query.edit_message_media.assert_not_awaited()
                    source.reply_photo.assert_not_awaited()

                    payment = SimpleNamespace(message_id=source_id+11, photo=(), document=None)
                    incoming = SimpleNamespace(message_id=source_id+10, text="1", reply_to_message=card,
                                               reply_text=AsyncMock(return_value=payment))
                    quantity_update = SimpleNamespace(effective_user=update.effective_user,
                        effective_chat=update.effective_chat, effective_message=incoming)
                    await self.handlers.purchase_message(quantity_update, None)
                    incoming.reply_text.assert_awaited_once()
                    total = incoming.reply_text.call_args
                    checkout_text=visible_html(total.args[0])
                    self.assertEqual(checkout_text,f'JV SUPPLY | CONFIRMAR COMPRA\n\nProducto: {item.product.name}\nCantidad: 1\nTotal: ${item.sale_price}\n\nSelecciona el método de pago:')
                    buttons = [value for row in total.kwargs["reply_markup"].inline_keyboard for value in row]
                    self.assertEqual([value.text for value in buttons], ["Wallet","USDT (BEP20)"])
                    self.assertEqual([len(row) for row in total.kwargs["reply_markup"].inline_keyboard], [1,1])
                    self.assertTrue(all(value.text != "Binance Pay" and not value.callback_data.startswith("demo:binance:")
                                        for value in buttons))
                    self.assertTrue(all(value.url is None for value in buttons))
                    session = self.handlers.purchases.get((123, 123))
                    self.assertEqual((session.product_key, session.quantity, session.stage), (key, 1, "payment"))
                    self.assertIsNone(session.selected_method)
                    query.message = payment
                    query.data = require_callback(total.kwargs['reply_markup'],text=method)
                    self.assertEqual(query.data,('demo:wallet:' if method=='Wallet' else 'demo:usdt:')+session.token)
                    update.callback_query = query
                    await self.handlers.callback(update, None)
                    query.edit_message_text.assert_awaited_once()
                    stopped = query.edit_message_text.call_args.kwargs
                    stopped_text = visible_html(stopped['text'])
                    if method=='Wallet':
                        self.assertTrue(stopped_text.startswith('JV SUPPLY | WALLET'))
                        self.assertIn('Saldo insuficiente. Recarga mediante USDT (BEP20).',stopped_text)
                        self.assertIn('Modo demostración. No se debitará saldo ni se comprarán productos reales.',stopped_text)
                    else:
                        self.assertTrue(stopped_text.startswith('USDT (BEP20) | CHECKOUT'))
                        self.assertIn('Estado: Esperando pago',stopped_text)
                        self.assertIn('Modo demostración. No envíes dinero.',stopped_text)
                    self.assertIn(item.product.name, stopped_text)
                    self.assertIn(str(item.sale_price), stopped_text)
                    self.assertNotIn('Binance Pay', stopped_text)
                    labels = [value.text for row in stopped['reply_markup'].inline_keyboard for value in row]
                    self.assertEqual(labels, ['Recargar saldo','Cancelar pago'] if method=='Wallet' else ['Cancelar pago'])
                    self.assertEqual(self.handlers.purchases.get((123, 123)).stage,'checkout')
                    source.reply_text.assert_awaited_once()
        self.assertEqual(commercial_snapshot(), before)


class RestockConfigurationTests(unittest.TestCase):
    def load(self, environment: dict):
        with tempfile.TemporaryDirectory() as directory, patch.dict("os.environ", environment, clear=True):
            return Settings.load(Path(directory) / "missing.env")

    def test_defaults_keep_restock_off_with_sixty_second_interval(self) -> None:
        settings = self.load({})
        self.assertFalse(settings.restock_enabled)
        self.assertEqual(settings.restock_interval, 60)
        self.assertEqual(settings.restock_channel_id, "")

    def test_enabled_configuration_requires_key_and_channel(self) -> None:
        for environment in ({"RESTOCK_ENABLED": "true"},
                            {"RESTOCK_ENABLED": "true", "CANBOSO_API_KEY": FAKE_KEY, "RESTOCK_CHANNEL_ENABLED": "true"}):
            with self.subTest(environment=tuple(environment)), self.assertRaises(ValueError):
                self.load(environment)
        for channel in ("-1001234567890", "@test_channel"):
            settings = self.load({"RESTOCK_ENABLED": "true", "CANBOSO_API_KEY": FAKE_KEY, "RESTOCK_CHANNEL_ID": channel})
            self.assertTrue(settings.restock_enabled)
            self.assertEqual(settings.restock_channel_id, channel)

    def test_invalid_switch_channel_and_short_interval_are_rejected(self) -> None:
        for key, value in (("RESTOCK_ENABLED", "yes"), ("RESTOCK_INTERVAL_SECONDS", "59"),
                           ("RESTOCK_INTERVAL_SECONDS", "NaN"), ("RESTOCK_CHANNEL_ID", "https://t.me/test"),
                           ("RESTOCK_CHANNEL_ID", "123")):
            with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                self.load({key: value})
