"""Selector común; solo callbacks de demostración, nunca botones Telegram Pay."""

from telegram import InlineKeyboardMarkup
import inspect
from decimal import Decimal, localcontext
from html import escape

from .buttons import button
from .catalog_ui import CatalogScreen
from .i18n import tr
from .payments import METHODS


def method_markup(callback, *, historical=False, topup=False,binance_manual=False):
    rows = []
    if not topup:
        rows.append([button('Binance Pay' if historical else 'Wallet', callback_data=callback('binance' if historical else 'wallet'))])
    rows.append([button('Binance Pay' if binance_manual and not historical and not topup else METHODS['usdt_bep20'],
        callback_data=callback('manual' if binance_manual and not historical and not topup else 'usdt'), style='success')])
    return InlineKeyboardMarkup(rows)


def checkout_methods(item, quantity, total, token, language, *, historical=False,binance_manual=False):
    t = lambda source, **values: tr(language, source, **values)
    price = ("$" if total.currency == "USD" else "") + str(total)
    text = t('JV SUPPLY | CONFIRMAR COMPRA')+'\n\n'
    text += t('Producto')+': '+item.product.name+'\n'+t('Cantidad: {quantity}', quantity=quantity)
    text += '\n'+t("Total: {price}", price=price)+'\n\n'+t('Selecciona el método de pago:')
    return CatalogScreen(text, method_markup(lambda method: f"demo:{method}:{token}", historical=historical,binance_manual=binance_manual))


def manual_binance_card(row):
    """Solo importe fijado y receptor real configurado. No QR/cotizaciones de red."""
    if not row:
        return CatalogScreen('Binance Pay no está disponible: revisa la configuración de la tienda.',InlineKeyboardMarkup([]))
    if row['status'] in ('cancelled','expired','failed') or row['state']=='rejected':
        return CatalogScreen('Este pedido está cerrado. No envíes fondos.',InlineKeyboardMarkup([]))
    if row['status']=='paid':
        return CatalogScreen('Pago confirmado. Recibirás tus credenciales en este chat.',InlineKeyboardMarkup([]))
    with localcontext() as context:
        context.prec=100
        amount=format(Decimal(row['usdt_units']).scaleb(-8),'f').rstrip('0').rstrip('.')
    text=('Binance Pay\n\nTotal a pagar: '+amount+' USDT\nBinance Pay ID: '+row['receiver']
        +'\n\nEnvía exactamente '+amount+' USDT mediante Binance Pay.'
        +'\nDespués de pagar, envía una captura del comprobante a este chat.'
        +'\nEl importe se reserva durante 10 minutos.'
        +'\n✅ Recibirás tus credenciales una vez confirmado el pago.')
    if row['state']=='submitted':
        text+='\n\nComprobante recibido.'
    return CatalogScreen(text,InlineKeyboardMarkup([
        [button('📎 Enviar comprobante',callback_data='manual:submit:'+row['attempt_id'],style='success')],
        [button('❌ Cancelar pedido',callback_data='manual:cancel:'+row['attempt_id'],style='danger')]]))


