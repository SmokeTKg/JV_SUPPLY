"""Adaptador Telegram Stars. El arranque no migra SQLite ni envia facturas."""

import asyncio
from decimal import Decimal, localcontext
import re
import logging
import time

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, RefundedPayment
from telegram.ext import CommandHandler, MessageHandler, PreCheckoutQueryHandler, filters

from .catalog_ui import CatalogScreen
from .stars import StarsCheckout, StarsEconomics, StarsOptions
from .stars_orders import StarsOrderWorker
from .providers.bite_purchase import BitePurchase
from .providers.bite_purchase import require_automatic_bite_product
from .wallet import FinancialOperationsDisabled


def stars_screen(item,quantity,total,token,language='es'):
    english=language=='en'
    text=('JV SUPPLY | CHECKOUT\n\n'+item.product.name+'\n'+('Quantity: ' if english else 'Cantidad: ')+str(quantity)
        +'\n'+('Catalog reference: ' if english else 'Referencia de catálogo: ')+str(total)
        +'\n\n'+('Digital purchases use Telegram Stars (XTR). The invoice will show the exact amount.' if english else
            'Las compras digitales utilizan Telegram Stars (XTR). La factura mostrará el importe exacto.'))
    rows=[]
    try:
        require_automatic_bite_product(item,quantity)
    except ValueError:
        text+='\n\n'+('This product is not enabled for automatic purchase.' if english else
            'Este producto no está habilitado para compra automática.')
    else:
        rows.append([InlineKeyboardButton('⭐ Telegram Stars',callback_data='demo:stars:'+token)])
    rows.append([InlineKeyboardButton('Cancel' if english else 'Cancelar',callback_data='demo:cancel:'+token)])
    return CatalogScreen(text,InlineKeyboardMarkup(rows))


