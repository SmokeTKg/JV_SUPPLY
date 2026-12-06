"""Textos y teclados de navegación, sin operaciones financieras."""

from html import escape
from telegram import InlineKeyboardButton, InlineKeyboardMarkup

from .admin import ADMIN_SECTIONS
from .i18n import EN, tr
from .buttons import button


WELCOME = 'Bienvenido a JV Supply\n\nSelecciona una opción para continuar.'
OPERATIONAL_NOTICE = (
    "Recibirás aquí avisos automáticos de reposiciones y productos nuevos. "
    "Puedes detenerlos con /silenciar y volver a recibirlos con /reanudar."
)
HELP = (
    "Ayuda de JV Supply\n\n/start — Abrir el menú principal.\n/ayuda o /help — Consultar esta ayuda.\n\n"
    "/silenciar — Detener avisos de reposiciones y productos nuevos.\n"
    "/reanudar — Volver a recibir avisos.\n\n"
    "Desde el menú puedes explorar la tienda, consultar tu cuenta, saldo y pedidos, o cambiar el idioma.\n"
    "Las compras, pagos y recargas estarán disponibles en una próxima etapa.\n"
    "Nunca compartas contraseñas ni códigos de acceso.\n\n"
    + OPERATIONAL_NOTICE
)
INFO = ("Información\n\nJV Supply ofrece productos digitales. Las compras y los pagos aún no están habilitados."
        "\n\n" + OPERATIONAL_NOTICE)
MENU_ROWS = (
    (("Tienda", "shop"), ("Mi cuenta", "account")),
    (("Mis pedidos", "orders"), ("Mi saldo", "balance")),
    (("Idioma", "language"),),
)

EN[WELCOME] = 'Welcome to JV Supply\n\nSelect an option to continue.'
EN[OPERATIONAL_NOTICE] = ("You will receive automatic restock and new product notifications here. "
                         "Use /silenciar to stop them and /reanudar to resume them.")
EN[INFO] = ("Information\n\nJV Supply offers digital products. Purchases and payments remain disabled.\n\n" + EN[OPERATIONAL_NOTICE])
EN[HELP] = ("JV Supply Help\n\n/start — Open the main menu.\n/ayuda or /help — Open this help.\n\n"
            "/silenciar — Stop restock and new product notifications.\n/reanudar — Resume notifications.\n\n"
            "Browse the store, account, balance and orders, or change your language from the menu.\n"
            "Purchases, payments and top-ups remain disabled. Never share passwords or access codes.\n\n" + EN[OPERATIONAL_NOTICE])


def main_menu(language="es") -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [button(tr(language,label), callback_data=f"menu:{key}", style="success" if key=="shop" else "primary") for label, key in row]
        for row in MENU_ROWS
    ])


def back_menu(language="es") -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[InlineKeyboardButton(tr(language,"Volver al menú principal"), callback_data="menu:home")]])


def admin_menu(language="es") -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [InlineKeyboardButton(tr(language,label), callback_data=f"admin:{key}")]
        for key, label in ADMIN_SECTIONS.items()
    ] + [[InlineKeyboardButton(tr(language,"Volver al menú principal"), callback_data="menu:home")]])


def welcome_html(language="es"):
    """Resalta solo la primera línea; el resto se mantiene sin adornos."""
    first, separator, second = tr(language, WELCOME).partition("\n\n")
    if not separator:
        raise ValueError("La bienvenida no tiene el separador esperado.")
    return "<b>" + escape(first) + "</b>\n\n" + escape(second)
