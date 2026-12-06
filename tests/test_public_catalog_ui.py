"""Contrato público limpio, estilos opcionales y origen de navegación; todo simulado."""

import inspect
import re
import tempfile
import unittest
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from telegram import InlineKeyboardButton, InlineKeyboardMarkup
from telegram.constants import KeyboardButtonStyle
from telegram.error import BadRequest

from jv_supply.bot import BotHandlers
from jv_supply.buttons import STYLE_SUPPORTED, button, plain_markup, with_callback
from jv_supply.catalog_ui import text_size
from jv_supply.config import Settings
from jv_supply.db.database import Database
from jv_supply.money import Money
from jv_supply.providers.base import ProviderRegistry
from jv_supply.providers.cache import CachedProvider
from jv_supply.restock import announcement
from jv_supply.telegram_ui import main_menu
from tests.test_catalog import FakeProvider, button_callback
from tests.ui_assertions import legacy_details_callback, visible_html
from tests.test_restock_store import verified


def product_buttons(screen):
    return [value for row in screen.markup.inline_keyboard for value in row if value.callback_data.startswith("shop:p:")]


class PublicCatalogUiTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.database = Database(Path(self.temp.name)/"public.sqlite3")
        self.database.initialize()
        self.now = [1000.0]
        self.first = FakeProvider(tuple(replace(verified(index,"5" if index%2 else "0"),name=f"ChatGPT MiXeD™ {index} 🧩",sold=Decimal(0)) for index in range(12)))
        self.first.provider_id = "canboso"
        other = tuple(replace(verified(index,"7"),name=f"Netflix MiXeD {index}",cost=Money(Decimal(8),"USD")) for index in range(13))
        unknown = (replace(other[7],stock=None),replace(other[8],stock=None,available=False),
                   replace(other[9],stock=Decimal(0),market_current=False),replace(other[10],market_current=False),
                   replace(other[11],stock=Decimal(0),market_current=None),replace(other[12],market_current=None))
        self.second = FakeProvider(other[:7]+unknown)
        self.second.provider_id = "bite_store"
        registry = ProviderRegistry(tuple(CachedProvider(raw,clock=lambda:self.now[0]) for raw in (self.first,self.second)))
        self.handlers = BotHandlers(Settings(),self.database,registry)
        self.handlers.users.register(101,"Cliente",None)
        self.store = self.handlers.storefront

    def update(self, data):
        message = SimpleNamespace(photo=(),reply_text=AsyncMock(),reply_photo=AsyncMock())
        query = SimpleNamespace(data=data,answer=AsyncMock(),edit_message_text=AsyncMock(),message=message)
        return SimpleNamespace(callback_query=query,effective_message=message,effective_chat=SimpleNamespace(type="private",id=101),
                               effective_user=SimpleNamespace(id=101,first_name="Cliente",username=None))

    async def test_public_screens_never_add_provider_labels_cache_or_inventory_headers(self):
        for language in ("es","en"):
            for data in ("menu:shop","shop:categories","shop:all","shop:c:chatgpt"):
                listing = await self.store.render(data,101,language)
                screens = [listing]
                if product_buttons(listing):
                    card = await self.store.render(product_buttons(listing)[0].callback_data,101,language)
                    detail = await self.store.render(legacy_details_callback(card),101,language)
                    screens.extend((card,detail))
                for screen in screens:
                    for text in (screen.text,*(value.text for row in screen.markup.inline_keyboard for value in row)):
                        for internal in ("Canboso","Bite Store","Proveedor:","Provider:","Descripción del proveedor","Supplier description","Detalle 1 de 1","caché","cache","guardados"):
                            self.assertNotIn(internal,text)

    async def test_catalog_header_is_exact_in_each_language_and_counts_stay_internal(self):
        for language,header in (("es","JV Supply | Productos\nPágina 2/2\n✅ Disponibles"),
                                ("en","JV Supply | Products\nPage 2/2\n✅ Available")):
            listing = await self.store.render("shop:l:all:s:1",101,language)
            self.assertEqual(listing.text,header)
            self.assertEqual((listing.page,listing.pages,listing.total),(1,2,13))
            self.assertFalse(any(value.text=="2/3" for row in listing.markup.inline_keyboard for value in row))

    async def test_original_description_links_warnings_and_supplier_mentions_are_never_scrubbed(self):
        original = "Canboso: instrucciones originales.\n\n- Activar aquí: https://example.test/setup?code=demo\n⚠ Garantía: 7 días.\nDescripción del proveedor: texto ORIGINAL del producto."
        self.first.products.return_value = (replace(self.first.products.return_value[1],description=original),)
        for language in ("es","en"):
            listing = await self.store.render("shop:c:chatgpt",101,language)
            card = await self.store.render(product_buttons(listing)[0].callback_data,101,language)
            callback = legacy_details_callback(card)
            fragments = []
            while callback:
                detail = await self.store.render(callback,101,language)
                prefix = self.first.products.return_value[0].name+"\n\n"
                self.assertTrue(detail.text.startswith(prefix))
                fragments.append(detail.text[len(prefix):])
                callback = next((value.callback_data for row in detail.markup.inline_keyboard for value in row
                                 if value.text == ("Siguiente detalle" if language=="es" else "Next section")),None)
            self.assertEqual(re.sub(r"\s", "", "".join(fragments)), re.sub(r"\s", "", original))
            self.assertEqual(len(fragments), 1)
            self.assertEqual([len(row) for row in detail.markup.inline_keyboard], [1])

    async def test_long_details_preserve_all_nonwhitespace_characters_in_one_message(self):
        original = "  Activación 🧩\r\nhttps://example.test/activate\n⚠ Condiciones originales.\n\n"*40
        product = replace(self.first.products.return_value[1],description=original)
        self.first.products.return_value = (product,)
        listing = await self.store.render("shop:c:chatgpt",101)
        card = await self.store.render(product_buttons(listing)[0].callback_data,101)
        callback = legacy_details_callback(card)
        fragments = []
        while callback:
            detail = await self.store.render(callback,101)
            self.assertLessEqual(text_size(detail.text),4096)
            self.assertTrue(detail.text.startswith(product.name+"\n\n"))
            fragments.append(detail.text[len(product.name+"\n\n"):])
            self.assertNotIn("Detalle ",detail.text)
            callback = next((value.callback_data for row in detail.markup.inline_keyboard for value in row if value.text=="Siguiente detalle"),None)
        self.assertEqual(len(fragments),1)
        self.assertEqual(re.sub(r"\s", "", "".join(fragments)), re.sub(r"\s", "", original))
        self.assertEqual([row[0].text for row in detail.markup.inline_keyboard], ["⬅️ Volver a ficha"])

    async def test_filter_changes_are_repeatable_checked_and_do_not_reuse_other_filter_results(self):
        items,_ = await self.handlers.catalog.service.items()
        expected = {"s":{item.key for item in items if (item.provider_id=="canboso" and int(item.product.external_id)%2) or (item.provider_id=="bite_store" and int(item.product.external_id)<7)},
                    "z":{item.key for item in items if item.provider_id=="canboso" and int(item.product.external_id)%2==0}}
        labels = {"s":"✅ Disponibles","z":"❌ Agotados"}
        for mode in ("s","z","s","s","z","s"):
            listing = await self.store.render(f"shop:l:all:{mode}:0",101)
            self.assertEqual(listing.page,0)
            self.assertEqual(listing.total,len(expected[mode]))
            selected = [value for row in listing.markup.inline_keyboard for value in row if value.text.startswith("▸ ")]
            self.assertEqual([value.text for value in selected],["▸ "+labels[mode]])
            found = set()
            for page in range(listing.pages):
                screen = await self.store.render(f"shop:l:all:{mode}:{page}",101)
                found.update(value.callback_data.split(":")[2] for value in product_buttons(screen))
            self.assertEqual(found,expected[mode])
            for target in labels:
                self.assertTrue(any(value.callback_data==f"shop:l:all:{target}:0" for row in listing.markup.inline_keyboard for value in row))

    async def test_selecting_filter_from_later_page_starts_at_first_filtered_page(self):
        listing = await self.store.render("shop:l:all:s:2",101)
        callback = button_callback(listing,"▸ ✅ Disponibles")
        self.assertEqual(callback,"shop:l:all:s:0")
        filtered = await self.store.render(callback,101)
        self.assertEqual((filtered.page,filtered.pages,filtered.total),(0,2,13))

    async def test_empty_filters_keep_all_three_controls_and_can_return_to_all(self):
        self.first.products.return_value = ()
        self.second.products.return_value = self.second.products.return_value[7:]
        for mode in ("s","z","a","s","a"):
            screen = await self.store.render(f"shop:l:all:{mode}:0",101)
            self.assertEqual(screen.total,0)
            for target in ("s","z"):
                self.assertTrue(any(value.callback_data==f"shop:l:all:{target}:0" for row in screen.markup.inline_keyboard for value in row))
            self.assertEqual(len([value for row in screen.markup.inline_keyboard for value in row if value.text.startswith("▸ ")]),1)

    async def test_filter_uses_the_latest_verified_snapshot_after_normal_cache_expiration(self):
        initial = await self.store.render("shop:l:all:z:0",101)
        changed_key = product_buttons(initial)[0].callback_data.split(":")[2]
        self.first.products.return_value = (replace(self.first.products.return_value[0],stock=Decimal(8),available=True),*self.first.products.return_value[1:])
        self.now[0] += 61
        available = await self.store.render("shop:l:all:s:0",101)
        exhausted = await self.store.render("shop:l:all:z:0",101)
        self.assertEqual((available.total,exhausted.total),(14,5))
        self.assertIn(changed_key,[value.callback_data.split(":")[2] for value in product_buttons(available)])
        self.assertNotIn(changed_key,[value.callback_data.split(":")[2] for value in product_buttons(exhausted)])

    async def test_unverified_zero_and_unknown_stock_never_appear_in_exhausted_or_available(self):
        for mode in ("s","z"):
            screen = await self.store.render(f"shop:l:all:{mode}:0",101)
            for value in product_buttons(screen):
                key = value.callback_data.split(":")[2]
                items,_ = await self.handlers.catalog.service.items()
                product = next((item.product for item in items if item.key==key), None)
                self.assertIsNotNone(product, f"El botón del filtro apunta a un producto ausente: {key}")
                self.assertIs(product.market_current,True)
                self.assertIsNotNone(product.stock)
        items,_ = await self.handlers.catalog.service.items()
        card = await self.handlers._catalog_screen("catalog:show:"+items[-1].key)
        self.assertIn("Stock: Por confirmar",card.text)
        self.assertNotIn("Estado:",card.text)
        self.assertNotIn("Vendidos:",card.text)

    async def test_category_and_classic_cards_restore_their_own_filter_and_page(self):
        for context in ("shop:l:all:s:1","shop:l:chatgpt:s:0"):
            listing = await self.store.render(context,101)
            card = await self.store.render(product_buttons(listing)[0].callback_data,101)
            detail = await self.store.render(legacy_details_callback(card),101)
            restored_card = await self.store.render(button_callback(detail,"⬅️ Volver a ficha"),101)
            restored = await self.store.render(button_callback(restored_card,"Volver a productos"),101)
            self.assertEqual(restored,listing)
            self.assertEqual(button_callback(card,"Volver a productos"),context)

    async def test_restock_callback_keeps_exact_key_opens_same_message_and_offers_store_and_menu(self):
        items,_ = await self.handlers.catalog.service.items()
        for item in (items[1],items[12]):
            event = {"kind":"restocked","provider_id":item.provider_id,"product_id":item.product.external_id,"previous_stock":"0","stock":str(item.product.stock)}
            text,markup = announcement(item,event,private_chat=True)
            value = markup.inline_keyboard[0][0]
            self.assertEqual(value.callback_data,"catalog:show:"+item.key)
            self.assertIsNone(value.url)
            update = self.update(value.callback_data)
            await self.handlers.callback(update,None)
            call = update.effective_message.reply_text.call_args
            self.assertTrue(visible_html(call.args[0]).startswith(item.product.name+"\n\n"))
            self.assertEqual(call.kwargs["reply_markup"].to_dict(), {"remove_keyboard": True})
            update.callback_query.edit_message_text.assert_not_awaited()
            update.effective_message.reply_text.assert_awaited_once()
            update.effective_message.reply_photo.assert_not_awaited()

    async def test_restock_full_details_keep_notification_origin_with_only_back_button(self):
        product = replace(self.first.products.return_value[1],description="Instrucciones originales.\n"*90)
        self.first.products.return_value = (product,)
        item = (await self.handlers.catalog.service.items())[0][0]
        card = await self.handlers._catalog_screen("catalog:show:"+item.key)
        detail = await self.handlers._catalog_screen(legacy_details_callback(card))
        restored = await self.handlers._catalog_screen(button_callback(detail,"⬅️ Volver a ficha"))
        self.assertEqual(card,restored)
        self.assertEqual(button_callback(restored,"Volver a productos"),"menu:shop")
        self.assertEqual([len(row) for row in restored.markup.inline_keyboard], [1, 1])
        self.assertEqual([row[0].text for row in detail.markup.inline_keyboard], ["⬅️ Volver a ficha"])
        self.assertEqual(re.sub(r"\s", "", detail.text[len(product.name+"\n\n"):]), re.sub(r"\s", "", product.description))

    async def test_disappeared_product_has_contextual_return_without_opening_a_different_offer(self):
        listing = await self.store.render("shop:l:all:s:1",101)
        callback = product_buttons(listing)[0].callback_data
        self.first.products.return_value = ()
        self.second.products.return_value = ()
        self.now[0] += 61
        screen = await self.store.render(callback,101)
        self.assertIn("ya no está disponible",screen.text)
        self.assertTrue(button_callback(screen,"⬅️ Volver a productos").startswith("shop:l:all:s:"))

    def test_official_button_styles_and_secondary_navigation_hierarchy(self):
        self.assertEqual(STYLE_SUPPORTED,"style" in inspect.signature(InlineKeyboardButton).parameters)
        self.assertEqual({value.value for value in (KeyboardButtonStyle.PRIMARY,KeyboardButtonStyle.SUCCESS,KeyboardButtonStyle.DANGER)}, {"primary","success","danger"})
        values = [value for row in main_menu().inline_keyboard for value in row]
        self.assertEqual([value.style for value in values],["success","primary","primary","primary","primary"])
        self.assertIsNone(button("Volver",callback_data="menu:home").style)
        for invalid in ("green","blue","red","random"):
            with self.subTest(style=invalid),self.assertRaises(ValueError):
                button("Acción",callback_data="example",style=invalid)

    async def test_product_styles_survive_callback_rewriting_and_unknown_stock_is_neutral(self):
        listing = await self.store.render("shop:l:all:s:0",101)
        self.assertEqual([value.style for value in product_buttons(listing)[:2]],["success","success"])
        exhausted = await self.store.render("shop:l:all:z:0",101)
        self.assertTrue(all(value.style == "danger" for value in product_buttons(exhausted)))
        last = await self.handlers.catalog.render("catalog:list:2")
        self.assertTrue(all(value.style is None for row in last.markup.inline_keyboard for value in row if value.callback_data.startswith("catalog:show:")))

    async def test_style_fallback_preserves_callbacks_urls_filter_checkmark_and_original_text(self):
        styled = button("Ver producto",callback_data="catalog:show:"+"a"*24,style="success")
        url = button("Canal",url="https://t.me/JVSupplyBot?start=restock_"+"a"*24,style="success")
        plain = plain_markup(InlineKeyboardMarkup([[styled,url]]))
        self.assertEqual(plain.inline_keyboard[0][0].callback_data,styled.callback_data)
        self.assertEqual(plain.inline_keyboard[0][1].url,url.url)
        with patch("jv_supply.buttons.STYLE_SUPPORTED",False):
            screen = await self.store.render("shop:l:all:s:0",101)
            self.assertTrue(all(value.style is None for row in screen.markup.inline_keyboard for value in row))
            self.assertEqual(button_callback(screen,"▸ ✅ Disponibles"),"shop:l:all:s:0")
            self.assertEqual(with_callback(styled,"catalog:show:"+"b"*24).text,styled.text)

    async def test_repeated_filter_callbacks_edit_without_duplicate_messages_or_start(self):
        update = self.update("shop:l:all:s:0")
        for mode in ("a","s","z","s","a"):
            update.callback_query.data = f"shop:l:all:{mode}:0"
            await self.handlers.callback(update,None)
        update.callback_query.edit_message_text.side_effect = BadRequest("Message is not modified")
        await self.handlers.callback(update,None)
        self.assertEqual(update.callback_query.edit_message_text.await_count,6)
        update.effective_message.reply_text.assert_not_awaited()
        update.effective_message.reply_photo.assert_not_awaited()

    async def test_restock_message_and_links_stay_unchanged_except_button_style(self):
        item = (await self.handlers.catalog.service.items())[0][1]
        event = {"kind":"restocked","provider_id":item.provider_id,"product_id":item.product.external_id,"previous_stock":"2","stock":"5"}
        expected = f"JV SUPPLY | RESTOCK\n\n{item.product.name}\n\n➕ Añadidas: 3\nStock actual: 5\nPrecio: $13.00 USD"
        for private in (True,False):
            text,markup = announcement(item,event,private_chat=private)
            self.assertEqual(text,expected)
            value = markup.inline_keyboard[0][0]
            self.assertEqual(value.style,"success")
            self.assertEqual(value.callback_data,"catalog:show:"+item.key if private else None)
            self.assertEqual(value.url,None if private else "https://t.me/JVSupplyBot?start=restock_"+item.key)
