"""Selector y checkout de demostración con los mismos fixtures privados de Telegram."""

import asyncio
import unittest
from decimal import Decimal
from unittest.mock import AsyncMock, patch

from telegram import ReplyKeyboardRemove

from jv_supply.bot import BotHandlers
from jv_supply.buttons import plain_markup
from jv_supply.config import Settings
from jv_supply.money import Money
from jv_supply.payment_ui import method_markup
from tests import test_purchase_conversation as checkout_fixtures
from tests import test_wallet_ui as wallet_fixtures
from tests.ui_assertions import require_callback, visible_html


class PaymentCheckoutTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        # Composición para reutilizar mocks sin heredar/duplicar pruebas antiguas.
        self.flow = checkout_fixtures.PurchaseConversationTests()
        self.flow.addCleanup = self.addCleanup
        self.flow.setUp()

    def attempts(self):
        with self.flow.database.connect() as connection:
            return [dict(row) for row in connection.execute("SELECT * FROM payment_attempts ORDER BY created_at,id")]

    async def checkout(self, *, item=None, user=101, quantity="2"):
        update = await self.flow.open(item, user_id=user)
        await self.flow.type_text(quantity, user_id=user)
        return update, self.flow.last()

    async def test_both_providers_and_languages_keep_exact_two_clean_method_names(self):
        items = await self.flow.items()
        for user, language in ((101, "es"), (202, "en")):
            self.flow.handlers.preferences.set_language(user, language)
            for item in (items[0], items[-1]):
                update, screen = await self.checkout(item=item, user=user)
                self.assertEqual([len(row) for row in screen["reply_markup"].inline_keyboard], [1, 1])
                self.assertEqual([b.text for row in screen["reply_markup"].inline_keyboard for b in row],
                                 ["Binance Pay", "USDT (BEP20)"])
                total = "16.00" if item is items[0] else "20.80"
                self.assertEqual(screen["text"], self.flow.expected_payment(total, 2, language=language, name=item.product.name))
                self.assertEqual(self.flow.handlers.preferences.language(user), language)
                update.effective_message.reply_text.assert_awaited_once()

    async def test_notification_still_opens_exact_card_and_preserves_complete_quote(self):
        item = (await self.flow.items())[-1]
        update, screen = await self.checkout(item=item, quantity="1")
        first = self.flow.sent(update.effective_message)
        self.assertIsInstance(first["reply_markup"], ReplyKeyboardRemove)
        self.assertEqual(first["parse_mode"], "HTML")
        reader = checkout_fixtures.QuoteReader()
        reader.feed(first["text"])
        self.assertEqual("".join(reader.quoted), checkout_fixtures.ORIGINAL)
        self.assertTrue(visible_html(first["text"]).startswith(item.product.name+"\n\n"))
        session = self.flow.session()
        self.assertEqual((session.product_key, session.provider_id, session.original_id),
                         (item.key, item.provider_id, item.product.external_id))
        self.assertEqual(session.quoted_total, Money(Decimal("10.40"), "USD"))
        self.assertIn("Total: $10.40 USD", screen["text"])

    async def test_each_method_records_one_unpaid_attempt_and_no_financial_side_effect(self):
        for label, method in (("Binance Pay", "binance_pay"), ("USDT (BEP20)", "usdt_bep20")):
            update, screen = await self.checkout()
            before = self.flow.snapshot(ignore_user_activity=True)
            with patch("httpx.AsyncClient.send", new=AsyncMock(side_effect=AssertionError("No red"))) as network:
                result = await self.flow.click(update, require_callback(screen["reply_markup"], text=label))
                network.assert_not_awaited()
            after = self.flow.snapshot(ignore_user_activity=True)
            previous = before.pop("payment_attempts")
            actual = after.pop("payment_attempts")
            self.assertEqual(len(actual), len(previous)+1)
            previous_events = before.pop('payment_events')
            actual_events = after.pop('payment_events')
            self.assertEqual(len(actual_events), len(previous_events)+1)
            self.assertEqual(actual_events[-1][3], 'pending')
            previous_items = before.pop('checkout_items')
            actual_items = after.pop('checkout_items')
            self.assertEqual(len(actual_items), len(previous_items)+1)
            self.assertEqual(after, before)
            rows = [row for row in self.attempts() if row["method"] == method]
            self.assertEqual(len(rows), 1)
            self.assertEqual((rows[0]["status"], rows[0]["amount_minor"], rows[0]["currency"], rows[0]["external_reference"]),
                             ("pending", 1600, "USD", None))
            self.flow.assert_checkout(result, label)

    async def test_duplicate_and_concurrent_clicks_cannot_create_multiple_attempts(self):
        update, screen = await self.checkout()
        route = require_callback(screen["reply_markup"], text="Binance Pay")
        await asyncio.gather(self.flow.click(update, route), self.flow.click(update, route))
        await self.flow.click(update, route)
        self.assertEqual(len(self.attempts()), 1)
        update.callback_query.edit_message_text.assert_awaited_once()

    async def test_selected_method_cannot_be_changed_by_a_stale_second_button(self):
        update, screen = await self.checkout()
        await self.flow.click(update, require_callback(screen["reply_markup"], text="Binance Pay"))
        await self.flow.click(update, require_callback(screen["reply_markup"], text="USDT (BEP20)"))
        self.assertEqual([row["method"] for row in self.attempts()], ["binance_pay"])

    async def test_payment_uses_the_exact_displayed_quote_without_refetching_or_conversion(self):
        update, screen = await self.checkout()
        self.flow.change(cost=Money(Decimal(99), "USD"))
        await self.flow.click(update, require_callback(screen["reply_markup"], text="Binance Pay"))
        self.assertIn("Total: $16.00 USD", screen["text"])
        self.assertEqual(self.attempts()[0]["amount_minor"], 1600)

    async def test_another_user_or_group_cannot_select_an_owners_payment(self):
        update, screen = await self.checkout()
        route = require_callback(screen["reply_markup"], text="Binance Pay")
        for kwargs in ({"user_id": 202}, {"chat_type": "group", "chat_id": -100}, {"chat_id": 202}):
            forged = self.flow.update(route, message=self.flow.session().anchor, **kwargs)
            await self.flow.handlers.callback(forged, self.flow.context)
            forged.callback_query.edit_message_text.assert_not_awaited()
        self.assertEqual(self.attempts(), [])
        self.assertEqual(self.flow.session().stage, "payment")

    async def test_each_user_has_an_independent_attempt_and_amount(self):
        first, a = await self.checkout(user=101, quantity="1")
        second, b = await self.checkout(user=202, quantity="3")
        await self.flow.click(first, require_callback(a["reply_markup"], text="Binance Pay"))
        await self.flow.click(second, require_callback(b["reply_markup"], text="USDT (BEP20)"))
        self.assertEqual(sorted((r["user_id"], r["amount_minor"], r["status"]) for r in self.attempts()),
                         [(101, 800, "pending"), (202, 2400, "pending")])

    async def test_restart_keeps_attempts_but_cannot_replay_expired_ram_checkout(self):
        update, screen = await self.checkout()
        route = require_callback(screen["reply_markup"], text="Binance Pay")
        await self.flow.click(update, route)
        old = self.attempts()
        self.flow.handlers = BotHandlers(Settings(), self.flow.database, self.flow.registry, historical_payments=True)
        stale = self.flow.update(route)
        await self.flow.handlers.callback(stale, self.flow.context)
        stale.callback_query.edit_message_text.assert_not_awaited()
        self.assertEqual(self.attempts(), old)

    async def test_invalid_zero_unknown_or_stale_stock_never_creates_a_payment_attempt(self):
        for stock, current in ((Decimal(0), True), (None, True), (Decimal(5), False)):
            self.flow.change(stock=stock, market_current=current)
            await self.flow.open()
            message = await self.flow.type_text("1")
            message.reply_text.assert_not_awaited()
        self.assertEqual(self.attempts(), [])

    async def test_invalid_quantities_do_not_offer_methods_or_record_attempts(self):
        await self.flow.open()
        for text in ("not a payment", "0", "-1", "1.01", "6", "receipt: anything"):
            await self.flow.type_text(text)
            self.assertEqual(self.flow.last()["reply_markup"].inline_keyboard, ())
        self.assertEqual(self.attempts(), [])

    async def test_switching_product_invalidates_old_payment_button(self):
        old, screen = await self.checkout()
        route = require_callback(screen["reply_markup"], text="Binance Pay")
        await self.flow.open((await self.flow.items())[-1], message=self.flow.message(250))
        await self.flow.click(old, route)
        self.assertEqual(self.attempts(), [])
        self.assertEqual(self.flow.session().provider_id, "bite_store")

    async def test_zero_price_stays_zero_and_demo_cannot_create_a_charge(self):
        self.flow.change(cost=Money(Decimal(0), "USD"))
        update, screen = await self.checkout(quantity="1")
        self.assertIn("Total: $0.00 USD", screen["text"])
        result = await self.flow.click(update, require_callback(screen["reply_markup"], text="Binance Pay"))
        self.assertIn("Sin pago", result["text"])
        self.assertEqual(self.attempts(), [])
        self.assertEqual(self.flow.session().stage, "closed")

    async def test_persistence_failure_does_not_claim_a_payment_or_hide_the_error(self):
        update, screen = await self.checkout()
        route = require_callback(screen["reply_markup"], text="Binance Pay")
        with patch.object(self.flow.handlers.payment_attempts, "create", side_effect=RuntimeError("synthetic")):
            with self.assertLogs("jv_supply.bot", level="ERROR") as logs, self.assertRaises(RuntimeError):
                await self.flow.click(update, route)
        self.assertIn("sin transacciones", " ".join(logs.output))
        self.assertNotIn("synthetic", " ".join(logs.output))
        self.assertEqual(self.flow.session().stage, "payment")
        self.assertEqual(self.attempts(), [])

    async def test_shop_commands_and_normal_navigation_remain_available_after_checkout(self):
        await self.checkout()
        command = self.flow.update(message=self.flow.message(301, text="/saldo"))
        await self.flow.handlers.balance_command(command, self.flow.context)
        command.effective_message.reply_text.assert_awaited_once()
        self.assertIsNone(self.flow.session())
        self.assertEqual(self.attempts(), [])


