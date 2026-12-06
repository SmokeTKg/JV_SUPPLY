"""Saldo e intenciones de recarga. No contiene cobros ni acreditación pública."""

import asyncio
import logging
import re
import secrets
import time
from dataclasses import dataclass, replace
from datetime import datetime, UTC
from decimal import Decimal

from telegram import InlineKeyboardMarkup

from .buttons import button
from .catalog_ui import CatalogScreen, page_number
from .config import Settings
from .i18n import tr
from .wallet import WalletIntegrityError, cents_money, parse_topup_amount
from .payments import PaymentAttempts
from .payment_ui import demo_result, method_markup, shared_receive_notice


logger = logging.getLogger(__name__)
KINDS = {"credit": "Crédito", "debit": "Débito", "refund": "Reembolso", "topup": "Solicitud de recarga",
         "purchase": "Compra con Wallet",
         "admin_credit": "Ajuste de crédito", "admin_debit": "Ajuste de débito"}
STATES = {"pending": "Pendiente", "confirmed": "Confirmado", "rejected": "Rechazado", "cancelled": "Cancelado",
          "recorded": "Registrado (histórico)", "verifying": "Verificando", "paid": "Pagado",
          "expired": "Vencido", "failed": "Fallido"}


@dataclass(frozen=True)
class TopupDraft:
    token: str
    expires_at: float
    anchor_id: int | None
    reply_id: int | None = None
    stage: str = "amount"
    amount: Decimal | None = None
    last_message_id: int = 0


