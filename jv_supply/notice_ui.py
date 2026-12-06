"""Contexto de apertura del aviso; no modifica mensajes, eventos ni entregas."""

import re
from dataclasses import replace

from telegram import InlineKeyboardMarkup

from .buttons import button, with_callback
from .catalog_ui import page_number
from .i18n import tr
from .purchase_preview import STAGES, quantity_value


def notice_route(data):
    parts = data.split(":")
    if parts[0] == "notice":
        if len(parts) >= 3 and re.fullmatch(r"[a-f0-9]{24}", parts[2]):
            if len(parts) == 3 and parts[1] == "show":
                return f"catalog:show:{parts[2]}", True
            if len(parts) == 4 and parts[1] == "details":
                try:
                    section = page_number(parts[3])
                except ValueError:
                    return "", True
                return f"catalog:details:{parts[2]}:{section}", True
            if len(parts) == 4 and parts[1] in STAGES:
                try:
                    quantity = quantity_value(parts[3])
                except ValueError:
                    return "", True
                return f"catalog:{parts[1]}:{parts[2]}:{quantity}", True
        return "", True
    return data, len(parts) == 3 and parts[:2] == ["catalog", "show"]


def from_notice(screen, language="es"):
    rows = []
    for row in screen.markup.inline_keyboard:
        converted = []
        for original in row:
            parts = (original.callback_data or "").split(":")
            if parts[:2] == ["catalog", "details"]:
                converted.append(with_callback(original, f"notice:details:{parts[2]}:{parts[-1]}"))
            elif parts[:2] == ["catalog", "show"]:
                converted.append(with_callback(original, f"notice:show:{parts[2]}"))
            elif len(parts) == 5 and parts[0] == "catalog" and parts[1] in STAGES:
                converted.append(with_callback(original, f"notice:{parts[1]}:{parts[2]}:{parts[-1]}"))
            elif parts[:2] == ["catalog", "list"]:
                # Un aviso no tiene categoría de origen. Su ficha conserva el
                # mismo regreso simple a tienda, sin añadir menús paralelos.
                converted.append(with_callback(original, "menu:shop"))
        if converted:
            rows.append(converted)
    if not rows:
        rows = [[button(tr(language, "Volver a productos"), callback_data="menu:shop")]]
    return replace(screen, markup=InlineKeyboardMarkup(rows))
