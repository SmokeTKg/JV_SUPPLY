"""Catálogo compacto de botones y fichas de texto editables."""

import inspect
import logging
import re
from collections.abc import Mapping
from dataclasses import dataclass
from html import escape

from telegram import InlineKeyboardButton, InlineKeyboardMarkup

from .catalog import Product
from .catalog_service import CatalogItem, CatalogService
from .providers.base import ProviderError
from .telegram_ui import back_menu
from .i18n import tr
from .buttons import button
from .purchase_preview import STAGES, quantity_value, render_preview


PAGE_SIZE = 10
PROVIDER_NAMES = {"canboso": "Canboso", "bite_store": "Bite Store"}
MESSAGE_LIMIT = 4096
logger = logging.getLogger(__name__)
CUSTOM_EMOJI_SUPPORTED = "icon_custom_emoji_id" in inspect.signature(InlineKeyboardButton).parameters


def text_size(text: str) -> int:
    return len(text.encode("utf-16-le")) // 2


def text_chunks(text: str, limit: int) -> list[str]:
    chunks, current, size = [], [], 0
    for character in text:
        width = text_size(character)
        if size + width > limit:
            chunks.append("".join(current))
            current, size = [], 0
        current.append(character)
        size += width
    if current or not chunks:
        chunks.append("".join(current))
    return chunks


def short_text(text: str, limit: int) -> str:
    return text if text_size(text) <= limit else text_chunks(text, limit - 1)[0] + "…"


def page_number(value: str) -> int:
    if not value.isascii() or not value.isdigit() or len(value) > 6:
        raise ValueError("Número de página inválido.")
    return int(value)


def pagination_rows(page: int, pages: int, route) -> list[list[InlineKeyboardButton]]:
    """Solo flechas utilizables en una fila; nunca un contador como botón."""
    if pages <= 1:
        return []
    row = []
    if page > 0:
        row.append(InlineKeyboardButton("⬅️", callback_data=route(page - 1)))
    if page + 1 < pages:
        row.append(InlineKeyboardButton("➡️", callback_data=route(page + 1)))
    return [row]


def stock_text(product: Product, language="es") -> str:
    if product.market_current is True and product.stock is not None:
        return str(product.stock)
    return tr(language, "Por confirmar")


def availability_text(product: Product, language="es") -> str:
    if product.stock is None or product.market_current is not True:
        return tr(language, "Disponibilidad sin confirmar")
    return tr(language, "Disponible · stock actualizado" if product.stock > 0 else "Agotado · stock actualizado")


def description_chunks(text: str, limit: int) -> list[str]:
    """Prefiere separar párrafos o líneas sin quitar ni añadir caracteres."""
    chunks = []
    while text:
        fragment = text_chunks(text, limit)[0]
        if len(fragment) < len(text):
            for separator in ("\n\n", "\n"):
                boundary = fragment.rfind(separator)
                if boundary >= len(fragment) // 2:
                    fragment = fragment[:boundary + len(separator)]
                    break
            # Un enlace que cabe en una página se mueve entero a la siguiente.
            # Solo cambia el límite; no se quitan espacios ni se reescribe la URL.
            for link in re.finditer(r"(?:https?://|tg://|t\.me/)[^\s<>\"']+", text, re.IGNORECASE):
                if link.start() < len(fragment) < link.end() and text_size(link.group()) <= limit:
                    fragment = text[:link.start()]
                    break
        chunks.append(fragment)
        text = text[len(fragment):]
    return chunks or [""]


@dataclass(frozen=True)
class CatalogScreen:
    text: str
    markup: InlineKeyboardMarkup
    photo: str | None = None
    product_ref: tuple[str, str] | None = None
    # Metadatos internos para navegación y pruebas; nunca se interpolan en la ficha.
    position: int | None = None
    total: int | None = None
    page: int | None = None
    pages: int | None = None
    html_text: str | None = None
    # Solo para originales que exceden el límite del mensaje, sin recortes.
    document_text: str | None = None


