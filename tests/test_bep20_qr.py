"""QR/Telegram simulados; no se valida aquí una imagen real del propietario."""

import tempfile
import unittest
from decimal import Decimal
from dataclasses import replace
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from PIL import Image
import httpx
from telegram.error import BadRequest, TimedOut

from jv_supply.bep20 import USDT_BSC_CONTRACT
from jv_supply.bep20_qr import (Bep20QrReader,Bep20QrScreen,QrCheck,prepare_qr_screen,
    qr_recipient,show_bep20_qr,MAX_QR_BYTES)
from jv_supply.bot import BotHandlers
from jv_supply.catalog_ui import CatalogScreen,text_size
from jv_supply.config import Settings
from jv_supply.money import Money
from jv_supply.nowpayments import NowPaymentsConfig,ReadOnlyNowPayments
from jv_supply.purchase_conversation import PurchaseConversations
from tests import test_wallet_bep20 as fixtures
from tests.ui_assertions import require_callback,visible_html


ADDRESS='0x'+'9'*40  # Sintético; nunca escrito en .env o usado para cobrar.


def png():
    """Imagen sintética sin QR; su decodificación se simula de forma explícita."""
    buffer=BytesIO()
    with Image.new('RGB',(128,128),'white') as image:
        image.save(buffer,format='PNG')
    return buffer.getvalue()


class QrFileTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path=Path(temp.name)/'owner-qr.png'
        self.raw=png()
        self.path.write_bytes(self.raw)

    def test_matching_decoded_address_publishes_only_the_validated_bytes(self):
        with patch('jv_supply.bep20_qr.decode_symbols',return_value=[(True,ADDRESS)]) as decode:
            result=Bep20QrReader(self.path).check(ADDRESS,ADDRESS)
        self.assertEqual(result,QrCheck(self.raw,''))
        decode.assert_called_once()
        self.path.write_bytes(b'changed after check')
        self.assertEqual(result.data,self.raw)

    def test_different_address_is_rejected(self):
        with patch('jv_supply.bep20_qr.decode_symbols',return_value=[(True,'0x'+'8'*40)]):
            result=Bep20QrReader(self.path).check(ADDRESS,ADDRESS)
        self.assertIsNone(result.data)
        self.assertIn('no coincide',result.reason)

    def test_missing_or_unconfigured_file_preserves_text_checkout(self):
        self.path.unlink()
        self.assertIsNone(Bep20QrReader(self.path).check(ADDRESS,ADDRESS).data)
        self.assertIn('archivo QR',Bep20QrReader(self.path).check(ADDRESS,ADDRESS).reason)
        self.assertIn('no configurado',Bep20QrReader().check(ADDRESS,ADDRESS).reason)

    def test_no_recipient_or_changed_configuration_cannot_publish_qr(self):
        with patch('jv_supply.bep20_qr.decode_symbols') as decode:
            for expected,configured in ((None,ADDRESS),(ADDRESS,''),(ADDRESS,'0x'+'8'*40)):
                self.assertIsNone(Bep20QrReader(self.path).check(expected,configured).data)
            decode.assert_not_called()

    def test_multiple_codes_non_qr_and_empty_decode_fail_closed(self):
        for decoded in ([],[(False,ADDRESS)],[(True,ADDRESS),(True,'0x'+'8'*40)]):
            with self.subTest(symbols=len(decoded)),patch('jv_supply.bep20_qr.decode_symbols',return_value=decoded):
                self.assertIsNone(Bep20QrReader(self.path).check(ADDRESS,ADDRESS).data)

    def test_corrupt_oversized_and_transparent_images_are_not_published(self):
        with patch('jv_supply.bep20_qr.decode_symbols') as decode:
            for raw in (b'not an image',b'x'*(MAX_QR_BYTES+1)):
                self.path.write_bytes(raw)
                self.assertIsNone(Bep20QrReader(self.path).check(ADDRESS,ADDRESS).data)
            with Image.new('RGBA',(128,128),(0,0,0,0)) as image:
                image.save(self.path)
            self.assertIsNone(Bep20QrReader(self.path).check(ADDRESS,ADDRESS).data)
            decode.assert_not_called()

    def test_optional_decoder_missing_never_causes_an_unverified_image_to_be_sent(self):
        with patch.dict('sys.modules',{'zxingcpp':None}):
            result=Bep20QrReader(self.path).check(ADDRESS,ADDRESS)
        self.assertIsNone(result.data)
        self.assertIn('zxing-cpp',result.reason)

    def test_documented_decoder_api_is_called_with_pillow_and_valid_symbols_only(self):
        marker=object()
        sdk=SimpleNamespace(BarcodeFormat=SimpleNamespace(QRCode=marker),
            read_barcodes=Mock(return_value=[SimpleNamespace(format=marker,text=ADDRESS)]))
        with patch.dict('sys.modules',{'zxingcpp':sdk}):
            result=Bep20QrReader(self.path).check(ADDRESS,ADDRESS)
        self.assertEqual(result.data,self.raw)
        self.assertIsInstance(sdk.read_barcodes.call_args.args[0],Image.Image)
        self.assertEqual(sdk.read_barcodes.call_args.kwargs,{'return_errors':False})

    def test_jpeg_uses_correct_filename_without_modifying_the_validated_image(self):
        with Image.new('RGB',(128,128),'white') as image:
            image.save(self.path,format='JPEG')
        raw=self.path.read_bytes()
        with patch('jv_supply.bep20_qr.decode_symbols',return_value=[(True,ADDRESS)]):
            result=Bep20QrReader(self.path).check(ADDRESS,ADDRESS)
        self.assertEqual(result.data,raw)
        self.assertEqual(result.filename,'bep20-qr.jpg')

    def test_erc681_bsc_and_token_address_are_checked(self):
        for value in (ADDRESS,'ethereum:'+ADDRESS+'@56',
                'ethereum:'+USDT_BSC_CONTRACT+'@56/transfer?address='+ADDRESS):
            self.assertEqual(qr_recipient(value),ADDRESS)
        for value in ('ethereum:'+ADDRESS+'@1','ethereum:'+ADDRESS,
                'ethereum:'+USDT_BSC_CONTRACT+'@56/transfer?address='+ADDRESS+'&uint256=1',
                'ethereum:0x'+'8'*40+'@56/transfer?address='+ADDRESS,'https://wallet.invalid/'+ADDRESS,
                ADDRESS+'\n'+'0x'+'8'*40):
            with self.subTest(payload_type=value.split(':',1)[0]),self.assertRaises(ValueError):
                qr_recipient(value)

    def test_path_is_optional_local_and_never_enables_financial_operations(self):
        with tempfile.TemporaryDirectory() as directory,patch.dict('os.environ',{'BEP20_QR_IMAGE_PATH':str(self.path)},clear=True):
            settings=Settings.load(Path(directory)/'missing.env')
        self.assertEqual(settings.bep20_qr_image_path,self.path)
        self.assertEqual(settings.payment_verification_mode,'disabled')
        self.assertFalse(settings.bep20_rpc_read_enabled)
        self.assertIsNone(Settings().bep20_qr_image_path)
        with self.assertRaises(ValueError):
            replace(Settings(),bep20_qr_image_path=Path('https://qr.invalid/file.png')).validate_bep20()