def binance_external_card(session, receiver):
    """Checkout compacto para Binance Pay con envío de comprobante a @jvcredt."""
    amount = session.binance_external_amount
    if (
        amount is None
        or not isinstance(amount, Decimal)
        or not amount.is_finite()
        or amount <= 0
        or session.quoted_item is None
        or session.quantity is None
    ):
        return CatalogScreen(
            'La cotización ya no está disponible. Vuelve a elegir el producto.',
            InlineKeyboardMarkup([]),
        )

    price = format(amount, '.2f')
    product = session.quoted_item.product.name
    quantity = str(session.quantity)

    plain_lines = [
        '💳 BINANCE PAY',
        '',
        'Producto',
        product,
        '',
        'Cantidad: ' + quantity,
        'Total: ' + price + ' USDT',
        'Binance Pay ID: ' + receiver,
        '',
        'Instrucciones:',
        '1) Envía exactamente ' + price + ' USDT por Binance Pay.',
        '2) Envía la captura y el producto adquirido.',
        '',
        '✅ Recibirás tus credenciales cuando se confirme el ingreso.',
    ]

    html_lines = [
        '<b>💳 BINANCE PAY</b>',
        '',
        '<b>Producto</b>',
        escape(product, quote=False),
        '',
        '<b>Cantidad:</b> ' + escape(quantity, quote=False),
        '<b>Total:</b> ' + escape(price, quote=False) + ' USDT',
        '<b>Binance Pay ID:</b> ' + escape(receiver, quote=False),
        '',
        '<b>Instrucciones</b>',
        '1) Envía exactamente <b>' + escape(price, quote=False) + ' USDT</b> por Binance Pay.',
        '2) Envía la captura y el producto adquirido.',
        '',
        '✅ Recibirás tus credenciales cuando se confirme el ingreso.',
    ]

    return CatalogScreen(
        '\n'.join(plain_lines),
        InlineKeyboardMarkup([
            [button('📩 Enviar comprobante', url='https://t.me/jvcredt', style='success')],
            [button('❌ Cancelar pedido', callback_data='demo:cancel:' + session.token, style='danger')],
        ]),
        html_text='\n'.join(html_lines),
    )
    """Instrucciones comerciales sencillas; el comprobante se envía a @jvcredt.

    No existe verificación automática, reserva de fondos ni entrega por este método.
    """
    amount = session.binance_external_amount
    if (amount is None or not isinstance(amount, Decimal) or not amount.is_finite()
            or amount <= 0 or session.quoted_item is None or session.quantity is None):
        return CatalogScreen('La cotización ya no está disponible. Vuelve a elegir el producto.',InlineKeyboardMarkup([]))
    price = format(amount, '.2f')
    product = session.quoted_item.product.name
    text = ('💛 BINANCE PAY\n\n'
        + '🛍 Producto: ' + product + '\n'
        + '🔢 Cantidad: ' + str(session.quantity) + '\n'
        + '💰 Total a pagar: ' + price + ' USDT\n\n'
        + '🆔 Binance Pay ID: ' + receiver + '\n\n'
        + '💸 Envía exactamente ' + price + ' USDT mediante Binance Pay al ID indicado.\n'
        + '⚠️ No envíes USDT mediante una red blockchain; este pago es solo por Binance Pay.\n\n'
        + '📸 Después de pagar, envía una captura del comprobante y escribe el nombre'
        + ' del producto comprado y la cantidad en este chat: @jvcredt\n\n'
        + '✅ Recibirás tus credenciales cuando se confirme el ingreso.')
    return CatalogScreen(text, InlineKeyboardMarkup([
        [button('📩 Enviar comprobante a @jvcredt',url='https://t.me/jvcredt',style='success')],
        [button('❌ Cancelar pedido',callback_data='demo:cancel:'+session.token,style='danger')]]))


def wallet_checkout_card(session, funds, language, *, attempt=None,progress=None):
    t = lambda source, **values: tr(language, source, **values)
    text = 'JV SUPPLY | WALLET\n\n'+t('Producto')+': '+session.quoted_item.product.name
    text += '\n'+t('Total: {price}', price=str(session.quoted_total))
    text += '\n'+t('Saldo disponible: {price}', price=str(funds.available))
    text += '\n'+t('Saldo suficiente.' if funds.sufficient else 'Saldo insuficiente. Recarga mediante USDT (BEP20).')
    text += '\n\n'+t('Modo demostración. No se debitará saldo ni se comprarán productos reales.')
    if attempt is not None:
        text+='\n'+t('Pedido: #{id}',id=attempt.id)+'\n'+checkout_state_text(progress,language)
    rows = []
    active=attempt is None or attempt.status in ('pending','verifying')
    if funds.sufficient and active:
        rows.append([button(t('Pagar con Wallet'),callback_data='demo:walletpay:'+session.token,style='success')])
    if active:
        rows.extend([[button(t('Recargar saldo'), callback_data='menu:topup')],
            [button(t('Cancelar pago'), callback_data='demo:cancel:'+session.token, style='danger')]])
    if attempt is not None:
        rows.append([button(t('Consultar pedido'),callback_data='demo:status:'+session.token)])
    return CatalogScreen(text, InlineKeyboardMarkup(rows))