class CatalogView:
    def __init__(self, service: CatalogService, *,
                 custom_icons: Mapping[tuple[str, str], str] | None = None,
                 custom_icons_enabled: bool = False, show_provider: bool = False) -> None:
        self.service = service
        self.custom_icons = dict(custom_icons or {})
        self.custom_icons_enabled = custom_icons_enabled
        # `show_provider` se admite por compatibilidad, sin exponer el proveedor.

    def _product_button(self, item: CatalogItem, page: int, *, show_provider: bool = False, language="es") -> InlineKeyboardButton:
        product = item.product
        label = f"{short_text(product.name, 120)} · {item.sale_price} · Stock: {short_text(stock_text(product, language), 40)}"
        style = ("success" if product.stock > 0 else "danger") if product.market_current is True and product.stock is not None else None
        custom = self.custom_icons.get((item.provider_id, product.external_id))
        if self.custom_icons_enabled and CUSTOM_EMOJI_SUPPORTED and isinstance(custom, str) and custom.isascii() and custom.isdigit():
            return button(label, callback_data=f"catalog:show:{item.key}:{page}", style=style, icon_custom_emoji_id=custom)
        # `emoji` también puede ser un código (chatgpt, gmail, etc.). El nombre
        # comercial completo, incluidos sus propios emojis, viene solo de `name`.
        return button(label, callback_data=f"catalog:show:{item.key}:{page}", style=style)

    def _list(self, items: tuple[CatalogItem, ...], page: int, warning: str, language="es") -> CatalogScreen:
        t = lambda source, **values: tr(language, source, **values)
        total_pages = (len(items) + PAGE_SIZE - 1) // PAGE_SIZE
        if page >= total_pages:
            return CatalogScreen(t("Esta página no está disponible. Vuelve a abrir Productos."), back_menu(language))
        selected = items[page * PAGE_SIZE:(page + 1) * PAGE_SIZE]
        rows = [[self._product_button(item, page, language=language)] for item in selected]
        rows.extend(pagination_rows(page, total_pages, lambda target: f"catalog:list:{target}"))
        rows.append([InlineKeyboardButton(t("⬅️ Volver a tienda"), callback_data="menu:shop"),
                     InlineKeyboardButton(t("Menú principal"), callback_data="menu:home")])
        text = t("JV Supply | Productos") + "\n\n" + t("Selecciona un producto para ver sus detalles.")
        return CatalogScreen(text + warning, InlineKeyboardMarkup(rows), total=len(items), page=page, pages=total_pages)

    async def render(self, data: str, language="es") -> CatalogScreen:
        t = lambda source, **values: tr(language, source, **values)
        try:
            items, failed = await self.service.items()
        except ProviderError:
            return CatalogScreen(t("El catálogo no está disponible temporalmente. Inténtalo más tarde."), back_menu(language))
        if not items:
            message = "El catálogo no está disponible temporalmente. Inténtalo más tarde." if failed else "Estamos preparando el catálogo. Vuelve a consultar pronto."
            return CatalogScreen(t(message), back_menu(language))
        warning = "\n" + t("Parte del catálogo no está disponible temporalmente.") if failed else ""
        parts = data.split(":")
        try:
            if data == "menu:products":
                return self._list(items, 0, warning, language)
            if len(parts) == 3 and parts[:2] in (["catalog", "list"], ["catalog", "refresh"]):
                return self._list(items, page_number(parts[2]), warning, language)
            valid_card = len(parts) in (3, 4) and parts[:2] in (["catalog", "show"], ["catalog", "item"])
            valid_detail = len(parts) in (4, 5) and parts[:2] == ["catalog", "details"]
            valid_preview = len(parts) in (4, 5) and parts[0] == "catalog" and parts[1] in STAGES
            if not valid_card and not valid_detail and not valid_preview:
                raise ValueError
            index = next((position for position, item in enumerate(items) if item.key == parts[2]), -1)
            if index < 0:
                return CatalogScreen(t("Este producto ya no está disponible. Vuelve a consultar el catálogo."), back_menu(language))
            page = page_number(parts[3]) if (valid_card and len(parts) == 4) or ((valid_detail or valid_preview) and len(parts) == 5) else index // PAGE_SIZE
            if page >= (len(items) + PAGE_SIZE - 1) // PAGE_SIZE:
                raise ValueError
            detail_page = page_number(parts[-1]) if valid_detail else None
            quantity = quantity_value(parts[-1]) if valid_preview else None
        except ValueError:
            return CatalogScreen(t("Esta opción no está disponible. Vuelve al catálogo."), back_menu(language))
        item = items[index]
        product = item.product
        heading = product.name
        metadata = dict(position=index+1, total=len(items), page=page, pages=(len(items)+PAGE_SIZE-1)//PAGE_SIZE)
        if valid_preview:
            text, markup = render_preview(item, parts[1], quantity, page, language)
            return CatalogScreen(text, markup, **metadata)
        if detail_page is not None:
            full = product.description or t("No hay una descripción disponible.")
            detail_heading = heading + "\n\n"
            text = detail_heading + full
            html_text = escape(detail_heading, quote=False) + "<blockquote>" + escape(full, quote=False) + "</blockquote>"
            document_text = None
            if text_size(text) > MESSAGE_LIMIT:
                logger.warning("[DETALLES] Texto íntegro supera el límite de Telegram | Sin recortes ni división")
                text = detail_heading + t("La descripción completa supera el límite de un mensaje de Telegram. No se ha recortado ni dividido.") + "\n\n" + t("La descripción completa está en el archivo adjunto.")
                html_text = None
                document_text = full
            # Los callbacks antiguos de secciones abren ahora siempre el texto completo.
            rows = [[InlineKeyboardButton(t("⬅️ Volver a ficha"), callback_data=f"catalog:show:{item.key}:{page}")]]
            return CatalogScreen(text, InlineKeyboardMarkup(rows), html_text=html_text, document_text=document_text, **metadata)
        stock = stock_text(product, language)
        summary = [t("Precio: {price}", price=item.sale_price), t("Stock: {stock}", stock=short_text(stock,80))]
        if product.sold is not None and product.market_current is True:
            summary.append(t("Vendidos: {sold}", sold=short_text(str(product.sold),80)))
        text = f"{heading}\n\n" + "\n".join(summary) + "\n\n" + t("Las compras y los pagos todavía están desactivados.")
        html_text = None
        document_text = None
        rows = [[button(t("Comprar ahora"), callback_data=f"catalog:quantity:{item.key}:{page}:1", style="success")]]
        if product.description:
            full_text = text + "\n\n" + product.description
            if text_size(full_text) <= MESSAGE_LIMIT:
                html_text = escape(text, quote=False) + "\n\n<blockquote>" + escape(product.description, quote=False) + "</blockquote>"
                text = full_text
            else:
                text += "\n\n" + t("La descripción completa está en el archivo adjunto.")
                document_text = product.description
        rows.append([InlineKeyboardButton(t("Volver a productos"), callback_data=f"catalog:list:{page}")])
        return CatalogScreen(text, InlineKeyboardMarkup(rows), html_text=html_text, document_text=document_text, **metadata)