class StarsTelegram:
    def __init__(self,settings,handlers,bot,environment):
        self.settings,self.handlers,self.bot=settings,handlers,bot
        self.options=StarsOptions.from_environment(environment)
        wait_flag=environment.get('SUPPLIER_TOPUP_WAIT_ENABLED','false')
        if not isinstance(wait_flag,str) or wait_flag.strip().lower() not in ('true','false'):
            raise ValueError('invalid_supplier_topup_flag')
        supplier_topups=wait_flag.strip().lower()=='true'
        if self.options.invoices and not supplier_topups:
            raise ValueError('Preparar la espera persistente del proveedor antes de aceptar pagos.')
        if self.options.invoices and not all((self.options.purchase,self.options.delivery,self.options.refunds)):
            raise ValueError('No habilitar cobros Stars sin compra, entrega y reembolsos preparados.')
        if self.options.invoices and settings.support_contact=='Soporte disponible próximamente.':
            raise ValueError('Configurar soporte de pagos real antes de habilitar Stars.')
        self.service=self.worker=None
        self.stop=asyncio.Event()
        self.task=None
        if any((self.options.invoices,self.options.settlement,self.options.purchase,self.options.delivery,self.options.refunds)):
            economics=None
            if self.options.invoices:
                try:
                    economics=StarsEconomics(Decimal(environment['STARS_NET_USD_PER_STAR']),Decimal(environment['STARS_FIXED_COST_USD']),
                        int(environment['STARS_ECONOMICS_EXPIRES_AT']),environment['STARS_ECONOMICS_REFERENCE'])
                    economics.validate(int(time.time()))
                except (KeyError,ValueError,ArithmeticError):
                    raise ValueError('Stars requiere costos y valor neto aprobados y vigentes.') from None
            approved=environment.get('STARS_BITE_CONTRACT_APPROVED','false')=='true'
            providers=('bite_store',) if approved and settings.bite_store_api_key else ()
            if self.options.invoices and not providers:
                raise ValueError('No hay proveedor de compra autorizado para cobrar Stars.')
            self.service=StarsCheckout(handlers.payment_attempts,bot,options=self.options,economics=economics,providers=providers,admin_ids=settings.admin_ids)
            adapter=BitePurchase.from_settings(settings,enabled=self.options.purchase,contract_approved=approved)
            self.worker=StarsOrderWorker(self.service,adapters={'bite_store':adapter},preflight=handlers.stars_fresh_item,
                manual_supplier_topup=supplier_topups)

    async def start(self):
        if self.service:
            if self.options.invoices:
                self.service.economics.validate(int(self.service.clock()))
            await asyncio.to_thread(self.service.authorize)
            if self.worker.manual_supplier_topup:
                from .stars_schema import validate_supplier_topups
                await asyncio.to_thread(validate_supplier_topups,self.service.database)
            if self.options.settlement:
                self.task=asyncio.create_task(self.worker.run(self.stop),name='stars-orders')

    async def close(self):
        self.stop.set()
        if self.task:
            # No cancela a ciegas una compra en curso; la espera es acotada y
            # cualquier cancelacion deja claimed/sending para revision.
            try:
                await asyncio.wait_for(self.task,timeout=20)
            except (TimeoutError,asyncio.CancelledError):
                pass

    async def precheckout(self,update,context):
        query=update.pre_checkout_query
        ok=False
        if query and self.service:
            try:
                ok=await asyncio.wait_for(asyncio.to_thread(self.service.precheckout,query.from_user.id,
                    query.invoice_payload,query.currency,query.total_amount,query.id),timeout=6)
            except Exception:
                logging.getLogger(__name__).warning('stars_precheckout_rejected_unavailable')
        if query:
            await query.answer(ok=ok,**({} if ok else {'error_message':'No se puede autorizar este pago. Abre el producto de nuevo o usa /paysupport.'}))

    async def successful(self,update,context):
        message,user=update.effective_message,update.effective_user
        if (not self.service or not message or not user or user.is_bot or message.chat.id!=user.id
                or message.chat.type!='private' or message.forward_origin is not None):
            return
        attempt_id,accepted=await asyncio.to_thread(self.service.receive,user.id,message.successful_payment,int(message.date.timestamp()))
        if accepted:
            self.service.wake.set()
        await message.reply_text('Pago Stars registrado. Pedido en proceso.' if accepted else
            'Pago Stars registrado para revisión. No se ejecutó una compra automática. Usa /paysupport.')

    async def refunded(self,update,context):
        message,user=update.effective_message,update.effective_user
        payment=message.refunded_payment if message else None
        if (not self.service or not user or message.chat.type!='private' or message.chat.id!=user.id
                or message.forward_origin is not None or type(payment) is not RefundedPayment):
            return
        await asyncio.to_thread(self.service.record_refund,user.id,payment)

    async def support(self,update,context):
        await update.effective_message.reply_text('Soporte de pagos JV Supply\n\n'+self.settings.support_contact+
            '\n\nIndica la referencia del pedido y el problema. No envíes contraseñas ni claves. '
            'JV Supply gestiona las compras y los reembolsos; el soporte de Telegram no los resuelve.')

    async def refund_command(self,update,context):
        from .security import require_admin
        try:
            require_admin(update.effective_user.id,self.settings.admin_ids)
            if not self.service:
                raise FinancialOperationsDisabled('Stars refund disabled')
            reviewed=len(context.args)==2 and context.args[1]=='REVISADO'
            reference=context.args[0] if len(context.args)==1 or reviewed else ''
            if not re.fullmatch(r'[a-f0-9]{32}',reference):
                raise ValueError('Uso: /refundstars <referencia del intento>')
            with self.service.database.connect() as connection:
                row=connection.execute('SELECT user_id FROM payment_attempts WHERE id=?',(reference,)).fetchone()
            if not row:
                raise ValueError('Pedido no disponible.')
            done=await self.service.refund(update.effective_user.id,self.settings.admin_ids,row[0],reference,reviewed_after_dispatch=reviewed)
            text='Reembolso confirmado por Telegram.' if done else 'Sin nuevo reembolso; revisar el estado persistido.'
        except (PermissionError,FinancialOperationsDisabled,ValueError):
            text='Reembolso no autorizado o requiere revisión. No se reintentó automáticamente.'
        await update.effective_message.reply_text(text)

    async def recover_command(self,update,context):
        """Revisar por ID persistido; no crea cobros, compras ni otra entrega."""
        from .security import require_admin
        message=update.effective_message
        try:
            user=update.effective_user
            require_admin(user.id,self.settings.admin_ids)
            if (user.is_bot or message.chat.type!='private' or message.chat.id!=user.id
                    or message.forward_origin is not None):
                raise PermissionError('private_admin_required')
            reference=context.args[0] if len(context.args)==1 else ''
            if not re.fullmatch(r'[a-f0-9]{32}',reference):
                raise ValueError('invalid_attempt_reference')
            if (not self.service or not isinstance(self.worker,StarsOrderWorker)
                    or self.worker.stars is not self.service
                    or not self.service.options.purchase or not self.service.options.delivery):
                raise FinancialOperationsDisabled('supplier_recovery_disabled')
            self.service.authorize('purchase')
            with self.service.database.connect() as connection:
                row=connection.execute("SELECT user_id FROM payment_attempts WHERE id=? AND method='telegram_stars' "
                    "AND purpose='checkout' AND status='paid'",(reference,)).fetchone()
            if row is None:
                raise ValueError('paid_checkout_required')
            # El comprador sale de SQLite, nunca de un argumento del comando.
            await self.worker.recover(row['user_id'],reference)
            delivered=await self.worker._deliver(row['user_id'],reference)
            text=('Entrega confirmada al comprador original.' if delivered else
                'Consulta registrada; entrega retenida o ya procesada. No se repitio la compra.')
        except (PermissionError,FinancialOperationsDisabled,ValueError):
            text='Recuperacion no autorizada o requiere revision. No se creo otra compra.'
        except Exception:
            logging.getLogger(__name__).warning('supplier_recovery_unavailable')
            text='Resultado sin confirmar; conserva el pedido para revision. No repitas la compra.'
        await message.reply_text(text)

    def register(self,application):
        application.add_handler(PreCheckoutQueryHandler(self.precheckout))
        application.add_handler(MessageHandler(filters.ChatType.PRIVATE & filters.SUCCESSFUL_PAYMENT,self.successful))
        application.add_handler(MessageHandler(filters.ChatType.PRIVATE & filters.StatusUpdate.REFUNDED_PAYMENT,self.refunded))
        application.add_handler(CommandHandler('paysupport',self.support,filters=filters.ChatType.PRIVATE))
        application.add_handler(CommandHandler('refundstars',self.refund_command,filters=filters.ChatType.PRIVATE))
        application.add_handler(CommandHandler('recoverpurchase',self.recover_command,filters=filters.ChatType.PRIVATE))
        application.add_handler(CommandHandler('resumeorder',self.resume_command,filters=filters.ChatType.PRIVATE))
        application.add_handler(CommandHandler('supplierorders',self.supplier_orders_command,filters=filters.ChatType.PRIVATE))

    async def supplier_orders_command(self,update,context):
        """Consulta disponible incluso con todos los movimientos desactivados."""
        from .security import require_admin
        message=update.effective_message
        user=update.effective_user
        if (not message or not user or user.is_bot or message.chat.type!='private'
                or message.chat.id!=user.id or message.forward_origin is not None):
            return
        try:
            require_admin(user.id,self.settings.admin_ids)
            args=context.args or []
            if len(args)>1 or (args and not re.fullmatch(r'[0-9]{1,4}',args[0])):
                raise ValueError('invalid_page')
            page=int(args[0]) if args else 1
            report=await asyncio.to_thread(self.handlers.orders.supplier_pending,user.id,self.settings.admin_ids,page=page)
            text='Pedidos pendientes de proveedor | pagina '+str(page)+'\nConsulta de solo lectura; no autoriza compras ni pagos.'
            if not self.service or not self.options.purchase:
                text+='\nCompra automatica: DESACTIVADA.'
            if not self.worker or not self.worker.manual_supplier_topup or not self.options.delivery:
                text+='\nAvisos automaticos de recarga: DESACTIVADOS; esta consulta no los activa.'
            if not report['schema_ready']:
                text+='\nEsquema de pedidos pendiente de revision; no se aplico ninguna migracion.'
            elif not report['rows']:
                text+='\nSin pedidos pendientes en esta pagina.'
            if not report['waits_ready']:
                text+='\nEspera/avisos de recarga: extension pendiente; no se instalo automaticamente.'
            for row in report['rows']:
                provider={'bite_store':'Bite Store','canboso':'Canboso'}.get(row['provider_id'],'Proveedor no autorizado')
                with localcontext() as precision:
                    precision.prec=40
                    cost=Decimal(row['unit_cost'])*row['quantity']
                    missing=max(Decimal(0),cost-Decimal(row['balance_amount'])) if row['balance_amount'] is not None else None
                name=' '.join(row['product_name'].split())[:70]
                text+='\n\n#'+row['attempt_id']+' | '+provider+'\nProducto: '+name+' | Cantidad: '+str(row['quantity'])
                text+='\nOrigen: '+row['source']+' | Metodo: '+row['method']
                text+='\nEstado: '+(row['wait_state'] or row['state'])+' | Entrega: '+row['delivery_state']
                text+='\nCoste aceptado: '+format(cost,'f')+' '+row['currency']
                text+='\nSaldo observado: '+(row['balance_amount']+' '+row['balance_currency'] if missing is not None else 'NO VERIFICADO')
                text+='\nFaltante observado: '+(format(missing,'f')+' '+row['currency'] if missing is not None else 'NO CALCULABLE')
                if row['observed_at'] is not None:
                    text+='\nLectura de saldo (epoch): '+str(row['observed_at'])+'; no es una consulta actual al proveedor.'
                if row['reason']:
                    text+='\nMotivo: '+row['reason']
                text+='\nAviso privado: '+(row['notice_state'] or 'sin registro')
                if row['wait_state'] in ('awaiting_supplier_topup','recheck_requested') and row['state']=='queued':
                    text+='\nRecomprobar (requiere autorizacion operativa): /resumeorder '+row['attempt_id']
                if row['provider_id']=='canboso':
                    text+='\nCompra Canboso bloqueada: contrato pendiente.'
            if report['more'] and page<1000:
                text+='\n\nSiguiente pagina: /supplierorders '+str(page+1)
        except PermissionError:
            text='Acceso reservado a administradores autorizados.'
        except ValueError:
            text='Uso: /supplierorders [pagina 1-1000]'
        except Exception:
            logging.getLogger(__name__).warning('supplier_orders_read_unavailable')
            text='Consulta no disponible. No se modifico ningun pedido.'
        await message.reply_text(text,parse_mode=None)

    async def resume_command(self,update,context):
        from .security import require_admin
        message=update.effective_message
        try:
            user=update.effective_user
            require_admin(user.id,self.settings.admin_ids)
            if (user.is_bot or message.chat.type!='private' or message.chat.id!=user.id or message.forward_origin is not None):
                raise PermissionError('private_admin_required')
            reference=context.args[0] if len(context.args)==1 else ''
            if not re.fullmatch(r'[a-f0-9]{32}',reference):
                raise ValueError('invalid_reference')
            if (not self.service or not isinstance(self.worker,StarsOrderWorker) or self.worker.stars is not self.service
                    or not self.worker.manual_supplier_topup or not self.service.options.purchase or not self.service.options.delivery):
                raise FinancialOperationsDisabled('supplier_resume_disabled')
            self.service.authorize('purchase')
            changed=await asyncio.to_thread(self.worker.orders.request_supplier_resume,user.id,self.settings.admin_ids,reference)
            self.service.wake.set()
            text=('Revision solicitada.' if changed else 'La revision ya estaba solicitada.')
            text+=' Se comprobara de nuevo saldo, precio y stock. No se cobrara otra vez al cliente.'
        except (PermissionError,ValueError,FinancialOperationsDisabled):
            text='No se puede reanudar: acceso no autorizado, pedido cerrado o compra que requiere revision.'
        except Exception:
            logging.getLogger(__name__).warning('supplier_resume_unavailable')
            text='No se pudo confirmar la solicitud. Conserva la referencia para revision.'
        await message.reply_text(text)
