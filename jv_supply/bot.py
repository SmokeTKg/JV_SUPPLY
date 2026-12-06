"""Enrutamiento Telegram: chat privado, autorización y consultas asíncronas."""

import asyncio
import logging
import re
import os
import hashlib
import httpx
from itertools import count
from decimal import localcontext
from dataclasses import dataclass, replace

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, LinkPreviewOptions, Update
from telegram.error import BadRequest, TelegramError
from telegram.ext import Application, CallbackQueryHandler, CommandHandler, ContextTypes, MessageHandler, filters

from .admin import AdminService
from .security import require_admin
from .catalog import Product
from .config import Settings
from .catalog_service import CatalogService
from .catalog_ui import CatalogScreen, CatalogView
from .catalog_delivery import show_catalog, show_text, reply_screen
from .catalog_media import CatalogImages
from .catalog_assets import LocalCatalogAssets
from .extraction.storage import ExtractionStore
from .extraction.documents import account_scope
from .extraction.sync import SnapshotCatalogProvider
from .db.database import Database,SchemaCompatibilityError
from .providers.base import ProviderError, ProviderRegistry
from .providers.canboso import CanbosoProvider
from .providers.bite_store import BiteStoreProvider
from .providers.persistent_cache import PersistentCatalogProvider, PublicCatalogCache
from .providers.live_catalog import LiveSnapshotCatalogProvider
from .providers.rate_limit import FreshProducts
from .restock import RestockService
from .restock_store import RestockStore
from .notifications_store import NotificationStore
from .notifications_delivery import NotificationDispatcher
from .orders import OrderRepository, STATUS_LABELS
from .telegram_ui import HELP, INFO, WELCOME, admin_menu, back_menu, main_menu, welcome_html
from .users import UserRepository
from .wallet import WalletRepository
from .wallet_ui import WalletView
from .payments import PaymentAttempts
from .payment_ui import demo_result, checkout_card
from .purchase_preview import quote
from .account_ui import AccountView
from .preferences import UserPreferences
from .store_ui import StoreView
from .i18n import tr
from .notice_ui import notice_route, from_notice
from .purchase_conversation import (PurchaseConversations, confirmed_maximum, parse_quantity,
                                    quantity_card, stage_screen, stopped_screen)


logger = logging.getLogger(__name__)


async def answer_callback(query, text=None):
    try:
        if text is None:
            await query.answer()
        else:
            await query.answer(text)
    except BadRequest as error:
        reason = str(error).casefold()
        if "query is too old" in reason or "query id is invalid" in reason:
            logger.debug("Confirmación de botón caducada; sin mensajes adicionales")
            return False
        raise
    return True


@dataclass
class StoredRestockProduct:
    provider_id: str
    product: Product

    async def products(self) -> tuple:
        return (self.product,)


