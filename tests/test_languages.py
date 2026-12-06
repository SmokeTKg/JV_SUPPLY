"""Traducción local individual; nombres y descripciones comerciales intactos."""

import tempfile
import re
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

from jv_supply.bot import BotHandlers
from jv_supply.config import Settings
from jv_supply.db.database import Database
from jv_supply.preferences import UserPreferences
from jv_supply.providers.base import ProviderRegistry
from jv_supply.restock import announcement
from jv_supply.telegram_ui import WELCOME, main_menu
from tests.test_catalog import FakeProvider, button_callback
from tests.test_restock_store import verified
from tests.ui_assertions import legacy_details_callback


class LanguageTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.database = Database(Path(self.temp.name)/"languages.sqlite3")
        self.database.initialize()
        self.product = replace(verified(stock="5"),name="🧩 ChatGPT MiXeD™ / 30 DÍAS",description="Ver detalles\nPrecio: original\n⚠ Garantía del proveedor.")
        self.provider = FakeProvider((self.product,))
        self.provider.provider_id = "canboso"
        self.handlers = BotHandlers(Settings(),self.database,ProviderRegistry((self.provider,)))
        for user_id in (101,202):
            self.handlers.users.register(user_id,"Cliente",None)

    def update(self, data, user_id=101, chat="private"):
        message = SimpleNamespace(photo=(),reply_text=AsyncMock())
        query = SimpleNamespace(data=data,answer=AsyncMock(),edit_message_text=AsyncMock(),message=message)
        return SimpleNamespace(callback_query=query,effective_message=message,
                               effective_chat=SimpleNamespace(id=user_id,type=chat),effective_user=SimpleNamespace(id=user_id,first_name="Cliente",username=None))

    async def test_spanish_is_default_and_start_has_five_original_language_choices(self):
        self.assertEqual(self.handlers.preferences.language(101),"es")
        update = self.update("")
        await self.handlers.start(update,None)
        update.effective_message.reply_text.assert_awaited_once_with(WELCOME,reply_markup=main_menu())

    async def test_language_callback_persists_after_restart_and_is_individual(self):
        update = self.update("lang:en")
        await self.handlers.callback(update,None)
        self.assertIn("Language saved",update.callback_query.edit_message_text.call_args.kwargs["text"])
        reopened = UserPreferences(Database(self.database.path))
        self.assertEqual(reopened.language(101),"en")
        self.assertEqual(reopened.language(202),"es")
        update.callback_query.data = "menu:home"
        await self.handlers.callback(update,None)
        call = update.callback_query.edit_message_text.call_args.kwargs
        self.assertIn("Welcome",call["text"])
        self.assertEqual([button.text for row in call["reply_markup"].inline_keyboard for button in row],["Store","My account","My orders","My balance","Language"])

    async def test_language_can_change_back_without_resetting_store_state_or_registration(self):
        registered = self.handlers.users.profile(101)["created_at"]
        self.handlers.preferences.remember(101,"all",{"filter":"a","page":2})
        for locale in ("en","es"):
            await self.handlers.callback(self.update("lang:"+locale),None)
        self.assertEqual(self.handlers.preferences.language(101),"es")
        self.assertEqual(self.handlers.preferences.state(101)["all"]["page"],2)
        self.assertEqual(self.handlers.users.profile(101)["created_at"],registered)

    async def test_invalid_language_and_group_callbacks_cannot_change_preferences(self):
        await self.handlers.callback(self.update("lang:fr"),None)
        self.assertEqual(self.handlers.preferences.language(101),"es")
        grouped = self.update("lang:en",chat="group")
        await self.handlers.callback(grouped,None)
        grouped.callback_query.edit_message_text.assert_not_awaited()
        with self.assertRaises(ValueError):
            self.handlers.preferences.set_language(101,"fr")

    async def test_english_product_cards_and_details_keep_supplier_text_exactly(self):
        items,_ = await self.handlers.catalog.service.items()
        card = await self.handlers.catalog.render("catalog:show:"+items[0].key,language="en")
        self.assertTrue(card.text.startswith(self.product.name+"\n\n"))
        self.assertEqual((card.position,card.total),(1,1))
        self.assertIn("Price: 13.00 USD",card.text)
        self.assertNotIn("Status:",card.text)
        self.assertIn("Stock: 5",card.text)
        detail = await self.handlers.catalog.render(legacy_details_callback(card),language="en")
        body = detail.text[len(self.product.name + "\n\n"):]
        self.assertEqual(re.sub(r"\s", "", body), re.sub(r"\s", "", self.product.description))
        self.assertNotIn("Supplier description",detail.text)
        self.assertEqual(self.provider.products.return_value[0],self.product)

    async def test_store_filters_categories_and_buttons_follow_user_language(self):
        self.handlers.preferences.set_language(101,"en")
        for data,expected in (("menu:shop","JV Supply | Products"),("shop:categories","Select a category"),("shop:all","JV Supply | Products"),("menu:account","My account"),("menu:orders","You have no orders yet"),("menu:balance","My balance"),("menu:topup","Do not send money")):
            with self.subTest(data=data):
                update = self.update(data)
                await self.handlers.callback(update,None)
                call = update.callback_query.edit_message_text.call_args.kwargs
                self.assertIn(expected,call["text"])
                if data=='menu:account':
                    rows=call['reply_markup'].inline_keyboard
                    self.assertEqual([[button.text for button in row] for row in rows],[['⬅️ Back']])
                    self.assertEqual(rows[0][0].callback_data,'menu:home')
                    self.assertNotIn('Volver',rows[0][0].text)
                    self.assertNotIn('Information',str(call['reply_markup']))
                    home=self.update(rows[0][0].callback_data)
                    await self.handlers.callback(home,None)
                    home.callback_query.edit_message_text.assert_awaited_once()
                    self.assertEqual(home.callback_query.edit_message_text.call_args.kwargs['reply_markup'],main_menu('en'))
                    self.assertEqual(self.handlers.preferences.language(101),'en')
                else:
                    self.assertTrue(any(button.text in ("Main menu","Back to menu","Back to main menu") for row in call["reply_markup"].inline_keyboard for button in row))

    async def test_help_info_silence_and_resume_are_localized_without_changing_commands(self):
        update = self.update("")
        self.handlers.preferences.set_language(101,"en")
        await self.handlers.start(update,None)
        await self.handlers.help(update,None)
        self.assertIn("JV Supply Help",update.effective_message.reply_text.call_args.args[0])
        await self.handlers.silence(update,None)
        self.assertIn("Notifications muted",update.effective_message.reply_text.call_args.args[0])
        await self.handlers.resume(update,None)
        self.assertIn("Notifications resumed",update.effective_message.reply_text.call_args.args[0])
        update.callback_query.data = "menu:info"
        await self.handlers.callback(update,None)
        self.assertIn("/silenciar",update.callback_query.edit_message_text.call_args.kwargs["text"])

    async def test_restock_and_new_product_templates_translate_only_bot_owned_text(self):
        item = (await self.handlers.catalog.service.items())[0][0]
        for kind,heading in (("restocked","RESTOCK"),("new","NEW PRODUCT")):
            event = {"kind":kind,"provider_id":"canboso","product_id":self.product.external_id,"previous_stock":"0","stock":"5"}
            text,markup = announcement(item,event,private_chat=True,language="en")
            self.assertIn("JV SUPPLY | "+heading,text)
            self.assertIn(self.product.name,text)
            self.assertIn("Current stock: 5\nPrice: $13.00 USD",text)
            self.assertEqual(markup.inline_keyboard[0][0].text,"Buy Now")
            self.assertIsNone(markup.inline_keyboard[0][0].url)

    async def test_stale_availability_and_missing_descriptions_translate_without_inventing_data(self):
        self.provider.products.return_value = (replace(self.product,description="",stock=None,available=None,market_current=False),)
        items,_ = await self.handlers.catalog.service.items()
        card = await self.handlers.catalog.render("catalog:show:"+items[0].key,language="en")
        self.assertIn("Stock: Unconfirmed",card.text)
        self.assertNotIn("Availability unconfirmed",card.text)
        self.assertNotIn("Status:",card.text)
        self.assertNotIn("Stock: 0",card.text)
        self.assertIsNone(items[0].product.stock)
        spanish = await self.handlers.catalog.render("catalog:show:"+items[0].key,language="es")
        self.assertIn("Stock: Por confirmar",spanish.text)
        self.assertNotIn("Stock: 0",spanish.text)
        self.assertNotIn("Estado:",spanish.text)
        detail = await self.handlers.catalog.render(legacy_details_callback(card),language="en")
        self.assertIn("No description is available.",detail.text)

    async def test_language_changes_do_not_change_restock_audience_or_silence(self):
        self.handlers.notifications.register_start(101,101)
        self.handlers.notifications.set_enabled(101,False)
        before = self.handlers.notifications.chat(101)
        await self.handlers.callback(self.update("lang:en"),None)
        self.assertEqual(self.handlers.notifications.chat(101),before)
