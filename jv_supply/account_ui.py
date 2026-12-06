"""Cuenta e historial de solo lectura. Toda entrega se autoriza por su comprador."""

import asyncio
import re
from decimal import Decimal, localcontext
from datetime import datetime, UTC

from telegram import InlineKeyboardButton as Button, InlineKeyboardMarkup as Markup

from .catalog_ui import CatalogScreen, description_chunks, page_number, short_text
from .i18n import tr
from .orders import STATUS_LABELS
from .wallet_ui import WalletView


ORDER_FILTERS = {"all": "Todos", "done": "✅ Entregados", "pending": "⏳ Pendientes", "refund": "Reembolsados", "cancel": "❌ Cancelados"}
ORDER_STATES = {"done": {"completed"}, "pending": {"draft", "pending", "processing"}, "refund": {"refunded"}, "cancel": {"cancelled"}}
ORDER_LABELS = STATUS_LABELS | {"refunded": "Reembolsado"}


def date_text(value):
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(UTC).strftime("%Y-%m-%d %H:%M UTC")
    except (ValueError, TypeError, AttributeError):
        return value or "—"


def order_number(value):
    if not value.isascii() or not value.isdigit() or len(value) > 19 or not 0 < int(value) <= 2**63 - 1:
        raise ValueError("Identificador de pedido inválido.")
    return int(value)


def account_date(value, language):
    try:
        date = datetime.fromisoformat(value.replace('Z','+00:00'))
        date = date.replace(tzinfo=UTC) if date.tzinfo is None else date.astimezone(UTC)
        months = (('Jan','Feb','Mar','Apr','May','Jun','Jul','Aug','Sep','Oct','Nov','Dec') if language=='en' else
                  ('Ene','Feb','Mar','Abr','May','Jun','Jul','Ago','Sep','Oct','Nov','Dic'))
        return f'{date.day:02d} {months[date.month-1]} {date.year:04d}'
    except (ValueError, TypeError, AttributeError):
        return '—'


