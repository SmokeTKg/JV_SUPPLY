"""Caption compacto en DEMO; cotizaciones temporales y Telegram simulado."""

import tempfile
import unittest
from decimal import Decimal
from html import escape
from html.parser import HTMLParser
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from telegram import InlineKeyboardMarkup

from jv_supply.bep20 import Bep20Deposits, DepositAllocation
from jv_supply.bep20_qr import QrCheck, prepare_qr_screen
from jv_supply.bot import BotHandlers
from jv_supply.buttons import button
from jv_supply.catalog_ui import CatalogScreen, text_size
from jv_supply.config import Settings
from jv_supply.money import Money
from jv_supply.purchase_conversation import PurchaseConversations
from tests import test_bep20_qr as qr_fixtures
from tests import test_wallet_bep20 as commerce_fixtures
from tests.ui_assertions import require_callback


ADDRESS=qr_fixtures.ADDRESS


class PiggyCaptionTests(unittest.TestCase):
    def setUp(self):
        self.attempt=SimpleNamespace(id='a'*32,user_id=101,method='usdt_bep20',status='pending')
        self.session=SimpleNamespace(token='b'*16,quoted_total=Money(Decimal('8.00'),'USD'),
            quoted_item=SimpleNamespace(product=SimpleNamespace(name='<Original & largo>')))
        self.deposit={'attempt_id':self.attempt.id,'user_id':101,'address_mode':'shared','recipient':ADDRESS,
            'source':'simulation','amount_units':'7123456000000000000'}
        self.cancel=button('Cancelar pago',callback_data='demo:cancel:'+self.session.token)
        self.base=CatalogScreen('Producto: texto anterior\nTotal: 8.00 USD\nVence: interno',InlineKeyboardMarkup([[self.cancel]]))
        self.check=QrCheck(b'validated-image-bytes','','bep20-qr-framed.png')

    def render(self,language='es',deposit=None):
        return prepare_qr_screen(self.base,self.session,self.attempt,self.deposit if deposit is None else deposit,self.check,language)

    def test_english_preview_matches_order_and_never_requests_real_transfer_or_txid(self):
        view=self.render('en')
        self.assertEqual(view.qr_caption,'\n\n'.join([
            '⚠️ DEMO — Do not send money',
            'Preview only: exact amount 7.123456 USDT (BEP20) to:',
            ADDRESS,
            '⚠️ Only USDT through BNB Smart Chain (BEP20).',
            'The recipient would need to receive exactly 7.123456 USDT. Network fees would be covered by the sender.',
            'TXID checking is not available in this preview.',
            'Order: #'+self.attempt.id]))
        for phrase in ('Please transfer','After transferring','submit the transaction hash','USDT USDT'):
            self.assertNotIn(phrase,view.qr_caption)
        self.assertEqual(view.qr_caption.count(ADDRESS),1)
        self.assertEqual(view.qr_caption.count('7.123456 USDT'),2)
        self.assertEqual(view.qr_caption.count('DEMO'),1)

    def test_missing_quote_does_not_use_product_usd_or_show_transfer_instructions(self):
        self.session.quoted_total=Money(Decimal('123.45'),'USD')
        for language in ('es','en'):
            caption=self.render(language,{**self.deposit,'amount_units':None,'source':'unconfigured'}).qr_caption
            self.assertIn('pendiente de cotización USDT' if language=='es' else 'awaiting a USDT quote',caption)
            self.assertIn(ADDRESS,caption)
            self.assertNotIn('123.45',caption)
            for phrase in ('Please transfer','Vista previa: importe exacto','Preview only: exact amount','Network fees','comisiones','TXID'):
                self.assertNotIn(phrase,caption)

    def test_decimal_precision_is_exact_and_display_never_adds_a_tolerance(self):
        for units,expected in (('7000000000000000001','7.000000000000000001'),('7000000000000000000','7'),('1','0.000000000000000001')):
            caption=self.render('en',{**self.deposit,'amount_units':units}).qr_caption
            self.assertEqual(caption.count(expected+' USDT'),2)
            self.assertNotIn('USDT USDT',caption)
            self.assertNotIn('tolerance',caption.lower())

    def test_quote_must_belong_to_this_owner_attempt_and_supported_source(self):
        for change in ({'user_id':202},{'attempt_id':'c'*32},{'source':'unconfigured'},{'source':'client_input'}):
            caption=self.render(deposit={**self.deposit,**change}).qr_caption
            self.assertIn('pendiente de cotización USDT',caption)
            self.assertNotIn('7.123456',caption)

    def test_incomplete_float_zero_negative_and_noncanonical_quotes_are_not_displayed(self):
        for units in (None,7.123456,False,'0','-1','1e18','01','bad',str(2**256)):
            with self.subTest(units_type=type(units).__name__):
                caption=self.render(deposit={**self.deposit,'amount_units':units}).qr_caption
                self.assertIn('pendiente de cotización USDT',caption)
                self.assertNotIn('importe exacto',caption)

    def test_caption_and_text_fallback_share_one_clean_body_and_same_validated_qr(self):
        view=self.render()
        self.assertEqual(view.text,view.qr_caption)
        self.assertEqual(view.qr_data,self.check.data)
        self.assertEqual(view.qr_filename,'bep20-qr-framed.png')
        self.assertIn('<code>'+ADDRESS+'</code>',view.html_text)
        self.assertLessEqual(text_size(view.qr_caption),1024)
        for technical in ('Producto:','Total: 8.00 USD','Vence:','SQLite','RPC','bsc:56','amount_units','simulation'):
            self.assertNotIn(technical,view.qr_caption)

    def test_controls_are_single_rows_without_duplicates_even_when_redecorating(self):
        self.base=CatalogScreen('old',InlineKeyboardMarkup([[self.cancel],[self.cancel],
            [button('Consultar pedido',callback_data='demo:status:'+self.session.token)]]))
        rows=self.render().markup.inline_keyboard
        self.assertEqual([len(row) for row in rows],[1,1])
        self.assertEqual([row[0].text for row in rows],['Consultar pedido','Cancelar pago'])
        self.assertTrue(all(row[0].copy_text is None for row in rows))
        self.assertEqual(rows[0][0].callback_data,'demo:status:'+self.session.token)
        self.assertEqual(rows[1][0].callback_data,self.cancel.callback_data)

    def test_closed_requests_keep_status_and_demo_without_transfer_copy_or_cancel(self):
        for status,label in (('cancelled','Pago cancelado'),('expired','Pago vencido')):
            self.attempt.status=status
            view=self.render()
            self.assertIn(label,view.qr_caption)
            self.assertIn('DEMO — No envíes dinero',view.qr_caption)
            self.assertNotIn('7.123456',view.qr_caption)
            self.assertEqual(view.markup.inline_keyboard,())
            self.assertIsNone(view.qr_data)

    def test_missing_image_notice_is_shown_once_without_a_duplicate_message_body(self):
        reason='No se pudo abrir el archivo QR. Continúa disponible el checkout de texto.'
        view=prepare_qr_screen(self.base,self.session,self.attempt,self.deposit,QrCheck(None,reason),'es')
        self.assertEqual(view.text,view.qr_caption)
        self.assertEqual(view.text.count(reason),1)
        self.assertIsNone(view.qr_data)
        self.assertEqual(view.text.count(ADDRESS),1)

    def test_complete_address_is_one_native_code_entity_without_padding_or_duplicate(self):
        for language in ('es','en'):
            for source in ('simulation','unconfigured'):
                with self.subTest(language=language,source=source):
                    view=self.render(language,{**self.deposit,'source':source})
                    parser=CaptionParser()
                    parser.feed(view.html_text)
                    self.assertEqual(parser.tags,['code'])
                    self.assertEqual(parser.code_text,ADDRESS)
                    self.assertEqual(''.join(parser.text),view.text)
                    self.assertEqual(view.html_text.count(ADDRESS),1)
                    self.assertEqual(view.html_text.count('<code>'),1)
                    self.assertNotIn('<pre>',view.html_text)
                    self.assertNotIn('</pre>',view.html_text)
                    self.assertNotIn('<code>\n',view.html_text)
                    self.assertNotIn('demo:copyaddress:',str(view.markup))

    def test_all_dynamic_caption_content_is_html_escaped_without_extra_entities(self):
        # Render aislado: no pretende aceptar este destino sintético como dirección EVM.
        hostile='<b>destino & "dato"</b>'
        self.attempt.id='<i>pedido & falso</i>'
        deposit={**self.deposit,'attempt_id':self.attempt.id,'recipient':hostile}
        view=self.render(deposit=deposit)
        parser=CaptionParser()
        parser.feed(view.html_text)
        self.assertEqual(parser.tags,['code'])
        self.assertEqual(parser.code_text,hostile)
        self.assertEqual(''.join(parser.text),view.text)
        self.assertIn('<code>'+escape(hostile,quote=False)+'</code>',view.html_text)
        self.assertIn(escape(self.attempt.id,quote=False),view.html_text)
        self.assertNotIn('<b>',view.html_text)
        self.assertNotIn('<i>',view.html_text)

    def test_missing_address_does_not_create_an_empty_code_block_or_copy_control(self):
        view=self.render(deposit={**self.deposit,'recipient':None})
        self.assertNotIn('<code>',view.html_text)
        self.assertIn('pendiente de cotización USDT',view.html_text)
        self.assertEqual([row[0].text for row in view.markup.inline_keyboard],['Cancelar pago'])


class CaptionParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.tags=[]
        self.text=[]
        self.code_text=''
        self.in_code=False

    def handle_starttag(self,tag,attrs):
        self.tags.append(tag)
        self.in_code=tag=='code'

    def handle_endtag(self,tag):
        if tag=='code':
            self.in_code=False

    def handle_data(self,data):
        self.text.append(data)
        if self.in_code:
            self.code_text+=data


class PersistedQuoteCaptionTests(commerce_fixtures.CommerceSupport,unittest.IsolatedAsyncioTestCase):
    async def test_stored_usdt_quote_is_used_in_one_photo_caption_without_confirming_payment(self):
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/'qr.png'
            raw=qr_fixtures.png()
            path.write_bytes(raw)
            self.flow.handlers=BotHandlers(Settings(bep20_receive_address=ADDRESS,bep20_qr_image_path=path),self.flow.database,self.flow.registry)
            self.flow.handlers.purchases=PurchaseConversations(clock=lambda:self.flow.now[0])
            self.flow.handlers.payment_attempts.clock=lambda:self.now[0]
            self.flow.handlers.bep20=Bep20Deposits(self.flow.handlers.payment_attempts,self.wallet,engine=self.engine,
                transport=self.transport,shared_recipient=ADDRESS,allocator=lambda _:DepositAllocation(ADDRESS,Decimal('7.123456')))
            self.flow.handlers.preferences.set_language(101,'en')
            update=await self.flow.open()
            await self.flow.type_text('1')
            menu=self.flow.last()['reply_markup']
            self.assertEqual([[b.text for b in row] for row in menu.inline_keyboard],[['Wallet'],['USDT (BEP20)']])
            query=update.callback_query
            query.data=require_callback(menu,text='USDT (BEP20)')
            query.message=self.flow.session().anchor
            photo=SimpleNamespace(message_id=query.message.message_id,photo=(object(),),document=None)
            query.edit_message_media=AsyncMock(return_value=photo)
            with patch('jv_supply.bep20_qr.decode_symbols',return_value=[(True,ADDRESS)]):
                await self.flow.handlers.callback(update,self.flow.context)
            query.edit_message_media.assert_awaited_once()
            query.edit_message_text.assert_not_awaited()
            self.flow.last_input.reply_text.assert_awaited_once()
            self.flow.last_input.reply_photo.assert_not_awaited()
            sent=query.edit_message_media.call_args.kwargs
            media=sent['media']
            self.assertFalse(media.show_caption_above_media)
            self.assertEqual(media.parse_mode,'HTML')
            caption=media.caption
            self.assertIn('<code>'+ADDRESS+'</code>',caption)
            self.assertEqual(caption.count(ADDRESS),1)
            rows=sent['reply_markup'].inline_keyboard
            self.assertEqual([row[0].text for row in rows],['Check order','Cancel payment'])
            self.assertEqual(media.media.input_file_content,raw)
            self.assertIn('7.123456 USDT (BEP20)',caption)
            self.assertNotIn('8.00 USDT',caption)
            self.assertIn('DEMO — Do not send money',caption)
            self.assertNotIn('Please transfer',caption)
            self.assertIn('Total: $8.00 USD',caption)
            self.assertIn('Quantity: 1',caption)
            self.assertIs(self.flow.session().anchor,photo)
            attempt_id=self.flow.session().attempt_id
            saved=self.flow.handlers.bep20.get(101,attempt_id)
            self.assertEqual(saved['amount_units'],'7123456000000000000')
            self.assertEqual(self.rows('payment_attempts')[0]['status'],'pending')
            for table in ('payment_receipts','payment_credits','wallet_movements','purchase_jobs','orders'):
                self.assertEqual(self.rows(table),[])
            self.transport.transaction.assert_not_awaited()
