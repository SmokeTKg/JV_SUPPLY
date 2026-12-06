"""Tienda por stock verificado, categorías y callbacks con contexto."""

import asyncio
import re
from dataclasses import replace
from decimal import Decimal

from telegram import InlineKeyboardButton as Button, InlineKeyboardMarkup as Markup

from .catalog_ui import CatalogScreen, CatalogView, PAGE_SIZE, page_number
from .i18n import tr
from .product_categories import LABELS, grouped
from .providers.base import ProviderError
from .buttons import button as styled_button, with_callback
from .purchase_preview import quantity_value


FILTERS = {"s": "✅ Disponibles", "z": "❌ Agotados"}


def stock_matches(product, mode):
    """Solo inventario numérico verificado; nunca convierte desconocidos en cero."""
    stock = product.stock
    return (product.market_current is True and isinstance(stock, Decimal) and stock.is_finite()
            and (stock > 0 if mode == "s" else stock == 0 if mode == "z" else False))


def remembered_list(state, category="all"):
    saved = state.get(category, {})
    if not isinstance(saved, dict):
        saved = {}
    mode = saved.get("filter", "s")
    mode = mode if isinstance(mode, str) and mode in FILTERS else "s"
    page = saved.get("page", 0)
    page = page if type(page) is int and 0 <= page <= 999999 else 0
    return f"shop:l:{category}:{mode}:{page}"


def category_pagination_rows(page, pages, language="es"):
    """Compatibilidad interna: la selección completa de categorías ya no se pagina."""
    return []


def category_button_rows(categories, language="es"):
    """Conserva el orden de la clasificación; Otros tiene su propia fila."""
    rows, pending = [], []
    for key in categories:
        value = styled_button(tr(language, LABELS[key]), callback_data=f"shop:c:{key}", style="primary")
        if key == "other":
            if pending:
                rows.append(pending)
                pending = []
            rows.append([value])
        else:
            pending.append(value)
            if len(pending) == 2:
                rows.append(pending)
                pending = []
    if pending:
        rows.append(pending)
    return rows


class ItemSelection:
    def __init__(self, items, failed):
        self.selected, self.failed = items, failed

    async def items(self):
        return self.selected, self.failed