class QrCheckoutTests(fixtures.CommerceSupport,unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        super().setUp()
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path=Path(temp.name)/'qr.png'
        self.raw=png()
        self.path.write_bytes(self.raw)
        settings=replace(Settings(),bep20_receive_address=ADDRESS,bep20_qr_image_path=self.path)
        self.flow.handlers=BotHandlers(settings,self.flow.database,self.flow.registry)
        self.flow.handlers.purchases=PurchaseConversations(clock=lambda:self.flow.now[0])

    async def confirmation(self):
        update=await self.flow.open()
        await self.flow.type_text('1')
        methods=self.flow.last()['reply_markup']
        self.assertEqual([[b.text for b in row] for row in methods.inline_keyboard],[['Wallet'],['USDT (BEP20)']])
        update.callback_query.data=require_callback(methods,text='USDT (BEP20)')
        anchor=self.flow.session().anchor
        update.callback_query.message=anchor
        photo=SimpleNamespace(message_id=anchor.message_id,photo=(SimpleNamespace(file_id='simulated-qr'),),document=None)
        photo.reply_photo=AsyncMock()
        photo.reply_text=AsyncMock()
        anchor.reply_photo=AsyncMock(return_value=photo)
        anchor.reply_text=AsyncMock()
        update.callback_query.edit_message_media=AsyncMock(return_value=photo)
        update.callback_query.edit_message_caption=AsyncMock()
        return update,photo

    async def test_one_photo_has_address_reference_demo_and_safe_order_buttons(self):
        update,photo=await self.confirmation()
        with patch('jv_supply.bep20_qr.decode_symbols',return_value=[(True,ADDRESS)]):
            await self.flow.handlers.callback(update,self.flow.context)
        update.callback_query.edit_message_media.assert_awaited_once()
        sent=update.callback_query.edit_message_media.call_args.kwargs
        self.assertEqual(sent['media'].media.input_file_content,self.raw)
        self.assertIn(ADDRESS,sent['media'].caption)
        self.assertIn('BEP20',sent['media'].caption)
        self.assertIn('pendiente de cotización USDT',sent['media'].caption)
        self.assertIn('No envíes dinero',sent['media'].caption)
        self.assertLessEqual(text_size(sent['media'].caption),1024)
        rows=sent['reply_markup'].inline_keyboard
        self.assertEqual([row[0].text for row in rows],['Consultar pedido','Cancelar pago'])
        self.assertIn('<code>'+ADDRESS+'</code>',sent['media'].caption)
        self.assertEqual(sent['media'].parse_mode,'HTML')
        self.assertIs(self.flow.session().anchor,photo)
        self.assertEqual(self.rows('payment_receipts'),[])
        self.assertEqual(self.rows('wallet_movements'),[])

    async def test_missing_file_keeps_text_with_warning_and_no_photo(self):
        update,_=await self.confirmation()
        self.path.unlink()
        await self.flow.handlers.callback(update,self.flow.context)
        update.callback_query.edit_message_media.assert_not_awaited()
        text=update.callback_query.edit_message_text.call_args.kwargs['text']
        self.assertIn('archivo QR',text)
        self.assertIn(ADDRESS,text)
        self.assertEqual(self.rows('payment_receipts'),[])

    async def test_mismatched_qr_is_never_sent(self):
        update,_=await self.confirmation()
        with patch('jv_supply.bep20_qr.decode_symbols',return_value=[(True,'0x'+'8'*40)]):
            await self.flow.handlers.callback(update,self.flow.context)
        update.callback_query.edit_message_media.assert_not_awaited()
        self.assertIn('QR rechazado',update.callback_query.edit_message_text.call_args.kwargs['text'])

    async def test_status_and_cancel_edit_the_same_photo_without_resending_or_confirming(self):
        update,_=await self.confirmation()
        with patch('jv_supply.bep20_qr.decode_symbols',return_value=[(True,ADDRESS)]):
            await self.flow.handlers.callback(update,self.flow.context)
            token=self.flow.session().token
            await self.flow.click(update,'demo:status:'+token)
            await self.flow.click(update,'demo:cancel:'+token)
        update.callback_query.edit_message_media.assert_awaited_once()
        self.assertEqual(update.callback_query.edit_message_caption.await_count,2)
        self.assertEqual(update.callback_query.edit_message_caption.call_args.kwargs['parse_mode'],'HTML')
        self.assertIn('<code>'+ADDRESS+'</code>',update.callback_query.edit_message_caption.call_args.kwargs['caption'])
        self.assertIn('Pago cancelado',update.callback_query.edit_message_caption.call_args.kwargs['caption'])
        self.assertEqual(self.rows('payment_attempts')[0]['status'],'cancelled')
        self.assertEqual(self.rows('payment_receipts'),[])
        self.assertEqual(self.rows('purchase_jobs'),[])

    async def test_uncertain_photo_send_is_not_retried(self):
        update,_=await self.confirmation()
        update.callback_query.edit_message_media.side_effect=TimedOut()
        with patch('jv_supply.bep20_qr.decode_symbols',return_value=[(True,ADDRESS)]),self.assertRaises(TimedOut):
            await self.flow.handlers.callback(update,self.flow.context)
        update.callback_query.message.reply_photo.assert_not_awaited()
        update.callback_query.edit_message_media.assert_awaited_once()

    async def test_explicit_edit_rejection_uses_one_photo_reply_and_rebinds_session(self):
        update,photo=await self.confirmation()
        source=update.callback_query.message
        update.callback_query.edit_message_media.side_effect=BadRequest('Message cannot be edited')
        with patch('jv_supply.bep20_qr.decode_symbols',return_value=[(True,ADDRESS)]):
            await self.flow.handlers.callback(update,self.flow.context)
        source.reply_photo.assert_awaited_once()
        self.assertEqual(source.reply_photo.call_args.kwargs['parse_mode'],'HTML')
        self.assertIn('<code>'+ADDRESS+'</code>',source.reply_photo.call_args.kwargs['caption'])
        source.reply_text.assert_not_awaited()
        self.assertIs(self.flow.session().anchor,photo)
        update.callback_query.edit_message_reply_markup.assert_awaited_once_with(reply_markup=None)

    async def test_native_code_block_and_legacy_address_callback_remain_usable(self):
        update,_=await self.confirmation()
        with patch('jv_supply.bep20_qr.decode_symbols',return_value=[(True,ADDRESS)]):
            await self.flow.handlers.callback(update,self.flow.context)
        sent=update.callback_query.edit_message_media.call_args.kwargs
        self.assertEqual(sent['media'].parse_mode,'HTML')
        self.assertEqual(sent['media'].caption.count('<code>'+ADDRESS+'</code>'),1)
        self.assertTrue(all(value.copy_text is None for row in sent['reply_markup'].inline_keyboard for value in row))
        await self.flow.click(update,'demo:copyaddress:'+self.flow.session().token)
        update.callback_query.answer.assert_awaited_with(ADDRESS)

    async def test_long_product_name_keeps_caption_valid_and_uses_only_persisted_usdt_amount(self):
        update,_=await self.confirmation()
        with patch('jv_supply.bep20_qr.decode_symbols',return_value=[(True,ADDRESS)]):
            await self.flow.handlers.callback(update,self.flow.context)
        session=self.flow.session()
        item=replace(session.quoted_item,product=replace(session.quoted_item.product,name='🧩'*256))
        session=replace(session,quoted_item=item)
        attempt=self.flow.handlers.payment_attempts.get(101,session.attempt_id)
        deposit=self.flow.handlers.bep20.get(101,attempt.id)
        deposit['amount_units']='7000000000000000001'
        deposit['source']='simulation'  # Cotización sintética explícita para esta prueba del render.
        screen=prepare_qr_screen(CatalogScreen('Monto exacto: pendiente de cotización USDT',
            update.callback_query.edit_message_media.call_args.kwargs['reply_markup']),session,attempt,deposit,QrCheck(self.raw,''),'en')
        self.assertLessEqual(text_size(screen.qr_caption),1024)
        self.assertIn('7.000000000000000001 USDT',screen.qr_caption)
        self.assertIn(attempt.id,screen.qr_caption)
        self.assertIn('<code>'+ADDRESS+'</code>',screen.html_text)

    async def test_status_and_copy_callbacks_cannot_be_used_by_another_user(self):
        update,_=await self.confirmation()
        with patch('jv_supply.bep20_qr.decode_symbols',return_value=[(True,ADDRESS)]):
            await self.flow.handlers.callback(update,self.flow.context)
        token=self.flow.session().token
        for action in ('status','copyaddress'):
            foreign=self.flow.update('demo:'+action+':'+token,user_id=202,message=self.flow.session().anchor)
            await self.flow.handlers.callback(foreign,self.flow.context)
            foreign.callback_query.edit_message_text.assert_not_awaited()
        self.assertEqual(self.rows('payment_receipts'),[])


class Bep20EstimateTests(unittest.IsolatedAsyncioTestCase):
    """Checkout existente, SQLite propia y dos GET simulados; cero red/dinero."""

    def setUp(self):
        for target in ('socket.getaddrinfo','socket.create_connection','socket.socket.connect','socket.socket.connect_ex'):
            guard=patch(target,side_effect=AssertionError('No red real en pruebas de estimacion'))
            mocked=guard.start()
            self.addCleanup(guard.stop)
            self.addCleanup(mocked.assert_not_called)
        self.qr=QrCheckoutTests()
        self.qr.addCleanup=self.addCleanup
        self.qr.setUp()
        self.flow=self.qr.flow
        self.calls=[]
        self.override=None
        self.minimum='0.0841597'  # Exclusivamente dato sintetico de este ensayo.
        self.amount='7.912345678901234567'
        self.secret='synthetic-quote-read-key'
        self.flow.handlers.bep20_estimates=ReadOnlyNowPayments(NowPaymentsConfig(self.secret),
            quotes_only=True,simulation=True,transport=httpx.MockTransport(self.reply),sleep=AsyncMock())
        self.addAsyncCleanup(self.flow.handlers.catalog_images.aclose)

    def reply(self,request):
        self.calls.append(request)
        if self.override:
            result=self.override(request)
            if result is not None:
                return result
        if request.url.path=='/v1/min-amount':
            return httpx.Response(200,json={'currency_from':'usdtbsc','currency_to':'usdtbsc','min_amount':self.minimum})
        if request.url.path=='/v1/estimate':
            return httpx.Response(200,json={'currency_from':'usd','currency_to':'usdtbsc',
                'amount_from':request.url.params['amount'],'estimated_amount':self.amount})
        raise AssertionError('Endpoint ajeno a estimaciones')

    async def open(self):
        update,photo=await self.qr.confirmation()
        with patch('jv_supply.bep20_qr.decode_symbols',return_value=[(True,ADDRESS)]):
            await self.flow.handlers.callback(update,self.flow.context)
        return update,photo,update.callback_query.edit_message_media.call_args.kwargs

    async def status(self,update):
        with patch('jv_supply.bep20_qr.decode_symbols',return_value=[(True,ADDRESS)]):
            await self.flow.click(update,'demo:status:'+self.flow.session().token)
        return update.callback_query.edit_message_caption.call_args.kwargs

    def assert_no_finance(self):
        for table in ('payment_receipts','payment_bindings','wallet_movements','purchase_jobs','orders'):
            self.assertEqual(self.qr.rows(table),[],table)
        for attempt in self.qr.rows('payment_attempts'):
            self.assertIn(attempt['status'],('pending','cancelled'))
        self.assertEqual(self.qr.path.read_bytes(),self.qr.raw)
        self.assertTrue(all(request.method=='GET' and not request.content for request in self.calls))

    async def test_estimate_and_minimum_reach_same_qr_caption_without_payable_amount_or_new_buttons(self):
        _,_,sent=await self.open()
        caption=sent['media'].caption
        self.assertIn('Estimación: '+self.amount+' USDTBSC',caption)
        self.assertIn('Mínimo variable consultado: '+self.minimum+' USDTBSC',caption)
        self.assertIn('Total: $8.00 USD',caption)
        self.assertIn('no es un importe final pagadero',caption)
        self.assertIn('No envíes fondos',caption)
        self.assertNotIn('Monto exacto: pendiente',caption)
        self.assertIn('<code>'+ADDRESS+'</code>',caption)
        self.assertEqual(sent['media'].media.input_file_content,self.qr.raw)
        self.assertEqual([row[0].text for row in sent['reply_markup'].inline_keyboard],['Consultar pedido','Cancelar pago'])
        self.assertEqual([request.url.path for request in self.calls],['/v1/min-amount','/v1/estimate'])
        self.assertEqual(self.calls[1].url.params['amount'],'8.00')
        self.assertTrue(all(request.headers['x-api-key']==self.secret for request in self.calls))
        self.assertNotIn(self.secret,caption)
        self.assertLessEqual(text_size(caption),1024)
        self.assert_no_finance()

    async def test_local_freshness_avoids_repeat_get_and_expired_amount_is_hidden(self):
        update,_,_=await self.open()
        caption=await self.status(update)
        self.assertIn(self.amount,caption['caption'])
        self.assertEqual(len(self.calls),2)
        self.flow.now[0]+=61
        caption=await self.status(update)
        self.assertIn('Estimación caducada',caption['caption'])
        self.assertNotIn(self.amount,caption['caption'])
        self.assertEqual(len(self.calls),2)
        self.assert_no_finance()

    async def test_changed_catalog_price_invalidates_even_a_fresh_estimate(self):
        update,_,_=await self.open()
        self.flow.change(cost=Money(Decimal('7'),'USD'))
        caption=await self.status(update)
        self.assertIn('El precio cambió',caption['caption'])
        self.assertNotIn(self.amount,caption['caption'])
        self.assertEqual(len(self.calls),2)
        self.assert_no_finance()

    async def test_below_or_equal_dynamic_minimum_is_not_an_official_payment_request(self):
        for minimum in ('10',self.amount):
            self.minimum=minimum
            with self.subTest(minimum=minimum):
                _,_,sent=await self.open()
                self.assertIn('no supera el mínimo variable',sent['media'].caption)
                self.assertIn('No hay solicitud de pago',sent['media'].caption)
                self.assertIn('Estimación:',sent['media'].caption)
        self.assert_no_finance()

    async def test_api_failures_are_explained_and_never_display_a_fabricated_amount(self):
        for failure in ('401','429','500','timeout','invalid_currency','invalid_json'):
            # Reutilizar el cliente: resetear solo la pausa sintetica entre escenarios.
            self.flow.handlers.bep20_estimates._paused_until=0
            def respond(request):
                if request.url.path!='/v1/estimate':
                    return None
                if failure=='timeout':
                    raise httpx.ReadTimeout('synthetic',request=request)
                if failure=='invalid_currency':
                    return httpx.Response(200,json={'currency_from':'usd','currency_to':'usdttrc20',
                        'amount_from':'8.00','estimated_amount':'7'})
                if failure=='invalid_json':
                    return httpx.Response(200,text='{')
                return httpx.Response(int(failure),json={'message':self.secret},headers={'Retry-After':'120'} if failure=='429' else {})
            self.override=respond
            with self.subTest(failure=failure):
                update,_,sent=await self.open()
                label='limitando' if failure=='429' else 'No se pudo obtener una estimación'
                self.assertIn(label,sent['media'].caption)
                self.assertNotIn(self.amount,sent['media'].caption)
                self.assertNotIn(self.secret,sent['media'].caption)
                calls=len(self.calls)
                await self.status(update)
                self.assertEqual(len(self.calls),calls)
        self.assert_no_finance()

    async def test_price_change_during_http_discards_the_received_estimate(self):
        def changed(request):
            if request.url.path=='/v1/estimate':
                self.flow.change(cost=Money(Decimal('7'),'USD'))
        self.override=changed
        _,_,sent=await self.open()
        self.assertIn('El precio cambió',sent['media'].caption)
        self.assertNotIn(self.amount,sent['media'].caption)
        self.assert_no_finance()

    async def test_missing_qr_keeps_estimate_in_text_without_exposing_a_payable_amount(self):
        self.qr.path.unlink()
        update,_=await self.qr.confirmation()
        await self.flow.handlers.callback(update,self.flow.context)
        update.callback_query.edit_message_media.assert_not_awaited()
        text=update.callback_query.edit_message_text.call_args.kwargs['text']
        self.assertIn('Estimación: '+self.amount,text)
        self.assertIn('No envíes fondos',text)
        self.assertIsNone(self.flow.handlers.bep20.get(101,self.flow.session().attempt_id)['amount_units'])
        self.assertEqual(self.qr.rows('payment_bindings'),[])

    async def test_missing_key_does_not_issue_get_or_invent_an_estimate(self):
        self.flow.handlers.bep20_estimates=ReadOnlyNowPayments(NowPaymentsConfig(),quotes_only=True,
            simulation=True,transport=httpx.MockTransport(self.reply),sleep=AsyncMock())
        _,_,sent=await self.open()
        self.assertIn('falta configurar NOWPayments',sent['media'].caption)
        self.assertNotIn(self.amount,sent['media'].caption)
        self.assertEqual(self.calls,[])
        self.assert_no_finance()

    async def test_long_unicode_product_and_english_estimate_fit_original_qr_caption(self):
        self.flow.change(name='🧩'*256)
        self.flow.handlers.preferences.set_language(101,'en')
        _,_,sent=await self.open()
        text=visible_html(sent['media'].caption)
        self.assertIn('Estimate: '+self.amount,text)
        self.assertIn('Do not send funds.',text)
        self.assertLessEqual(text_size(text),1024)
        self.assertEqual(sent['media'].media.input_file_content,self.qr.raw)
        self.assert_no_finance()

    async def test_wallet_foreign_callbacks_and_cancel_do_not_issue_estimation_requests(self):
        update=await self.flow.open()
        await self.flow.type_text('1')
        await self.flow.click(update,require_callback(self.flow.last()['reply_markup'],text='Wallet'))
        self.assertEqual(self.calls,[])
        update,_,_=await self.open()
        session=self.flow.session()
        foreign=self.flow.update('demo:status:'+session.token,user_id=202,message=session.anchor)
        await self.flow.handlers.callback(foreign,self.flow.context)
        self.assertEqual(len(self.calls),2)
        await self.flow.click(update,'demo:cancel:'+session.token)
        self.assertEqual(len(self.calls),2)
        self.assert_no_finance()
