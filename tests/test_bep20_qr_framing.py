"""Encuadre visual; imágenes sintéticas y SQLite temporal, sin operaciones reales."""

import tempfile
import unittest
from dataclasses import replace
from io import BytesIO
from pathlib import Path
from unittest.mock import patch

from PIL import Image, ImageChops, ImageDraw

from jv_supply.bep20_qr import (Bep20QrReader,QrCheck,frame_qr_image,qr_content_bounds,
    qr_ink_bounds,qr_recipient,decode_symbols,QR_CANVAS_SIZE)
from tests import test_bep20_qr as fixtures
from tests import test_wallet_bep20 as commerce_fixtures


ADDRESS=fixtures.ADDRESS


def synthetic_grid(modules=33,scale=3):
    """Patrón geométrico de tres finders; NO es un QR de pago válido."""
    image=Image.new('RGB',(modules*scale,modules*scale),'white')
    draw=ImageDraw.Draw(image)
    for left,top in ((0,0),(modules-7,0),(0,modules-7)):
        for row in range(7):
            for column in range(7):
                black=(row in (0,6) or column in (0,6) or (2<=row<=4 and 2<=column<=4))
                if black:
                    x,y=(left+column)*scale,(top+row)*scale
                    draw.rectangle((x,y,x+scale-1,y+scale-1),fill='black')
    for module in range(8,modules-8):
        if module%2==0:
            x=module*scale
            draw.rectangle((x,6*scale,x+scale-1,7*scale-1),fill='black')
            draw.rectangle((6*scale,x,7*scale-1,x+scale-1),fill='black')
    return image


def asymmetric_image(code):
    image=Image.new('RGB',(code.width+47,code.height+69),'white')
    image.paste(code,(30,32))
    image.putpixel((0,image.height-1),(0,0,0))
    image.putpixel((1,image.height-1),(0,0,0))
    return image