class StoreView:
    def __init__(self, service, preferences):
        self.service, self.preferences = service, preferences

    async def render(self, data, user_id, language="es"):
        t = lambda source, **values: tr(language, source, **values)
        home = [Button(t("Menú principal"), callback_data="menu:home")]
        if data == "menu:shop":
            data = "shop:cats:0"
        elif data in ("shop:classic", "shop:all"):
            data = "shop:l:all:s:0"
        if data == "shop:categories":
            data = "shop:cats:0"
        try:
            items, failed = await self.service.items()
        except ProviderError:
            items, failed = (), True
        categories = grouped(items)
        state = await asyncio.to_thread(self.preferences.state, user_id)
        parts = data.split(":")
        if len(parts) == 3 and parts[:2] == ["shop", "c"]:
            data = f"shop:l:{parts[2]}:s:0"
            parts = data.split(":")
        warning = ""
        if failed:
            warning += "\n\n" + t("Parte del catálogo no está disponible temporalmente.")
        if len(parts) == 3 and parts[:2] == ["shop", "cats"]:
            # Los índices de mensajes antiguos abren el panel completo. No se migra
            # ni se borra la preferencia histórica _grid de SQLite.
            rows = category_button_rows(categories, language)
            rows.append([Button(t("📦 Ver todos los productos"), callback_data=remembered_list(state)), *home])
            text = "JV Supply | " + t("Tienda") + "\n\n" + t("Selecciona una categoría.")
            if not items:
                text += "\n" + t("El catálogo no está disponible temporalmente. Inténtalo más tarde." if failed else "No hay productos en esta vista.")
            return CatalogScreen(text + warning, Markup(rows), total=len(items), page=0, pages=1)
        try:
            action = parts[1]
            if action == "l" and len(parts) == 5:
                category, mode, raw_page = parts[2:]
                key, detail = None, None
            elif action in ("p", "d", "q", "r", "pay") and len(parts) == (6 if action == "p" else 7):
                key, category, mode, raw_page = parts[2:6]
                detail = page_number(parts[6]) if action == "d" else None
                quantity = quantity_value(parts[6]) if action in ("q", "r", "pay") else None
                if not re.fullmatch(r"[a-f0-9]{24}", key):
                    raise ValueError
            else:
                raise ValueError
            page = page_number(raw_page)
            # Los botones antiguos de Todos pasan por la misma separación estricta.
            if mode == "a":
                mode = "s"
            if mode not in FILTERS or category not in ("all", *LABELS):
                raise ValueError
        except (ValueError, IndexError):
            return CatalogScreen(t("La selección ya no existe. Vuelve a categorías."), Markup([[Button(t("⬅️ Volver a categorías"), callback_data="shop:cats:0"), *home]]))
        selected = items if category == "all" else categories.get(category, ())
        selected = tuple(item for item in selected if stock_matches(item.product, mode))
        page = min(page, max(0, (len(selected) - 1) // PAGE_SIZE))
        await asyncio.to_thread(self.preferences.remember, user_id, category, {"filter": mode, "page": page})
        view = CatalogView(ItemSelection(selected, failed))
        if key is None:
            if selected:
                screen = await view.render(f"catalog:list:{page}", language=language)
            else:
                screen = CatalogScreen(t("JV Supply | Productos") + "\n\n" + t("No hay productos en esta vista.") + warning,
                                       Markup([]), total=0, page=0, pages=1)
        else:
            if not any(item.key == key for item in selected):
                screen = CatalogScreen(t("Este producto ya no está disponible. Vuelve a consultar el catálogo."), Markup([
                    [Button(t("⬅️ Volver a productos"), callback_data=f"shop:l:{category}:{mode}:{page}")]]))
            else:
                callback = f"catalog:show:{key}:{page}" if detail is None else f"catalog:details:{key}:{page}:{detail}"
                if action in ("q", "r", "pay"):
                    stage = {"q": "quantity", "r": "summary", "pay": "payment"}[action]
                    callback = f"catalog:{stage}:{key}:{page}:{quantity}"
                screen = await view.render(callback, language=language)
        rows = []
        for row in screen.markup.inline_keyboard:
            transformed = []
            for button in row:
                callback = button.callback_data
                if callback in ("menu:shop", "menu:home"):
                    continue  # El pie contextual se añade solo al listado, nunca a la ficha.
                if callback and callback.startswith("catalog:"):
                    original = callback.split(":")
                    if original[1] in ("list", "refresh"):
                        callback = f"shop:l:{category}:{mode}:{original[2]}"
                    elif original[1] == "show":
                        callback = f"shop:p:{original[2]}:{category}:{mode}:{original[3]}"
                    elif original[1] == "details":
                        callback = f"shop:d:{original[2]}:{category}:{mode}:{original[3]}:{original[4]}"
                    elif original[1] in ("quantity", "summary", "payment"):
                        stage = {"quantity": "q", "summary": "r", "payment": "pay"}[original[1]]
                        callback = f"shop:{stage}:{original[2]}:{category}:{mode}:{original[3]}:{original[4]}"
                transformed.append(with_callback(button, callback))
            if transformed:
                rows.append(transformed)
        # Las fichas y sus pasos conservan un único regreso contextual al producto/listado.
        if key is not None:
            return replace(screen, markup=Markup(rows))
        styles = {"s": "success", "z": "danger"}
        rows.append([styled_button(("▸ " if value == mode else "") + t(label), callback_data=f"shop:l:{category}:{value}:0",
                                   style=styles[value] if value == mode else None) for value, label in FILTERS.items()])
        if category == "all":
            back = Button(t("Categorías"), callback_data="shop:categories")
        else:
            back = Button(t("⬅️ Volver a categorías"), callback_data="shop:cats:0")
        rows.append([back, *home])
        text = t("JV Supply | Productos") + "\n" + t("Página {page}/{pages}", page=page+1, pages=screen.pages) + "\n" + t(FILTERS[mode])
        if not selected:
            text += "\n\n" + t("No hay productos con stock confirmado en esta vista.")
        return replace(screen, text=text+warning, markup=Markup(rows))
