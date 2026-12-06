"""Vista DEMO sin Binance, reservas cobrables, proveedores ni mensajes reales."""

from dataclasses import replace
from decimal import Decimal
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

from jv_supply.bot import BotHandlers, build_application
from jv_supply.config import Settings
from jv_supply.db.database import Database
from jv_supply.money import Money
from jv_supply.payment_ui import checkout_card
from jv_supply.personal_amounts import personal_amount_preview
from tests import test_checkout_flow as fixtures
from tests.ui_assertions import require_callback, visible_html


class BinanceCheckoutPreviewTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.setup = fixtures.CheckoutSupport()
        self.setup.addCleanup = self.addCleanup
        self.setup.setUp()
        self.flow = self.setup.flow
        self.flow.handlers.settings = replace(Settings(), binance_checkout_preview=True)

    def financial_snapshot(self):
        names = ('payment_attempts', 'payment_events', 'payment_claims', 'payment_bindings', 'payment_receipts',
                 'personal_pay_amounts', 'personal_pay_reviews', 'personal_pay_read_gates', 'personal_pay_monitor_cache',
                 'purchase_jobs', 'orders', 'wallet_operations', 'wallet_movements')
        return {name: self.setup.rows(name) for name in names}

    async def test_normal_environment_loading_disables_retired_preview(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict('os.environ', {}, clear=True):
            settings = Settings.load(Path(directory)/'missing.env')
        self.assertFalse(settings.binance_checkout_preview)
        self.assertFalse(settings.binance_unique_amount_enabled)
        self.assertFalse(settings.binance_personal_read_enabled)
        self.assertIsNone(settings.binance_demo_usdt_per_usd)
        self.assertEqual(settings.payment_verification_mode, 'disabled')
        self.flow.handlers.settings = settings
        _, _, screen = await self.setup.begin()
        # El arranque ya no selecciona la vista Binance; este fixture conserva su
        # comparación histórica explícita, no el selector comercial público.
        self.assertIn('💳 Binance Pay — Checkout', screen['text'])

    async def test_internal_legacy_alternative_can_be_selected_explicitly(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict('os.environ', {'BINANCE_CHECKOUT_PREVIEW': 'false'}, clear=True):
            settings = Settings.load(Path(directory)/'missing.env')
        self.assertFalse(settings.binance_checkout_preview)
        self.flow.handlers.settings = settings
        _, _, screen = await self.setup.begin()
        self.assertIn('💳 Binance Pay — Checkout\n━━━━━━━━━━━━━━━━━━━━', screen['text'])
        self.assertIn('Amount: 8.00 USD', screen['text'])
        self.assertIsNotNone(self.flow.session().attempt_id)

    async def test_two_units_991_usd_show_1982_base_and_six_decimal_synthetic_example(self):
        self.flow.change(cost=Money(Decimal('7.62'), 'USD'))  # 30% => 9.91 USD.
        _, confirmation, screen = await self.setup.begin(quantity='2')
        self.assertIn('19.82 USD', confirmation['text'])
        self.assertIn('💳 BINANCE PAY CHECKOUT', screen['text'])
        self.assertIn('Pedido: #DEMO-', screen['text'])
        self.assertIn('Precio base: 19.82 USD', screen['text'])
        self.assertIn('Importe ilustrativo (DEMO):\n19.820001 USDT', screen['text'])
        self.assertIn('No es una cotización ni una obligación de pago.', screen['text'])
        self.assertIn('DEMO — No envíes dinero', screen['text'])
        self.assertIn('Vencimiento ilustrativo: 15 minutos.', screen['text'])
        self.assertNotIn('\n\n\n', screen['text'])
        self.assertIsNone(self.flow.session().attempt_id)

    async def test_preview_buttons_are_safe_and_native_copy_is_only_the_illustrative_number(self):
        _, _, screen = await self.setup.begin()
        rows = screen['reply_markup'].inline_keyboard
        self.assertEqual([len(row) for row in rows], [1, 1, 1])
        self.assertEqual([row[0].text for row in rows], ['Pay ID', 'Copy Amount', 'Cancel Payment'])
        self.assertEqual(rows[1][0].copy_text.text, '8.000001')
        for label in ('Binance Pay ID:', 'Titular:', 'Holder:', 'Cómo pagar:', 'How to pay:', 'Envía el importe', 'Send the exact amount', '0x'):
            self.assertNotIn(label, screen['text'])

    async def test_preview_creation_and_callbacks_never_touch_financial_repositories(self):
        before = self.financial_snapshot()
        attempts = self.flow.handlers.payment_attempts
        with patch.object(attempts, 'create_checkout', side_effect=AssertionError('No attempt')), \
                patch.object(attempts, 'get', side_effect=AssertionError('No attempt read')), \
                patch.object(attempts, 'cancel', side_effect=AssertionError('No attempt cancel')), \
                patch.object(attempts, 'submit_client_reference', side_effect=AssertionError('No claim')), \
                patch.object(self.flow.handlers.personal_amounts, 'create_checkout', side_effect=AssertionError('No reservation')), \
                patch.object(self.flow.handlers.personal_pay, 'review', new=AsyncMock(side_effect=AssertionError('No Binance'))):
            update, _, screen = await self.setup.begin()
            cancel = require_callback(screen['reply_markup'], text='Cancel Payment')
            await self.flow.click(update, require_callback(screen['reply_markup'], text='Pay ID'))
            await self.flow.type_text('FICTIONAL_REFERENCE')
            await self.flow.click(update, cancel)
        self.assertEqual(before, self.financial_snapshot())

    async def test_pay_id_is_fictitious_in_memory_never_echoed_or_verified(self):
        update, _, screen = await self.setup.begin()
        await self.flow.click(update, require_callback(screen['reply_markup'], text='Pay ID'))
        incoming = await self.flow.type_text('PRIVATE_FICTITIOUS_REFERENCE')
        incoming.reply_text.assert_not_awaited()
        edited = visible_html(self.flow.bot.edit_message_text.call_args.kwargs['text'])
        self.assertIn('Referencia ficticia recibida; no se verificó ningún pago.', edited)
        self.assertNotIn('PRIVATE_FICTITIOUS_REFERENCE', edited)
        self.assertNotIn('PRIVATE_FICTITIOUS_REFERENCE', repr(self.flow.session()))
        self.assertTrue(self.flow.session().binance_preview.reference_submitted)
        self.assertFalse(self.flow.session().binance_preview.can_confirm or self.flow.session().binance_preview.can_enqueue)
        self.assertEqual(self.setup.rows('payment_claims'), [])

    async def test_invalid_id_can_retry_without_creating_or_echoing_a_claim(self):
        update, _, screen = await self.setup.begin()
        await self.flow.click(update, require_callback(screen['reply_markup'], text='Pay ID'))
        await self.flow.type_text('sensitive\ninvalid')
        self.assertIn('ID de pago inválido', visible_html(self.flow.bot.edit_message_text.call_args.kwargs['text']))
        self.assertNotIn('sensitive', self.flow.bot.edit_message_text.call_args.kwargs['text'])
        self.assertEqual(self.flow.session().stage, 'awaiting_id')
        await self.flow.type_text('FICTITIOUS_VALID')
        self.assertEqual(self.flow.session().stage, 'checkout')
        self.assertEqual(self.setup.rows('payment_claims'), [])

    async def test_repeated_click_and_message_do_not_create_another_preview_or_duplicate_cards(self):
        update, _, screen = await self.setup.begin()
        first = self.flow.session().binance_preview
        await self.flow.click(update, 'demo:binance:'+self.flow.session().token)
        self.assertIs(self.flow.session().binance_preview, first)
        id_route = require_callback(screen['reply_markup'], text='Pay ID')
        await self.flow.click(update, id_route)
        await self.flow.click(update, id_route)
        incoming = await self.flow.type_text('FICTITIOUS')
        await self.flow.handlers.purchase_message(self.flow.update(message=incoming), self.flow.context)
        self.flow.bot.edit_message_text.assert_awaited_once()

    async def test_cancel_changes_only_the_current_demo_and_removes_buttons(self):
        update, _, screen = await self.setup.begin()
        result = await self.flow.click(update, require_callback(screen['reply_markup'], text='Cancel Payment'))
        self.assertIn('Demostración cancelada.', result['text'])
        self.assertEqual(result['reply_markup'].inline_keyboard, ())
        self.assertEqual(self.flow.session().stage, 'closed')
        self.assertEqual(self.setup.rows('payment_attempts'), [])

    async def test_other_users_cannot_submit_reference_to_the_preview(self):
        update, _, screen = await self.setup.begin()
        session = self.flow.session()
        foreign = self.flow.update(require_callback(screen['reply_markup'], text='Pay ID'), user_id=202, message=session.anchor)
        await self.flow.handlers.callback(foreign, self.flow.context)
        self.assertEqual(self.flow.session().stage, 'checkout')
        self.assertFalse(self.flow.session().binance_preview.reference_submitted)

    async def test_preview_interaction_lasts_fifteen_minutes_then_expires_without_sql(self):
        update, _, screen = await self.setup.begin()
        self.flow.now[0] += 650
        await self.flow.click(update, require_callback(screen['reply_markup'], text='Pay ID'))
        self.assertEqual(self.flow.session().stage, 'awaiting_id')
        self.flow.now[0] += 251
        self.assertIsNone(self.flow.session())
        self.assertEqual(self.setup.rows('payment_attempts'), [])

    async def test_second_preview_changes_example_without_reserving_real_usdt(self):
        await self.setup.begin()
        first = self.flow.session().binance_preview
        await self.setup.begin()
        second = self.flow.session().binance_preview
        self.assertNotEqual(first.id, second.id)
        self.assertNotEqual(first.display_amount, second.display_amount)
        self.assertEqual(self.setup.rows('personal_pay_amounts'), [])

    async def test_usdt_checkout_is_unchanged(self):
        _, _, screen = await self.setup.begin('USDT (BEP20)')
        self.assertIn('USDT (BEP20) | CHECKOUT', screen['text'])
        self.assertIn('Monto exacto: pendiente de cotización USDT', screen['text'])
        self.assertIn('Total: $8.00 USD', screen['text'])
        self.assertIsNone(self.flow.session().binance_preview)
        self.assertIsNotNone(self.flow.session().attempt_id)

    async def test_preview_preserves_long_valid_name_and_escapes_html_in_both_languages(self):
        await self.setup.begin()
        session = self.flow.session()
        name = '<Original & "Largo"> ' + 'L'*235
        item = replace(session.quoted_item, product=replace(session.quoted_item.product, name=name))
        for language in ('es', 'en'):
            card = checkout_card(replace(session, quoted_item=item), None, language, demo_preview=session.binance_preview)
            self.assertIn(name, card.text)
            self.assertIn('&lt;Original &amp; "Largo"&gt;', card.html_text)
            self.assertEqual(visible_html(card.html_text), card.text)
            self.assertIn('DEMO', card.text)

    async def test_preview_overrides_existing_read_monitor_and_reminder_flags(self):
        settings = replace(Settings(), binance_checkout_preview=True, binance_unique_amount_enabled=True,
                           binance_personal_read_enabled=True, binance_unique_reminders_enabled=True)
        handlers = BotHandlers(settings, self.flow.database, self.flow.registry, historical_payments=True)
        self.assertFalse(handlers.personal_pay.enabled)
        self.assertFalse(handlers.personal_amount_monitor.enabled)
        self.assertIsNone(handlers.personal_amount_monitor.reminder_sender)

    async def test_application_does_not_start_monitor_for_preview_even_when_old_flags_are_true(self):
        settings = replace(Settings(token='123456:'+'A'*35), binance_checkout_preview=True,
                           binance_unique_amount_enabled=True, binance_personal_read_enabled=True)
        application = build_application(settings, self.flow.database, self.flow.registry)
        monitor = application.bot_data['personal_amount_monitor']
        self.assertIsNone(monitor)
        with patch('jv_supply.restock.RestockService.start', new=AsyncMock()):
            await application.post_init(application)
        await application.post_shutdown(application)

    async def test_pure_preview_needs_no_database_credentials_quote_or_network(self):
        with patch.object(Database, 'connect', side_effect=AssertionError('No database')), \
                patch.dict('os.environ', {}, clear=True):
            preview = personal_amount_preview(Money(Decimal('19.82'), 'USD'), 'a'*16, 1)
        self.assertEqual(preview.display_amount, '19.820001')
        self.assertEqual(str(preview.base_price), '19.82 USD')
