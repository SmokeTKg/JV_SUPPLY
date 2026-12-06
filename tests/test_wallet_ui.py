"""Saldo y solicitudes con Telegram simulado y SQLite temporal, nunca dinero real."""

import tempfile
import unittest
from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from telegram import CallbackQuery, Chat, Message, Update, User

from jv_supply.bot import BotHandlers
from jv_supply.config import Settings
from jv_supply.db.database import Database
from jv_supply.users import UserRepository
from tests.ui_assertions import require_callback
from tests.test_catalog import FakeProvider
from tests.test_restock_store import verified
from jv_supply.providers.base import ProviderRegistry


class WalletUiTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.database=Database(Path(temp.name)/"ui-wallet.sqlite3")
        self.database.initialize()
        self.settings=Settings(topup_requests_enabled=True)
        self.provider=FakeProvider((verified(stock="5"),))
        self.provider.provider_id="canboso"
        self.handlers=BotHandlers(self.settings,self.database,ProviderRegistry((self.provider,)))
        for user in (101,202):
            self.handlers.users.register(user,"Cliente",None)
        self.now=[1000.0]
        self.handlers.wallet_view.clock=lambda:self.now[0]
        self.sequence=100

    @staticmethod
    def telegram_message(message_id,text=None):
        # Ambos mensajes respetan la API real, incluido el devuelto por reply_text.
        message=Mock(spec_set=Message)
        message.message_id=message_id
        message.text=text
        message.photo=()
        message.document=None
        message.reply_to_message=None
        message.forward_origin=None
        message.via_bot=None
        message.reply_text=AsyncMock(spec=Message.reply_text)
        message.reply_photo=AsyncMock(spec=Message.reply_photo)
        message.reply_document=AsyncMock(spec=Message.reply_document)
        return message

    def message(self,text=None):
        self.sequence+=1
        message=self.telegram_message(self.sequence,text)
        self.sequence+=1
        message.reply_text.return_value=self.telegram_message(self.sequence)
        return message

    def update(self,data=None,*,user=101,chat_id=None,kind="private",message=None):
        message=message or self.message()
        query=None
        if data is not None:
            query=Mock(spec_set=CallbackQuery)
            query.data=data
            query.message=message
            query.answer=AsyncMock(spec=CallbackQuery.answer)
            query.edit_message_text=AsyncMock(spec=CallbackQuery.edit_message_text)
            query.edit_message_media=AsyncMock(spec=CallbackQuery.edit_message_media)
            query.edit_message_reply_markup=AsyncMock(spec=CallbackQuery.edit_message_reply_markup)
        return SimpleNamespace(callback_query=query,effective_message=message,
            effective_user=SimpleNamespace(id=user,first_name="Cliente",username=None),
            effective_chat=SimpleNamespace(id=user if chat_id is None else chat_id,type=kind))

    async def click(self,route,**kwargs):
        update=self.update(route,**kwargs)
        await self.handlers.callback(update,None)
        update.effective_message.reply_text.assert_not_awaited()
        update.callback_query.edit_message_text.assert_awaited_once()
        return update,update.callback_query.edit_message_text.call_args.kwargs

    async def amount(self,text,*,user=101):
        update=self.update(user=user,message=self.message(text))
        await self.handlers.purchase_message(update,None)
        return update

    async def draft(self,amount="12.34",user=101):
        await self.click("menu:topup",user=user)
        update=await self.amount(amount,user=user)
        update.effective_message.reply_text.assert_awaited_once()
        call=update.effective_message.reply_text.call_args
        return update,call

    async def confirm(self,amount="12.34",user=101):
        update,call=await self.draft(amount,user)
        # Compatibilidad del callback publicado de fase 1, sin exigir su boton
        # en el recorrido nuevo importe -> metodo -> solicitud pendiente.
        route='topup:confirm:'+self.handlers.wallet_view.session((user,user)).token
        target=update.effective_message.reply_text.return_value
        return await self.click(route,user=user,message=target)

    def operations(self):
        with self.database.connect() as connection:
            return tuple(connection.execute("SELECT COUNT(*) FROM "+t).fetchone()[0]
                         for t in ("wallet_operations","wallet_movements","orders"))

    async def test_balance_menu_is_zero_usd_with_topup_entry_when_requests_are_enabled(self):
        update,screen=await self.click("menu:balance")
        self.assertEqual(screen["text"],"JV Supply | Mi saldo\n\nSaldo disponible: $0.00 USD")
        self.assertEqual([b.text for row in screen["reply_markup"].inline_keyboard for b in row],
                         ["Historial de movimientos","Recargar saldo","Menú principal"])
        self.assertEqual(self.operations(),(0,0,0))

    async def test_empty_history_is_clear_and_preserves_topup_entry(self):
        _,screen=await self.click("wallet:history:0")
        self.assertIn("Aún no tienes movimientos.",screen["text"])
        self.assertEqual(require_callback(screen["reply_markup"],text="Recargar saldo"),"menu:topup")
        self.assertFalse(any(b.text in ("⬅️","➡️") for row in screen["reply_markup"].inline_keyboard for b in row))

    async def test_native_balance_command_uses_same_view_and_ignores_forged_target_arguments(self):
        self.handlers.wallet.request_topup(202,Decimal("99.99"),"PRIVATE-OTHER")
        _,expected=await self.click("menu:balance")
        update=self.update(message=self.message("/saldo 202"))
        await self.handlers.balance_command(update,SimpleNamespace(args=["202"]))
        self.assertEqual(update.effective_message.reply_text.call_args.args[0],expected["text"])
        self.assertEqual(update.effective_message.reply_text.call_args.kwargs["reply_markup"],expected["reply_markup"])
        self.assertNotIn("99.99",expected["text"])

    async def test_default_disabled_requests_never_collect_amount_or_create_operations(self):
        self.handlers=BotHandlers(Settings(),self.database,ProviderRegistry((self.provider,)))
        _,screen=await self.click("menu:topup")
        self.assertIn("todavía no están disponibles",screen["text"])
        self.assertIn("No envíes dinero",screen["text"])
        update=await self.amount("10")
        update.effective_message.reply_text.assert_not_awaited()
        self.assertEqual(self.operations(),(0,0,0))

    async def test_amount_confirmation_pending_request_never_increases_balance(self):
        update,screen=await self.confirm()
        self.assertIn("Importe: $12.34 USD",screen["text"])
        self.assertIn("Estado: Pendiente",screen["text"])
        self.assertIn("no aumenta tu saldo",screen["text"])
        self.assertNotIn("Confirmar solicitud",[b.text for row in screen["reply_markup"].inline_keyboard for b in row])
        self.assertEqual(self.operations(),(1,0,0))
        self.assertEqual(str(self.handlers.wallet.available(101)),"0.00 USD")

    async def test_repeated_confirmation_is_idempotent_even_after_restart(self):
        update,first=await self.confirm()
        route=update.callback_query.data
        _,second=await self.click(route,message=update.callback_query.message)
        self.assertEqual(first,second)
        self.handlers=BotHandlers(self.settings,self.database,ProviderRegistry((self.provider,)))
        _,third=await self.click(route,message=update.callback_query.message)
        self.assertEqual(third,first)
        self.assertEqual(self.operations(),(1,0,0))

    async def test_invalid_amounts_explain_error_and_can_retry_without_restarting(self):
        for raw in ("0","-1","1.001","500.01","text","NaN","1e2"):
            await self.click("menu:topup")
            invalid=await self.amount(raw)
            self.assertIn("Importe inválido",invalid.effective_message.reply_text.call_args.args[0])
            self.assertEqual(self.handlers.wallet_view.session((101,101)).stage,"amount")
            valid=await self.amount("1.00")
            self.assertIn("Selecciona el método de pago.",valid.effective_message.reply_text.call_args.args[0])
            self.assertEqual(self.operations(),(0,0,0))

    async def test_confirmation_is_bound_to_correct_message_and_owner(self):
        update,call=await self.draft()
        route='topup:confirm:'+self.handlers.wallet_view.session((101,101)).token
        _,wrong=await self.click(route,message=self.message())
        self.assertIn("caducado",wrong["text"])
        _,foreign=await self.click(route,user=202,message=update.effective_message.reply_text.return_value)
        self.assertIn("caducado",foreign["text"])
        self.assertEqual(self.operations(),(0,0,0))

    async def test_topup_sessions_are_isolated_between_users(self):
        await self.click("menu:topup",user=101)
        await self.click("menu:topup",user=202)
        await self.amount("5.00",user=101)
        await self.amount("6.00",user=202)
        self.assertEqual(self.handlers.wallet_view.session((101,101)).amount,Decimal(5))
        self.assertEqual(self.handlers.wallet_view.session((202,202)).amount,Decimal(6))
        self.assertNotEqual(self.handlers.wallet_view.session((101,101)).token,self.handlers.wallet_view.session((202,202)).token)

    async def test_cancel_and_expiry_clear_draft_without_ledger_changes(self):
        update,screen=await self.click("menu:topup")
        route=require_callback(screen["reply_markup"],text="Cancelar")
        await self.click(route,message=update.callback_query.message)
        self.assertIsNone(self.handlers.wallet_view.session((101,101)))
        await self.click("menu:topup")
        self.now[0]+=601
        message=await self.amount("5")
        message.effective_message.reply_text.assert_not_awaited()
        self.assertIsNone(self.handlers.wallet_view.session((101,101)))
        self.assertEqual(self.operations(),(0,0,0))

    async def test_history_paginates_states_without_other_users_references_or_private_keys(self):
        for index in range(11):
            self.handlers.wallet.request_topup(101,Decimal(index+1),f"PRIVATE-{index}")
        other=self.handlers.wallet.request_topup(202,Decimal(99),"SECRET-OTHER")
        for page in range(3):
            _,screen=await self.click(f"wallet:history:{page}")
            self.assertIn(f"Página {page+1}/3",screen["text"])
            self.assertNotIn(other["id"],screen["text"])
            self.assertNotIn("PRIVATE-",screen["text"])
            self.assertLess(len(screen["text"]),4096)

    async def test_english_wallet_and_request_flow_keep_original_amounts(self):
        self.handlers.preferences.set_language(101,"en")
        _,balance=await self.click("menu:balance")
        self.assertEqual(balance["text"],"JV Supply | My balance\n\nAvailable balance: $0.00 USD")
        await self.click("menu:topup")
        update=await self.amount("12,34")
        self.assertIn("Select a payment method.",update.effective_message.reply_text.call_args.args[0])
        route=require_callback(update.effective_message.reply_text.call_args.kwargs["reply_markup"],text="USDT (BEP20)")
        _,pending=await self.click(route,message=update.effective_message.reply_text.return_value)
        self.assertIn("Amount: $12.34 USD",pending["text"])
        self.assertIn("Status: Pending",pending["text"])

    async def test_group_channel_and_mismatched_private_access_are_rejected_before_reading(self):
        for kind,chat_id in (("group",-1),("channel",-1),("private",202)):
            update=self.update("menu:balance",kind=kind,chat_id=chat_id)
            with patch.object(self.handlers.wallet,"available",side_effect=AssertionError("No leer otro saldo")):
                await self.handlers.callback(update,None)
            update.callback_query.edit_message_text.assert_not_awaited()
            update.effective_message.reply_text.assert_not_awaited()

    async def test_forged_credit_and_other_owner_history_callbacks_cannot_create_funds(self):
        for route in ("wallet:credit:100","wallet:history:0:202","topup:confirm:"+"a"*32,"wallet:admin:credit"):
            await self.click(route)
        self.assertEqual(self.operations(),(0,0,0))
        self.assertEqual(str(self.handlers.wallet.available(101)),"0.00 USD")

    async def test_buy_now_clears_topup_draft_and_keeps_demo_payment_disabled(self):
        await self.click("menu:topup")
        item=(await self.handlers.catalog.service.items())[0][0]
        update=self.update("catalog:show:"+item.key)
        await self.handlers.callback(update,None)
        self.assertIsNone(self.handlers.wallet_view.session((101,101)))
        self.assertEqual(self.handlers.purchases.get((101,101)).stage,"quantity")
        incoming=await self.amount("1")
        call=incoming.effective_message.reply_text.call_args
        buttons=[b for row in call.kwargs["reply_markup"].inline_keyboard for b in row]
        self.assertEqual([b.text for b in buttons],["Wallet","USDT (BEP20)"])
        self.assertIn('Selecciona el método de pago:',call.args[0])
        self.assertIsNone(self.handlers.purchases.get((101,101)).selected_method)
        self.assertEqual(self.operations(),(0,0,0))

    async def test_topup_start_clears_buy_now_and_commands_clear_only_transient_sessions(self):
        item=(await self.handlers.catalog.service.items())[0][0]
        await self.handlers.callback(self.update("catalog:show:"+item.key),None)
        await self.click("menu:topup")
        self.assertIsNone(self.handlers.purchases.get((101,101)))
        await self.handlers.balance_command(self.update(message=self.message("/saldo")),None)
        self.assertIsNone(self.handlers.wallet_view.session((101,101)))
        self.assertEqual(self.operations(),(0,0,0))

    async def test_inconsistent_legacy_balance_is_not_reported_as_zero_or_negative(self):
        with self.database.connect() as connection:
            connection.execute("INSERT INTO wallet_movements(user_id,currency,amount,kind,idempotency_key) VALUES(101,'USD','-5','debit','bad-legacy')")
        _,screen=await self.click("menu:balance")
        self.assertIn("requiere revisión interna",screen["text"])
        self.assertNotIn("$0.00",screen["text"])
        self.assertNotIn("-5",screen["text"])

    def test_reply_messages_match_sdk_contract_and_callback_effective_message(self):
        source=self.message("12.34")
        reply=source.reply_text.return_value
        self.assertNotEqual(source.message_id,reply.message_id)
        real=Message(message_id=999,date=datetime.now(UTC),chat=Chat(101,"private"))
        for message in (real,source,reply):
            with self.subTest(message_id=message.message_id):
                query=CallbackQuery("simulated-query",User(101,"Cliente",False),"private",message=message,data="menu:balance")
                update=Update(1,callback_query=query)
                self.assertIs(update.effective_message,message)
                self.assertIs(update.effective_message,query.message)
                for method in ("reply_text","reply_photo","reply_document"):
                    self.assertTrue(callable(getattr(message,method)))
        for message in (source,reply):
            self.assertIsInstance(message.reply_text,AsyncMock)
            message.reply_text.assert_not_awaited()
            with self.assertRaises(AttributeError):
                message.not_a_telegram_method=AsyncMock()
        update=self.update("menu:balance",message=reply)
        self.assertIs(update.effective_message,update.callback_query.message)


