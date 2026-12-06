"""Consulta privada efímera. Sin repositorios financieros, reservas ni pedidos.

Los callbacks contienen un token aleatorio ligado al usuario, chat y mensaje.
Una consulta dura diez minutos; reiniciar el proceso la descarta de forma segura.
"""

import re
import secrets
import time
from dataclasses import dataclass, field, replace
from decimal import Decimal
from html import escape

from telegram import InlineKeyboardMarkup

from .buttons import button
from .catalog_ui import CatalogScreen, MESSAGE_LIMIT, short_text, stock_text, text_size
from .i18n import tr
from .purchase_preview import quote
from .money import Money
from .payment_ui import checkout_methods


SESSION_TTL = 600
MAX_SESSIONS = 2048


def confirmed_maximum(product):
    stock = product.stock
    if (product.market_current is not True or not isinstance(stock, Decimal)
            or not stock.is_finite() or stock < 1):
        return 0
    # El producto conserva su stock original; solo se consultan unidades enteras.
    return int(stock)


def parse_quantity(text, maximum):
    value = text.strip() if isinstance(text, str) else ""
    if not re.fullmatch(r"[0-9]{1,4096}", value):
        raise ValueError("integer")
    quantity = int(value)
    if quantity <= 0:
        raise ValueError("positive")
    if quantity > maximum:
        raise ValueError("stock")
    return quantity


@dataclass(frozen=True)
class Consultation:
    owner: tuple[int, int]
    token: str
    product_key: str
    provider_id: str
    original_id: str
    card_route: str
    expires_at: float
    anchor: object = None
    stage: str = "quantity"
    quantity: int | None = None
    last_message_id: int = 0
    origin_message_id: int | None = None
    retry_message_id: int | None = None
    quoted_total: Money | None = None
    quoted_item: object = None
    attempt_id: str | None = None
    selected_method: str | None = None
    binance_preview: object = None
    binance_external_amount: Decimal | None = None  # Cotización efímera y no acreditable.
    # Orientacion visual efimera; nunca terms, recibos, importes de deposito o ledger.
    usdt_estimate: dict = field(default_factory=dict,repr=False,compare=False)


class PurchaseConversations:
    def __init__(self, *, clock=time.monotonic, ttl=SESSION_TTL):
        self.clock, self.ttl = clock, ttl
        self._sessions = {}

    def _prune(self):
        now = self.clock()
        for owner, session in tuple(self._sessions.items()):
            if session.expires_at <= now:
                self._sessions.pop(owner, None)

    def get(self, owner):
        self._prune()
        return self._sessions.get(owner)

    def clear(self, owner):
        self._sessions.pop(owner, None)

    def open(self, owner, item, route, anchor):
        previous = self.get(owner)
        origin = getattr(anchor, "message_id", None)
        same = (previous is not None and previous.product_key == item.key
                and previous.card_route == route
                and previous.origin_message_id == origin and previous.stage != "closed")
        if len(self._sessions) >= MAX_SESSIONS and owner not in self._sessions:
            self._sessions.pop(next(iter(self._sessions)))
        session = Consultation(owner, previous.token if same else secrets.token_hex(8), item.key,
                               item.provider_id, item.product.external_id, route,
                               previous.expires_at if same else self.clock() + self.ttl, anchor,
                               stage="opening", last_message_id=previous.last_message_id if previous else 0,
                               origin_message_id=origin if type(origin) is int else None)
        self._sessions[owner] = session
        return session

    def update(self, session, **changes):
        if self.get(session.owner) is not session:
            return None
        result = replace(session, **changes)
        self._sessions[session.owner] = result
        return result

    def callback(self, owner, token, message):
        session = self.get(owner)
        if session is None or not secrets.compare_digest(session.token, token):
            return None
        anchor_id = getattr(session.anchor, "message_id", None)
        if type(anchor_id) is int and getattr(message, "message_id", None) != anchor_id:
            return None
        return session


def flow_button(session, action, label, language, style=None):
    return button(tr(language, label), callback_data=f"demo:{action}:{session.token}", style=style)


def quantity_card(screen, item, session, language):
    """Ficha de checkout independiente: nunca hereda textos o teclados de la tienda."""
    t = lambda source, **values: tr(language, source, **values)
    maximum = confirmed_maximum(item.product)
    note = (t("Introduce la cantidad que deseas comprar (1–{maximum}):", maximum=maximum) if maximum else
            t("No hay stock confirmado suficiente para esa cantidad."))
    fields = [t("Precio: {price}", price=display_price(item.sale_price)),
              t("Stock: {stock}", stock=short_text(stock_text(item.product, language), 80))]
    if item.product.sold is not None and item.product.market_current is True:
        fields.append(t("Vendidos: {sold}", sold=short_text(str(item.product.sold), 80)))
    heading = item.product.name + "\n\n" + "\n\n".join(fields)
    html_heading = "<b>" + escape(item.product.name, quote=False) + "</b>\n\n" + escape("\n\n".join(fields), quote=False)
    full = item.product.description
    description = t("Descripción:") + "\n" + full if full else ""
    text = heading + ("\n\n" + description if description else "") + "\n\n" + note
    html = html_heading + ("\n\n<b>" + escape(t("Descripción:"), quote=False) + "</b>\n<blockquote>"
                          + escape(full, quote=False) + "</blockquote>" if full else "")
    html += "\n\n" + escape(note, quote=False)
    document = None
    if text_size(text) > MESSAGE_LIMIT and full:
        text = heading + "\n\n" + t("La descripción completa está en el archivo adjunto.") + "\n\n" + note
        html, document = None, item.product.description
        if text_size(text) > 1024:
            # El adjunto conserva también los datos completos si no caben en su pie.
            document = heading + "\n\n" + description
            text = item.product.name + "\n\n" + t("La descripción completa está en el archivo adjunto.") + "\n\n" + note
            if text_size(text) > 1024:
                document += "\n\n" + note
                text = item.product.name + "\n\n" + t("La descripción completa está en el archivo adjunto.")
                text += "\n\n" + t("Introduce una cantidad entera. El límite completo está en el archivo adjunto.")
    return replace(screen, text=text, html_text=html, document_text=document, markup=InlineKeyboardMarkup([]),
                   photo=None, product_ref=None)


def display_price(price):
    return ("$" if price.currency == "USD" else "") + str(price)


def stage_screen(item, session, stage, language, *, historical=False,binance_manual=False):
    preview = quote(item, session.quantity, maximum=confirmed_maximum(item.product))
    return checkout_methods(item, session.quantity, preview.estimated_total, session.token, language,
        historical=historical,binance_manual=binance_manual)


def stopped_screen(session, text, language):
    return CatalogScreen(tr(language, text), InlineKeyboardMarkup([]))
