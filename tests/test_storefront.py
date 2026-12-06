"""Tienda multiproveedor, categorías y navegación con datos simulados."""

import tempfile
import unittest
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
from telegram.error import BadRequest

from jv_supply.bot import BotHandlers
from jv_supply.catalog_service import product_key
from jv_supply.config import Settings
from jv_supply.db.database import Database
from jv_supply.money import Money
from jv_supply.preferences import UserPreferences
from jv_supply.product_categories import category_for, grouped
from jv_supply.providers.base import ProviderRegistry
from jv_supply.providers.cache import CachedProvider
from jv_supply.telegram_ui import main_menu
from tests.test_catalog import FakeProvider, button_callback
from tests.ui_assertions import legacy_details_callback
from tests.test_restock_store import verified
from tests.ui_assertions import require_button


def selections(screen):
    return [button for row in screen.markup.inline_keyboard for button in row
            if button.callback_data.startswith("shop:p:")]


class StorefrontTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.database = Database(Path(self.temp.name) / "store.sqlite3")
        self.database.initialize()
        self.now = [1000.0]
        self.first = FakeProvider(tuple(replace(verified(index, "5"), name=f"🧩 CHAT GPT Plus / {index}™ — 30 DÍAS") for index in range(15)))
        self.first.provider_id = "canboso"
        self.second = FakeProvider(tuple(replace(verified(index, "0"), name=f"{'ChatGPT' if index < 10 else 'Netflix'} MiXeD {index}",
                                               cost=Money(Decimal("8"), "USD")) for index in range(12)))
        self.second.provider_id = "bite_store"
        registry = ProviderRegistry(tuple(CachedProvider(provider, clock=lambda: self.now[0]) for provider in (self.first,self.second)))
        self.handlers = BotHandlers(Settings(), self.database, registry)
        self.handlers.users.register(101,"Cliente",None)
        self.handlers.users.register(202,"Another client",None)
        self.store = self.handlers.storefront

    def update(self, data):
        message = SimpleNamespace(photo=(), reply_text=AsyncMock(), reply_photo=AsyncMock())
        query = SimpleNamespace(data=data, message=message, answer=AsyncMock(), edit_message_text=AsyncMock())
        return SimpleNamespace(callback_query=query,effective_message=message,effective_chat=SimpleNamespace(id=101,type="private"),
                               effective_user=SimpleNamespace(id=101,first_name="Cliente",username=None))

    async def test_main_menu_has_five_working_entries_without_support_or_dead_buttons(self):
        menu = main_menu()
        self.assertEqual([button.text for row in menu.inline_keyboard for button in row], ["Tienda","Mi cuenta","Mis pedidos","Mi saldo","Idioma"])
        for row in menu.inline_keyboard:
            for button in row:
                update = self.update(button.callback_data)
                await self.handlers.callback(update,None)
                update.callback_query.edit_message_text.assert_awaited_once()
                update.effective_message.reply_text.assert_not_awaited()
                self.assertNotIn("Soporte",update.callback_query.edit_message_text.call_args.kwargs["text"])
        self.assertNotIn("menu:topup",[button.callback_data for row in menu.inline_keyboard for button in row])

    async def test_store_opens_populated_categories_in_two_columns(self):
        entry = await self.store.render("shop:categories",101)
        screen = entry
        category_buttons = [button for row in screen.markup.inline_keyboard for button in row if button.callback_data.startswith("shop:c:")]
        self.assertEqual([(button.text,button.callback_data) for button in category_buttons], [("ChatGPT","shop:c:chatgpt"),("Netflix","shop:c:netflix")])
        self.assertEqual(screen.total,27)
        self.assertEqual(len(screen.markup.inline_keyboard[0]),2)
        self.assertNotIn("Grok",screen.text)
        items,_ = await self.handlers.catalog.service.items()
        self.assertEqual(sum(len(value) for value in grouped(items).values()),len(items))

    def test_category_matching_rejects_similar_and_ambiguous_brands_without_changing_names(self):
        cases = {"Grok":"grok","Grokking":"other","Netflixy":"other","CANVASS":"other","GeminiX":"other",
                 "ChatGPT + Netflix":"other","OpenAI ChatGPT Codex":"chatgpt","NordVPN 30 días":"vpn",
                 "Office 365":"microsoft","Office Desk":"other","API GPT":"other","Apple Pay ChatGPT":"chatgpt",
                 "Canva™":"canva","Grok®":"grok"}
        for name,expected in cases.items():
            with self.subTest(name=name):
                product = replace(verified(),name=name)
                self.assertEqual(category_for(product),expected)
                self.assertEqual(product.name,name)

    async def test_classic_keeps_all_provider_order_prices_and_ten_per_page(self):
        items,_ = await self.handlers.catalog.service.items()
        seen = set()
        for mode in ("s","z"):
            expected = [item for item in items if item.product.stock>0] if mode=="s" else [item for item in items if item.product.stock==0]
            pages = (len(expected)+9)//10
            found = []
            for page in range(pages):
                screen = await self.store.render(f"shop:l:all:{mode}:{page}",101)
                self.assertEqual((screen.page,screen.pages,screen.total),(page,pages,len(expected)))
                buttons = selections(screen)
                self.assertEqual(len(buttons),min(10,len(expected)-page*10))
                found.extend(button.callback_data.split(":")[2] for button in buttons)
            self.assertEqual(found,[item.key for item in expected])
            self.assertFalse(seen.intersection(found))
            seen.update(found)
        self.assertEqual(len(seen),27)
        self.first.products.assert_awaited_once()
        self.second.products.assert_awaited_once()

    async def test_available_and_exhausted_filters_exclude_unknown_and_saved_stock(self):
        self.first.products.return_value = (verified(0,"3"),verified(1,"0"),verified(2,None),replace(verified(3,"7"),market_current=False),replace(verified(4,"0"),market_current=False))
        self.second.products.return_value = ()
        for mode,expected in (("a",1),("s",1),("z",1)):
            with self.subTest(mode=mode):
                screen = await self.store.render(f"shop:l:all:{mode}:0",101)
                self.assertEqual(len(selections(screen)),expected)
                if mode!="a":
                    self.assertNotIn("sin verificación actual",selections(screen)[0].text)

    async def test_category_products_details_and_back_keep_filter_page_and_provider(self):
        listing = await self.store.render("shop:l:chatgpt:s:1",101)
        self.assertEqual(listing.total,15)
        self.assertTrue(all("Netflix" not in button.text for button in selections(listing)))
        card = await self.store.render(selections(listing)[3].callback_data,101)
        self.assertEqual((card.position,card.total),(14,15))
        detail = await self.store.render(legacy_details_callback(card),101)
        restored = await self.store.render(button_callback(detail,"⬅️ Volver a ficha"),101)
        self.assertEqual(restored,card)
        back = await self.store.render(button_callback(card,"Volver a productos"),101)
        self.assertEqual(back.text,listing.text)
        self.assertEqual(back.markup,listing.markup)

    async def test_bite_same_original_id_opens_its_own_offer(self):
        screen = await self.store.render("shop:l:all:z:0",101)
        card = await self.store.render(selections(screen)[0].callback_data,101)
        self.assertNotIn("Proveedor:",card.text)
        self.assertIn("Precio: 10.40 USD",card.text)
        self.assertIn("Stock: 0",card.text)
        self.assertIn(self.second.products.return_value[0].name,card.text)

    async def test_switching_views_and_restart_restore_classic_page_and_filter(self):
        await self.store.render("shop:l:all:z:1",101)
        await self.store.render("shop:cats:0",101)
        await self.store.render("shop:c:chatgpt",101)
        from jv_supply.store_ui import StoreView
        reopened = StoreView(self.handlers.catalog.service,UserPreferences(Database(self.database.path)))
        remembered = reopened.preferences.state(101)["all"]
        screen = await reopened.render(f"shop:l:all:{remembered['filter']}:{remembered['page']}",101)
        self.assertEqual((screen.page,screen.pages,screen.total),(1,2,12))
        self.assertEqual(len(selections(screen)),2)

    async def test_category_page_is_remembered_after_switching_back_from_classic(self):
        await self.store.render("shop:l:chatgpt:s:2",101)
        await self.store.render("shop:all",101)
        screen = await self.store.render("shop:c:chatgpt",101)
        self.assertEqual((screen.page,screen.pages,screen.total),(0,2,15))

    async def test_many_category_pages_return_to_the_same_grid_page(self):
        from jv_supply.product_categories import LABELS
        self.first.products.return_value = tuple(replace(verified(index,"5"),name=label) for index,label in enumerate(LABELS.values()))
        self.second.products.return_value = ()
        grid = await self.store.render("shop:cats:1",101)
        button = require_button(grid.markup, callback_prefix="shop:c:")
        selected = await self.store.render(button.callback_data,101)
        self.assertEqual((grid.page,grid.pages),(0,1))
        self.assertEqual(button_callback(selected,"⬅️ Volver a categorías"),"shop:cats:0")

    async def test_removed_product_and_expired_category_have_safe_return_paths(self):
        listing = await self.store.render("shop:l:netflix:z:0",101)
        callback = selections(listing)[0].callback_data
        self.second.products.return_value = self.second.products.return_value[:10]
        self.now[0] += 61
        screen = await self.store.render(callback,101)
        self.assertIn("ya no está disponible",screen.text)
        self.assertTrue(any(button.callback_data.startswith("shop:") for row in screen.markup.inline_keyboard for button in row))
        grid = await self.store.render("shop:cats:0",101)
        self.assertNotIn("shop:c:netflix",[button.callback_data for row in grid.markup.inline_keyboard for button in row])

    async def test_pagination_clamps_after_catalog_shrink_and_invalid_callbacks_do_not_crash(self):
        self.second.products.return_value = tuple(replace(p,stock=Decimal(3),available=True) for p in self.second.products.return_value)
        await self.store.render("shop:l:all:s:2",101)
        self.second.products.return_value = ()
        self.now[0] += 61
        screen = await self.store.render("shop:l:all:s:2",101)
        self.assertEqual((screen.page,screen.pages,screen.total),(1,2,15))
        for data in ("shop:bad","shop:l:missing:s:0","shop:l:all:invalid:0","shop:l:all:s:-1","shop:p:wrong:all:s:0"):
            with self.subTest(data=data):
                invalid = await self.store.render(data,101)
                self.assertIn("ya no existe",invalid.text)

    async def test_callback_sizes_and_names_remain_safe_in_both_languages(self):
        for language in ("es","en"):
            for data in ("menu:shop","shop:l:all:s:1","shop:l:chatgpt:s:1"):
                screen = await self.store.render(data,101,language)
                for row in screen.markup.inline_keyboard:
                    for button in row:
                        self.assertLessEqual(len(button.callback_data.encode()),64)
                if selections(screen):
                    items,_ = await self.handlers.catalog.service.items()
                    expected = {item.key:item for item in items}
                    key = selections(screen)[0].callback_data.split(":")[2]
                    self.assertIn(key,expected)
                    card = await self.store.render(selections(screen)[0].callback_data,101,language)
                    self.assertIn(expected[key].product.name,card.text)
                    self.assertIn("13.00 USD",card.text)

    async def test_legacy_product_and_restock_callbacks_return_to_modern_classic_view(self):
        update = self.update("catalog:list:1")
        await self.handlers.callback(update,None)
        markup = update.callback_query.edit_message_text.call_args.kwargs["reply_markup"]
        self.assertTrue(any(button.text=="▸ ✅ Disponibles" for row in markup.inline_keyboard for button in row))
        self.assertTrue(any(button.text=="Categorías" and button.callback_data=="shop:categories" for row in markup.inline_keyboard for button in row))

    async def test_empty_store_has_no_empty_categories_or_network_side_effects(self):
        self.first.products.return_value = ()
        self.second.products.return_value = ()
        entry = await self.store.render("menu:shop",101)
        screen = entry
        self.assertIn("No hay productos",screen.text)
        self.assertFalse(any(button.callback_data.startswith("shop:c:") for row in screen.markup.inline_keyboard for button in row))

    async def test_classification_and_views_do_not_change_names_costs_or_original_ids(self):
        original = self.first.products.return_value + self.second.products.return_value
        await self.store.render("menu:shop",101)
        await self.store.render("shop:l:all:s:0",101)
        self.assertEqual(self.first.products.return_value + self.second.products.return_value,original)
        with self.database.connect() as connection:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM orders").fetchone()[0],0)
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM wallet_movements").fetchone()[0],0)

    async def test_expired_callback_confirmation_does_not_duplicate_messages_or_change_preferences(self):
        update = self.update("lang:en")
        update.callback_query.answer.side_effect = BadRequest("Query is too old and response timeout expired or query ID is invalid")
        await self.handlers.callback(update,None)
        update.callback_query.edit_message_text.assert_not_awaited()
        update.effective_message.reply_text.assert_not_awaited()
        self.assertEqual(self.handlers.preferences.language(101),"es")
