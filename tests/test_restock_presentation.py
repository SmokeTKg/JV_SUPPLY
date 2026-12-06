"""Avisos y apertura privada: Telegram simulado, sin polling ni anuncios reales."""

import tempfile
import unittest
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from telegram import ReplyKeyboardRemove

from telegram.error import BadRequest

from jv_supply.bot import BotHandlers
from jv_supply.catalog_service import product_key
from jv_supply.config import Settings
from jv_supply.db.database import Database
from jv_supply.money import Money
from jv_supply.providers.base import ProviderRegistry
from jv_supply.restock import RestockService, announcement
from jv_supply.restock_store import RestockStore
from jv_supply.telegram_ui import WELCOME
from tests.test_catalog import FakeProvider
from tests.test_restock_store import verified
from tests.ui_assertions import require_callback, legacy_details_callback, visible_html


class RestockPresentationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.database = Database(Path(self.temp.name) / "presentation.sqlite3")
        self.database.initialize()
        self.canboso = tuple(replace(verified(index, "5"), name=f"MiXeD 🧩 CodeX™ / {index} — 30 DÍAS", sold=Decimal("0"))
                             for index in range(15))
        self.bite = tuple(replace(product, cost=Money(Decimal("8"), "USD"), stock=Decimal("7"), sold=Decimal("9"))
                          for product in self.canboso[:12])
        providers = []
        for provider_id, products in (("canboso", self.canboso), ("bite_store", self.bite)):
            provider = FakeProvider(products)
            provider.provider_id = provider_id
            providers.append(provider)
        self.settings = Settings()  # Sin claves ni publicaciones habilitadas.
        self.handlers = BotHandlers(self.settings, self.database, ProviderRegistry(tuple(providers)))
        self.handlers.catalog_images.get = AsyncMock(side_effect=AssertionError("La ficha de texto no solicita imágenes"))

    def event(self, item):
        return {"id": "synthetic-event", "provider_id": item.provider_id, "product_id": item.product.external_id,
                "kind": "restocked", "previous_stock": "0", "stock": str(item.product.stock)}

    def update(self, callback, *, photo=False):
        message = SimpleNamespace(message_id=100, photo=(SimpleNamespace(file_id="original-photo"),) if photo else (),
                                  reply_text=AsyncMock(), reply_photo=AsyncMock())
        message.reply_text.return_value = SimpleNamespace(message_id=150, photo=(), document=None)
        query = SimpleNamespace(data=callback, message=message, answer=AsyncMock(), edit_message_text=AsyncMock(),
                                edit_message_reply_markup=AsyncMock(), edit_message_media=AsyncMock())
        return SimpleNamespace(callback_query=query, effective_message=message,
                               effective_chat=SimpleNamespace(type="private", id=101),
                               effective_user=SimpleNamespace(id=101, first_name="Cliente de prueba", username=None))

    async def representative_items(self):
        items, failed = await self.handlers.catalog.service.items()
        self.assertFalse(failed)
        return items[0], items[len(self.canboso)]

    async def test_private_buttons_resolve_provider_and_original_id_without_start_or_url(self):
        first, second = await self.representative_items()
        self.assertEqual(first.product.external_id, second.product.external_id)
        callbacks = []
        for item in (first, second):
            _, markup = announcement(item, self.event(item), private_chat=True)
            button = markup.inline_keyboard[0][0]
            self.assertEqual(button.text, "Buy Now")
            self.assertIsNone(button.url)
            self.assertEqual(button.callback_data, "catalog:show:" + product_key(item.provider_id, item.product.external_id))
            self.assertLessEqual(len(button.callback_data.encode()), 64)
            self.assertNotIn("start", button.callback_data)
            callbacks.append(button.callback_data)
        self.assertNotEqual(*callbacks)

    async def test_channel_buttons_keep_deep_links_for_each_provider(self):
        for item in await self.representative_items():
            with self.subTest(provider=item.provider_id):
                _, markup = announcement(item, self.event(item))
                button = markup.inline_keyboard[0][0]
                self.assertIsNone(button.callback_data)
                self.assertEqual(button.url, "https://t.me/JVSupplyBot?start=restock_" + item.key)

    async def test_private_text_announcements_edit_same_message_into_correct_global_card(self):
        total = len(self.canboso) + len(self.bite)
        for item, position, price in zip(await self.representative_items(), (1, len(self.canboso) + 1), ("13.00 USD", "10.40 USD")):
            with self.subTest(provider=item.provider_id):
                _, markup = announcement(item, self.event(item), private_chat=True)
                update = self.update(markup.inline_keyboard[0][0].callback_data)
                with patch.object(self.handlers, "start", new=AsyncMock(side_effect=AssertionError("No generar /start"))):
                    await self.handlers.callback(update, None)
                query = update.callback_query
                query.answer.assert_awaited_once()
                query.edit_message_text.assert_not_awaited()
                text = visible_html(update.effective_message.reply_text.call_args.args[0])
                self.assertTrue(text.startswith(item.product.name+"\n\n"))
                self.assertNotIn("Proveedor:",text)
                screen = await self.handlers._catalog_screen(query.data)
                self.assertEqual((screen.position,screen.total),(position,total))
                self.assertIn("Precio: $" + price, text)
                self.assertIn(f"Stock: {item.product.stock}\n\nVendidos: {item.product.sold}\n", text)
                self.assertNotIn(WELCOME, text)
                update.effective_message.reply_text.assert_awaited_once()
                self.assertIsInstance(update.effective_message.reply_text.call_args.kwargs["reply_markup"], ReplyKeyboardRemove)
                update.effective_message.reply_photo.assert_not_awaited()
                query.edit_message_media.assert_not_awaited()

    async def test_notice_alias_keeps_one_card_and_tienda_returns_safely_with_legacy_details_available(self):
        item = (await self.representative_items())[1]
        _, markup = announcement(item, self.event(item), private_chat=True)
        update = self.update(markup.inline_keyboard[0][0].callback_data)
        query = update.callback_query
        await self.handlers.callback(update, None)
        self.assertIsInstance(update.effective_message.reply_text.call_args.kwargs["reply_markup"], ReplyKeyboardRemove)
        # El alias antiguo no debe emitir una segunda ficha.
        query.data = "notice:show:" + item.key
        await self.handlers.callback(update, None)
        query.edit_message_text.assert_not_awaited()
        update.effective_message.reply_text.assert_awaited_once()
        card = await self.handlers._catalog_screen(query.data)
        detail = await self.handlers._catalog_screen(legacy_details_callback(card))
        self.assertIn(item.product.description, detail.text)
        self.assertEqual(require_callback(detail.markup, text="⬅️ Volver a ficha"), query.data)
        await self.handlers.shop_command(update, None)
        restored = update.effective_message.reply_text.call_args.args[0]
        self.assertIn("JV Supply | Productos", restored)
        self.assertIn("✅ Disponibles", restored)
        self.assertEqual(update.effective_message.reply_text.await_count, 2)

    async def test_photo_announcement_opens_one_text_card_and_retires_original_keyboard(self):
        item = (await self.representative_items())[1]
        _, markup = announcement(item, self.event(item), private_chat=True)
        update = self.update(markup.inline_keyboard[0][0].callback_data, photo=True)
        await self.handlers.callback(update, None)
        query = update.callback_query
        query.edit_message_text.assert_not_awaited()
        query.edit_message_media.assert_not_awaited()
        update.effective_message.reply_photo.assert_not_awaited()
        update.effective_message.reply_text.assert_awaited_once()
        self.assertIn(item.product.name, visible_html(update.effective_message.reply_text.call_args.args[0]))
        query.edit_message_reply_markup.assert_not_awaited()

    async def test_repeated_callback_not_modified_does_not_create_another_message(self):
        item = (await self.representative_items())[0]
        _, markup = announcement(item, self.event(item), private_chat=True)
        update = self.update(markup.inline_keyboard[0][0].callback_data)
        await self.handlers.callback(update, None)
        update.callback_query.edit_message_text.side_effect = BadRequest("Message is not modified")
        await self.handlers.callback(update, None)
        update.callback_query.edit_message_text.assert_not_awaited()
        update.effective_message.reply_text.assert_awaited_once()

    async def test_deleted_or_unknown_product_does_not_open_welcome_or_a_different_offer(self):
        update = self.update("catalog:show:" + "f" * 24)
        await self.handlers.callback(update, None)
        text = update.effective_message.reply_text.call_args.args[0]
        self.assertIn("ya no está disponible", text)
        self.assertNotIn(WELCOME, text)
        update.effective_message.reply_text.assert_awaited_once()

    async def test_stored_fallback_separates_equal_ids_and_marks_availability_unverified(self):
        for provider_id, product in (("canboso", self.canboso[0]), ("bite_store", self.bite[0])):
            product = replace(product, external_id="stored-only-id")
            store = RestockStore(self.database, provider_id, "presentation-test")
            token = store.claim_poll(1000, 60)
            self.assertEqual(store.record(token, (product,), 1000), 0)
            self.handlers.restocks[provider_id] = RestockService(self.settings, store, None, self.handlers.catalog.service)
        for provider_id, price in (("canboso", "13.00 USD"), ("bite_store", "10.40 USD")):
            with self.subTest(provider=provider_id):
                update = self.update("catalog:show:" + product_key(provider_id, "stored-only-id"))
                await self.handlers.callback(update, None)
                text = update.effective_message.reply_text.call_args.args[0]
                self.assertIn("Precio: " + price, text)
                self.assertIn("Stock: Por confirmar", text)
                self.assertNotIn(WELCOME, text)
                update.effective_message.reply_text.assert_awaited_once()

    async def test_event_from_other_provider_cannot_create_button_for_same_original_id(self):
        item = (await self.representative_items())[0]
        with self.assertRaises(ValueError):
            announcement(item, {**self.event(item), "provider_id": "bite_store"}, private_chat=True)
