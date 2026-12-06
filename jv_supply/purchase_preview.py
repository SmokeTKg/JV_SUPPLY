"""Consulta visual de compra. No importa clientes de proveedor, pedidos ni saldo."""

from dataclasses import dataclass
from decimal import localcontext

from telegram import InlineKeyboardMarkup

from .buttons import button
from .i18n import tr
from .money import Money


STAGES = frozenset(("quantity", "summary", "payment"))
MAX_PREVIEW_QUANTITY = 999


class PreviewUnavailable(ValueError):
    pass


def quantity_value(raw):
    if not isinstance(raw, str) or not raw.isascii() or not raw.isdigit() or len(raw) > 3:
        raise ValueError("Cantidad inválida.")
    value = int(raw)
    if not 1 <= value <= MAX_PREVIEW_QUANTITY:
        raise ValueError("Cantidad fuera de rango.")
    return value


@dataclass(frozen=True)
class PurchasePreview:
    provider_id: str
    original_id: str
    quantity: int
    unit_price: Money
    estimated_total: Money


def quote(item, quantity, *, maximum=MAX_PREVIEW_QUANTITY):
    product = item.product
    if (type(quantity) is not int or not 1 <= quantity <= maximum
            or product.market_current is not True or product.stock is None or product.stock < quantity):
        raise PreviewUnavailable("La cantidad requiere stock actual verificado.")
    unit = item.sale_price.rounded()
    with localcontext() as context:
        context.prec = 40
        total = Money(unit.amount * quantity, unit.currency).rounded()
    return PurchasePreview(item.provider_id, product.external_id, quantity, unit, total)


def render_preview(item, stage, quantity, page, language="es"):
    """Cada paso se recalcula con la oferta actual; ningún callback confirma compras."""
    t = lambda source, **values: tr(language, source, **values)
    back = [button(t("⬅️ Volver a ficha"), callback_data=f"catalog:show:{item.key}:{page}")]
    notice = t("Las compras y los pagos todavía están desactivados.")
    notice += "\n" + t("Esta consulta no crea pedidos, cargos ni reservas.")
    try:
        preview = quote(item, quantity)
    except PreviewUnavailable:
        text = item.product.name + "\n\n" + t("No hay stock confirmado suficiente para esa cantidad.") + "\n\n" + notice
        return text, InlineKeyboardMarkup([back])
    except (ValueError, ArithmeticError):
        return item.product.name + "\n\n" + t("No se puede calcular esta consulta con la cantidad seleccionada.") + "\n\n" + notice, InlineKeyboardMarkup([back])
    heading = {"quantity": "Cantidad", "summary": "Resumen", "payment": "Método de pago"}[stage]
    text = t(heading) + "\n\n" + item.product.name + "\n\n"
    text += t("Precio unitario: {price}", price=preview.unit_price) + "\n"
    text += t("Stock: {stock}", stock=item.product.stock) + "\n"
    text += t("Cantidad: {quantity}", quantity=quantity) + "\n"
    text += t("Total estimado: {price}", price=preview.estimated_total) + "\n\n" + notice
    rows = []
    if stage == "quantity":
        maximum = min(MAX_PREVIEW_QUANTITY, int(item.product.stock))
        choices = sorted({value for value in (1, 2, 3, 5, 10, quantity) if value <= maximum})
        rows.append([button(("✅ " if value == quantity else "") + str(value), callback_data=f"catalog:quantity:{item.key}:{page}:{value}") for value in choices])
        arrows = []
        if quantity > 1:
            arrows.append(button("➖", callback_data=f"catalog:quantity:{item.key}:{page}:{quantity-1}"))
        if quantity < maximum:
            arrows.append(button("➕", callback_data=f"catalog:quantity:{item.key}:{page}:{quantity+1}"))
        if arrows:
            rows.append(arrows)
        rows.append([button(t("Ver resumen"), callback_data=f"catalog:summary:{item.key}:{page}:{quantity}", style="primary")])
    elif stage == "summary":
        rows.append([button(t("Ver estado de pago"), callback_data=f"catalog:payment:{item.key}:{page}:{quantity}", style="primary")])
        rows.append([button(t("Cambiar cantidad"), callback_data=f"catalog:quantity:{item.key}:{page}:{quantity}")])
    else:
        text += "\n\n" + t("No hay métodos de pago habilitados.")
        rows.append([button(t("Volver al resumen"), callback_data=f"catalog:summary:{item.key}:{page}:{quantity}")])
    rows.append(back)
    return text, InlineKeyboardMarkup(rows)