class WalletConfigTests(unittest.TestCase):
    def load(self, values):
        with tempfile.TemporaryDirectory() as directory,patch.dict("os.environ",values,clear=True):
            return Settings.load(Path(directory)/"missing.env")

    def test_demo_requests_default_on_with_safe_limits_and_original_markup(self):
        settings=self.load({})
        self.assertTrue(settings.topup_requests_enabled)
        self.assertEqual((settings.topup_min_usd,settings.topup_max_usd),(Decimal(1),Decimal(500)))
        self.assertEqual(settings.global_markup,Decimal(30))

    def test_request_limits_can_be_configured_without_payment_configuration(self):
        settings=self.load({"TOPUP_REQUESTS_ENABLED":"true","TOPUP_MIN_USD":"2.50","TOPUP_MAX_USD":"100.00"})
        self.assertTrue(settings.topup_requests_enabled)
        self.assertEqual(settings.topup_min_usd,Decimal("2.50"))
        self.assertFalse(settings.restock_enabled)

    def test_invalid_request_settings_fail_closed(self):
        for key,value in (("TOPUP_REQUESTS_ENABLED","yes"),("TOPUP_MIN_USD","0"),("TOPUP_MIN_USD","NaN"),
                          ("TOPUP_MIN_USD","1.001"),("TOPUP_MAX_USD","Infinity"),("TOPUP_MAX_USD","0.50")):
            with self.subTest(key=key,value=value),self.assertRaises(ValueError):
                self.load({key:value})