class QrFramingTests(unittest.TestCase):
    def test_detects_actual_code_and_ignores_isolated_external_pixels(self):
        with synthetic_grid() as code,asymmetric_image(code) as original:
            before=original.tobytes()
            self.assertEqual(qr_content_bounds(original),(30,32,30+code.width,32+code.height))
            self.assertNotEqual(qr_ink_bounds(original),qr_content_bounds(original))
            with frame_qr_image(original) as framed:
                self.assertEqual(framed.size,(1200,1200))
            self.assertEqual(original.tobytes(),before)

    def test_square_center_and_four_equal_white_margins(self):
        with synthetic_grid() as code,asymmetric_image(code) as original,frame_qr_image(original) as framed:
            left,top,right,bottom=qr_ink_bounds(framed)
            self.assertEqual((left,top,QR_CANVAS_SIZE-right,QR_CANVAS_SIZE-bottom),(138,138,138,138))
            self.assertEqual((right-left,bottom-top),(924,924))
            for box in ((0,0,1200,top),(0,bottom,1200,1200),(0,top,left,bottom),(right,top,1200,bottom)):
                with framed.crop(box) as margin:
                    self.assertEqual(margin.getextrema(),((255,255),(255,255),(255,255)))

    def test_identical_scale_in_both_axes_and_no_added_blur_or_pixel_filter(self):
        with synthetic_grid() as code,asymmetric_image(code) as original,frame_qr_image(original) as framed:
            bounds=qr_ink_bounds(framed)
            side=bounds[2]-bounds[0]
            with code.resize((side,side),Image.Resampling.NEAREST) as expected,framed.crop(bounds) as actual:
                with ImageChops.difference(actual,expected) as difference:
                    self.assertIsNone(difference.getbbox())
                self.assertEqual({color for _,color in actual.getcolors(3)},{(0,0,0),(255,255,255)})
                self.assertEqual(actual.width*code.height,actual.height*code.width)

    def test_quiet_zone_is_at_least_four_modules_for_different_versions(self):
        for modules in (21,25,29,33,37,57,177):
            with self.subTest(modules=modules),synthetic_grid(modules,scale=3) as code,frame_qr_image(code) as framed:
                left,top,right,bottom=qr_ink_bounds(framed)
                self.assertEqual((left,top,1200-right,1200-bottom),(left,left,left,left))
                self.assertEqual((right-left)%modules,0)
                self.assertGreaterEqual(left,4*((right-left)//modules))

    def test_blank_and_non_square_non_qr_images_are_not_composed(self):
        with Image.new('RGB',(128,128),'white') as blank,self.assertRaises(ValueError):
            frame_qr_image(blank)
        with synthetic_grid() as code:
            with Image.new('RGB',(code.width+10,code.height),'black') as invalid,self.assertRaises(ValueError):
                frame_qr_image(invalid)

    def test_derived_image_is_decoded_again_and_original_file_is_unchanged(self):
        with tempfile.TemporaryDirectory() as directory,synthetic_grid() as code,asymmetric_image(code) as original:
            path=Path(directory)/'original.png'
            original.save(path)
            raw=path.read_bytes()
            with patch('jv_supply.bep20_qr.decode_symbols',side_effect=[[(True,ADDRESS)],[(True,ADDRESS)]]) as decoder:
                result=Bep20QrReader(path).check(ADDRESS,ADDRESS)
            self.assertEqual(decoder.call_count,2)
            self.assertEqual(result.filename,'bep20-qr-framed.png')
            self.assertEqual(path.read_bytes(),raw)
            with Image.open(BytesIO(result.data)) as framed:
                self.assertEqual(framed.size,(1200,1200))

    def test_failed_changed_or_ambiguous_derived_decode_uses_validated_original(self):
        for decoded in ([],[(True,'0x'+'8'*40)],[(True,ADDRESS),(True,ADDRESS)]):
            with self.subTest(symbols=len(decoded)),tempfile.TemporaryDirectory() as directory,synthetic_grid() as code:
                path=Path(directory)/'original.png'
                code.save(path)
                raw=path.read_bytes()
                with patch('jv_supply.bep20_qr.decode_symbols',side_effect=[[(True,ADDRESS)],decoded]):
                    result=Bep20QrReader(path).check(ADDRESS,ADDRESS)
                self.assertEqual(result,QrCheck(raw,''))
                self.assertEqual(path.read_bytes(),raw)

    def test_same_address_with_changed_payload_still_rejects_derived_image(self):
        with tempfile.TemporaryDirectory() as directory,synthetic_grid() as code:
            path=Path(directory)/'original.png'
            code.save(path)
            raw=path.read_bytes()
            with patch('jv_supply.bep20_qr.decode_symbols',side_effect=[[(True,ADDRESS)],[(True,'ethereum:'+ADDRESS+'@56')]]):
                result=Bep20QrReader(path).check(ADDRESS,ADDRESS)
            self.assertEqual(result.data,raw)
            self.assertEqual(result.filename,'bep20-qr.png')

    def test_missing_corrupt_and_wrong_original_address_never_yield_a_derived_image(self):
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/'missing.png'
            self.assertIsNone(Bep20QrReader(path).check(ADDRESS,ADDRESS).data)
            path.write_bytes(b'invalid image')
            self.assertIsNone(Bep20QrReader(path).check(ADDRESS,ADDRESS).data)
            with synthetic_grid() as code:
                code.save(path)
            with patch('jv_supply.bep20_qr.decode_symbols',return_value=[(True,'0x'+'8'*40)]) as decoder:
                self.assertIsNone(Bep20QrReader(path).check(ADDRESS,ADDRESS).data)
                decoder.assert_called_once()

    def test_real_zxing_decoder_reads_identical_content_before_and_after_framing(self):
        # Requisito de esta fase: lector nativo instalado. No se salta si falta.
        import zxingcpp
        barcode=zxingcpp.create_barcode(ADDRESS,zxingcpp.BarcodeFormat.QRCode,ec_level='50%')
        with Image.fromarray(barcode.to_image(scale=5)) as native:
            with asymmetric_image(native) as original,frame_qr_image(original) as framed:
                self.assertEqual(decode_symbols(original),[(True,ADDRESS)])
                self.assertEqual(decode_symbols(framed),[(True,ADDRESS)])
                self.assertEqual(qr_recipient(decode_symbols(framed)[0][1]),ADDRESS)

    def test_real_decoder_and_reader_deliver_square_png_without_replacing_source(self):
        import zxingcpp
        barcode=zxingcpp.create_barcode(ADDRESS,zxingcpp.BarcodeFormat.QRCode,ec_level='50%')
        with tempfile.TemporaryDirectory() as directory,Image.fromarray(barcode.to_image(scale=5)) as native:
            path=Path(directory)/'original.png'
            with asymmetric_image(native) as original:
                original.save(path)
            raw=path.read_bytes()
            result=Bep20QrReader(path).check(ADDRESS,ADDRESS)
            self.assertEqual(result.filename,'bep20-qr-framed.png')
            self.assertEqual(path.read_bytes(),raw)
            with Image.open(BytesIO(result.data)) as framed:
                self.assertEqual(framed.size,(1200,1200))
                self.assertEqual(qr_recipient(decode_symbols(framed)[0][1]),ADDRESS)


class FramedQrTelegramTests(commerce_fixtures.CommerceSupport,unittest.IsolatedAsyncioTestCase):
    # Solo reutiliza CommerceSupport; no hereda ni duplica las pruebas anteriores.
    async def test_framed_png_keeps_caption_buttons_and_one_photo_upload(self):
        from jv_supply.bot import BotHandlers
        from jv_supply.config import Settings
        from jv_supply.purchase_conversation import PurchaseConversations
        from tests.ui_assertions import require_callback
        from types import SimpleNamespace
        from unittest.mock import AsyncMock
        with tempfile.TemporaryDirectory() as directory,synthetic_grid() as code,asymmetric_image(code) as original:
            path=Path(directory)/'original.png'
            original.save(path)
            raw=path.read_bytes()
            settings=replace(Settings(),bep20_receive_address=ADDRESS,bep20_qr_image_path=path)
            self.flow.handlers=BotHandlers(settings,self.flow.database,self.flow.registry)
            self.flow.handlers.purchases=PurchaseConversations(clock=lambda:self.flow.now[0])
            update=await self.flow.open()
            await self.flow.type_text('1')
            menu=self.flow.last()['reply_markup']
            self.assertEqual([[b.text for b in row] for row in menu.inline_keyboard],[['Wallet'],['USDT (BEP20)']])
            update.callback_query.data=require_callback(menu,text='USDT (BEP20)')
            update.callback_query.message=self.flow.session().anchor
            result=SimpleNamespace(message_id=update.callback_query.message.message_id,photo=(object(),),document=None)
            update.callback_query.edit_message_media=AsyncMock(return_value=result)
            with patch('jv_supply.bep20_qr.decode_symbols',return_value=[(True,ADDRESS)]):
                await self.flow.handlers.callback(update,self.flow.context)
            self.flow.last_input.reply_text.assert_awaited_once()
            self.flow.last_input.reply_photo.assert_not_awaited()
            update.callback_query.edit_message_media.assert_awaited_once()
            sent=update.callback_query.edit_message_media.call_args.kwargs
            with Image.open(BytesIO(sent['media'].media.input_file_content)) as framed:
                self.assertEqual(framed.size,(1200,1200))
            self.assertEqual(path.read_bytes(),raw)
            caption=sent['media'].caption
            for label in ('Pedido: #','pendiente de cotización USDT','BNB Smart Chain (BEP20)',ADDRESS,'No envíes dinero'):
                self.assertIn(label,caption)
            self.assertNotIn('Producto:',caption)
            self.assertNotIn('Total: 8.00 USD',caption)
            self.assertIn('Total: $8.00 USD',caption)
            self.assertIn('Cantidad: 1',caption)
            self.assertNotIn('Vence:',caption)
            self.assertEqual(caption.count(ADDRESS),1)
            self.assertFalse(sent['media'].show_caption_above_media)
            self.assertEqual(sent['media'].parse_mode,'HTML')
            self.assertIn('<code>'+ADDRESS+'</code>',caption)
            self.assertEqual([row[0].text for row in sent['reply_markup'].inline_keyboard],
                             ['Consultar pedido','Cancelar pago'])
            self.assertEqual(self.rows('payment_receipts'),[])
            self.assertEqual(self.rows('wallet_movements'),[])