def checkout_state_text(progress,language,*,include_label=True):
    labels={'pending':'Pendiente de pago','payment_review':'Pago en revisión',
        'awaiting_supplier_topup':'Esperando recarga del proveedor','processing':'Procesando pedido',
        'delivered':'Entregado','manual_review':'Revisión manual','expired':'Pago vencido',
        'cancelled':'Pago cancelado','failed':'Revisión manual'}
    label=tr(language,labels.get(progress.get('state') if progress else None,'Revisión manual'))
    if progress and progress.get('simulation'):
        label+=' (DEMO)'
    return tr(language,'Estado: {state}',state=label) if include_label else label


def checkout_controls(session,attempt,language,*,address=None,amount=None,can_check=False):
    from telegram import CopyTextButton
    t=lambda value:tr(language,value)
    rows=[]
    active=attempt.status in ('pending','verifying')
    if active and can_check and address and amount:
        rows.append([button('Submit TXID / Check',callback_data='demo:txid:'+session.token,style='success')])
    if active and address:
        rows.append([button(t('Copiar dirección'),copy_text=CopyTextButton(address))])
    if active and amount:
        rows.append([button(t('Copiar importe'),copy_text=CopyTextButton(amount))])
    rows.append([button(t('Consultar pedido'),callback_data='demo:status:'+session.token)])
    if active:
        rows.append([button(t('Cancelar pago'),callback_data='demo:cancel:'+session.token,style='danger')])
    return InlineKeyboardMarkup(rows)


def shared_receive_notice(deposit, language):
    if not deposit or deposit.get('address_mode')!='shared':
        return ''
    return ('\n'+tr(language,'Dirección compartida configurada (DEMO; recepción desactivada):')
            +'\n'+deposit['recipient']+'\n'+tr(language,'Control de dirección y atribución pendientes. No envíes dinero.'))


CHECKOUT_STATES = {'pending': 'Esperando pago', 'verifying': 'Verificando pago', 'paid': 'Pago confirmado',
                   'processing': 'Preparando pedido', 'completed': 'Entrega completada',
                   'expired': 'Pago vencido', 'cancelled': 'Pago cancelado', 'failed': 'Error o revisión necesaria'}

DIVIDER = '────────────────────'


def binance_checkout_card(session, attempt, language, *, awaiting_id=False, has_claim=False, input_error=False, personal_review=None):
    t = lambda source, **values: tr(language, source, **values)
    status = attempt.status if attempt else 'pending'
    plain, html = [], []
    def line(value, *, bold=False):
        plain.append(value)
        safe = escape(value, quote=False)
        html.append('<b>'+safe+'</b>' if bold else safe)
    line('💳 Binance Pay — Checkout', bold=True)
    line('━━━━━━━━━━━━━━━━━━━━')
    line(session.quoted_item.product.name, bold=True)
    line('Amount: '+str(session.quoted_total), bold=True)
    line('')
    line('⚠️ '+t('DEMO — No envíes dinero'))
    if status in ('pending','verifying'):
        if has_claim:
            line(t('ID de prueba registrado. Verificación real no habilitada.' if personal_review is None
                   else 'ID registrado. Confirmación comercial desactivada.'))
        elif awaiting_id:
            line(t('Escribe aquí un Order ID ficticio.'))
        if input_error:
            line(t('ID de pago inválido. Usa entre 1 y 128 letras, números, guiones o guiones bajos.'))
    if status != 'pending' or has_claim:
        review_labels = {'verifying': 'Verificando pago', 'pending_verification': 'Pendiente de verificación',
                         'api_error': 'Pendiente de verificación', 'ambiguous': 'Pendiente de verificación',
                         'reused': 'Comprobante ya utilizado'}
        label = review_labels.get(personal_review, CHECKOUT_STATES.get(status, CHECKOUT_STATES['failed']))
        line(t('Estado: {state}', state=t(label)), bold=True)
    rows = []
    if status in ('pending','verifying'):
        if not awaiting_id and not has_claim:
            rows.append([button('Pay ID', callback_data='demo:paymentid:'+session.token, style='success')])
        rows.append([button('Cancel Payment', callback_data='demo:cancel:'+session.token, style='danger')])
    return CatalogScreen('\n'.join(plain), InlineKeyboardMarkup(rows), html_text='\n'.join(html))


