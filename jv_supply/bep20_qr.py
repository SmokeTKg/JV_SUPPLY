"""Presentación QR local: nunca consulta RPC ni constituye evidencia de pago."""

import re
import warnings
from dataclasses import dataclass, fields, replace
from decimal import Decimal, localcontext
from html import escape
from io import BytesIO
from pathlib import Path
from urllib.parse import parse_qsl

from PIL import Image, ImageChops
from telegram import InlineKeyboardMarkup, InputFile, InputMediaPhoto
from telegram.error import BadRequest

from .bep20 import receive_address, USDT_BSC_CONTRACT
from .buttons import button
from .catalog_delivery import show_catalog, retire_keyboard, unchanged
from .catalog_ui import CatalogScreen, short_text, text_size
from .i18n import tr
from .payment_ui import CHECKOUT_STATES


MAX_QR_BYTES=2_000_000
QR_CANVAS_SIZE=1200
QR_TARGET_SIZE=960


def qr_ink_bounds(image):
    """Límites de todos los píxeles no blancos, sin umbral aplicado a la imagen."""
    with image.convert('RGB') as rgb, Image.new('RGB',image.size,'white') as white:
        with ImageChops.difference(rgb,white) as difference:
            return difference.getbbox()


def qr_content_bounds(image):
    """Proyectar la tinta para excluir puntos aislados externos, sin filtrar el QR.

    Los finders ocupan 7 módulos en los bordes. Incluso para versión 40,
    7/177 supera 1/32: se conservan sus extremos y se descarta polvo de 1–2 px.
    Después se exige cuadrado, tres finders inequívocos y relectura del contenido.
    """
    with image.convert('L') as gray:
        data=gray.tobytes()
    width,height=image.size
    rows=[width-data[y*width:(y+1)*width].count(b'\xff') for y in range(height)]
    columns=[height-data[x::width].count(b'\xff') for x in range(width)]
    row_min=max(2,(max(rows)+31)//32)
    column_min=max(2,(max(columns)+31)//32)
    occupied_rows=[index for index,count in enumerate(rows) if count>=row_min]
    occupied_columns=[index for index,count in enumerate(columns) if count>=column_min]
    if not occupied_rows or not occupied_columns:
        return None
    return (occupied_columns[0],occupied_rows[0],occupied_columns[-1]+1,occupied_rows[-1]+1)


def _qr_module_count(code):
    # Análisis de los centros de los módulos de los finders; no reescribe píxeles.
    candidates=[]
    with code.convert('L') as gray:
        pixels=gray.load()
        for modules in range(21,178,4):
            corners=[]
            for left,top in ((0,0),(modules-7,0),(0,modules-7),(modules-7,modules-7)):
                matches=True
                for row in range(7):
                    for column in range(7):
                        x=int((left+column+0.5)*code.width/modules)
                        y=int((top+row+0.5)*code.height/modules)
                        expected=(row in (0,6) or column in (0,6) or (2<=row<=4 and 2<=column<=4))
                        if (pixels[x,y]<128)!=expected:
                            matches=False
                            break
                    if not matches:
                        break
                corners.append(matches)
            if sum(corners)<3:
                continue
            # El conteo de alternancias del timing distingue versiones próximas
            # cuyos centros de finder podrían caer en los mismos píxeles.
            near=int(6.5*code.width/modules)
            far=int((modules-6.5)*code.width/modules)
            lines=[]
            if corners[0] and corners[1]:
                lines.append([pixels[x,near] for x in range(code.width)])
            if corners[2] and corners[3]:
                lines.append([pixels[x,far] for x in range(code.width)])
            if corners[0] and corners[2]:
                lines.append([pixels[near,y] for y in range(code.height)])
            if corners[1] and corners[3]:
                lines.append([pixels[far,y] for y in range(code.height)])
            expected_runs=modules-12
            if all(1+sum((a<128)!=(b<128) for a,b in zip(line,line[1:]))==expected_runs for line in lines):
                candidates.append(modules)
    if len(candidates)!=1:
        raise ValueError('QR grid not established')
    return candidates[0]


def frame_qr_image(image):
    """Componer una imagen derivada; nunca cambia el original ni regenera el QR."""
    bounds=qr_content_bounds(image)
    if bounds is None:
        raise ValueError('Empty QR area')
    width,height=bounds[2]-bounds[0],bounds[3]-bounds[1]
    if width!=height:
        raise ValueError('Non-square QR area')
    with image.convert('RGB') as rgb, rgb.crop(bounds) as code:
        modules=_qr_module_count(code)
        # Cuatro módulos de quiet zone en CADA lado. Un módulo par permite
        # márgenes enteros idénticos en el lienzo par, sin estirar ningún eje.
        module_pixels=min(QR_TARGET_SIZE//modules,QR_CANVAS_SIZE//(modules+8))
        module_pixels-=module_pixels%2
        if module_pixels<2:
            raise ValueError('Insufficient QR resolution')
        side=modules*module_pixels
        margin=(QR_CANVAS_SIZE-side)//2
        canvas=Image.new('RGB',(QR_CANVAS_SIZE,QR_CANVAS_SIZE),'white')
        try:
            with code.resize((side,side),Image.Resampling.NEAREST) as scaled:
                canvas.paste(scaled,(margin,margin))
            if (margin<4*module_pixels or qr_ink_bounds(canvas)!=(margin,margin,margin+side,margin+side)):
                raise ValueError('Non-uniform QR margin')
            return canvas
        except Exception:
            canvas.close()
            raise


def _validated_framed_bytes(image, original_payload, expected):
    with frame_qr_image(image) as framed:
        symbols=decode_symbols(framed)
        if (len(symbols)!=1 or symbols[0][0] is not True or symbols[0][1]!=original_payload
                or qr_recipient(symbols[0][1])!=expected):
            raise ValueError('Framed QR does not match')
        with BytesIO() as output:
            framed.save(output,format='PNG')
            data=output.getvalue()
    if len(data)>MAX_QR_BYTES:
        raise ValueError('Framed QR too large')
    return data


class DecoderUnavailable(RuntimeError):
    pass


def decode_symbols(image):
    try:
        import zxingcpp
    except (ImportError,OSError):
        raise DecoderUnavailable from None
    return [(value.format==zxingcpp.BarcodeFormat.QRCode,value.text) for value in zxingcpp.read_barcodes(image,return_errors=False)]


def qr_recipient(payload):
    """Solo direcciones y ERC-681 BSC sin importes, gas ni instrucciones externas."""
    if not isinstance(payload,str) or len(payload)>512:
        raise ValueError('unsupported_qr')
    value=payload.strip()
    if re.fullmatch(r'0x[a-fA-F0-9]{40}',value):
        return receive_address(value)
    match=re.fullmatch(r'ethereum:(?:pay-)?(0x[a-fA-F0-9]{40})@([0-9]{1,9})(/transfer\?[^#]+)?',value)
    if match is None or int(match[2])!=56:
        raise ValueError('unsupported_qr')
    if match[3] is None:
        return receive_address(match[1])
    if match[1].lower()!=USDT_BSC_CONTRACT:
        raise ValueError('wrong_token')
    pairs=parse_qsl(match[3].split('?',1)[1],keep_blank_values=True,strict_parsing=True)
    if len(pairs)!=1 or pairs[0][0]!='address':
        raise ValueError('unsupported_qr')
    return receive_address(pairs[0][1])


@dataclass(frozen=True)
class QrCheck:
    data: bytes | None
    reason: str
    filename: str = 'bep20-qr.png'


class Bep20QrReader:
    def __init__(self, path=None):
        self.path=path

    def check(self, expected_recipient, configured_recipient):
        if self.path is None:
            return QrCheck(None,'QR no configurado. Continúa disponible el checkout de texto.')
        try:
            expected=receive_address(expected_recipient)
            configured=receive_address(configured_recipient)
            if expected!=configured:
                raise ValueError('address_changed')
        except ValueError:
            return QrCheck(None,'QR no verificado: falta una dirección coincidente para esta solicitud.')
        path=Path(self.path)
        if not path.is_absolute():
            path=Path(__file__).resolve().parents[1]/path
        try:
            with path.open('rb') as source:
                raw=source.read(MAX_QR_BYTES+1)
        except (OSError,ValueError):
            return QrCheck(None,'No se pudo abrir el archivo QR. Continúa disponible el checkout de texto.')
        if len(raw)>MAX_QR_BYTES:
            return QrCheck(None,'QR no verificado: imagen demasiado grande.')
        try:
            with warnings.catch_warnings():
                warnings.simplefilter('error',Image.DecompressionBombWarning)
                with Image.open(BytesIO(raw)) as image:
                    width,height=image.size
                    filename='bep20-qr.jpg' if image.format=='JPEG' else 'bep20-qr.png'
                    if (image.format not in ('PNG','JPEG') or getattr(image,'n_frames',1)!=1
                            or min(width,height)<32 or max(width,height)>4096 or width*height>8_000_000
                            or max(width,height)>20*min(width,height)):
                        raise ValueError('invalid_image')
                    image.load()
                    if image.info.get('transparency') is not None or ('A' in image.getbands() and image.getchannel('A').getextrema()!=(255,255)):
                        raise ValueError('ambiguous_transparency')
                    symbols=decode_symbols(image)
            if len(symbols)!=1 or symbols[0][0] is not True:
                raise ValueError('ambiguous_qr')
            if qr_recipient(symbols[0][1])!=expected:
                return QrCheck(None,'QR rechazado: el destino no coincide con la dirección configurada.')
        except DecoderUnavailable:
            return QrCheck(None,'QR no verificado: falta el lector local zxing-cpp.')
        except Exception:
            # Nunca imprimir imagen, ruta privada, payload ni excepciones del decoder.
            return QrCheck(None,'QR no verificable o ambiguo. No se publicará la imagen.')
        # Composición en memoria a partir de los mismos bytes leídos. La imagen
        # derivada solo se publica tras volver a decodificar contenido y destino.
        try:
            with Image.open(BytesIO(raw)) as original:
                framed=_validated_framed_bytes(original,symbols[0][1],expected)
            return QrCheck(framed,'','bep20-qr-framed.png')
        except Exception:
            # Conserva el comportamiento previo: el ORIGINAL ya pasó la validación.
            # No se envía una composición cuya geometría o lectura sea incierta.
            pass
        # No se vuelve a abrir ni a escribir la ruta del propietario.
        return QrCheck(raw,'',filename)


@dataclass(frozen=True)
class Bep20QrScreen(CatalogScreen):
    qr_data: bytes | None = None
    qr_caption: str = ''
    qr_language: str = 'es'
    qr_filename: str = 'bep20-qr.png'


def _persisted_usdt_amount(attempt, deposit):
    """Solo formatea la cotización de ESTE intento; nunca calcula USD/USDT."""
    if (not deposit or deposit.get('attempt_id')!=attempt.id or deposit.get('user_id')!=attempt.user_id
            or deposit.get('source')!='simulation' or attempt.method!='usdt_bep20'):
        return None
    units=deposit.get('amount_units')
    if not isinstance(units,str) or not re.fullmatch(r'[1-9][0-9]{0,77}',units) or int(units)>=2**256:
        return None
    with localcontext() as context:
        context.prec=100
        value=format(Decimal(units).scaleb(-18),'f')
    # Quitar ceros de presentación no cambia el importe entero persistido.
    return value.rstrip('0').rstrip('.') if '.' in value else value


def _preview_caption(attempt, deposit, address, language, *, status_text=None,estimate=None):
    t=lambda value,**params:tr(language,value,**params)
    paragraphs=['⚠️ '+t('DEMO — No envíes dinero')]
    active=attempt.status in ('pending','verifying')
    amount=_persisted_usdt_amount(attempt,deposit) if active else None
    if not active:
        paragraphs.append(status_text or t('Estado: {state}',state=t(CHECKOUT_STATES.get(attempt.status,CHECKOUT_STATES['failed']))))
        if address:
            paragraphs.append(address)
    elif estimate is not None:
        labels={
            'expired':'Estimación caducada. Abre el producto de nuevo para actualizarla.',
            'price_changed':'El precio cambió. Abre el producto de nuevo antes de consultar otra estimación.',
            'context_changed':'La confirmación cambió. Abre el producto de nuevo.',
            'price_unverified':'No se pudo verificar el precio actual. Consulta de nuevo más tarde.',
            'stock_unverified':'No hay stock confirmado suficiente. Abre el producto de nuevo.',
            'not_configured':'Estimación no disponible: falta configurar NOWPayments.',
            'rate_limited':'NOWPayments está limitando las consultas. Espera antes de consultar de nuevo.',
            'unavailable':'No se pudo obtener una estimación de NOWPayments. Consulta de nuevo más tarde.'}
        if estimate.get('status') in ('ready','below_minimum'):
            paragraphs.append(t('Estimación: {amount} USDTBSC',amount=format(estimate['amount'],'f')))
            if estimate.get('queried_at'):
                paragraphs.append(t('Consultada: {time} UTC',time=estimate['queried_at']))
            paragraphs.append(t('Mínimo variable consultado: {amount} USDTBSC',amount=format(estimate['minimum'],'f')))
            if estimate['status']=='below_minimum':
                paragraphs.append(t('El importe estimado no supera el mínimo variable. No hay solicitud de pago.'))
            paragraphs.append(t('Vigencia local máxima: 60 s; el proveedor no garantiza este precio.'))
        else:
            paragraphs.append(t(labels.get(estimate.get('status'),labels['unavailable'])))
        paragraphs.append(t('Orientativa: no es un importe final pagadero. Comisiones e ingreso neto no verificados.'))
        if address:
            paragraphs.append(address)
        paragraphs.append(t('Red: BNB Smart Chain (BEP20)'))
        paragraphs.append(t('Dirección y QR solo de vista previa DEMO; no son una solicitud oficial. No envíes fondos.'))
    elif amount is None or not address:
        paragraphs.append(t('Monto exacto: pendiente de cotización USDT'))
        if address:
            paragraphs.append(address)
        paragraphs.append(t('Red: BNB Smart Chain (BEP20)'))
        paragraphs.append(t('Sin cotización válida no hay una solicitud de pago.'))
    else:
        # No existe modo comercial habilitado: redacción hipotética, sin pedir fondos/TXID.
        paragraphs.extend([
            t('Vista previa: importe exacto {amount} USDT (BEP20) para:',amount=amount),
            address,
            '⚠️ '+t('Solo USDT por BNB Smart Chain (BEP20).'),
            t('El destinatario tendría que recibir exactamente {amount} USDT. Las comisiones de red correrían a cargo del remitente.',amount=amount),
            t('La comprobación de TXID no está disponible en esta vista previa.')])
    if active and status_text:
        paragraphs.append(status_text)
    paragraphs.append(t('Pedido: #{id}',id=attempt.id))
    return '\n\n'.join(paragraphs)


def prepare_qr_screen(screen, session, attempt, deposit, check, language, *, progress=None,estimate=None):
    t=lambda value,**params:tr(language,value,**params)
    address=deposit.get('recipient') if deposit and deposit.get('address_mode') in ('shared','processor') else None
    active=attempt.status in ('pending','verifying')
    rows=[]
    if active and address:
        rows.append([button(t('Consultar pedido'),callback_data='demo:status:'+session.token)])
    if active:
        cancel=next((value for row in screen.markup.inline_keyboard for value in row
                     if value.callback_data=='demo:cancel:'+session.token),None)
        rows.append([cancel or button(t('Cancelar pago'),callback_data='demo:cancel:'+session.token,style='danger')])
    if progress is not None:
        rows=list(screen.markup.inline_keyboard)
    from .payment_ui import checkout_state_text
    caption=_preview_caption(attempt,deposit,address,language,status_text=checkout_state_text(progress,language) if progress else None,
        estimate=estimate)
    if progress is not None and any(value.callback_data=='demo:txid:'+session.token for row in rows for value in row):
        caption=caption.replace(t('La comprobación de TXID no está disponible en esta vista previa.'),
            'La comprobación es simulada y no autoriza operaciones reales.')
    if progress is not None and getattr(session,'stage',None)=='awaiting_id':
        caption+='\n\nTXID de prueba (0x + 64 dígitos hexadecimales). Solo se consulta el pago asignado; el texto no confirma un pago.'
    if getattr(session,'quantity',None) is not None:
        # Sin selector intermedio, conservar producto/cantidad/total en la foto.
        detail='\n'+t('Cantidad: {quantity}',quantity=session.quantity)
        detail+='\n'+t('Total: {price}',price=('$' if session.quoted_total.currency=='USD' else '')+str(session.quoted_total))
        budget=max(0,1024-text_size(caption)-text_size(detail)-4)
        summary=short_text(session.quoted_item.product.name,budget)+detail
        head,separator,tail=caption.partition('\n\n')
        caption=head+'\n\n'+summary+(separator+tail if separator else '')
    if active and check.reason and text_size(caption+'\n'+t(check.reason))<=1024:
        caption+='\n'+t(check.reason)
    # El destino ya validado ocupa un párrafo completo: una sola entidad code,
    # sin alterar el texto copiado ni interpretar otros datos como HTML.
    html_caption='\n\n'.join('<code>'+escape(part,quote=False)+'</code>' if address and part==address
                             else escape(part,quote=False) for part in caption.split('\n\n'))
    values={field.name:getattr(screen,field.name) for field in fields(CatalogScreen)}
    values.update(text=caption,html_text=html_caption,markup=InlineKeyboardMarkup(rows))
    return Bep20QrScreen(**values,qr_data=check.data if active else None,qr_caption=caption,qr_language=language,qr_filename=check.filename)


async def show_bep20_qr(query, screen, images):
    if not isinstance(screen,Bep20QrScreen):
        return await show_catalog(query,screen,images)
    current=query.message
    if current is None:
        return None
    caption=screen.html_text if screen.html_text is not None else screen.qr_caption
    parse_mode='HTML' if screen.html_text is not None else None
    if getattr(current,'photo',None):
        try:
            await query.edit_message_caption(caption=caption,reply_markup=screen.markup,parse_mode=parse_mode,show_caption_above_media=False)
            return current
        except BadRequest as error:
            if unchanged(error):
                return current
    if screen.qr_data is None:
        return await show_catalog(query,screen,images)
    try:
        result=await query.edit_message_media(media=InputMediaPhoto(InputFile(screen.qr_data,filename=screen.qr_filename),
            caption=caption,parse_mode=parse_mode,show_caption_above_media=False),reply_markup=screen.markup)
        return result if type(getattr(result,'message_id',None)) is int else current
    except BadRequest as error:
        if unchanged(error):
            return current
    # Solo un rechazo explícito permite intentar una respuesta nueva. Timeouts se propagan.
    try:
        result=await current.reply_photo(photo=InputFile(screen.qr_data,filename=screen.qr_filename),caption=caption,
                                         reply_markup=screen.markup,parse_mode=parse_mode,show_caption_above_media=False)
    except BadRequest:
        reason=tr(screen.qr_language,'Telegram no aceptó la imagen QR. El bot no ha confirmado ningún pago.')
        return await show_catalog(query,replace(screen,text=screen.text+'\n'+reason,
            html_text=screen.html_text+'\n'+escape(reason,quote=False) if screen.html_text is not None else None),images)
    await retire_keyboard(query)
    return result
