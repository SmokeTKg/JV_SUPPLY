"""Búsquedas de botones con errores de aserción explícitos, nunca StopIteration."""

from html.parser import HTMLParser


def visible_html(text):
    """Decodifica solo el marcado enviado por el bot, preservando etiquetas literales escapadas."""
    class Reader(HTMLParser):
        def __init__(self):
            super().__init__(convert_charrefs=True)
            self.parts = []
        def handle_data(self, value):
            self.parts.append(value)
    reader = Reader()
    reader.feed(text)
    return "".join(reader.parts)


def legacy_details_callback(screen):
    """Ejercita callbacks de mensajes antiguos sin exigir un botón redundante en fichas nuevas."""
    markup = getattr(screen, "markup", screen)
    for row in markup.inline_keyboard:
        for button in row:
            if button.text in ("Ver detalles", "View details"):
                return button.callback_data
    for row in markup.inline_keyboard:
        for button in row:
            parts = (button.callback_data or "").split(":")
            if parts[:2] == ["catalog", "quantity"]:
                return f"catalog:details:{parts[2]}:{parts[3]}:0"
            if parts[:2] == ["shop", "q"]:
                return f"shop:d:{parts[2]}:{parts[3]}:{parts[4]}:{parts[5]}:0"
            if parts[:2] == ["notice", "quantity"]:
                return f"notice:details:{parts[2]}:0"
    raise AssertionError("Falta el identificador contextual del producto para comprobar su callback antiguo de detalles.")


def require_button(markup, *, text=None, callback_prefix=None):
    if text is None and callback_prefix is None:
        raise AssertionError("La búsqueda debe indicar el texto o el prefijo de callback del botón.")
    buttons = [button for row in markup.inline_keyboard for button in row]
    for button in buttons:
        if ((text is None or button.text == text)
                and (callback_prefix is None or (isinstance(button.callback_data, str)
                                                and button.callback_data.startswith(callback_prefix)))):
            return button
    expected = []
    if text is not None:
        expected.append(f"texto {text!r}")
    if callback_prefix is not None:
        expected.append(f"callback que empiece por {callback_prefix!r}")
    available = [button.text for button in buttons]
    raise AssertionError(f"Falta el botón con {' y '.join(expected)}. Botones disponibles: {available!r}")


def require_callback(markup, *, text=None, callback_prefix=None):
    button = require_button(markup, text=text, callback_prefix=callback_prefix)
    if not isinstance(button.callback_data, str) or not button.callback_data:
        raise AssertionError(f"El botón {button.text!r} no tiene un callback válido.")
    return button.callback_data