class PaymentButtonCompatibilityTests(unittest.TestCase):
    def test_official_styles_only_and_exact_labels_without_urls_or_pay_buttons(self):
        markup = method_markup(lambda method: "demo:"+method+":"+"a"*16)
        self.assertEqual([b.text for row in markup.inline_keyboard for b in row], ["Wallet", "USDT (BEP20)"])
        self.assertEqual([len(row) for row in markup.inline_keyboard], [1, 1])
        for row in markup.inline_keyboard:
            for value in row:
                self.assertLessEqual(len(value.callback_data.encode()), 64)
                self.assertIsNone(value.pay)
                self.assertIsNone(value.url)
                self.assertTrue(set(value.to_dict()) <= {"text", "callback_data", "style"})
        self.assertNotIn('style',markup.inline_keyboard[0][0].to_dict())
        self.assertIn(markup.inline_keyboard[1][0].to_dict().get("style"), (None, "success"))

    def test_sdk_and_client_fallback_keep_wallet_and_usdt_callbacks_and_clean_names(self):
        callback = lambda method: "demo:"+method+":"+"a"*16
        with patch("jv_supply.buttons.STYLE_SUPPORTED", False):
            fallback = method_markup(callback)
        self.assertTrue(all("style" not in b.to_dict() for row in fallback.inline_keyboard for b in row))
        self.assertEqual(plain_markup(method_markup(callback)), fallback)
        self.assertEqual([b.callback_data for row in fallback.inline_keyboard for b in row],
                         [callback("wallet"),callback("usdt")])


class TopupPaymentUiTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.flow = wallet_fixtures.WalletUiTests()
        self.flow.addCleanup = self.addCleanup
        self.flow.setUp()

    async def test_pending_topup_offers_only_bep20_without_crediting(self):
        for language in ("es", "en"):
            self.flow.handlers.preferences.set_language(101, language)
            # El helper de confirmación conserva su idioma original; crear la solicitud interna.
            operation = self.flow.handlers.wallet.request_topup(101, Decimal("12.34"), "fixture:"+language)
            screen = self.flow.handlers.wallet_view._pending(operation, language)
            self.assertEqual([b.text for row in screen.markup.inline_keyboard for b in row], ["USDT (BEP20)"])
            self.assertIn("12.34 USD", screen.text)
            self.assertIn("Pending" if language == "en" else "Pendiente", screen.text)
            self.assertEqual(self.flow.handlers.wallet.available(101).amount, Decimal(0))

    async def test_each_topup_method_is_unpaid_idempotent_and_does_not_change_request_or_money(self):
        _, screen = await self.flow.confirm()
        for label, method in (("USDT (BEP20)", "usdt_bep20"),):
            route = require_callback(screen["reply_markup"], text=label)
            before = self.flow.operations()
            await self.flow.click(route)
            await self.flow.click(route)
            self.assertEqual(self.flow.operations(), before)
            with self.flow.database.connect() as connection:
                rows = connection.execute("SELECT user_id,amount_minor,currency,status FROM payment_attempts WHERE method=?", (method,)).fetchall()
                self.assertEqual([tuple(row) for row in rows], [(101, 1234, "USD", "pending")])
                self.assertEqual(connection.execute("SELECT status FROM wallet_operations").fetchone()[0], "pending")

    async def test_topup_methods_cannot_be_selected_by_another_owner(self):
        _, screen = await self.flow.confirm()
        route = require_callback(screen["reply_markup"], text="USDT (BEP20)")
        _, result = await self.flow.click(route, user=202)
        self.assertIn("caducado", result["text"])
        with self.flow.database.connect() as connection:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM payment_attempts").fetchone()[0], 0)

    async def test_disabled_topup_entry_cannot_capture_an_amount_or_show_transfer_instructions(self):
        self.flow.handlers.wallet_view.settings = Settings()
        _, screen = await self.flow.click("menu:topup")
        self.assertIn("No envíes dinero", screen["text"])
        incoming = await self.flow.amount("12.34")
        incoming.effective_message.reply_text.assert_not_awaited()
        self.assertEqual(self.flow.operations(), (0, 0, 0))
        self.assertNotIn("Binance Pay", [b.text for row in screen["reply_markup"].inline_keyboard for b in row])

    async def test_expired_or_cancelled_pending_request_cannot_create_a_payment_attempt(self):
        _, screen = await self.flow.confirm()
        route = require_callback(screen["reply_markup"], text="USDT (BEP20)")
        with self.flow.database.connect() as connection:
            row = connection.execute("SELECT id,created_at FROM wallet_operations").fetchone()
        from datetime import datetime
        created = datetime.fromisoformat(row["created_at"].replace("Z", "+00:00")).timestamp()
        self.flow.handlers.payment_attempts.clock = lambda: created+601
        _, result = await self.flow.click(route)
        self.assertIn("caducado", result["text"])
        self.flow.handlers.payment_attempts.clock = lambda: created
        self.flow.handlers.wallet.cancel_topup(101, row["id"])
        _, result = await self.flow.click(route)
        self.assertIn("caducado", result["text"])
        with self.flow.database.connect() as connection:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM payment_attempts").fetchone()[0], 0)