def unique_binance_checkout_card(session, attempt, reservation, language, *, awaiting_id=False, has_claim=False, input_error=False, illustrative=False, persistent_state=None):
    """Misma ancla Telegram; no instrucciones de transferencia en demostración."""
    t = lambda source, **values: tr(language, source, **values)
    lines = [('💳 BINANCE PAY CHECKOUT', True), (t('Pedido: #{id}', id=attempt.id), False),
             (session.quoted_item.product.name, True)]
    if illustrative:
        lines.append((t('Precio base: {price}', price=str(reservation.base_price)), False))
    lines += [('', False), (t('Importe ilustrativo (DEMO):' if illustrative else 'Importe exacto:'), False),
             (reservation.display_amount+' USDT', True), ('', False), ('⚠️ '+t('DEMO — No envíes dinero'), False),
             (t('Ejemplo sintético. No es una cotización ni una obligación de pago.' if illustrative
                else 'Importe de prueba; cotización no habilitada para cobros.'), False)]
    if awaiting_id:
        lines.append((t('Escribe una referencia ficticia para probar la interfaz.' if illustrative else 'Escribe aquí un Order ID ficticio.'), False))
    elif has_claim:
        lines.append((t('Referencia ficticia recibida; no se verificó ningún pago.' if illustrative else 'Referencia auxiliar registrada; no confirma el pago.'), False))
    else:
        lines.append((t('Puedes copiar el importe o probar Pay ID con una referencia ficticia.'), False))
    if input_error:
        lines.append((t('ID de pago inválido. Usa entre 1 y 128 letras, números, guiones o guiones bajos.'), False))
    active = attempt.status in ('pending', 'verifying')
    if illustrative:
        labels = {'PENDING': 'Demostración pendiente.', 'CHECKING': 'Verificando evidencia de prueba.',
                  'VERIFIED': 'Pago verificado en simulación.', 'AMBIGUOUS': 'Coincidencia ambigua; pago pendiente.',
                  'EXPIRED': 'Pago vencido', 'FAILED': 'Error o revisión necesaria'}
        lines.append((t(labels.get(persistent_state, 'Demostración pendiente.' if active else 'Demostración cancelada.')), True))
    else:
        lines.append((t('Pago pendiente de confirmación.') if active else t(CHECKOUT_STATES.get(attempt.status, CHECKOUT_STATES['failed'])), True))
    lines.append((t('Vencimiento ilustrativo: 15 minutos.' if illustrative else 'El pedido vence en 15 minutos.'), False))
    rows = []
    if active and persistent_state not in ('VERIFIED','EXPIRED','FAILED'):
        rows.append([button('Pay ID', callback_data='demo:paymentid:'+session.token, style='success')])
        from telegram import InlineKeyboardButton
        if 'copy_text' in inspect.signature(InlineKeyboardButton).parameters:
            from telegram import CopyTextButton
            rows.append([button('Copy Amount' if illustrative else t('Copiar importe'), copy_text=CopyTextButton(reservation.display_amount))])
        else:
            rows.append([button('Copy Amount' if illustrative else t('Copiar importe'), callback_data='demo:copyamount:'+session.token)])
        rows.append([button('Cancel Payment' if illustrative else t('Cancelar pago'), callback_data='demo:cancel:'+session.token, style='danger')])
    plain = '\n'.join(value for value, _ in lines)
    html = '\n'.join('<b>'+escape(value, quote=False)+'</b>' if bold else escape(value, quote=False) for value, bold in lines)
    return CatalogScreen(plain, InlineKeyboardMarkup(rows), html_text=html)