class WalletView:
    def __init__(self, wallet, settings=None, *, clock=time.monotonic, payments=None, deposits=None):
        self.wallet, self.settings, self.clock = wallet, settings or Settings(), clock
        self.settings.validate_wallet()
        self.drafts = {}
        self.payments = payments if payments is not None else PaymentAttempts(wallet.database)
        self.deposits = deposits

    def session(self, owner):
        for key, value in tuple(self.drafts.items()):
            if value.expires_at <= self.clock():
                self.drafts.pop(key, None)
        return self.drafts.get(owner)

    def clear(self, owner):
        self.drafts.pop(owner, None)

    def bind(self, owner, message):
        draft = self.session(owner)
        value = getattr(message, "message_id", None)
        if draft is not None and type(value) is int:
            self.drafts[owner] = replace(draft, reply_id=value)

    @staticmethod
    def _back(language):
        return [button(tr(language, "⬅️ Mi saldo"), callback_data="menu:balance")]

    def _blocked(self, language):
        text = tr(language, "Recargar saldo") + "\n\n" + tr(language, "Las recargas todavía no están disponibles. No envíes dinero; te informaremos cuando el servicio esté habilitado.")
        return CatalogScreen(text, InlineKeyboardMarkup([[*self._back(language), button(tr(language, "Menú principal"), callback_data="menu:home")]]))

    def _pending(self, operation, language, *, attempt=None, deposit=None):
        t = lambda source, **values: tr(language, source, **values)
        text = t("Solicitud de recarga") + "\n\n" + t("Importe: {price}", price="$"+str(cents_money(operation["amount_cents"])))
        text += "\n" + t("Estado: {state}", state=t(STATES[attempt.status if attempt else operation["status"]]))
        text += "\n" + t("Referencia: {reference}", reference=operation["id"])
        text += "\n\n" + t("Esta solicitud no aumenta tu saldo. Los cobros y las recargas reales siguen desactivados.")
        if attempt:
            if attempt.method == 'usdt_bep20':
                text += '\nUSDT (BEP20)\n'+t('Red: BNB Smart Chain (BEP20)')
                text += '\n'+t('Pedido: #{id}',id=attempt.id)
                text += '\n'+t('Vence: {time}',time=datetime.fromtimestamp(attempt.expires_at,UTC).strftime('%Y-%m-%d %H:%M UTC'))
            text += "\n\n" + t("El pago todavía no está disponible.")
            text += shared_receive_notice(deposit,language)
        markup = (method_markup(lambda method: f"topup:{method}:{operation['id']}", topup=True)
                  if operation["status"] == "pending" and attempt is None else InlineKeyboardMarkup([self._back(language)]))
        return CatalogScreen(text, markup)

    async def _pending_screen(self, operation, language, *, attempt=None):
        deposit = (await asyncio.to_thread(self.deposits.get,operation['user_id'],attempt.id)
                   if self.deposits is not None and attempt is not None else None)
        return self._pending(operation,language,attempt=attempt,deposit=deposit)

    async def render(self, data, user_id, language="es"):
        t = lambda source, **values: tr(language, source, **values)
        try:
            if data == "menu:balance":
                available = await asyncio.to_thread(self.wallet.available, user_id)
                rows = [[button(t("Historial de movimientos"), callback_data="wallet:history:0", style="primary")],
                        [button(t("Menú principal"), callback_data="menu:home")]]
                if self.settings.topup_requests_enabled:
                    rows.insert(1, [button(t("Recargar saldo"), callback_data="menu:topup", style="primary")])
                return CatalogScreen("JV Supply | "+t("Mi saldo")+"\n\n"+t("Saldo disponible: {price}", price="$"+str(available)),
                    InlineKeyboardMarkup(rows))
            if data == "menu:topup":
                return self._blocked(language)
            parts = data.split(":")
            if len(parts) != 3 or parts[:2] != ["wallet", "history"]:
                raise ValueError
            result = await asyncio.to_thread(self.wallet.history, user_id, page_number(parts[2]))
            text = "JV Supply | "+t("Historial de movimientos")
            if not result["total"]:
                text += "\n\n"+t("Aún no tienes movimientos.")
            else:
                text += "\n"+t("Página {page}/{pages}", page=result["page"]+1, pages=result["pages"])
                for item in result["items"]:
                    date = datetime.fromisoformat(item["created_at"].replace("Z", "+00:00")).astimezone(UTC).strftime("%Y-%m-%d %H:%M UTC")
                    status = item["status"]
                    if item["kind"] == "topup":
                        attempt = await asyncio.to_thread(self.payments.topup_attempt, user_id, item["reference"])
                        if attempt is not None:
                            status = attempt.status
                    text += "\n\n"+t(KINDS[item["kind"]])+" · "+str(item["amount"])+"\n"+t(STATES[status])
                    text += "\n"+t("Fecha")+": "+date+"\n"+t("Referencia: {reference}", reference=item["reference"])
            rows, arrows = [], []
            if result["page"]:
                arrows.append(button("⬅️", callback_data=f"wallet:history:{result['page']-1}"))
            if result["page"]+1 < result["pages"]:
                arrows.append(button("➡️", callback_data=f"wallet:history:{result['page']+1}"))
            if arrows:
                rows.append(arrows)
            rows.extend([[button(t("Recargar saldo"), callback_data="menu:topup", style="primary"), *self._back(language)],
                         [button(t("Menú principal"), callback_data="menu:home")]])
            return CatalogScreen(text, InlineKeyboardMarkup(rows))
        except WalletIntegrityError:
            logger.warning("[SALDO] Historial inconsistente; sin operaciones monetarias")
            return CatalogScreen(t("El saldo requiere revisión interna. No se ha realizado ninguna operación."), InlineKeyboardMarkup([self._back(language)]))
        except (ValueError, ArithmeticError):
            return CatalogScreen(t("Esta opción no está disponible. Vuelve al menú principal."), InlineKeyboardMarkup([self._back(language)]))

    async def action(self, data, owner, message, language):
        t = lambda source, **values: tr(language, source, **values)
        if data in ("menu:topup", "topup:start"):
            self.clear(owner)
            if not self.settings.topup_requests_enabled:
                return self._blocked(language)
            if len(self.drafts) >= 2048:
                self.session(owner)
                if len(self.drafts) >= 2048:
                    self.drafts.pop(next(iter(self.drafts)))
            draft = TopupDraft(secrets.token_hex(16), self.clock()+600, getattr(message, "message_id", None))
            self.drafts[owner] = draft
            text = t("Recargar saldo")+"\n\n"+t("Introduce el importe en USD ({minimum}–{maximum}). Máximo dos decimales.",
                minimum=self.settings.topup_min_usd, maximum=self.settings.topup_max_usd)
            text += "\n\n"+t("Solo se prepara una solicitud. No envíes dinero: los cobros y las recargas reales siguen desactivados.")
            return CatalogScreen(text, InlineKeyboardMarkup([[button(t("Cancelar"), callback_data="topup:cancel:"+draft.token)]]))
        parts = data.split(":")
        if len(parts) >= 2 and parts[1] in ('binance','draftbinance'):
            return self._blocked(language)
        if (len(parts) == 3 and parts[0] == 'topup' and parts[1] == 'draftusdt'
                and re.fullmatch(r'[a-f0-9]{32}', parts[2]) and owner[0] == owner[1]):
            token = parts[2]
            previous = await asyncio.to_thread(self.wallet.by_key, owner[0], 'topup:'+token)
            if previous is not None and previous['kind'] == 'topup':
                attempt = await asyncio.to_thread(self.payments.topup_attempt, owner[0], previous['id'])
                return await self._pending_screen(previous, language, attempt=attempt)
            draft = self.session(owner)
            if (not self.settings.topup_requests_enabled or draft is None or draft.stage != 'confirm'
                    or not secrets.compare_digest(draft.token, token)
                    or getattr(message, 'message_id', None) != draft.reply_id):
                return CatalogScreen(t('La solicitud ha caducado. Abre Recargar saldo de nuevo.'), InlineKeyboardMarkup([self._back(language)]))
            method = 'usdt_bep20'
            claimed = replace(draft, stage='recording')
            self.drafts[owner] = claimed
            try:
                if self.deposits is not None:
                    operation, attempt = await asyncio.to_thread(self.deposits.request_topup, owner[0], draft.amount, token,
                        minimum=self.settings.topup_min_usd, maximum=self.settings.topup_max_usd)
                else:
                    operation, attempt = await asyncio.to_thread(self.payments.request_topup, self.wallet, owner[0], method, draft.amount, token,
                        minimum=self.settings.topup_min_usd, maximum=self.settings.topup_max_usd)
            except Exception:
                if self.session(owner) is claimed:
                    self.drafts[owner] = draft
                raise
            if self.session(owner) is claimed:
                self.clear(owner)
            return await self._pending_screen(operation, language, attempt=attempt)
        if (len(parts) == 3 and parts[0] == "topup" and parts[1] == "usdt"
                and re.fullmatch(r"[a-f0-9]{32}", parts[2]) and owner[0] == owner[1]):
            operation = await asyncio.to_thread(self.wallet.operation, owner[0], parts[2])
            if operation is not None and operation["kind"] == "topup" and operation["status"] == "pending":
                created = datetime.fromisoformat(operation["created_at"].replace("Z", "+00:00"))
                ttl = min(600, int(created.timestamp()+600-self.payments.clock()))
                if ttl > 0:
                    method = "usdt_bep20"
                    if self.deposits is not None:
                        attempt = await asyncio.to_thread(self.deposits.select_topup, owner[0], operation['id'], ttl=ttl)
                        deposit = await asyncio.to_thread(self.deposits.get,owner[0],attempt.id)
                        if deposit and deposit.get('address_mode')=='shared':
                            return self._pending(operation,language,attempt=attempt,deposit=deposit)
                    else:
                        await asyncio.to_thread(self.payments.create, owner[0], method, cents_money(operation["amount_cents"]),
                            "topup", operation["id"], "topup-method:"+operation["id"]+":"+method, ttl=ttl)
                    return demo_result(language)
            return CatalogScreen(t("La solicitud ha caducado. Abre Recargar saldo de nuevo."), InlineKeyboardMarkup([self._back(language)]))
        if len(parts) != 3 or parts[1] not in ("confirm", "cancel") or not re.fullmatch(r"[a-f0-9]{32}", parts[2]):
            return CatalogScreen(t("La solicitud ha caducado. Abre Recargar saldo de nuevo."), InlineKeyboardMarkup([self._back(language)]))
        token = parts[2]
        if parts[1] == "confirm":
            previous = await asyncio.to_thread(self.wallet.by_key, owner[0], "topup:"+token)
            if previous is not None and previous["kind"] == "topup":
                return self._pending(previous, language)
        draft = self.session(owner)
        if (draft is None or not secrets.compare_digest(draft.token, token)
                or getattr(message, "message_id", None) not in (draft.anchor_id, draft.reply_id)):
            return CatalogScreen(t("La solicitud ha caducado. Abre Recargar saldo de nuevo."), InlineKeyboardMarkup([self._back(language)]))
        if parts[1] == "cancel":
            self.clear(owner)
            return CatalogScreen(t("Solicitud cancelada."), InlineKeyboardMarkup([self._back(language)]))
        if not self.settings.topup_requests_enabled:
            self.clear(owner)
            return self._blocked(language)
        if draft.stage != "confirm" or getattr(message, "message_id", None) != draft.reply_id:
            return CatalogScreen(t("La solicitud ha caducado. Abre Recargar saldo de nuevo."), InlineKeyboardMarkup([self._back(language)]))
        operation = await asyncio.to_thread(self.wallet.request_topup, owner[0], draft.amount, "topup:"+token,
            minimum=self.settings.topup_min_usd, maximum=self.settings.topup_max_usd)
        self.clear(owner)
        return self._pending(operation, language)

    async def receive(self, update, language):
        user, chat, message = update.effective_user, update.effective_chat, update.effective_message
        if not user or not chat or chat.type != "private" or chat.id != user.id or not message:
            return None
        owner = (user.id, chat.id)
        draft = self.session(owner)
        text = getattr(message, "text", None)
        if (draft is None or draft.stage != "amount" or not isinstance(text, str) or text.startswith("/")
                or getattr(update, "edited_message", None) or getattr(message, "forward_origin", None) or getattr(message, "via_bot", None)):
            return None
        message_id = getattr(message, "message_id", 0)
        reply = getattr(message, "reply_to_message", None)
        if (type(message_id) is not int or message_id <= max(draft.last_message_id, draft.anchor_id or 0)
                or reply is not None and getattr(reply, "message_id", None) not in (draft.anchor_id, draft.reply_id)):
            return None
        t = lambda source, **values: tr(language, source, **values)
        try:
            amount = parse_topup_amount(text, self.settings.topup_min_usd, self.settings.topup_max_usd)
            self.drafts[owner] = replace(draft, amount=amount, stage="confirm", last_message_id=message_id)
            text = t("Selecciona el método de pago.")+"\n"+t("Total: {price}", price=f"${amount:.2f} USD")
            return CatalogScreen(text, method_markup(lambda method: f"topup:draft{method}:{draft.token}", topup=True))
        except ValueError:
            self.drafts[owner] = replace(draft, last_message_id=message_id)
            text = t("Importe inválido. Introduce entre {minimum} y {maximum} USD, con un máximo de dos decimales.",
                     minimum=self.settings.topup_min_usd, maximum=self.settings.topup_max_usd)
            rows = [[button(t("Cancelar"), callback_data="topup:cancel:"+draft.token)]]
        return CatalogScreen(text, InlineKeyboardMarkup(rows))