class BotHandlers:
    def __init__(self, settings: Settings, database: Database, registry: ProviderRegistry | None = None, *, historical_payments=False, commercial_checkout=False) -> None:
        # El recorrido publico Wallet/BEP20 es una vista DEMO sin cobros.
        # Solo pruebas aisladas pueden inyectar el puerto financiero existente.
        self.commercial_checkout = commercial_checkout is True
        self.stars_telegram = None
        if historical_payments:
            from pathlib import Path
            from tempfile import gettempdir
            if not database.path.resolve().is_relative_to(Path(gettempdir()).resolve()):
                raise ValueError('El arnés histórico solo admite SQLite temporal.')
        self._historical_payments = historical_payments is True
        self.settings = settings
        self.database = database
        self.users = UserRepository(database)
        settings.validate_wallet()
        self.wallet = WalletRepository(database, settings.admin_ids)
        self.payment_attempts = PaymentAttempts(database)
        from .bep20 import Bep20Deposits
        self.bep20 = Bep20Deposits(self.payment_attempts,self.wallet,confirmations=settings.bep20_min_confirmations,
                                   shared_recipient=settings.bep20_receive_address)
        from .bep20_qr import Bep20QrReader
        self.bep20_qr = Bep20QrReader(settings.bep20_qr_image_path)
        self.wallet_payments = None  # Solo se inyecta el arnés financiero temporal.
        self.checkout_fees = None  # Cotizacion/costes explicitos del mismo arnes.
        self.bep20_estimates = None  # Cliente GET exclusivo; se registra en build_application.
        self.manual_binance = None  # Instalacion y activacion explicitas; nunca compra proveedores.
        self.personal_pay = self.personal_amounts = self.personal_amount_monitor = self.personal_checkout = None
        if self._historical_payments:
            from .personal_reconciliation import PersonalPayReconciler, PersonalPayCheckoutCoordinator
            from .personal_amounts import PersonalAmountReservations, PersonalAmountMonitor
            self.personal_pay = PersonalPayReconciler(self.payment_attempts, read_enabled=settings.binance_personal_read_enabled and not settings.binance_checkout_preview)
            self.personal_amounts = PersonalAmountReservations(self.payment_attempts)
            self.personal_amount_monitor = PersonalAmountMonitor(self.personal_amounts,
                read_enabled=settings.binance_personal_read_enabled and not settings.binance_checkout_preview,
                reminder_sender=self._personal_amount_reminder if settings.binance_unique_reminders_enabled and not settings.binance_checkout_preview else None)
            self.personal_checkout = PersonalPayCheckoutCoordinator(self.personal_amounts, self.personal_amount_monitor)
        self._binance_preview_sequence = count(1)
        self.wallet_view = WalletView(self.wallet, settings, payments=self.payment_attempts, deposits=self.bep20)
        self.orders = OrderRepository(database)
        self.admin = AdminService(database, settings.admin_ids)
        self.catalog = CatalogView(CatalogService(registry or ProviderRegistry(()), database, settings.global_markup))
        self.preferences = UserPreferences(database)
        self.storefront = StoreView(self.catalog.service, self.preferences)
        self.account = AccountView(self.users, self.wallet, self.orders, self.wallet_view)
        self.purchases = PurchaseConversations()
        local_mode = settings.catalog_source == "snapshot" or (settings.catalog_source == "auto" and (settings.extraction_path / "piggyai.sqlite3").is_file())
        self.catalog_images = CatalogImages(local_assets=LocalCatalogAssets(settings.extraction_path, settings.canboso_api_key), allow_remote=not local_mode)
        self.restock = RestockService(settings, RestockStore(database, "canboso", account_scope(settings.canboso_api_key)),
                                      None, self.catalog.service)
        self.notifications = NotificationStore(self.restock.store, settings)
        self.restocks = {"canboso": self.restock}
        self.notification_stores = {"canboso": self.notifications}

    async def _register(self, update: Update) -> bool:
        if not update.effective_user or not update.effective_chat:
            return False
        if update.effective_chat.type != "private":
            return False
        user = update.effective_user
        if getattr(update.effective_chat, "id", user.id) != user.id:
            return False
        message = getattr(update, "effective_message", None)
        text = getattr(message, "text", None)
        if not getattr(update, "callback_query", None) and isinstance(text, str) and text.startswith("/"):
            self.purchases.clear((user.id, getattr(update.effective_chat, "id", user.id)))
            self.wallet_view.clear((user.id, getattr(update.effective_chat, "id", user.id)))
        await asyncio.to_thread(self.users.register, user.id, user.first_name, user.username)
        return True

    async def start(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if await self._register(update) and update.effective_message:
            self.purchases.clear(self._purchase_owner(update))
            self.wallet_view.clear(self._purchase_owner(update))
            user_id = update.effective_user.id
            language = await asyncio.to_thread(self.preferences.language, user_id)
            await asyncio.to_thread(self.notifications.register_start, user_id,
                                    getattr(update.effective_chat, "id", user_id))
            args = getattr(context, "args", None)
            if args and re.fullmatch(r"restock_[a-f0-9]{24}", args[0]):
                screen, session = await self._prepare_purchase(self._purchase_owner(update),
                    f"notice:show:{args[0][8:]}", update.effective_message, language)
                try:
                    anchor = await reply_screen(update.effective_message, screen, remove_reply_keyboard=True)
                except Exception:
                    if session is not None and self.purchases.get(session.owner) is session:
                        self.purchases.clear(session.owner)
                    raise
                if session is not None:
                    self.purchases.update(session, anchor=anchor, stage="quantity")
                return
            await update.effective_message.reply_text(welcome_html(language), reply_markup=main_menu(language), parse_mode="HTML")

    async def _navigation_screen(self, data: str, user_id: int, language: str) -> CatalogScreen:
        """Pantallas compartidas por comandos y botones, sin simular callbacks."""
        if data in ("menu:balance", "menu:topup") or data.startswith("wallet:"):
            return await self.wallet_view.render(data, user_id, language)
        if data == "menu:shop" or data.startswith("shop:"):
            return await self.storefront.render(data, user_id, language)
        if data in ("menu:account", "menu:orders", "menu:balance") or data.startswith("orders:"):
            return await self.account.render(data, user_id, language)
        if data == "menu:language" or data.startswith("lang:"):
            if data in ("lang:es", "lang:en"):
                language = data[5:]
                await asyncio.to_thread(self.preferences.set_language, user_id, language)
            text = tr(language,"Idioma guardado." if data in ("lang:es","lang:en") else "Elige tu idioma.")
            markup = InlineKeyboardMarkup([[InlineKeyboardButton("Español", callback_data="lang:es"),
                                            InlineKeyboardButton("English", callback_data="lang:en")],
                                           [InlineKeyboardButton(tr(language,"Volver al menú principal"), callback_data="menu:home")]])
            return CatalogScreen(text, markup)
        raise ValueError("Pantalla de navegación no reconocida.")

    async def _open_command(self, update: Update, command: str, data: str) -> None:
        message, user, chat = update.effective_message, update.effective_user, update.effective_chat
        # Protege también llamadas directas al handler y el aviso de error, antes de consultar SQLite.
        if not message or not user or not chat or chat.type != "private" or getattr(chat, "id", user.id) != user.id:
            return
        language = "es"
        try:
            if not await self._register(update):
                return
            self.purchases.clear(self._purchase_owner(update))
            self.wallet_view.clear(self._purchase_owner(update))
            language = await asyncio.to_thread(self.preferences.language, user.id)
            screen = await self._navigation_screen(data, user.id, language)
            await message.reply_text(screen.text, reply_markup=screen.markup, parse_mode=None,
                                     link_preview_options=LinkPreviewOptions(is_disabled=True))
        except Exception as error:
            # No registra argumentos, IDs, texto privado, credenciales ni el mensaje de la excepción.
            logger.error("[COMANDOS] Error al ejecutar /%s | Tipo: %s", command, type(error).__name__)
            try:
                await message.reply_text(tr(language,"No pudimos atender tu solicitud. Inténtalo de nuevo con /start."),
                                         reply_markup=back_menu(language), parse_mode=None)
            except TelegramError as delivery_error:
                logger.warning("[COMANDOS] No se pudo entregar la respuesta de error | Tipo: %s", type(delivery_error).__name__)

    async def shop_command(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        session = self.purchases.get(self._purchase_owner(update))
        parts = session.card_route.split(":") if session else []
        route = "menu:shop"
        if len(parts) == 6 and parts[:2] == ["shop", "p"]:
            route = f"shop:l:{parts[3]}:{parts[4]}:{parts[5]}"
        elif len(parts) == 4 and parts[:2] == ["catalog", "show"]:
            route = f"shop:l:all:s:{parts[3]}"
        await self._open_command(update, "tienda", route)

    async def account_command(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        await self._open_command(update, "cuenta", "menu:account")

    async def balance_command(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        await self._open_command(update, "saldo", "menu:balance")

    async def orders_command(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        await self._open_command(update, "pedidos", "menu:orders")

    async def language_command(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        await self._open_command(update, "idioma", "menu:language")

    async def _operational_alerts(self, update: Update, enabled: bool) -> None:
        if not await self._register(update) or not update.effective_message:
            return
        registered = await asyncio.to_thread(self.notifications.set_enabled, update.effective_user.id, enabled)
        language = await asyncio.to_thread(self.preferences.language, update.effective_user.id)
        if not registered:
            text = "Primero envía /start para iniciar JV Supply."
        elif enabled:
            text = "Avisos reanudados. Recibirás reposiciones y productos nuevos. Usa /silenciar para detenerlos."
        else:
            text = "Avisos silenciados. Usa /reanudar para volver a recibir reposiciones y productos nuevos."
        await update.effective_message.reply_text(tr(language,text), parse_mode=None)

    async def silence(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        await self._operational_alerts(update, False)

    async def resume(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        await self._operational_alerts(update, True)

    async def _catalog_screen(self, data: str, language="es") -> CatalogScreen:
        data, notice = notice_route(data)
        finish = lambda screen: from_notice(screen, language) if notice else screen
        parts = data.split(":")
        if len(parts) >= 3 and parts[0] == "catalog" and parts[1] in ("show", "item", "details", "quantity", "summary", "payment"):
            try:
                items, _ = await self.catalog.service.items()
            except ProviderError:
                items = ()
            if not any(item.key == parts[2] for item in items):
                for provider_id, service in self.restocks.items():
                    product = await asyncio.to_thread(service.store.stored_product, parts[2])
                    if product is not None:
                        provider = StoredRestockProduct(provider_id, product)
                        view = CatalogView(CatalogService(ProviderRegistry((provider,)), self.database, self.settings.global_markup))
                        return finish(await view.render(data, language=language))
        return finish(await self.catalog.render(data, language=language))

    async def restock_status(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        user, chat = update.effective_user, update.effective_chat
        if (not user or not chat or chat.type!='private' or getattr(chat,'id',user.id)!=user.id
                or not update.effective_message):
            return
        language = await asyncio.to_thread(self.preferences.language, update.effective_user.id)
        try:
            require_admin(user.id,self.admin.admin_ids)
        except PermissionError:
            await update.effective_message.reply_text(tr(language,"Acceso reservado a administradores autorizados."))
            return
        sections = []
        for provider_id, service in self.restocks.items():
            prefix = tr(language,"Proveedor: {provider}", provider=provider_id) + "\n" if len(self.restocks) > 1 else ""
            sections.append(prefix + await service.status_text(language) + "\n\n" +
                            await asyncio.to_thread(self.notification_stores[provider_id].status_text, language))
        text = "\n\n".join(sections)
        await update.effective_message.reply_text(text, parse_mode=None)

    async def notifications_status(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        await self.restock_status(update, context)

    async def help(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if await self._register(update) and update.effective_message:
            language = await asyncio.to_thread(self.preferences.language, update.effective_user.id)
            await update.effective_message.reply_text(tr(language,HELP), reply_markup=back_menu(language))

    async def administration(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not await self._register(update) or not update.effective_message:
            return
        language = await asyncio.to_thread(self.preferences.language, update.effective_user.id)
        try:
            text = await asyncio.to_thread(self.admin.overview, update.effective_user.id, language)
        except PermissionError:
            await update.effective_message.reply_text(tr(language,"Acceso reservado a administradores autorizados."))
            return
        await update.effective_message.reply_text(text, reply_markup=admin_menu(language))

    async def callback(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        query = update.callback_query
        if query is None:
            return
        if not await self._register(update):
            await answer_callback(query)
            return
        language = await asyncio.to_thread(self.preferences.language, update.effective_user.id)
        data = query.data if isinstance(query.data, str) else ""
        if data.startswith('manual:'):
            await self._manual_callback(update,context,data)
            return
        if data.startswith("demo:"):
            self.wallet_view.clear(self._purchase_owner(update))
            await self._purchase_callback(update, data, language)
            return
        if query.data == "catalog:buy_disabled":
            await answer_callback(query,tr(language,"Las compras y los pagos todavía están desactivados."))
            return
        if not await answer_callback(query):
            return
        if data == "menu:topup" or data.startswith("topup:"):
            owner = self._purchase_owner(update)
            self.purchases.clear(owner)
            screen = await self.wallet_view.action(data, owner, query.message, language)
            anchor = await show_catalog(query, screen, self.catalog_images)
            self.wallet_view.bind(owner, anchor)
            return
        card_route = self._purchase_entry(data)
        if card_route is not None:
            await self._begin_purchase(update, card_route, language)
            return
        owner = self._purchase_owner(update)
        self.purchases.clear(owner)
        self.wallet_view.clear(owner)
        markup = back_menu(language)
        if data == "menu:notifications" or data.startswith("notify:"):
            text = "Este menú ya no está disponible. Usa /silenciar para detener los avisos o /reanudar para volver a recibirlos."
        elif (data in ("menu:shop", "menu:account", "menu:orders", "menu:balance", "menu:language")
              or data.startswith(("shop:", "orders:", "lang:", "wallet:"))):
            screen = await self._navigation_screen(data, update.effective_user.id, language)
            await show_catalog(query, screen, self.catalog_images)
            return
        elif data == "menu:products" or data.startswith(("catalog:list:", "catalog:refresh:")):
            page = data.rsplit(":",1)[-1] if data.startswith("catalog:") else "0"
            await show_catalog(query, await self.storefront.render(f"shop:l:all:s:{page}", update.effective_user.id, language), self.catalog_images)
            return
        elif data.startswith(("catalog:", "notice:")):
            await show_catalog(query, await self._catalog_screen(data, language), self.catalog_images)
            return
        elif data.startswith("admin:"):
            try:
                text = await asyncio.to_thread(self.admin.section, update.effective_user.id, data[6:], language)
                markup = admin_menu(language)
            except PermissionError:
                text = "Acceso reservado a administradores autorizados."
            except ValueError:
                text = "Esta opción no está disponible. Vuelve al menú principal."
        elif data == "menu:home":
            text, markup = tr(language,WELCOME), main_menu(language)
            await show_text(query, text, markup, html_text=welcome_html(language))
            return
        else:
            text = await self._page(data, update, language)
        await show_text(query, tr(language,text), markup)

    @staticmethod
    def _purchase_owner(update):
        user, chat = update.effective_user, update.effective_chat
        if not user or not chat or chat.type != "private" or getattr(chat, "id", user.id) != user.id:
            return None
        return user.id, getattr(chat, "id", user.id)

    @staticmethod
    def _purchase_entry(data):
        # Se conservan los callbacks publicados y los IDs compuestos del catálogo.
        if re.fullmatch(r"catalog:(?:show|item):[a-f0-9]{24}", data):
            return "notice:show:" + data.split(":")[2]
        parts = data.split(":")
        # Seleccionar un producto inicia la entrada de cantidad en un solo clic.
        if (len(parts) == 6 and parts[:2] == ["shop", "p"]
                or len(parts) in (3, 4) and parts[0] == "catalog" and parts[1] in ("show", "item")
                or len(parts) == 3 and parts[:2] == ["notice", "show"]):
            return data.replace("catalog:item:", "catalog:show:", 1)
        if len(parts) == 4 and parts[0] == "notice" and parts[1] in ("quantity", "summary", "payment"):
            return f"notice:show:{parts[2]}"
        if len(parts) in (4, 5) and parts[0] == "catalog" and parts[1] in ("quantity", "summary", "payment"):
            return f"catalog:show:{parts[2]}" + (":"+parts[3] if len(parts) == 5 else "")
        if len(parts) == 7 and parts[0] == "shop" and parts[1] in ("q", "r", "pay"):
            return f"shop:p:{parts[2]}:{parts[3]}:{parts[4]}:{parts[5]}"
        return None

    async def _purchase_item(self, key):
        try:
            items, _ = await self.catalog.service.items()
        except ProviderError:
            return None
        return next((item for item in items if item.key == key), None)

    async def _begin_purchase(self, update, route, language):
        owner = self._purchase_owner(update)
        if owner is None:
            return
        self.wallet_view.clear(owner)
        source = update.callback_query.message
        previous = self.purchases.get(owner)
        source_id = getattr(source, "message_id", None)
        if (previous is not None and type(source_id) is int and previous.origin_message_id == source_id
                and previous.card_route == route and previous.stage != "closed"):
            return
        screen, session = await self._prepare_purchase(owner, route, source, language)
        try:
            anchor = await reply_screen(source, screen, remove_reply_keyboard=True)
        except Exception:
            if session is not None and self.purchases.get(owner) is session:
                self.purchases.clear(owner)
            raise
        if session is not None:
            self.purchases.update(session, anchor=anchor, stage="quantity")

    async def _prepare_purchase(self, owner, route, anchor, language):
        screen = (await self.storefront.render(route, owner[0], language) if route.startswith("shop:")
                  else await self._catalog_screen(route, language))
        key = route.split(":")[2]
        item = await self._purchase_item(key)
        if item is None or not confirmed_maximum(item.product) or screen.position is None:
            self.purchases.clear(owner)
        session = None
        # Una ficha histórica sigue siendo consultable, pero no acepta cantidades.
        if item is not None and screen.position is not None:
            if confirmed_maximum(item.product):
                session = self.purchases.open(owner, item, route, anchor)
            screen = quantity_card(screen, item, session, language)
        return replace(screen, markup=InlineKeyboardMarkup([])), session

    async def _checkout_screen(self, session, attempt, language, **options):
        if session.selected_method == 'binance_external' and self.settings.binance_external_enabled:
            from .payment_ui import binance_external_card
            return binance_external_card(session, self.settings.binance_pay_id)
        if session.selected_method=='binance_pay' and not self._historical_payments and self.manual_binance is not None:
            from .payment_ui import manual_binance_card
            return manual_binance_card(await asyncio.to_thread(self.manual_binance.detail,session.owner[0],session.attempt_id))
        if not self._historical_payments and session.selected_method == 'wallet':
            from .payment_ui import wallet_checkout_card
            funds=await asyncio.to_thread(self.wallet.purchase_funds,session.owner[0],session.quoted_total)
            progress=await asyncio.to_thread(self.orders.checkout_status,session.owner[0],attempt.id) if attempt else None
            return wallet_checkout_card(session,funds,language,attempt=attempt,progress=progress)
        if session.binance_preview is not None:
            state = None
            if session.attempt_id is not None:
                projection = await asyncio.to_thread(self.personal_amounts.status, session.owner[0], session.attempt_id)
                state = projection['state'] if projection else None
            return checkout_card(session, None, language, demo_preview=session.binance_preview, persistent_state=state, **options)
        reservation = None
        if self._historical_payments and self.settings.binance_unique_amount_enabled and session.selected_method == 'binance_pay' and attempt is not None:
            reservation = await asyncio.to_thread(self.personal_amounts.get, session.owner[0], attempt.id)
        screen = checkout_card(session, attempt, language, unique_amount=reservation, **options)
        if not self._historical_payments and attempt is not None and session.selected_method == 'usdt_bep20':
            from datetime import datetime, UTC
            details = '\n'+tr(language,'Pedido: #{id}',id=attempt.id)
            details += '\n'+tr(language,'Vence: {time}',time=datetime.fromtimestamp(attempt.expires_at,UTC).strftime('%Y-%m-%d %H:%M UTC'))
            from .payment_ui import shared_receive_notice
            deposit = await asyncio.to_thread(self.bep20.get,session.owner[0],attempt.id)
            port=self._checkout_port()
            estimate=await self._bep20_estimate(session,attempt) if port is None else None
            if port is not None:
                request=await asyncio.to_thread(port.nowpayments.request,session.owner[0],attempt.id)
                if request and request['state'] in ('created','reconciled'):
                    deposit={'attempt_id':attempt.id,'user_id':attempt.user_id,'source':'simulation',
                        'address_mode':'processor','recipient':request['recipient'],'amount_units':request['amount_units']}
            details += shared_receive_notice(deposit,language)
            screen = replace(screen,text=screen.text+details)
            progress=await asyncio.to_thread(self.orders.checkout_status,session.owner[0],attempt.id)
            if self.commercial_checkout or port is not None:
                from .payment_ui import checkout_controls,checkout_state_text,CHECKOUT_STATES
                from .bep20_qr import _persisted_usdt_amount
                address=deposit.get('recipient') if deposit else None
                amount=_persisted_usdt_amount(attempt,deposit)
                old=tr(language,'Estado: {state}',state=tr(language,CHECKOUT_STATES.get(attempt.status,CHECKOUT_STATES['failed'])))
                screen=replace(screen,text=screen.text.replace(old,checkout_state_text(progress,language)),
                    markup=checkout_controls(session,attempt,language,address=address,amount=amount,can_check=port is not None))
            if self.commercial_checkout or port is not None or estimate is not None or self.settings.bep20_qr_image_path is not None or (deposit and deposit.get('address_mode')=='shared'):
                from .bep20_qr import prepare_qr_screen, QrCheck
                check=(await asyncio.to_thread(self.bep20_qr.check,
                        deposit.get('recipient') if deposit else None,self.settings.bep20_receive_address)
                       if attempt.status in ('pending','verifying') else QrCheck(None,''))
                screen=prepare_qr_screen(screen,session,attempt,deposit,check,language,
                    progress=progress if self.commercial_checkout or port is not None else None,estimate=estimate)
        return screen

    async def _bep20_estimate(self,session,attempt):
        """Solo orientacion GET de ESTA consulta; sin efectos financieros/SQLite."""
        from datetime import datetime,UTC
        from .nowpayments import NowPaymentsError,ReadOnlyNowPayments
        from .wallet import FinancialOperationsDisabled
        if self.bep20_estimates is None or attempt.status not in ('pending','verifying'):
            return None
        if not isinstance(self.bep20_estimates,ReadOnlyNowPayments) or self.bep20_estimates.quotes_only is not True:
            return {'status':'not_configured'}
        if (attempt.method!='usdt_bep20' or attempt.user_id!=session.owner[0] or attempt.id!=session.attempt_id
                or attempt.amount!=session.quoted_total or attempt.amount.currency!='USD'):
            return {'status':'context_changed'}

        async def current_price():
            try:
                item=await self._purchase_item(session.product_key)
            except ProviderError:
                return 'price_unverified'
            if item is None:
                return 'price_unverified'
            if ((item.provider_id,item.product.external_id)!=(session.provider_id,session.original_id)
                    or item.sale_price!=session.quoted_item.sale_price):
                return 'price_changed'
            if (confirmed_maximum(item.product) or 0)<session.quantity:
                return 'stock_unverified'
            return None

        problem=await current_price()
        if problem:
            return {'status':problem}
        cache=session.usdt_estimate
        now=self.purchases.clock()
        context=(attempt.id,attempt.user_id,attempt.amount,session.product_key,session.quantity)
        if cache.get('context')==context:
            if now<cache.get('until',0):
                return cache
            if cache.get('status') in ('ready','below_minimum'):
                return {'status':'expired'}
        start=now
        try:
            async def read():
                minimum=await self.bep20_estimates.minimum()
                amount=await self.bep20_estimates.estimate(attempt.amount.amount)
                return minimum,amount
            minimum,amount=await asyncio.wait_for(read(),12)
            result={'status':'ready' if amount>minimum else 'below_minimum','amount':amount,'minimum':minimum,
                'until':min(start+60,session.expires_at),'queried_at':datetime.now(UTC).strftime('%H:%M:%S')}
        except NowPaymentsError as error:
            status=('rate_limited' if error.code=='rate_limited' else 'not_configured'
                if error.code=='missing_or_invalid_api_key' else 'unavailable')
            result={'status':status,'until':self.purchases.clock()+max(30,error.retry_after or 0)}
        except (TimeoutError,OSError,FinancialOperationsDisabled):
            result={'status':'unavailable','until':self.purchases.clock()+30}
        if self.purchases.get(session.owner) is not session:
            return {'status':'expired'}
        problem=await current_price()  # No publicar un total obsoleto tras esperar HTTP.
        if problem:
            return {'status':problem}
        cache.clear()
        cache.update(result,context=context)
        return cache if self.purchases.clock()<cache['until'] else {'status':'expired'}

    def _checkout_port(self):
        from .checkout_integration import CheckoutIntegration
        if not isinstance(self.wallet_payments,CheckoutIntegration):
            return None
        self.wallet_payments._authorize()  # Scope temporal/transportes falsos; no modo live.
        return self.wallet_payments

    async def _checked_checkout(self,session,language):
        port=self._checkout_port()
        if port is not None and session.selected_method=='usdt_bep20':
            await port.check(session.owner[0],session.attempt_id)
        attempt=await asyncio.to_thread(self.payment_attempts.get,session.owner[0],session.attempt_id)
        if attempt is None:
            return None,None
        if port is not None and attempt.status=='paid':
            await port.dispatch_paid(session.owner[0],attempt.id)
        if attempt.status not in ('pending','verifying'):
            session=self.purchases.update(session,stage='closed')
        return session,await self._checkout_screen(session,attempt,language) if session else None

    async def _quote_binance_external(self, total):
        """USD a USDT usando el bid público USDT/USD de Kraken.

        Es un precio comercial fijado al entrar en la pantalla, NO prueba de pago.
        No realiza un cobro ni asume paridad 1:1.
        """
        from decimal import Decimal, ROUND_CEILING, InvalidOperation
        from email.utils import parsedate_to_datetime
        import time
        if total is None or total.currency != 'USD' or total.amount <= 0:
            raise ValueError('Precio USD no disponible.')
        async with httpx.AsyncClient(timeout=8, follow_redirects=False, trust_env=False) as client:
            response = await client.get('https://api.kraken.com/0/public/Ticker',params={'pair':'USDTUSD'})
        if response.status_code != 200 or len(response.content)>65536:
            raise ValueError('Cotización USD/USDT no disponible.')
        try:
            date = parsedate_to_datetime(response.headers['Date'])
            if date.tzinfo is None or abs(time.time()-date.timestamp())>90:
                raise ValueError('Cotización sin fecha válida.')
            payload=response.json()
            if not isinstance(payload,dict) or payload.get('error') != [] or not isinstance(payload.get('result'),dict) or len(payload['result']) != 1:
                raise ValueError('Mercado USDT/USD no disponible.')
            ticker=next(iter(payload['result'].values()))
            bid=Decimal(str(ticker['b'][0])); ask=Decimal(str(ticker['a'][0]))
            if not bid.is_finite() or not ask.is_finite() or not Decimal('0') < bid <= ask:
                raise ValueError('Tasa de cambio inválida.')
            with localcontext() as context:
                context.prec=50
                amount=(total.amount/bid).quantize(Decimal('0.01'),rounding=ROUND_CEILING)
            if amount<=0 or amount>Decimal('100000000'):
                raise ValueError('Importe fuera de rango.')
            return amount
        except (KeyError, IndexError, TypeError, AttributeError, InvalidOperation, OverflowError) as error:
            raise ValueError('No se pudo verificar la tasa USD/USDT.') from error

    async def _open_bep20_checkout(self, session, language):
        """Reutilizar el intento y la vista BEP20 desde cantidad o un menu antiguo."""
        if session.quoted_total.amount <= 0:
            return self.purchases.update(session, stage='closed'), demo_result(language)
        ttl = max(1, min(600, int(session.expires_at-self.purchases.clock())))
        port=self._checkout_port()
        if port is not None and callable(self.checkout_fees):
            attempt=await port.open_usdt(session.owner[0],session.quoted_total,session.quoted_item,session.quantity,
                'checkout:'+session.token,self.checkout_fees(),ttl=ttl)
        else:
            attempt = await asyncio.to_thread(self.bep20.open_checkout, session.owner[0], session.quoted_total,
                session.quoted_item, session.quantity, 'checkout:'+session.token, ttl=ttl)
        current = self.purchases.update(session, stage='checkout', attempt_id=attempt.id, selected_method='usdt_bep20')
        if current is None:
            return None, None
        terms = await asyncio.to_thread(self.payment_attempts.settlement_terms, current.owner[0], attempt.id)
        return current, await self._checkout_screen(current, attempt, language, terms=terms)

    async def _open_binance_preview(self, session, update, language):
        from .personal_amounts import personal_amount_preview
        try:
            attempt_id = None
            if self.personal_checkout.enabled:
                from .personal_amounts import PersonalAmountPreview
                attempt, reservation = await self.personal_checkout.open(session.owner[0], session.quoted_total,
                    session.quoted_item, session.quantity, 'checkout:'+session.token)
                attempt_id = attempt.id
                preview = PersonalAmountPreview(attempt.id, session.quoted_total, reservation.amount)
            else:
                preview = personal_amount_preview(session.quoted_total, session.token, next(self._binance_preview_sequence))
        except Exception:
            self.purchases.update(session, stage='payment')
            raise
        session = self.purchases.update(session, stage='checkout', selected_method='binance_pay', attempt_id=attempt_id,
                                        binance_preview=preview, expires_at=self.purchases.clock()+900)
        if session is None:
            return
        screen = await self._checkout_screen(session, None, language)
        anchor = await show_catalog(update.callback_query, screen, self.catalog_images)
        self.purchases.update(session, anchor=anchor)

    async def _receive_binance_preview_reference(self, session, text, context, language):
        # La referencia ficticia no se conserva ni sale hacia ningún verificador.
        value = text.strip() if isinstance(text, str) else ''
        valid = re.fullmatch(r'[A-Za-z0-9_-]{1,128}', value) is not None
        preview = replace(session.binance_preview, reference_submitted=True) if valid else session.binance_preview
        session = self.purchases.update(session, stage='checkout' if valid else 'awaiting_id', binance_preview=preview)
        if session is None:
            return
        screen = await self._checkout_screen(session, None, language, awaiting_id=not valid, input_error=not valid)
        await context.bot.edit_message_text(chat_id=session.owner[1], message_id=session.anchor.message_id,
            text=screen.html_text, reply_markup=screen.markup, parse_mode='HTML',
            link_preview_options=LinkPreviewOptions(is_disabled=True))

    async def _personal_amount_reminder(self, user_id, attempt_id, expires_at):
        attempt = await asyncio.to_thread(self.payment_attempts.get, user_id, attempt_id)
        if attempt is None or attempt.status != 'pending' or attempt.expires_at != expires_at:
            return False
        bot = getattr(self, '_personal_reminder_bot', None)
        if bot is None:
            return False
        language = await asyncio.to_thread(self.preferences.language, user_id)
        await bot.send_message(chat_id=user_id, text=tr(language,
            'Recordatorio: tu checkout de prueba vence pronto. DEMO — No envíes dinero.'))
        return True

    async def _purchase_callback(self, update, data, language):
        parts = data.split(":")
        if len(parts) != 3 or not re.fullmatch(r"[a-f0-9]{16}", parts[2]):
            await answer_callback(update.callback_query, tr(language, "La consulta ha caducado. Abre el producto de nuevo."))
            return
        session = self.purchases.callback(self._purchase_owner(update), parts[2], update.callback_query.message)
        if session is None:
            await answer_callback(update.callback_query, tr(language, "La consulta ha caducado. Abre el producto de nuevo."))
            return
        if parts[1]=='stars' and not self._historical_payments:
            await answer_callback(update.callback_query,'Este recorrido usa Wallet / USDT BEP20 en DEMO. Cobros desactivados.')
            return
        if parts[1]=='usdt' and (self.settings.binance_manual_enabled or self.settings.binance_external_enabled) and not self._historical_payments:
            await answer_callback(update.callback_query,'Abre el producto de nuevo para elegir el método vigente.')
            return
        if not self._historical_payments and parts[1] in ('binance','paymentid'):
            await answer_callback(update.callback_query, tr(language, 'Este método ya no está disponible.'))
            return
        if parts[1]=='copyaddress' and not self._historical_payments:
            if session.selected_method=='usdt_bep20' and session.attempt_id is not None and session.stage=='checkout':
                deposit=await asyncio.to_thread(self.bep20.get,session.owner[0],session.attempt_id)
                if deposit and deposit.get('address_mode')=='shared':
                    await answer_callback(update.callback_query,deposit['recipient'])
                    return
            await answer_callback(update.callback_query,tr(language,'Esta opción no está disponible. Vuelve al menú principal.'))
            return
        if parts[1]=='copyamount' and not self._historical_payments:
            deposit=(await asyncio.to_thread(self.bep20.get,session.owner[0],session.attempt_id)
                if session.selected_method=='usdt_bep20' and session.attempt_id else None)
            from .bep20_qr import _persisted_usdt_amount
            attempt=await asyncio.to_thread(self.payment_attempts.get,session.owner[0],session.attempt_id) if deposit else None
            amount=_persisted_usdt_amount(attempt,deposit) if attempt else None
            await answer_callback(update.callback_query,amount+' USDT (DEMO)' if amount else 'Importe no verificado.')
            return
        if parts[1] == 'copyamount':
            if session.binance_preview is not None:
                await answer_callback(update.callback_query, session.binance_preview.display_amount+' USDT (DEMO)')
                return
            if session.selected_method == 'binance_pay' and session.attempt_id is not None:
                reservation = await asyncio.to_thread(self.personal_amounts.get, session.owner[0], session.attempt_id)
                if reservation is not None:
                    await answer_callback(update.callback_query, reservation.display_amount+' USDT')
            return
        if not await answer_callback(update.callback_query):
            return
        action = parts[1]
        if action in ('wallet','usdt','manual') and not self._historical_payments and session.quoted_total and session.quoted_total.currency!='USD':
            screen=stopped_screen(session,'No hay conversión verificable a USD para este producto. No se creó un cobro.',language)
            await show_catalog(update.callback_query,screen,self.catalog_images)
            return
        if session.binance_preview is not None and action in ('cancel', 'paymentid'):
            preview = session.binance_preview
            if action == 'cancel':
                if session.stage == 'closed':
                    return
                if session.attempt_id is not None and self.personal_checkout.enabled:
                    status = await self.personal_checkout.cancel(session.owner[0], session.attempt_id)
                    if status and status['state'] == 'VERIFIED':
                        screen = await self._checkout_screen(session, None, language)
                        await show_catalog(update.callback_query, screen, self.catalog_images)
                        return
                session = self.purchases.update(session, stage='closed', binance_preview=replace(preview, status='cancelled'))
            else:
                if session.stage != 'checkout' or preview.status != 'pending' or preview.reference_submitted:
                    return
                if session.attempt_id is not None and self.personal_checkout.enabled:
                    projection = await asyncio.to_thread(self.personal_amounts.status, session.owner[0], session.attempt_id)
                    if projection is None or projection['state'] in ('VERIFIED','EXPIRED','FAILED'):
                        screen = await self._checkout_screen(session, None, language)
                        await show_catalog(update.callback_query, screen, self.catalog_images)
                        return
                session = self.purchases.update(session, stage='awaiting_id')
            if session is not None:
                screen = await self._checkout_screen(session, None, language, awaiting_id=session.stage == 'awaiting_id')
                anchor = await show_catalog(update.callback_query, screen, self.catalog_images)
                self.purchases.update(session, anchor=anchor)
            return
        if action=='manual' and not self._historical_payments and self.settings.binance_external_enabled:
            if session.stage!='payment' or session.quoted_total is None or session.quantity is None:
                return
            claimed=self.purchases.update(session,stage='recording')
            if claimed is None:
                return
            try:
                item=await self._purchase_item(session.product_key)
                if (item is None or (item.provider_id,item.product.external_id)!=(session.provider_id,session.original_id)
                        or item.sale_price != session.quoted_item.sale_price
                        or (confirmed_maximum(item.product) or 0)<session.quantity):
                    raise ValueError('El producto, precio o stock cambiaron. Abre el producto de nuevo.')
                amount=await self._quote_binance_external(session.quoted_total)
                latest=await self._purchase_item(session.product_key)
                if (latest is None or (latest.provider_id,latest.product.external_id)!=(session.provider_id,session.original_id)
                        or latest.sale_price != item.sale_price
                        or (confirmed_maximum(latest.product) or 0)<session.quantity):
                    raise ValueError('El producto, precio o stock cambiaron durante la cotización.')
                session=self.purchases.update(claimed,stage='checkout',selected_method='binance_external',
                    binance_external_amount=amount)
                if session is None:
                    return
                screen=await self._checkout_screen(session,None,language)
            except (ValueError,OSError,TimeoutError,httpx.HTTPError,ArithmeticError):
                self.purchases.update(claimed,stage='payment')
                screen=CatalogScreen('No se pudo fijar el importe Binance Pay. No envíes fondos; vuelve a intentarlo.',InlineKeyboardMarkup([]))
        elif action=='manual' and not self._historical_payments:
            if not self.settings.binance_manual_enabled or session.stage!='payment' or session.quoted_total is None:
                return
            claimed=self.purchases.update(session,stage='recording')
            if claimed is None:
                return
            try:
                if self.manual_binance is None:
                    raise ValueError('Binance Pay no configurado.')
                item=await self._purchase_item(session.product_key)
                if (item is None or (item.provider_id,item.product.external_id)!=(session.provider_id,session.original_id)
                        or item.sale_price!=session.quoted_item.sale_price or (confirmed_maximum(item.product) or 0)<session.quantity):
                    raise ValueError('El producto, stock o precio cambió. Abre el producto de nuevo.')
                quote=await asyncio.wait_for(self.manual_binance.quote(session.quoted_total),12)
                current=await self._purchase_item(session.product_key)
                if (current is None or current.provider_id!=item.provider_id or current.product.external_id!=item.product.external_id
                        or current.sale_price!=item.sale_price or (confirmed_maximum(current.product) or 0)<session.quantity):
                    raise ValueError('El precio o stock cambió durante la cotización.')
                attempt=await asyncio.to_thread(self.manual_binance.open,session.owner[0],session.quoted_total,
                    item,session.quantity,'binance-manual:'+session.token,quote)
                session=self.purchases.update(claimed,stage='checkout',selected_method='binance_pay',attempt_id=attempt.id)
                if session is None:
                    return
                screen=await self._checkout_screen(session,attempt,language)
            except (ValueError,OSError,TimeoutError,httpx.HTTPError,SchemaCompatibilityError):
                self.purchases.update(claimed,stage='payment')
                screen=CatalogScreen('Binance Pay no disponible. Verifica el ID configurado, la habilitación del flujo y la cotización. No envíes fondos.',InlineKeyboardMarkup([]))
        elif action == 'status' and not self._historical_payments:
            if session.selected_method not in ('wallet','usdt_bep20') or session.attempt_id is None or session.stage not in ('checkout','awaiting_id','closed'):
                return
            session,screen=await self._checked_checkout(session,language)
            if screen is None:
                return
        elif action=='txid' and not self._historical_payments:
            if session.selected_method!='usdt_bep20' or session.attempt_id is None or session.stage!='checkout':
                return
            if self._checkout_port() is None:
                return
            session=self.purchases.update(session,stage='awaiting_id')
            screen=await self._checkout_screen(session,await asyncio.to_thread(self.payment_attempts.get,session.owner[0],session.attempt_id),language)
        elif action == "cancel":
            if session.stage in ('closed','cancelling'):
                return
            if session.attempt_id is None:
                self.purchases.clear(session.owner)
                screen = stopped_screen(session, "Consulta cancelada.", language)
            else:
                claimed = self.purchases.update(session, stage='cancelling')
                if claimed is None:
                    return
                try:
                    attempt = await asyncio.to_thread(self.payment_attempts.cancel, session.owner[0], session.attempt_id)
                except Exception:
                    self.purchases.update(claimed, stage=session.stage)
                    raise
                session = self.purchases.update(claimed, stage='closed')
                if session is None:
                    return
                screen = await self._checkout_screen(session, attempt, language)
        elif action == 'paymentid':
            if session.stage != 'checkout' or session.selected_method != 'binance_pay' or session.attempt_id is None:
                return
            attempt = await asyncio.to_thread(self.payment_attempts.get, session.owner[0], session.attempt_id)
            if attempt is None:
                return
            if attempt.status == 'verifying':
                return  # Un ID ya recibido no abre otra captura ni bloquea Cancelar.
            session = self.purchases.update(session, stage='awaiting_id' if attempt.status == 'pending' else 'closed')
            if session is None:
                return
            screen = await self._checkout_screen(session, attempt, language, awaiting_id=session.stage == 'awaiting_id')
        elif action == 'usdt' and not self._historical_payments:
            if session.quantity is None or session.stage != 'payment' or session.quoted_total is None:
                return
            claimed = self.purchases.update(session, stage='recording')
            if claimed is None:
                return
            try:
                session, screen = await self._open_bep20_checkout(claimed, language)
                if session is None:
                    return
            except Exception:
                self.purchases.update(claimed, stage='payment')
                raise
        elif action == 'walletpay' and not self._historical_payments:
            if session.selected_method != 'wallet' or session.stage != 'checkout':
                return
            if self.wallet_payments is None or (self.commercial_checkout and self._checkout_port() is None):
                screen=await self._checkout_screen(session,await asyncio.to_thread(self.payment_attempts.get,session.owner[0],session.attempt_id),language)
            else:
                claimed = self.purchases.update(session,stage='recording')
                if claimed is None:
                    return
                try:
                    item = await self._purchase_item(session.product_key)
                    if item is None or item.provider_id!=session.provider_id or item.product.external_id!=session.original_id:
                        raise ValueError('Producto no disponible.')
                    if ((confirmed_maximum(item.product) or 0) < session.quantity
                            or item.sale_price != session.quoted_item.sale_price):
                        raise ValueError('El stock o el precio cambiaron. Abre el producto de nuevo.')
                    attempt = await asyncio.to_thread(self.wallet_payments.open,session.owner[0],session.quoted_total,item,session.quantity,'checkout:wallet:'+session.token)
                    if attempt.id!=session.attempt_id:
                        raise ValueError('El intento no coincide con la confirmación.')
                    result = await self.wallet_payments.pay(session.owner[0],attempt.id)
                    if result is None:
                        raise ValueError('No hay autorización de pago verificable.')
                    session = self.purchases.update(claimed,stage='closed' if result.status=='paid' else 'checkout',attempt_id=attempt.id)
                    if session is None:
                        return
                    if result.status=='paid':
                        port=self._checkout_port()
                        if port is not None:
                            await port.dispatch_paid(session.owner[0],attempt.id)
                            screen=await self._checkout_screen(session,result,language)
                        else:
                            screen = CatalogScreen(tr(language,'Pago Wallet verificado en simulación. Compra real desactivada.'),InlineKeyboardMarkup([]))
                    else:
                        screen = await self._checkout_screen(session,result,language)
                except Exception:
                    self.purchases.update(claimed,stage='checkout')
                    raise
        elif action == 'wallet' and not self._historical_payments:
            if session.quantity is None or session.stage != 'payment' or session.quoted_total is None:
                return
            claimed=self.purchases.update(session,stage='recording')
            if claimed is None:
                return
            try:
                attempt=await asyncio.to_thread(self.payment_attempts.create_checkout,session.owner[0],'wallet',session.quoted_total,
                    session.quoted_item,session.quantity,'checkout:wallet:'+session.token)
            except Exception:
                self.purchases.update(claimed,stage='payment')
                raise
            session = self.purchases.update(claimed, stage='checkout', selected_method='wallet',attempt_id=attempt.id)
            if session is None:
                return
            screen = await self._checkout_screen(session,attempt,language)
        elif action in ("binance", "usdt") and self._historical_payments:
            if session.quantity is None or session.stage != "payment" or session.quoted_total is None:
                return
            # Reclamar antes de esperar SQLite evita carreras entre dos callbacks.
            claimed = self.purchases.update(session, stage="recording")
            if claimed is None:
                return
            method = "binance_pay" if action == "binance" else "usdt_bep20"
            if method == 'binance_pay' and self.settings.binance_checkout_preview:
                await self._open_binance_preview(claimed, update, language)
                return
            try:
                ttl = max(1, min(600, int(session.expires_at-self.purchases.clock())))
                if session.quoted_total.amount > 0:
                    if method == 'binance_pay' and self.settings.binance_unique_amount_enabled:
                        from .personal_amounts import account_scope
                        if session.quoted_total.currency != 'USD':
                            raise ValueError('No hay cotización USDT para esta moneda.')
                        with localcontext() as context:
                            context.prec = 60
                            base_usdt = session.quoted_total.amount * self.settings.binance_demo_usdt_per_usd
                        uid = os.getenv('BINANCE_PERSONAL_ACCOUNT_UID', '').strip()
                        scope = account_scope(uid) if uid else hashlib.sha256(b'jv-supply-offline-demo').hexdigest()
                        attempt, _ = await asyncio.to_thread(self.personal_amounts.create_checkout, session.owner[0],
                            session.quoted_total, session.quoted_item, session.quantity, 'checkout:'+session.token,
                            base_usdt=base_usdt, scope=scope, precision=self.settings.binance_unique_precision)
                    else:
                        attempt = await asyncio.to_thread(self.payment_attempts.create_checkout, session.owner[0], method,
                            session.quoted_total, session.quoted_item, session.quantity, "checkout:"+session.token, ttl=ttl)
            except Exception:
                self.purchases.update(claimed, stage="payment")
                logger.error("[PAGOS] No se pudo registrar el intento de demostración; sin transacciones")
                raise
            if session.quoted_total.amount <= 0:
                self.purchases.update(claimed, stage='closed')
                screen = demo_result(language)
            else:
                extra = ({'expires_at': self.purchases.clock()+900} if method == 'binance_pay' and self.settings.binance_unique_amount_enabled else {})
                session = self.purchases.update(claimed, stage='checkout', attempt_id=attempt.id, selected_method=method, **extra)
                if session is None:
                    return
                terms = await asyncio.to_thread(self.payment_attempts.settlement_terms, session.owner[0], attempt.id)
                screen = await self._checkout_screen(session, attempt, language, terms=terms)
        else:
            return
        from .bep20_qr import Bep20QrScreen, show_bep20_qr
        anchor = (await show_bep20_qr(update.callback_query, screen, self.catalog_images)
                  if isinstance(screen,Bep20QrScreen) else await show_catalog(update.callback_query,screen,self.catalog_images))
        if session is not None and session.attempt_id:
            self.purchases.update(session, anchor=anchor)

    async def _manual_callback(self,update,context,data):
        from telegram import ForceReply
        import sqlite3
        parts=data.split(':')
        if len(parts)!=3 or not re.fullmatch(r'[a-f0-9]{32}',parts[2]):
            await answer_callback(update.callback_query,'Pedido no disponible.')
            return
        action,reference=parts[1:]
        service=self.manual_binance
        if service is None:
            await answer_callback(update.callback_query,'Este método no está habilitado.')
            return
        owner=self._purchase_owner(update)
        if owner is None:
            return
        actor=owner[0]
        try:
            if action in ('submit','cancel'):
                row=await asyncio.to_thread(service.detail,actor,reference)
                if row is None:
                    raise ValueError('Pedido no disponible.')
                if action=='cancel':
                    attempt=await asyncio.to_thread(self.payment_attempts.cancel,actor,reference)
                    await answer_callback(update.callback_query,'Pedido cancelado.' if attempt.status=='cancelled' else 'El pedido ya está cerrado.')
                    from .payment_ui import manual_binance_card
                    await show_catalog(update.callback_query,manual_binance_card(await asyncio.to_thread(service.detail,actor,reference)),self.catalog_images)
                    return
                if not await asyncio.to_thread(service.reserve_upload,actor,reference):
                    await answer_callback(update.callback_query,'Responde al mensaje que solicita el comprobante, o revisa si ya lo enviaste.')
                    return
                await answer_callback(update.callback_query)
                try:
                    prompt=await update.callback_query.message.reply_text('Adjunta una imagen del comprobante para el pedido #'+reference+'.',
                        reply_markup=ForceReply(selective=True,input_field_placeholder='Adjunta el comprobante'))
                except Exception:
                    await asyncio.to_thread(service.bind_upload,actor,reference)
                    logger.warning('manual_payment_upload_prompt_uncertain')
                    return
                await asyncio.to_thread(service.bind_upload,actor,reference,prompt.message_id)
                return
            # El ID del actor proviene de Telegram y se contrasta con ADMIN_IDS y el scope SQL.
            await asyncio.to_thread(service.authorize,actor)
            row=await asyncio.to_thread(service.admin_detail,actor,reference)
            if row is None:
                raise ValueError('Pedido no disponible.')
            if action=='deliver':
                delivery=await asyncio.to_thread(service.delivery_status,actor,reference)
                if delivery and delivery['delivery_state']=='ready':
                    await answer_callback(update.callback_query)
                    delivered=await self._send_manual_delivery(context,delivery['user_id'],reference)
                    await context.bot.send_message(chat_id=actor,text='Entrega confirmada.' if delivered else 'Entrega sin confirmar. No se reintentará automáticamente.')
                    return
                if delivery and delivery['delivery_state'] in ('sending','review','sent'):
                    await answer_callback(update.callback_query,'Entrega ya enviada o incierta. Sin reenvío automático.')
                    return
            if action=='reject':
                changed=await asyncio.to_thread(service.review,actor,reference,reject=True)
                await answer_callback(update.callback_query,'Rechazado.' if changed else 'El pedido ya fue procesado.')
                if changed:
                    await context.bot.send_message(chat_id=row['user_id'],text='No se confirmó el pago del pedido #'+reference+'. Contacta con soporte si realizaste una transferencia.')
                return
            kind={'approve':'confirm','deliver':'credentials'}.get(action)
            if kind is None or not await asyncio.to_thread(service.reserve_prompt,actor,reference,kind):
                await answer_callback(update.callback_query,'Acción ya solicitada o pedido no disponible. Usa el mensaje anterior.')
                return
            await answer_callback(update.callback_query)
            text=('Antes de confirmar, comprueba el ingreso real en tu Binance, el destinatario, USDT, el importe exacto y '
                'la asociación inequívoca del pagador con este comprador. La captura NO demuestra el pago. '
                'Si existe duda, no confirmes. Responde: RECIBIDO REFERENCIA_BINANCE IMPORTE_USDT'
                if kind=='confirm' else 'Responde a este mensaje con las credenciales que deseas entregar al comprador original. No se comprará nada al proveedor.')
            try:
                prompt=await context.bot.send_message(chat_id=actor,text='Pedido #'+reference+'\n\n'+text,
                    reply_markup=ForceReply(selective=True))
            except Exception:
                await asyncio.to_thread(service.bind_prompt,actor,reference,kind)
                logger.warning('manual_payment_admin_prompt_uncertain')
                return
            await asyncio.to_thread(service.bind_prompt,actor,reference,kind,prompt.message_id)
        except (PermissionError,ValueError,sqlite3.DatabaseError,SchemaCompatibilityError):
            await answer_callback(update.callback_query,'Acción no autorizada, configuración incompleta o pedido no disponible.')

    async def manual_proof(self,update,context):
        import sqlite3
        service=self.manual_binance
        owner=self._purchase_owner(update)
        message=update.effective_message
        if service is None or owner is None or message is None or not await self._register(update):
            return
        try:
            reply=getattr(message,'reply_to_message',None)
            reference=await asyncio.to_thread(service.upload,owner[0],getattr(reply,'message_id',None))
            if reference is None:
                await message.reply_text('Pulsa «Enviar comprobante» y responde al mensaje del pedido correspondiente.')
                return
            photos=getattr(message,'photo',())
            image=photos[-1] if photos else getattr(message,'document',None)
            if (image is None or (not photos and not str(getattr(image,'mime_type','')).startswith('image/'))
                    or getattr(image,'file_size',None) is None or not 0<image.file_size<=10*1024*1024):
                await message.reply_text('Envía una imagen de hasta 10 MB.')
                return
            changed=await asyncio.to_thread(service.submit,owner[0],reference,image.file_id,image.file_unique_id,message.message_id)
            if not changed:
                await message.reply_text('Comprobante ya recibido o pedido cerrado.')
                return
            await message.reply_text('Comprobante recibido para el pedido #'+reference+'. Recibirás tus credenciales una vez confirmado el pago.')
            for admin in sorted(service.admin_ids):
                row=await asyncio.to_thread(service.reserve_notice,admin,reference)
                if row is None:
                    continue
                from decimal import Decimal,localcontext
                with localcontext() as precision:
                    precision.prec=100
                    amount=format(Decimal(row['usdt_units']).scaleb(-8),'f')
                profile=await asyncio.to_thread(self.users.profile,owner[0])
                name=(profile['first_name'] if profile else '')[:64]
                username=(profile['username'] if profile and profile['username'] else '')[:64]
                text=('Comprobante NO verificado\nPedido #'+reference+'\nProducto: '+row['product_name'][:256]
                    +'\nCantidad: '+str(row['quantity'])+'\nImporte: '+amount+' USDT'
                    +'\nComprador: '+str(owner[0])+' '+name+(' @'+username if username else '')
                    +'\nVerifica el ingreso real y su atribución antes de confirmar.')
                markup=InlineKeyboardMarkup([[InlineKeyboardButton('✅ Confirmar pago',callback_data='manual:approve:'+reference),
                    InlineKeyboardButton('❌ Rechazar',callback_data='manual:reject:'+reference)]])
                try:
                    # Los file_id de documentos no se reutilizan como Photo.
                    sent=(await context.bot.send_photo(chat_id=admin,photo=image.file_id,caption=text,reply_markup=markup)
                        if photos else await context.bot.send_document(chat_id=admin,document=image.file_id,caption=text,reply_markup=markup))
                except Exception:
                    await asyncio.to_thread(service.finish_notice,admin,reference)
                    logger.warning('manual_payment_notice_uncertain')
                else:
                    await asyncio.to_thread(service.finish_notice,admin,reference,sent.message_id)
        except (ValueError,PermissionError,SchemaCompatibilityError,sqlite3.DatabaseError):
            await message.reply_text('No se pudo asociar el comprobante. No se ha confirmado ningún pago.')

    async def _manual_admin_message(self,update,context):
        service=self.manual_binance
        message=update.effective_message
        owner=self._purchase_owner(update)
        if service is None or owner is None or owner[0] not in service.admin_ids or message is None:
            return False
        reply=getattr(message,'reply_to_message',None)
        if reply is None or not isinstance(getattr(message,'text',None),str) or getattr(message,'forward_origin',None) is not None:
            return False
        import sqlite3
        try:
            prompt=await asyncio.to_thread(service.prompt,owner[0],reply.message_id)
            if prompt is None:
                return False
            reference=prompt['attempt_id']
            if prompt['kind']=='confirm':
                values=message.text.strip().split()
                if len(values)!=3 or values[0]!='RECIBIDO':
                    await message.reply_text('Formato: RECIBIDO REFERENCIA_BINANCE IMPORTE_USDT. Comprueba primero el ingreso y el comprador.')
                    return True
                changed=await asyncio.to_thread(service.review,owner[0],reference,transaction=values[1],received=values[2])
                if changed:
                    await message.reply_text('Pago confirmado. Compra automática desactivada. Envía ahora las credenciales.',
                        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton('📩 Enviar credenciales',callback_data='manual:deliver:'+reference)]]))
                else:
                    await message.reply_text('El pedido ya fue procesado; sin nueva confirmación.')
                return True
            buyer=await asyncio.to_thread(service.stage_delivery,owner[0],reference,message.text)
            if buyer is None:
                await message.reply_text('La entrega ya fue preparada o el pedido no está autorizado. Sin reenvío.')
                return True
            delivered=await self._send_manual_delivery(context,buyer,reference)
            await message.reply_text('Entrega confirmada al comprador original.' if delivered else
                'Entrega sin confirmar. No se repetirá automáticamente; revisa antes de reenviar.')
            return True
        except (ValueError,PermissionError,sqlite3.DatabaseError,SchemaCompatibilityError):
            await message.reply_text('No se confirmó la operación: referencia duplicada, importe incorrecto, configuración o estado incompatible.')
            return True

    async def _send_manual_delivery(self,context,buyer,reference):
        async def send_private(user,screen):
            if screen.document_text is not None:
                from .catalog_delivery import description_file
                sent=await context.bot.send_document(chat_id=user,document=description_file(screen),caption=screen.text,reply_markup=screen.markup)
            else:
                sent=await context.bot.send_message(chat_id=user,text=screen.text,reply_markup=screen.markup,parse_mode=None)
            return sent.message_id
        return await self.manual_binance.deliver(buyer,reference,send_private)

    async def purchase_message(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        """Solo texto privado nuevo de una consulta abierta; nunca procesa comandos."""
        owner, message = self._purchase_owner(update), update.effective_message
        if owner is None or message is None:
            return
        if await self._manual_admin_message(update,context):
            return
        if self.wallet_view.session(owner) is not None:
            language = await asyncio.to_thread(self.preferences.language, owner[0])
            screen = await self.wallet_view.receive(update, language)
            if screen is not None:
                try:
                    anchor = await reply_screen(message, screen)
                    self.wallet_view.bind(owner, anchor)
                except Exception:
                    self.wallet_view.clear(owner)
                    raise
            return
        if getattr(update, "edited_message", None):
            return
        text = getattr(message, "text", None)
        if not isinstance(text, str) or text.startswith("/"):
            return
        session = self.purchases.get(owner)
        if session is None or session.stage not in ('quantity','awaiting_id'):
            return
        if session.stage == 'awaiting_id' and not self._historical_payments:
            if session.selected_method!='usdt_bep20' or self._checkout_port() is None:
                return  # Un texto antiguo no reactiva un método retirado.
        if getattr(message, "forward_origin", None) or getattr(message, "via_bot", None):
            return
        reply = getattr(message, "reply_to_message", None)
        anchor_id = getattr(session.anchor, "message_id", None)
        message_id = getattr(message, "message_id", 0)
        if (reply is not None and getattr(reply, "message_id", None) not in (anchor_id, session.retry_message_id)
                or type(message_id) is not int or message_id <= max(session.last_message_id, anchor_id or 0)):
            return
        if session.stage == 'awaiting_id':
            claimed = self.purchases.update(session, stage='recording_id', last_message_id=message_id)
            if claimed is None:
                return
            language = await asyncio.to_thread(self.preferences.language, owner[0])
            if claimed.binance_preview is not None:
                await self._receive_binance_preview_reference(claimed, text, context, language)
                return
            if not self._historical_payments:
                # El texto solo inicia una consulta del pago ya asignado al pedido.
                # No se registra como evidencia ni se envía al conciliador.
                if not re.fullmatch(r'0x[a-fA-F0-9]{64}',text.strip()):
                    session=self.purchases.update(claimed,stage='awaiting_id')
                    if session is None:
                        return
                    attempt=await asyncio.to_thread(self.payment_attempts.get,owner[0],session.attempt_id)
                    screen=await self._checkout_screen(session,attempt,language)
                else:
                    try:
                        session=self.purchases.update(claimed,stage='checkout')
                        if session is None:
                            return
                        session,screen=await self._checked_checkout(session,language)
                    except Exception:
                        current=self.purchases.get(owner)
                        if current is not None:
                            self.purchases.update(current,stage='checkout')
                        raise
                if screen is not None:
                    content=screen.html_text if screen.html_text is not None else screen.text
                    options=dict(chat_id=owner[1],message_id=session.anchor.message_id,reply_markup=screen.markup,
                        parse_mode='HTML' if screen.html_text is not None else None)
                    if getattr(session.anchor,'photo',None):
                        await context.bot.edit_message_caption(caption=content,**options)
                    else:
                        await context.bot.edit_message_text(text=content,**options,link_preview_options=LinkPreviewOptions(is_disabled=True))
                return
            try:
                claim = await asyncio.to_thread(self.payment_attempts.submit_client_reference, owner[0], session.attempt_id, text)
                attempt = await asyncio.to_thread(self.payment_attempts.get, owner[0], session.attempt_id)
                session = self.purchases.update(claimed, stage='checkout' if claim else 'closed')
                if session is None:
                    return
                screen = await self._checkout_screen(session, attempt, language, has_claim=claim is not None)
                if claim is not None and self.personal_pay is not None and self.personal_pay.enabled and not self.settings.binance_unique_amount_enabled:
                    interim = await self._checkout_screen(session, attempt, language, has_claim=True, personal_review='verifying')
                    await context.bot.edit_message_text(chat_id=owner[1], message_id=session.anchor.message_id,
                        text=interim.html_text if interim.html_text is not None else interim.text,
                        reply_markup=interim.markup, parse_mode='HTML' if interim.html_text is not None else None,
                        link_preview_options=LinkPreviewOptions(is_disabled=True))
                    review = await self.personal_pay.review(owner[0], session.attempt_id)
                    if self.purchases.get(owner) is not session:
                        return
                    attempt = await asyncio.to_thread(self.payment_attempts.get, owner[0], session.attempt_id)
                    screen = await self._checkout_screen(session, attempt, language, has_claim=True, personal_review=review.state)
            except ValueError:
                session = self.purchases.update(claimed, stage='awaiting_id')
                if session is None:
                    return
                attempt = await asyncio.to_thread(self.payment_attempts.get, owner[0], session.attempt_id)
                screen = await self._checkout_screen(session, attempt, language, awaiting_id=True, input_error=True)
            except Exception:
                self.purchases.update(claimed, stage='awaiting_id')
                logger.error('[PAGOS] No se pudo registrar la referencia del cliente; sin confirmacion')
                raise
            if session is None:
                return
            # Actualiza la misma ficha. Nunca refleja el ID ni crea un pago confirmado.
            await context.bot.edit_message_text(chat_id=owner[1], message_id=session.anchor.message_id,
                text=screen.html_text if screen.html_text is not None else screen.text, reply_markup=screen.markup,
                parse_mode='HTML' if screen.html_text is not None else None,
                link_preview_options=LinkPreviewOptions(is_disabled=True))
            return
        session = self.purchases.update(session, stage="validating", last_message_id=message_id)
        if session is None:
            return
        language = await asyncio.to_thread(self.preferences.language, owner[0])
        item = await self._purchase_item(session.product_key)
        if self.purchases.get(owner) is not session:
            return
        try:
            if item is None or (item.provider_id, item.product.external_id) != (session.provider_id, session.original_id):
                raise ValueError("unavailable")
            maximum = confirmed_maximum(item.product)
            if not maximum:
                raise ValueError("unavailable")
            quantity = parse_quantity(text, maximum)
            selected = replace(session, quantity=quantity)
            screen = stage_screen(item, selected, "payment", language, historical=self._historical_payments,
                binance_manual=self.settings.binance_manual_enabled or self.settings.binance_external_enabled)
            total = quote(item, quantity, maximum=maximum).estimated_total
            if self.commercial_checkout and not (self.settings.binance_manual_enabled or self.settings.binance_external_enabled):
                screen=replace(screen,text=screen.text+'\n\nDEMO — No envíes dinero. Cobros públicos desactivados.')
            session = self.purchases.update(session, stage="payment", quantity=quantity, quoted_total=total, quoted_item=item)
        except (ValueError, ArithmeticError) as error:
            reason = str(error)
            label = ("No hay stock confirmado suficiente para esa cantidad." if reason == "unavailable" else
                     "La cantidad supera el stock confirmado. Introduce un número entre 1 y {maximum}." if reason == "stock" else
                     "Introduce un número entero mayor que cero, sin decimales." if reason in ("integer", "positive") else
                     "No se puede calcular esta consulta con la cantidad seleccionada.")
            session = self.purchases.update(session, stage="closed" if reason == "unavailable" else "quantity")
            screen = stopped_screen(session, tr(language, label, maximum=confirmed_maximum(item.product) if item else 0), language)
        if session is None:
            return
        try:
            anchor = await reply_screen(message, screen)
        except Exception:
            if self.purchases.get(owner) is session:
                self.purchases.update(session, stage="closed")
            raise
        if type(getattr(anchor, "message_id", None)) is int:
            if session.stage in ('payment', 'checkout'):
                self.purchases.update(session, anchor=anchor)
            elif session.stage == "quantity":
                self.purchases.update(session, retry_message_id=anchor.message_id)

    async def _page(self, data: str, update: Update, language="es") -> str:
        user = update.effective_user
        if data == "menu:balance":
            balances = await asyncio.to_thread(self.wallet.balances, user.id)
            detail = "\n".join(str(balance) for balance in balances) if balances else "Todavía no tienes saldo ni movimientos registrados."
            return f"Mi saldo\n\n{detail}\n\nLas recargas aún no están habilitadas."
        if data == "menu:orders":
            orders = await asyncio.to_thread(self.orders.recent, user.id)
            detail = "\n".join(
                f"#{order['id']} — {STATUS_LABELS.get(order['status'], order['status'])} — {order['sale_price']} {order['currency']}"
                for order in orders
            ) if orders else "Todavía no tienes pedidos registrados."
            return f"Mis pedidos\n\n{detail}"
        if data == "menu:topup":
            return tr(language,"Recargar saldo") + "\n\n" + tr(language,"Las recargas todavía no están disponibles. No envíes dinero; te informaremos cuando el servicio esté habilitado.")
        if data == "menu:profile":
            username = f"@{user.username}" if user.username else tr(language,"Sin nombre de usuario")
            return tr(language,"Mi perfil") + "\n\n" + tr(language,"Nombre") + f": {user.first_name}\n" + tr(language,"Usuario") + f": {username}\n" + tr(language,"ID de Telegram") + f": {user.id}"
        if data == "menu:support":
            return "Esta opción no está disponible. Vuelve al menú principal."
        if data == "menu:info":
            return tr(language,INFO)
        return "Esta opción no está disponible. Vuelve al menú principal."


async def on_error(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    logger.error("Error procesando actualización: %s", type(context.error).__name__)
    if isinstance(update, Update) and update.effective_message and update.effective_chat.type == "private":
        try:
            application = getattr(context, "application", None)
            preferences = application.bot_data.get("preferences") if application else None
            language = await asyncio.to_thread(preferences.language, update.effective_user.id) if preferences and update.effective_user else "es"
            await update.effective_message.reply_text(
                tr(language,"No pudimos atender tu solicitud. Inténtalo de nuevo con /start."),
                reply_markup=back_menu(language),
            )
        except TelegramError:
            logger.warning("No se pudo enviar el aviso de error.")


def build_application(settings: Settings, database: Database, registry: ProviderRegistry | None = None) -> Application:
    settings.validate_restock()
    settings.validate_wallet()
    clients, fresh_readers = {}, {}
    if settings.canboso_api_key:
        clients["canboso"] = CanbosoProvider(settings.canboso_api_key, timeout=settings.canboso_timeout)
        fresh_readers["canboso"] = FreshProducts(clients["canboso"])
    if settings.bite_store_api_key:
        clients["bite_store"] = BiteStoreProvider(settings.bite_store_api_key, timeout=settings.bite_store_timeout)
        fresh_readers["bite_store"] = FreshProducts(clients["bite_store"], min_interval=settings.bite_store_interval, wait_for_slot=False)
        if not clients["bite_store"].contract_verified:
            logger.warning("Bite Store pendiente de verificar contrato comercial; no se publicarán precios ni stock supuestos.")
    if registry is None:
        providers = []
        if settings.canboso_api_key:
            store = ExtractionStore(settings.extraction_path)
            if settings.catalog_source == "snapshot":
                provider = SnapshotCatalogProvider(store, settings.canboso_api_key)
            else:
                cache = PublicCatalogCache(database, "canboso", account_scope(settings.canboso_api_key))
                provider = PersistentCatalogProvider(fresh_readers["canboso"], cache)
                if settings.catalog_source == "auto" and store.path.is_file():
                    provider = LiveSnapshotCatalogProvider(SnapshotCatalogProvider(store, settings.canboso_api_key), provider, current_only=True)
            providers.append(provider)
        if settings.bite_store_api_key:
            cache = PublicCatalogCache(database, "bite_store", account_scope(settings.bite_store_api_key))
            providers.append(PersistentCatalogProvider(fresh_readers["bite_store"], cache))
        registry = ProviderRegistry(tuple(providers))
    handlers = BotHandlers(settings, database, registry, commercial_checkout=True)
    from .nowpayments import NowPaymentsConfig,ReadOnlyNowPayments
    # Settings.load ya cargo .env. No se habilitan polling financiero ni POST.
    handlers.bep20_estimates=ReadOnlyNowPayments(NowPaymentsConfig(api_key=os.getenv('NOWPAYMENTS_API_KEY','')),
        quotes_only=True)
    if settings.binance_manual_enabled:
        from .payments import ManualBinanceCheckout
        handlers.manual_binance=ManualBinanceCheckout(handlers.payment_attempts,settings.binance_pay_id,settings.admin_ids,enabled=True)
    async def stars_fresh_item(key):
        previous=await handlers._purchase_item(key)
        reader=fresh_readers.get(previous.provider_id) if previous else None
        if reader is None:
            return None
        recent=reader._last_products
        # Reutilizar solo una lectura autentica recien completada, no el cache
        # comercial. Evita otra consulta si catalogo/restock acaba de verificarla.
        products=(recent if recent is not None and 0<=reader.clock()-reader._completed_at<=3 else await reader.products())
        items=await handlers.catalog.service.price_products(previous.provider_id,products)
        return next((item for item in items if item.key==key),None)
    handlers.stars_fresh_item=stars_fresh_item
    if settings.restock_enabled:
        handlers.restock.provider = fresh_readers.get("canboso")
    if settings.bite_store_api_key:
        bite_settings = replace(settings, restock_interval=settings.bite_store_interval, canboso_timeout=settings.bite_store_timeout)
        bite_store = RestockStore(database, "bite_store", account_scope(settings.bite_store_api_key))
        reader = fresh_readers["bite_store"] if clients["bite_store"].contract_verified else None
        handlers.restocks["bite_store"] = RestockService(bite_settings, bite_store, reader, handlers.catalog.service)
        handlers.notification_stores["bite_store"] = NotificationStore(bite_store, bite_settings)

    async def start_restock(application: Application) -> None:
        if handlers.stars_telegram:
            await handlers.stars_telegram.start()
        if handlers._historical_payments and settings.binance_unique_amount_enabled and not settings.binance_checkout_preview:
            handlers._personal_reminder_bot = application.bot
            await handlers.personal_amount_monitor.start()
        for service in handlers.restocks.values():
            if service.provider is not None or not settings.restock_enabled:
                await service.start()

    async def stop_restock(application: Application) -> None:
        if handlers.stars_telegram:
            await handlers.stars_telegram.close()
        if handlers.personal_amount_monitor is not None:
            await handlers.personal_amount_monitor.stop()
        for service in handlers.restocks.values():
            await service.stop()

    async def close_provider(application: Application) -> None:
        await stop_restock(application)
        await handlers.catalog_images.aclose()
        for client in clients.values():
            await client.aclose()

    application = (Application.builder().token(settings.require_token()).concurrent_updates(False)
                   .post_init(start_restock).post_stop(stop_restock).post_shutdown(close_provider).build())
    from .stars_telegram import StarsTelegram
    # Mantener recibos, soporte y devoluciones historicas; este recorrido no crea
    # facturas Stars ni habilita Wallet/USDT comercial por banderas del entorno.
    stars_environment=dict(os.environ,STARS_INVOICES_ENABLED='false')
    handlers.stars_telegram=StarsTelegram(settings,handlers,application.bot,stars_environment)
    application.bot_data['stars']=handlers.stars_telegram
    assets = LocalCatalogAssets(settings.extraction_path, settings.canboso_api_key)

    async def original_image(product):
        return await assets.restock_image(product.image_url, ("canboso", product.external_id))

    handlers.restock.announcer = NotificationDispatcher(handlers.notifications, application.bot, original_image, concurrency=3)
    if "bite_store" in handlers.restocks:
        async def no_unverified_image(product):
            return None
        handlers.restocks["bite_store"].announcer = NotificationDispatcher(handlers.notification_stores["bite_store"], application.bot, no_unverified_image, concurrency=3)
    application.bot_data["restock"] = handlers.restock
    application.bot_data["restock_services"] = handlers.restocks
    application.bot_data["notifications"] = handlers.notifications
    application.bot_data["preferences"] = handlers.preferences
    application.bot_data['personal_amount_monitor'] = handlers.personal_amount_monitor
    for command, handler in (("start", handlers.start), ("tienda", handlers.shop_command), ("cuenta", handlers.account_command),
                            ("saldo", handlers.balance_command), ("pedidos", handlers.orders_command), ("idioma", handlers.language_command),
                            (("help", "ayuda"), handlers.help), ("admin", handlers.administration),
                            ("silenciar", handlers.silence), ("reanudar", handlers.resume),
                            ("restock_status", handlers.restock_status), ("notifications_status", handlers.notifications_status)):
        application.add_handler(CommandHandler(command, handler, filters=filters.ChatType.PRIVATE))
    application.add_handler(CallbackQueryHandler(handlers.callback))
    application.add_handler(MessageHandler(filters.ChatType.PRIVATE & filters.TEXT & ~filters.COMMAND, handlers.purchase_message))
    if settings.binance_manual_enabled:
        application.add_handler(MessageHandler(filters.ChatType.PRIVATE & (filters.PHOTO | filters.Document.IMAGE),handlers.manual_proof))
    handlers.stars_telegram.register(application)
    application.add_error_handler(on_error)
    return application