def checkout_card(session, attempt, language, *, terms=None, awaiting_id=False, has_claim=False, input_error=False, personal_review=None, unique_amount=None, demo_preview=None, persistent_state=None):
    if session.selected_method == 'binance_pay':
        if demo_preview is not None:
            return unique_binance_checkout_card(session, demo_preview, demo_preview, language, awaiting_id=awaiting_id,
                has_claim=has_claim or demo_preview.reference_submitted, input_error=input_error, illustrative=True, persistent_state=persistent_state)
        if unique_amount is not None:
            return unique_binance_checkout_card(session, attempt, unique_amount, language, awaiting_id=awaiting_id,
                                                has_claim=has_claim, input_error=input_error)
        return binance_checkout_card(session, attempt, language, awaiting_id=awaiting_id, has_claim=has_claim, input_error=input_error,
                                     personal_review=personal_review)
    t = lambda source, **values: tr(language, source, **values)
    method = session.selected_method
    name = session.quoted_item.product.name
    title = 'BINANCE PAY | CHECKOUT' if method == 'binance_pay' else 'USDT (BEP20) | CHECKOUT'
    text = title+'\n\n'+t('Producto')+': '+name+'\n'+t('Cantidad: {quantity}', quantity=session.quantity)
    if method == 'binance_pay':
        text += '\n'+t('Monto: {price}', price=str(session.quoted_total))
    else:
        if terms is not None and terms.asset == 'USDT' and terms.network == 'bsc:56':
            with localcontext() as context:
                context.prec = 100
                units = format(Decimal(terms.amount_units).scaleb(-terms.decimals), 'f')
            text += '\n'+t('Monto exacto: {amount} USDT', amount=units)
        else:
            text += '\n'+t('Monto exacto: pendiente de cotización USDT')
        text += '\n'+t('Red: BNB Smart Chain (BEP20)')
        text += '\n'+t('Total: {price}', price=('$' if session.quoted_total.currency == 'USD' else '')+str(session.quoted_total))
    status = attempt.status if attempt else 'pending'
    text += '\n'+t('Estado: {state}', state=t(CHECKOUT_STATES.get(status, CHECKOUT_STATES['failed'])))
    # La Fase 3 solo permite modo disabled. No hay destinos o identidades reales
    # habilitados; nunca se muestran direcciones, QR ni conversiones inventadas.
    text += '\n\n'+t('Modo demostración. No envíes dinero.')
    rows = []
    if status in ('pending','verifying'):
        if method == 'binance_pay':
            if awaiting_id:
                text += '\n'+t('Introduce el ID de pago de Binance Pay. El ID no confirma un pago.')
            elif has_claim:
                text += '\n'+t('ID registrado para revisión. Todavía no confirma un pago.')
            else:
                rows.append([button(t('Introducir ID de pago'), callback_data='demo:paymentid:'+session.token)])
        rows.append([button(t('Cancelar pago'), callback_data='demo:cancel:'+session.token)])
    return CatalogScreen(text, InlineKeyboardMarkup(rows))


def delivery_card(order, content, language='es'):
    from .catalog_ui import text_size, MESSAGE_LIMIT
    t = lambda source, **values: tr(language, source, **values)
    heading = t('JV SUPPLY | ENTREGA')+'\n'+DIVIDER+'\n\n'+t('Producto')+': '+order['product_name']
    heading += '\n'+t('Pedido: #{id}', id=order['id'])+'\n'+t('Unidades entregadas: {quantity}', quantity=order['quantity'])
    heading += '\n'+t('Formato: {format}', format=order.get('delivery_format') or t('No informado'))
    text = heading+'\n\n'+DIVIDER+'\n\n'+content+'\n\n'+DIVIDER
    markup = InlineKeyboardMarkup([[button(t('Mis pedidos'), callback_data='menu:orders')],
                                   [button(t('Seguir comprando'), callback_data='menu:shop')]])
    if text_size(text) > MESSAGE_LIMIT:
        caption = heading+'\n\n'+t('Los datos completos están en el archivo adjunto.')
        if text_size(caption) > 1024:
            return CatalogScreen(t('JV SUPPLY | ENTREGA')+'\n\n'+t('Los datos completos están en el archivo adjunto.'),
                                 markup, document_text=text)
        return CatalogScreen(caption, markup, document_text=content)
    return CatalogScreen(text, markup)


def demo_result(language):
    return CatalogScreen(tr(language, "Modo demostración · Sin pago") + "\n\n" +
                         tr(language, "Las compras y los pagos todavía no están disponibles."), InlineKeyboardMarkup([]))