class AccountView:
    def __init__(self, users, wallet, orders, wallet_view=None):
        self.users, self.wallet, self.orders = users, wallet, orders
        self.wallet_view = wallet_view or WalletView(wallet)

    async def _order_status(self,order,user_id,language):
        if order.get('attempt_id') and order['status'] not in ('refunded','cancelled','failed'):
            from .payment_ui import checkout_state_text
            progress=await asyncio.to_thread(self.orders.checkout_status,user_id,order['attempt_id'])
            if progress is not None:
                return checkout_state_text(progress,language,include_label=False)
        return tr(language,ORDER_LABELS.get(order['status'],order['status']))

    async def render(self, data, user_id, language="es"):
        t = lambda source, **values: tr(language, source, **values)
        home = [Button(t("Volver al menú principal"), callback_data="menu:home")]
        if data == "menu:balance":
            return await self.wallet_view.render(data, user_id, language)
        if data == "menu:account":
            profile, balances = await asyncio.gather(
                asyncio.to_thread(self.users.profile, user_id), asyncio.to_thread(self.wallet.balances, user_id))
            usd = next((value for value in balances if value.currency=='USD'),None)
            balance = f'{usd.amount:.2f} USD' if usd is not None else '0.00 USD'
            account_back = Markup([[Button('⬅️ '+t('Volver'),callback_data='menu:home')]])
            if not profile:
                return CatalogScreen(t("Esta opción no está disponible. Vuelve al menú principal."), account_back)
            fields = [("👤", "Nombre", profile["first_name"]), ("🆔", "ID de usuario", profile["telegram_id"]),
                      ("🔗", "Usuario", "@" + profile["username"] if profile["username"] else t("Sin nombre de usuario")),
                      ("📅", "Se unió", account_date(profile["created_at"],language)), ("💰", "Total Balance", balance)]
            return CatalogScreen("👤 " + t("Mi Cuenta") + "\n━━━━━━━━━━━━━━━━━━\n\n" +
                                 "\n".join(f"{icon} {t(label)}: {value}" for icon, label, value in fields),
                                 account_back)
        parts = data.split(":")
        if len(parts)==3 and parts[:2]==['orders','checkout']:
            from .payment_ui import checkout_state_text
            status=(await asyncio.to_thread(self.orders.checkout_status,user_id,parts[2])
                if re.fullmatch(r'[a-f0-9]{32}',parts[2]) else None)
            back=[Button(t('Volver a pedidos'),callback_data='menu:orders')]
            if status is None:
                return CatalogScreen(t('Este pedido no está disponible.'),Markup([back,home]))
            with localcontext() as context:
                context.prec=40
                total=format(Decimal(status['amount_minor']).scaleb(-status['scale']),'f')+' '+status['currency']
            text=t('Pedido #{id}',id=status['id'])+'\n\n'+short_text(status['product_name'],800)
            text+='\n'+t('Cantidad: {quantity}',quantity=status['quantity'])+'\n'+t('Total: {price}',price=total)
            text+='\n'+checkout_state_text(status,language)
            rows=[]
            if status['order_id'] is not None:
                rows.append([Button(t('Ver pedido'),callback_data=f"orders:show:{status['order_id']}:all:0")])
            rows.extend([[Button(t('Consultar pedido'),callback_data=data)],back,home])
            return CatalogScreen(text,Markup(rows))
        try:
            if data == "menu:orders":
                parts = ["orders", "list", "all", "0"]
            if parts[0] != "orders":
                raise ValueError
            kind = parts[1]
            if kind == "list" and len(parts) == 4:
                mode, page = parts[2], page_number(parts[3])
                order_id, section = None, 0
            elif kind in ("show", "delivery") and len(parts) == (5 if kind == "show" else 6):
                order_id, mode, page = order_number(parts[2]), parts[3], page_number(parts[4])
                section = page_number(parts[5]) if kind == "delivery" else 0
            else:
                raise ValueError
            if mode not in ORDER_FILTERS:
                raise ValueError
        except (ValueError, IndexError):
            return CatalogScreen(t("Esta opción no está disponible. Vuelve al menú principal."), Markup([home]))
        listing = f"orders:list:{mode}:{page}"
        back = [Button(t("Volver a pedidos"), callback_data=listing)]
        if order_id is not None:
            order = await asyncio.to_thread(self.orders.detail, user_id, order_id)
            if not order:
                return CatalogScreen(t("Este pedido no está disponible."), Markup([back, home]))
            if kind == "delivery":
                content = await asyncio.to_thread(self.orders.delivery, user_id, order_id)
                if not content:
                    return CatalogScreen(t("La entrega no está disponible."), Markup([back, home]))
                chunks = description_chunks(content, 3400)
                if section >= len(chunks):
                    return CatalogScreen(t("Esta página no está disponible."), Markup([back, home]))
                navigation = [Button(t(label), callback_data=f"orders:delivery:{order_id}:{mode}:{page}:{target}")
                              for label, target in (("Anterior", section - 1), ("Siguiente", section + 1)) if 0 <= target < len(chunks)]
                rows = ([navigation] if navigation else []) + [[Button(t("Pedido #{id}", id=order_id), callback_data=f"orders:show:{order_id}:{mode}:{page}")], back, home]
                return CatalogScreen(t("Entrega del pedido #{id}", id=order_id) + "\n" + t("Página {page} de {pages}", page=section + 1, pages=len(chunks)) + "\n\n" + chunks[section], Markup(rows))
            status = await self._order_status(order,user_id,language)
            fields = [("Producto", short_text(order["product_name"], 800)), ("Cantidad", order["quantity"] if order["quantity"] is not None else t("No registrada")),
                      ("Importe", f"{order['sale_price']} {order['currency']}"), ("Fecha", date_text(order["created_at"])), ("Estado", status)]
            rows = ([[Button(t("Ver entrega"), callback_data=f"orders:delivery:{order_id}:{mode}:{page}:0")]]
                    if order["has_delivery"] and order["status"] == "completed" else []) + [back, home]
            return CatalogScreen(t("Pedido #{id}", id=order_id) + "\n\n" + "\n".join(f"{t(label)}: {value}" for label, value in fields), Markup(rows))
        orders, spent = await asyncio.gather(asyncio.to_thread(self.orders.history, user_id), asyncio.to_thread(self.orders.spent, user_id))
        selected = [row for row in orders if mode == "all" or row["status"] in ORDER_STATES[mode]]
        pages = max(1, (len(selected) + 4) // 5)
        page = min(page, pages - 1)
        text = t("Mis pedidos") + "\n\n" + t("Pedidos totales: {count}", count=len(orders)) + "\n" + t("Total gastado: {amount}", amount=" · ".join(str(value) for value in spent) or t("Sin gastos registrados"))
        text += "\n" + t("Página {page} de {pages}", page=page + 1, pages=pages)
        rows = []
        pending=()
        if mode in ('all','pending') and page==0:
            pending=await asyncio.to_thread(self.orders.checkout_pending,user_id)
            if pending:
                text+='\n\n'+t('Solicitudes de checkout pendientes: {count}',count=len(pending))
                rows.extend([[Button(t('Pedido #{id}',id=reference),callback_data='orders:checkout:'+reference)] for reference in pending])
        for order in selected[page * 5:(page + 1) * 5]:
            status = await self._order_status(order,user_id,language)
            quantity = order["quantity"] if order["quantity"] is not None else t("No registrada")
            text += f"\n\n#{order['id']} · {short_text(order['product_name'], 150)}\n{t('Cantidad')}: {quantity} · {order['sale_price']} {order['currency']}\n{date_text(order['created_at'])} · {status}"
            rows.append([Button(t("Pedido #{id}", id=order["id"]), callback_data=f"orders:show:{order['id']}:{mode}:{page}")])
        if not selected and not pending:
            text += "\n\n" + t("Aún no tienes pedidos" if not orders else "No hay pedidos con este filtro.")
            rows.append([Button(t("Explorar la tienda"), callback_data="menu:shop")])
        if pages > 1:
            rows.append([Button("⬅️", callback_data=f"orders:list:{mode}:{max(0,page-1)}"), Button(f"{page+1}/{pages}", callback_data=f"orders:list:{mode}:{page}"), Button("➡️", callback_data=f"orders:list:{mode}:{min(pages-1,page+1)}")])
        if orders:
            filters = [Button(t(label), callback_data=f"orders:list:{key}:0") for key, label in ORDER_FILTERS.items()]
            rows.extend([filters[index:index+2] for index in range(0,len(filters),2)])
        rows.append(home)
        return CatalogScreen(text, Markup(rows))
