"""Estilos oficiales opcionales; el texto y el callback no dependen del color."""

import inspect

from telegram import InlineKeyboardButton, InlineKeyboardMarkup


STYLE_SUPPORTED = "style" in inspect.signature(InlineKeyboardButton).parameters
STYLES = frozenset(("primary", "success", "danger"))


def button(text, *, style=None, **kwargs):
    if style is not None and style not in STYLES:
        raise ValueError("Estilo de botón no oficial.")
    if STYLE_SUPPORTED and style is not None:
        kwargs["style"] = style
    return InlineKeyboardButton(text, **kwargs)


def with_callback(original, callback):
    # Reescribir una ruta no debe descartar su estilo ni su icono compatible.
    values = original.to_dict()
    text = values.pop("text")
    values["callback_data"] = callback
    return button(text, **values)


def plain_markup(markup):
    """Alternativa explícita para consumidores sin estilos, conservando las rutas."""
    rows = []
    for row in markup.inline_keyboard:
        buttons = []
        for original in row:
            values = original.to_dict()
            values.pop("style", None)
            buttons.append(InlineKeyboardButton(**values))
        rows.append(buttons)
    return InlineKeyboardMarkup(rows)
