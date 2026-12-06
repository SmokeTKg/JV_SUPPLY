"""Presentacion compacta y HTML seguro; sin modificar motores ni contactar Telegram."""

import unittest
from decimal import Decimal
from html import escape
from html.parser import HTMLParser
from types import SimpleNamespace

from jv_supply.money import Money
from jv_supply.payment_ui import checkout_card
from jv_supply.catalog_ui import text_size
from tests.test_checkout_flow import CheckoutSupport
from tests.ui_assertions import visible_html, require_callback


class BoldReader(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.tags, self.bold, self.current = [], [], None

    def handle_starttag(self, tag, attrs):
        self.tags.append((tag, attrs))
        if tag == 'b':
            self.current = []

    def handle_data(self, data):
        if self.current is not None:
            self.current.append(data)

    def handle_endtag(self, tag):
        if tag == 'b' and self.current is not None:
            self.bold.append(''.join(self.current))
            self.current = None


class BinanceRenderingTests(unittest.TestCase):
    def session(self, name='Producto original'):
        return SimpleNamespace(selected_method='binance_pay', quoted_item=SimpleNamespace(product=SimpleNamespace(name=name)),
                               quoted_total=Money(Decimal('13.00'), 'USD'), token='a'*16, quantity=2)

    def test_long_special_names_are_complete_bold_escaped_and_never_html_injection(self):
        for language in ('es','en'):
            for name in ('MiXeD <b>literal</b> & "quotes" 🧩', 'Producto largo 🧩 '*60+'<script>literal</script> & final'):
                with self.subTest(language=language, name_length=len(name)):
                    screen = checkout_card(self.session(name), SimpleNamespace(status='pending'), language)
                    reader = BoldReader()
                    reader.feed(screen.html_text)
                    self.assertIn(name, reader.bold)
                    self.assertIn('Amount: 13.00 USD', reader.bold)
                    self.assertTrue(all(tag=='b' and not attrs for tag, attrs in reader.tags))
                    self.assertIn(escape(name, quote=False), screen.html_text)
                    self.assertNotIn('<script>', screen.html_text)
                    self.assertEqual(visible_html(screen.html_text), screen.text)
                    self.assertLessEqual(text_size(screen.text), 4096)

    def test_every_render_variant_has_one_separator_and_no_excessive_vertical_space(self):
        for language in ('es','en'):
            for status, options in (('pending',{}), ('pending',{'awaiting_id':True}),
                                    ('pending',{'awaiting_id':True,'input_error':True}),
                                    ('verifying',{'has_claim':True}), ('cancelled',{}), ('expired',{})):
                screen = checkout_card(self.session(), SimpleNamespace(status=status), language, **options)
                lines = screen.text.splitlines()
                self.assertEqual(lines[0], '💳 Binance Pay — Checkout')
                self.assertEqual(lines[1], '━━━━━━━━━━━━━━━━━━━━')
                self.assertEqual(lines.count('━━━━━━━━━━━━━━━━━━━━'), 1)
                self.assertLessEqual(lines.count(''), 1)
                self.assertNotIn('\n\n\n', screen.text)
                self.assertLessEqual(len(lines), 12)
                self.assertNotIn('Cantidad:', screen.text)
                self.assertNotIn('Quantity:', screen.text)
                self.assertEqual(visible_html(screen.html_text), screen.text)

    def test_demo_has_only_interface_test_steps_no_invented_destination_or_transfer_steps(self):
        for language in ('es','en'):
            screen = checkout_card(self.session(), SimpleNamespace(status='pending'), language)
            self.assertIn('⚠️', screen.text)
            self.assertIn('⚠️ DEMO — No envíes dinero' if language=='es' else '⚠️ DEMO — Do not send money', screen.text)
            self.assertNotIn('How to pay:', screen.text)
            self.assertNotIn('Para probar la interfaz:', screen.text)
            for forbidden in ('Binance Pay ID:', 'Titular:', 'Dirección:', '0x', 'Envía el importe', 'Send the exact amount'):
                self.assertNotIn(forbidden, screen.text)
            self.assertEqual([len(row) for row in screen.markup.inline_keyboard], [1,1])
            self.assertEqual([row[0].callback_data for row in screen.markup.inline_keyboard],
                             ['demo:paymentid:'+'a'*16, 'demo:cancel:'+'a'*16])
            self.assertTrue(all(row[0].url is None for row in screen.markup.inline_keyboard))

    def test_pending_id_and_error_states_remain_compact_and_keep_cancel_callback(self):
        for options in ({'awaiting_id':True}, {'awaiting_id':True,'input_error':True}, {'has_claim':True}):
            screen = checkout_card(self.session(), SimpleNamespace(status='pending'), 'es', **options)
            self.assertEqual(len(screen.markup.inline_keyboard), 1)
            self.assertEqual(screen.markup.inline_keyboard[0][0].callback_data, 'demo:cancel:'+'a'*16)
            self.assertIn('Producto original', screen.text)
            self.assertIn('Amount: 13.00 USD', screen.text)

    def test_demo_order_is_exact_and_button_labels_are_fixed_in_both_languages(self):
        for language, warning in (('es','⚠️ DEMO — No envíes dinero'), ('en','⚠️ DEMO — Do not send money')):
            screen = checkout_card(self.session('Nombre completo'), SimpleNamespace(status='pending'), language)
            self.assertEqual(screen.text.splitlines(), ['💳 Binance Pay — Checkout', '━━━━━━━━━━━━━━━━━━━━',
                                                       'Nombre completo', 'Amount: 13.00 USD', '', warning])
            self.assertEqual([row[0].text for row in screen.markup.inline_keyboard], ['Pay ID', 'Cancel Payment'])
            for label in ('Binance Pay ID:', 'Holder:', 'How to pay:', 'Estado:', 'Status:'):
                self.assertNotIn(label, screen.text)


class BinanceRenderingIntegrationTests(CheckoutSupport, unittest.IsolatedAsyncioTestCase):
    async def test_product_special_characters_stay_bold_on_initial_checkout_and_after_id(self):
        name = 'Producto <literal> & "MiXeD" 🧩'
        self.flow.change(name=name)
        update, _, screen = await self.begin()
        initial = update.callback_query.edit_message_text.call_args.kwargs
        self.assertEqual(initial['parse_mode'], 'HTML')
        self.assertIn('<b>'+escape(name, quote=False)+'</b>', initial['text'])
        self.assertNotIn('<literal>', initial['text'])
        await self.flow.click(update, require_callback(screen['reply_markup'], text='Pay ID'))
        message = await self.flow.type_text('DEMO123')
        message.reply_text.assert_not_awaited()
        sent = self.flow.bot.edit_message_text.call_args.kwargs
        self.assertEqual(sent['parse_mode'], 'HTML')
        self.assertIn('<b>'+escape(name, quote=False)+'</b>', sent['text'])
        self.assertIn('⚠️ DEMO', sent['text'])
        self.assertIn('Verificación real no habilitada.', visible_html(sent['text']))
        self.assertNotIn('DEMO123', sent['text'])
        self.assertEqual(self.rows('payment_receipts'), [])
        self.assertEqual(self.rows('orders'), [])
        update.effective_message.reply_text.assert_awaited_once()

    async def test_pay_id_and_cancel_keep_same_attempt_without_approval_or_delivery(self):
        update, _, screen = await self.begin()
        attempt_id = self.flow.session().attempt_id
        await self.flow.click(update, require_callback(screen['reply_markup'], text='Pay ID'))
        await self.flow.type_text('FICTITIOUS-ORDER-ID')
        self.assertEqual(self.rows('payment_claims')[0]['attempt_id'], attempt_id)
        self.assertEqual(self.rows('checkout_items')[0]['attempt_id'], attempt_id)
        self.assertEqual(self.rows('payment_claims')[0]['client_reference'], 'FICTITIOUS-ORDER-ID')
        await self.flow.click(update, require_callback(screen['reply_markup'], text='Cancel Payment'))
        self.assertEqual(len(self.rows('payment_attempts')), 1)
        self.assertEqual(self.rows('payment_attempts')[0]['id'], attempt_id)
        self.assertEqual(self.rows('payment_attempts')[0]['status'], 'cancelled')
        for table in ('payment_receipts','purchase_jobs','orders','wallet_movements'):
            self.assertEqual(self.rows(table), [])
