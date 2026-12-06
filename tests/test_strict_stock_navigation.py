"""Contrato de tienda disponible/agotada; APIs y Telegram simulados, SQLite temporal."""

import re
import tempfile
import unittest
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from jv_supply.bot import BotHandlers
from jv_supply.catalog_service import product_key
from jv_supply.catalog_ui import text_size
from jv_supply.config import Settings
from jv_supply.db.database import Database
from jv_supply.money import Money
from jv_supply.product_categories import CATEGORIES, grouped
from jv_supply.providers.base import ProviderError, ProviderRegistry
from jv_supply.providers.cache import CachedProvider
from jv_supply.store_ui import stock_matches
from tests.test_catalog import FakeProvider
from tests.test_restock_store import verified
from tests.ui_assertions import require_callback, legacy_details_callback, visible_html


DESCRIPTION = 'ORIGINAL MiXeD™ 🧩\r\nInstrucciones: <literal> & conservar.\nhttps://example.test/A?X=1&Y=2\nGarantía: 7 días.'
FILTER_TEXT = {"es":{"s":"✅ Disponibles", "z":"❌ Agotados"}, "en":{"s":"✅ Available", "z":"❌ Out of stock"}}


def values(screen):
    return [button for row in screen.markup.inline_keyboard for button in row]


def selections(screen):
    return [button for button in values(screen) if button.callback_data.startswith("shop:p:")]


class StrictStockNavigationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.database = Database(Path(self.temp.name) / "strict-stock.sqlite3")
        self.database.initialize()
        self.now = [1000.0]
        def sample(index, provider):
            stock = None if index%11 == 0 else Decimal(0) if index%3 == 0 else Decimal(5)
            brand = "TikTok" if provider == "canboso" or index < 24 else "Netflix"
            return replace(verified(index), name=f"{brand} MiXeD™ 🧩 {provider} {index}", description=DESCRIPTION,
                           stock=stock, market_current=index%13 != 0, available=bool(index%2), sold=Decimal(index),
                           cost=Money(Decimal(10 if provider=="canboso" else 8), "USD"))
        self.first = FakeProvider(tuple(sample(index,"canboso") for index in range(36)))
        self.second = FakeProvider(tuple(sample(index,"bite_store") for index in range(36)))
        self.first.provider_id, self.second.provider_id = "canboso", "bite_store"
        registry = ProviderRegistry(tuple(CachedProvider(provider, clock=lambda:self.now[0], stale_on_error=True) for provider in (self.first,self.second)))
        self.handlers = BotHandlers(Settings(),self.database,registry)
        self.handlers.users.register(101,"Cliente simulado",None)

    async def render(self, route, language="es"):
        return await self.handlers.storefront.render(route,101,language)

    def update(self):
        message = SimpleNamespace(photo=(),reply_text=AsyncMock(),reply_photo=AsyncMock())
        query = SimpleNamespace(data="menu:shop",message=message,answer=AsyncMock(),edit_message_text=AsyncMock())
        return SimpleNamespace(callback_query=query,effective_message=message,effective_chat=SimpleNamespace(type="private",id=101),
                               effective_user=SimpleNamespace(id=101,first_name="Cliente simulado",username=None))

    async def click(self, update, route):
        update.callback_query.data = route
        await self.handlers.callback(update,None)
        update.effective_message.reply_text.assert_not_awaited()
        update.effective_message.reply_photo.assert_not_awaited()
        return update.callback_query.edit_message_text.call_args.kwargs

    async def expected(self, mode, category="all"):
        items,_ = await self.handlers.catalog.service.items()
        source = items if category=="all" else grouped(items).get(category,())
        return tuple(item for item in source if item.product.market_current is True and item.product.stock is not None
                     and (item.product.stock>0 if mode=="s" else item.product.stock==0))

    def assert_filters(self, screen, mode, category, language):
        filters = screen.markup.inline_keyboard[-2]
        self.assertEqual([(b.text,b.callback_data) for b in filters],
                         [(("▸ " if key==mode else "")+FILTER_TEXT[language][key],f"shop:l:{category}:{key}:0") for key in ("s","z")])
        self.assertFalse(any(b.text in ("Todos","All","✅ Todos","✅ All") or ":a:" in b.callback_data for b in values(screen)))

    async def test_tienda_command_and_main_button_open_available_list_directly_in_both_languages(self):
        for language in FILTER_TEXT:
            self.handlers.preferences.set_language(101,language)
            update = self.update()
            await self.handlers.shop_command(update,None)
            sent = update.effective_message.reply_text.call_args
            expected = await self.render("menu:shop",language)
            self.assertEqual(sent.args[0],expected.text)
            self.assertEqual(sent.kwargs["reply_markup"],expected.markup)
            self.assertEqual((expected.page,expected.total),(0,len(await self.expected("s"))))
            self.assertIn(FILTER_TEXT[language]["s"],expected.text)
            self.assertTrue(selections(expected))
            self.assertEqual([b.callback_data for b in expected.markup.inline_keyboard[-1]],["shop:categories","menu:home"])

    async def test_categories_are_explicit_two_columns_and_selection_always_starts_available(self):
        self.handlers.preferences.remember(101,"tiktok",{"filter":"z","page":1})
        for language in FILTER_TEXT:
            grid = await self.render("shop:categories",language)
            items,_ = await self.handlers.catalog.service.items()
            keys = list(grouped(items))
            self.assertEqual([b.callback_data for b in values(grid) if b.callback_data.startswith("shop:c:")],["shop:c:"+key for key in keys])
            self.assertTrue(all(1 <= len(row) <= 2 for row in grid.markup.inline_keyboard))
            self.assertFalse(any(b.text in ("⬅️","➡️") or re.fullmatch(r"\d+/\d+",b.text) for b in values(grid)))
            selected = await self.render(require_callback(grid.markup,text="TikTok"),language)
            self.assertEqual((selected.page,selected.total),(0,len(await self.expected("s","tiktok"))))
            self.assert_filters(selected,"s","tiktok",language)

    async def test_header_contains_dynamic_filtered_page_and_state_while_keyboard_contains_only_usable_arrows(self):
        for language in FILTER_TEXT:
            for mode in ("s","z"):
                expected = await self.expected(mode)
                pages = (len(expected)+9)//10
                for page in range(pages):
                    screen = await self.render(f"shop:l:all:{mode}:{page}",language)
                    title = "JV Supply | Productos" if language=="es" else "JV Supply | Products"
                    number = f"Página {page+1}/{pages}" if language=="es" else f"Page {page+1}/{pages}"
                    self.assertEqual(screen.text, title+"\n"+number+"\n"+FILTER_TEXT[language][mode])
                    rows = [row for row in screen.markup.inline_keyboard if any(b.text in ("⬅️","➡️") for b in row)]
                    controls = []
                    if page>0: controls.append(("⬅️",f"shop:l:all:{mode}:{page-1}"))
                    if page+1<pages: controls.append(("➡️",f"shop:l:all:{mode}:{page+1}"))
                    self.assertEqual([[(b.text,b.callback_data) for b in row] for row in rows],[controls] if controls else [])
                    self.assertFalse(any(re.fullmatch(r"\d+/\d+",b.text) for b in values(screen)))
                    for row in rows:
                        for b in row:
                            destination = await self.render(b.callback_data,language)
                            self.assertEqual(destination.page,page-1 if b.text=="⬅️" else page+1)

    async def test_available_never_contains_zero_unknown_or_saved_stock_from_either_provider_on_any_page(self):
        for category in ("all","tiktok","netflix"):
            expected = await self.expected("s",category)
            found = []
            for page in range(max(1,(len(expected)+9)//10)):
                screen = await self.render(f"shop:l:{category}:s:{page}")
                found.extend(b.callback_data.split(":")[2] for b in selections(screen))
            self.assertEqual(found,[item.key for item in expected])
            self.assertTrue(all(item.product.stock>0 and item.product.market_current is True for item in expected))
            if category=="all": self.assertEqual({item.provider_id for item in expected},{"canboso","bite_store"})

    async def test_exhausted_never_contains_positive_unknown_or_saved_stock_from_either_provider_on_any_page(self):
        for category in ("all","tiktok","netflix"):
            expected = await self.expected("z",category)
            found = []
            for page in range(max(1,(len(expected)+9)//10)):
                screen = await self.render(f"shop:l:{category}:z:{page}")
                found.extend(b.callback_data.split(":")[2] for b in selections(screen))
            self.assertEqual(found,[item.key for item in expected])
            self.assertTrue(all(item.product.stock==0 and item.product.market_current is True for item in expected))
            if category=="all": self.assertEqual({item.provider_id for item in expected},{"canboso","bite_store"})

    async def test_legacy_all_callbacks_are_normalized_before_listing_card_and_return(self):
        for route in ("shop:all","shop:classic","shop:l:all:a:0","shop:l:tiktok:a:0"):
            screen = await self.render(route)
            self.assertTrue(all(":a:" not in b.callback_data for b in values(screen)))
            self.assertIn("✅ Disponibles",screen.text)
            self.assertTrue(selections(screen))
        item = (await self.expected("s"))[0]
        card = await self.render(f"shop:p:{item.key}:all:a:0")
        self.assertEqual(require_callback(card.markup,text="Volver a productos"),"shop:l:all:s:0")
        zero = (await self.expected("z"))[0]
        missing = await self.render(f"shop:p:{zero.key}:all:a:0")
        self.assertIn("ya no está disponible",missing.text)

    async def test_legacy_catalog_refresh_and_list_callbacks_cannot_bypass_verified_stock_filter(self):
        update = self.update()
        expected = {item.key for item in await self.expected("s")}
        with patch.object(self.handlers,"start",new=AsyncMock()) as start:
            for route in ("menu:products","catalog:list:1","catalog:refresh:1"):
                sent = await self.click(update,route)
                keys = {b.callback_data.split(":")[2] for row in sent["reply_markup"].inline_keyboard for b in row if b.callback_data.startswith("shop:p:")}
                self.assertTrue(keys and keys.issubset(expected))
                self.assertIn("✅ Disponibles",sent["text"])
            start.assert_not_awaited()

    async def test_switching_filters_resets_to_first_page_for_general_and_category_in_both_languages(self):
        for language in FILTER_TEXT:
            self.handlers.preferences.set_language(101,language)
            for category in ("all","tiktok"):
                update = self.update()
                sent = await self.click(update,f"shop:l:{category}:s:2")
                for mode in ("z","s","z","s"):
                    route = require_callback(sent["reply_markup"],callback_prefix=f"shop:l:{category}:{mode}:0")
                    sent = await self.click(update,route)
                    self.assertEqual(self.handlers.preferences.state(101)[category],{"filter":mode,"page":0})
                    screen = await self.render(route,language)
                    self.assert_filters(screen,mode,category,language)
                    self.assertIn(FILTER_TEXT[language][mode],sent["text"])

    async def test_fresh_category_selection_ignores_previous_exhausted_state_without_changing_global_context(self):
        await self.render("shop:l:all:z:1")
        await self.render("shop:l:tiktok:z:1")
        grid = await self.render("shop:categories")
        screen = await self.render(require_callback(grid.markup,text="TikTok"))
        self.assertEqual(screen.page,0)
        self.assertEqual(self.handlers.preferences.state(101)["tiktok"],{"filter":"s","page":0})
        self.assertEqual(self.handlers.preferences.state(101)["all"],{"filter":"z","page":1})

    async def test_categories_back_button_restores_exact_global_filter_and_page(self):
        for language in FILTER_TEXT:
            before = await self.render("shop:l:all:z:1",language)
            grid = await self.render(require_callback(before.markup,callback_prefix="shop:categories"),language)
            back = "⬅️ Volver a productos" if language=="es" else "⬅️ Back to products"
            route = require_callback(grid.markup,text=back)
            self.assertEqual(route,"shop:l:all:z:1")
            self.assertEqual(await self.render(route,language),before)

    async def test_cards_and_original_details_return_to_exact_filter_page_and_category_in_both_languages(self):
        for language in FILTER_TEXT:
            for category in ("all","tiktok"):
                for mode in ("s","z"):
                    route = f"shop:l:{category}:{mode}:1"
                    listing = await self.render(route,language)
                    self.assertEqual(listing.page,1)
                    card = await self.render(selections(listing)[0].callback_data,language)
                    detail = await self.render(legacy_details_callback(card),language)
                    self.assertTrue(visible_html(detail.html_text).endswith(DESCRIPTION))
                    label = "⬅️ Volver a ficha" if language=="es" else "⬅️ Back to product"
                    self.assertEqual(await self.render(require_callback(detail.markup,text=label),language),card)
                    back = "Volver a productos" if language=="es" else "Back to products"
                    self.assertEqual(require_callback(card.markup,text=back),route)
                    self.assertEqual(await self.render(route,language),listing)

    async def test_changed_stock_moves_only_between_appropriate_views_and_old_card_returns_safely(self):
        before = await self.render("shop:l:all:s:0")
        old = selections(before)[0].callback_data
        old_key = old.split(":")[2]
        original = self.first.products.return_value
        self.first.products.return_value = tuple(replace(p,stock=Decimal(0)) if p.external_id=="1" else replace(p,stock=Decimal(9)) if p.external_id=="3" else p for p in original)
        self.now[0] += 61
        missing = await self.render(old)
        self.assertIn("ya no está disponible",missing.text)
        self.assertEqual(require_callback(missing.markup,text="⬅️ Volver a productos"),"shop:l:all:s:0")
        positive = {item.key for item in await self.expected("s")}
        zero = {item.key for item in await self.expected("z")}
        self.assertNotIn(old_key,positive)
        self.assertIn(old_key,zero)
        self.assertIn(product_key("canboso","3"),positive)
        self.assertNotIn(product_key("canboso","3"),zero)
        self.assertIsNone(self.first.products.return_value[11].stock)

    async def test_failed_provider_cache_is_never_reclassified_as_available_or_exhausted(self):
        await self.render("menu:shop")
        self.first.products.side_effect = ProviderError("Fallo simulado")
        self.now[0] += 61
        for mode in ("s","z"):
            screen = await self.render(f"shop:l:all:{mode}:0")
            items,_ = await self.handlers.catalog.service.items()
            expected = [item for item in items if item.provider_id=="bite_store" and item.product.market_current is True and item.product.stock is not None and (item.product.stock>0 if mode=="s" else item.product.stock==0)]
            self.assertEqual(screen.total,len(expected))
            first_keys = {item.key for item in items if item.provider_id=="canboso"}
            self.assertFalse(first_keys.intersection(b.callback_data.split(":")[2] for b in selections(screen)))

    def test_unknown_invalid_and_unverified_numbers_are_rejected_without_any_zero_conversion(self):
        for stock in (None,"0","5","",False,0,5,Decimal("NaN"),Decimal("Infinity"),Decimal(-1)):
            product = SimpleNamespace(stock=stock,market_current=True)
            self.assertFalse(stock_matches(product,"s"))
            self.assertFalse(stock_matches(product,"z"))
            self.assertIs(product.stock,stock)
        for current in (False,None):
            for stock in (Decimal(0),Decimal(5)):
                self.assertFalse(stock_matches(SimpleNamespace(stock=stock,market_current=current),"s"))
                self.assertFalse(stock_matches(SimpleNamespace(stock=stock,market_current=current),"z"))
        self.assertTrue(stock_matches(SimpleNamespace(stock=Decimal(0),market_current=True),"z"))
        self.assertTrue(stock_matches(SimpleNamespace(stock=Decimal(5),market_current=True),"s"))

    async def test_both_provider_identities_prices_names_sold_and_original_descriptions_remain_unchanged(self):
        items,_ = await self.handlers.catalog.service.items()
        self.assertEqual(len(items),72)
        self.assertEqual(len({item.key for item in items}),72)
        original = self.first.products.return_value+self.second.products.return_value
        self.assertEqual(tuple(item.product for item in items),original)
        for item in (items[1],items[37]):
            card = await self.handlers._catalog_screen("catalog:show:"+item.key)
            self.assertTrue(card.text.startswith(item.product.name+"\n\n"))
            self.assertIn("Precio: "+("13.00 USD" if item.provider_id=="canboso" else "10.40 USD"),card.text)
            self.assertIn("Vendidos: 1",card.text)
            self.assertTrue(visible_html(card.html_text).endswith(DESCRIPTION))

    async def test_unknown_only_view_is_empty_without_inventing_stock_or_removing_the_underlying_products(self):
        self.first.products.return_value = tuple(replace(p,stock=None) for p in self.first.products.return_value)
        self.second.products.return_value = ()
        for mode in ("s","z"):
            screen = await self.render(f"shop:l:all:{mode}:0")
            self.assertEqual((screen.total,screen.page,screen.pages),(0,0,1))
            self.assertEqual(selections(screen),[])
            self.assertIn("Página 1/1",screen.text)
            self.assertFalse(any(b.text in ("⬅️","➡️") for b in values(screen)))
            self.assert_filters(screen,mode,"all","es")
        items,_ = await self.handlers.catalog.service.items()
        self.assertEqual(len(items),36)
        self.assertTrue(all(item.product.stock is None for item in items))

    async def test_style_fallback_retains_filter_selection_and_callbacks(self):
        for language in FILTER_TEXT:
            for mode in ("s","z"):
                with patch("jv_supply.buttons.STYLE_SUPPORTED",False):
                    screen = await self.render(f"shop:l:all:{mode}:0",language)
                self.assertTrue(all(b.style is None for b in values(screen)))
                self.assert_filters(screen,mode,"all",language)
                self.assertEqual(sum(b.text.startswith("▸ ") for b in values(screen)),1)

    async def test_message_and_keyboard_limits_hold_for_full_taxonomy_and_product_pages(self):
        for language in FILTER_TEXT:
            for route in ("menu:shop","shop:categories","shop:l:tiktok:z:1"):
                screen = await self.render(route,language)
                self.assertLessEqual(text_size(screen.text),4096)
                self.assertTrue(all(1 <= len(row) <= 2 for row in screen.markup.inline_keyboard))
                self.assertTrue(all(b.text and 1 <= len(b.callback_data.encode()) <= 64 for b in values(screen)))
                self.assertLessEqual(len(selections(screen)),10)
                self.assertIsNone(screen.photo)
        self.first.products.return_value = tuple(replace(verified(index,"3"),name=label+" ORIGINAL") for index,(_,label,_) in enumerate(CATEGORIES))
        self.second.products.return_value = ()
        self.now[0] += 61
        grid = await self.render("shop:categories")
        self.assertEqual(len([b for b in values(grid) if b.callback_data.startswith("shop:c:")]),len(CATEGORIES))

    async def test_navigation_does_not_modify_commercial_data_restock_audience_or_start_workers(self):
        self.handlers.notifications.register_start(101,101)
        self.handlers.notifications.set_enabled(101,False)
        tables = ("products","orders","wallet_movements","restock_inventory","restock_events","restock_batches","notification_deliveries","operational_chats")
        def snapshot():
            with self.database.connect() as connection:
                return {table:[tuple(row) for row in connection.execute(f"SELECT * FROM {table} ORDER BY rowid").fetchall()] for table in tables}
        before = snapshot()
        originals = self.first.products.return_value+self.second.products.return_value
        update = self.update()
        for route in ("menu:shop","shop:categories","shop:c:tiktok","shop:l:tiktok:z:1","catalog:refresh:1"):
            await self.click(update,route)
        self.assertEqual(snapshot(),before)
        self.assertEqual(self.first.products.return_value+self.second.products.return_value,originals)
        self.assertTrue(all(service.task is None for service in self.handlers.restocks.values()))
