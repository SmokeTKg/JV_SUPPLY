"""Recorrido real de handlers y repositorios; extremos externos 100 % simulados."""

import asyncio
from contextlib import redirect_stdout
from dataclasses import replace
from decimal import Decimal
from io import StringIO
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from jv_supply.money import Money
from jv_supply.wallet import FinancialOperationsDisabled
from tests.complete_demo_support import CompleteDemo
from tests.ui_assertions import visible_html


class CompleteDemoTests(unittest.IsolatedAsyncioTestCase):
    def demo(self):
        runtime=CompleteDemo(enabled=True)
        self.addCleanup(runtime.close)
        return runtime

    async def opened(self,runtime,*,provider='canboso',user=101):
        update=await runtime.select(provider,user_id=user)
        await runtime.quantity('1',user_id=user)
        await runtime.choose(update,'USDT (BEP20)')
        session=runtime.fixture.session(user)
        self.assertIsNotNone(session.attempt_id)
        request=runtime.nowpayments.request(user,session.attempt_id)
        self.assertEqual(request['state'],'created')
        return update,session.attempt_id

    async def paid(self,runtime,**options):
        update,attempt_id=await self.opened(runtime,**options)
        runtime.state(attempt_id,'finished',ipn=True)
        result=await runtime.check(options.get('user',101),attempt_id)
        self.assertEqual(result.status,'paid')
        return update,attempt_id

    def no_checkout_effects(self,runtime):
        for table in ('payment_receipts','payment_credits','purchase_jobs','orders','wallet_movements'):
            self.assertEqual(runtime.rows(table),[],table)
        self.assertEqual(runtime.supplier_calls,[])
        self.assertEqual(runtime.sent,[])

    async def test_explicit_enablement_and_external_updates_are_rejected(self):
        with patch('tests.complete_demo_support.fixtures.PurchaseConversationTests') as fixture:
            with self.assertRaises(FinancialOperationsDisabled):
                CompleteDemo()
            fixture.assert_not_called()
        runtime=self.demo()
        with self.assertRaises(FinancialOperationsDisabled):
            await runtime.handlers.callback(object(),runtime.fixture.context)
        with self.assertRaises(FinancialOperationsDisabled):
            await runtime.handlers.callback(runtime.fixture.update('menu:main'),SimpleNamespace(bot=object()))
        self.no_checkout_effects(runtime)

    async def test_product_quantity_methods_and_original_description_are_preserved(self):
        runtime=self.demo()
        update=await runtime.select()
        card=runtime.fixture.sent(update.effective_message)
        self.assertIn(runtime.fixture.first.products.return_value[0].description,visible_html(card['text']))
        session=runtime.fixture.session()
        self.assertEqual(session.stage,'quantity')
        self.assertEqual(session.quoted_item,None)
        # La selección usa el handler original; una cantidad crea un solo resumen.
        summary=await runtime.quantity('2')
        rows=summary['reply_markup'].inline_keyboard
        self.assertEqual([[b.text for b in row] for row in rows],[['Wallet'],['USDT (BEP20)']])
        self.assertIn('16.00 USD',summary['text'])
        self.assertEqual(runtime.fixture.session().quoted_item.product.description,
                         runtime.fixture.first.products.return_value[0].description)
        self.assertNotIn('Binance',summary['text'])
        self.assertEqual(runtime.rows('payment_attempts'),[])
        update.effective_message.reply_photo.assert_not_awaited()

    async def test_wallet_sufficient_balance_completes_one_purchase_and_private_delivery(self):
        runtime=self.demo()
        runtime.seed_wallet(101,Decimal('20'))
        update=await runtime.select()
        await runtime.quantity('2')
        view=await runtime.choose(update,'Wallet')
        self.assertIn('20.00',view['text'])
        await runtime.click(update,'walletpay')
        self.assertEqual(runtime.wallet.available(101).amount,Decimal('4.00'))
        self.assertEqual(len(runtime.rows('payment_receipts')),1)
        self.assertEqual(runtime.rows('payment_credits'),[])
        self.assertEqual(runtime.supplier_calls[0][2],2)
        self.assertEqual(len(runtime.supplier_calls),1)
        self.assertEqual([sent[0] for sent in runtime.sent],[101])
        self.assertEqual(runtime.rows('purchase_jobs')[0]['delivery_state'],'sent')
        self.assertIn('SIMULADO',runtime.sent[0][1].text)
        self.assertEqual(runtime.rows('nowpayments_requests'),[])
        await runtime.click(update,'walletpay')
        await runtime.drain()
        self.assertEqual(len(runtime.supplier_calls),1)
        self.assertEqual(len(runtime.sent),1)
        self.assertEqual(runtime.wallet.available(101).amount,Decimal('4.00'))

    async def test_wallet_insufficient_balance_and_forged_pay_do_not_create_funds(self):
        runtime=self.demo()
        update=await runtime.select()
        await runtime.quantity('1')
        view=await runtime.choose(update,'Wallet')
        self.assertIn('0.00',view['text'])
        self.assertTrue(any('Recargar' in b.text for row in view['reply_markup'].inline_keyboard for b in row))
        await runtime.click(update,'walletpay')
        self.assertEqual(runtime.wallet.available(101).amount,Decimal('0.00'))
        self.no_checkout_effects(runtime)
        self.assertTrue(all(row['status']!='paid' for row in runtime.rows('payment_attempts')))

    async def test_bep20_qr_caption_status_callback_finishes_without_redesign_or_second_photo(self):
        runtime=self.demo()
        update,attempt_id=await self.opened(runtime)
        screen=runtime.screens[attempt_id]
        address=runtime.nowpayments.request(101,attempt_id)['recipient']
        self.assertIn('<code>'+address+'</code>',screen.html_text)
        self.assertEqual(screen.html_text.count(address),1)
        self.assertIn('DEMO',screen.text)
        self.assertIn('BNB Smart Chain (BEP20)',screen.text)
        self.assertEqual([[b.text for b in row] for row in screen.markup.inline_keyboard],
                         [['Consultar pedido'],['Cancelar pago']])
        update.callback_query.edit_message_media.assert_awaited_once()
        update.effective_message.reply_photo.assert_not_awaited()
        self.no_checkout_effects(runtime)
        runtime.state(attempt_id,'finished',ipn=True)
        await runtime.click(update,'status')
        self.assertEqual(runtime.attempts.get(101,attempt_id).status,'paid')
        self.assertEqual(len(runtime.sent),1)
        self.assertEqual(len(runtime.supplier_calls),1)
        update.callback_query.edit_message_media.assert_awaited_once()
        update.callback_query.edit_message_caption.assert_awaited_once()
        self.assertEqual(runtime.rows('payment_credits'),[])
        self.assertEqual(runtime.rows('wallet_movements'),[])

    async def test_customer_text_txid_and_legacy_binance_callbacks_never_authorize(self):
        runtime=self.demo()
        update,attempt_id=await self.opened(runtime)
        await runtime.fixture.type_text('0x'+'a'*64)
        for action in ('binance','paymentid','copyamount'):
            await runtime.click(update,action)
        self.assertEqual(len(runtime.rows('payment_attempts')),1)
        self.assertEqual(runtime.attempts.get(101,attempt_id).status,'pending')
        self.no_checkout_effects(runtime)

    async def test_waiting_confirming_confirmed_partial_failed_expired_do_not_dispatch(self):
        for status in ('waiting','confirming','confirmed','partially_paid','failed','expired'):
            with self.subTest(status=status):
                runtime=self.demo()
                update,attempt_id=await self.opened(runtime)
                runtime.state(attempt_id,status,ipn=True)
                await runtime.click(update,'status')
                self.assertNotEqual(runtime.attempts.get(101,attempt_id).status,'paid')
                self.no_checkout_effects(runtime)
                queue=runtime.rows('nowpayments_queue')[0]
                self.assertEqual(queue['state'],'pending' if status in ('waiting','confirming','confirmed') else 'review')

    async def test_invalid_signature_does_not_enqueue_or_authorize(self):
        runtime=self.demo()
        _,attempt_id=await self.opened(runtime)
        before=runtime.rows('nowpayments_queue')
        with self.assertRaises(ValueError):
            runtime.ipn(attempt_id,valid=False)
        self.assertEqual(runtime.rows('nowpayments_inbox'),[])
        self.assertEqual(runtime.rows('nowpayments_queue'),before)
        self.no_checkout_effects(runtime)

    async def test_duplicate_callbacks_and_concurrent_workers_have_one_receipt_purchase_delivery(self):
        runtime=self.demo()
        _,attempt_id=await self.opened(runtime)
        self.assertEqual(runtime.state(attempt_id,'finished',ipn=True),'accepted')
        self.assertEqual(runtime.ipn(attempt_id),'duplicate')
        await asyncio.gather(runtime.check(101,attempt_id),runtime.check(101,attempt_id))
        await asyncio.gather(runtime.drain(),runtime.drain())
        runtime.restart()
        await runtime.poll()
        self.assertEqual(len(runtime.rows('payment_receipts')),1)
        self.assertEqual(len(runtime.rows('orders')),1)
        self.assertEqual(len(runtime.supplier_calls),1)
        self.assertEqual(len(runtime.sent),1)

    async def test_lost_ipn_recovers_by_persisted_status_query_after_restart(self):
        runtime=self.demo()
        _,attempt_id=await self.opened(runtime)
        await runtime.check(101,attempt_id)  # waiting: siguiente consulta a +60.
        runtime.state(attempt_id,'finished')  # Sin IPN.
        runtime.restart()
        runtime.advance(61)  # Reloj sintético, sin sleeps.
        await runtime.poll()
        self.assertEqual(runtime.attempts.get(101,attempt_id).status,'paid')
        self.assertEqual(len(runtime.sent),1)
        self.assertEqual(sum(method=='POST' for method,path in runtime.http_calls),1)

    async def test_out_of_order_waiting_ipn_cannot_undo_finished_api_payment(self):
        runtime=self.demo()
        _,attempt_id=await self.opened(runtime)
        runtime.state(attempt_id,'waiting',ipn=True)
        runtime.state(attempt_id,'finished')
        await runtime.poll()
        runtime.state(attempt_id,'waiting',ipn=True)
        await runtime.poll()
        self.assertEqual(runtime.attempts.get(101,attempt_id).status,'paid')
        self.assertEqual(len(runtime.sent),1)
        self.assertEqual(len(runtime.supplier_calls),1)

    async def test_authenticated_but_contradictory_api_result_cannot_authorize(self):
        runtime=self.demo()
        _,attempt_id=await self.opened(runtime)
        runtime.state(attempt_id,'finished',order_id='a'*32)
        await runtime.check(101,attempt_id)
        self.assertEqual(runtime.rows('nowpayments_queue')[0]['state'],'review')
        self.no_checkout_effects(runtime)

    async def test_wrong_asset_response_remains_pending_without_effects(self):
        runtime=self.demo()
        _,attempt_id=await self.opened(runtime)
        runtime.state(attempt_id,'finished',pay_currency='usdttrc20')
        await runtime.check(101,attempt_id)
        self.assertEqual(runtime.attempts.get(101,attempt_id).status,'pending')
        self.assertEqual(runtime.rows('nowpayments_queue')[0]['state'],'pending')
        self.assertIn('payment_context_mismatch',[r['reason'] for r in runtime.rows('nowpayments_audit')])
        self.no_checkout_effects(runtime)

    async def test_two_buyers_same_amount_have_exclusive_invoices_and_private_deliveries(self):
        runtime=self.demo()
        _,first=await self.paid(runtime,user=101)
        _,second=await self.paid(runtime,user=202)
        one,two=runtime.nowpayments.request(101,first),runtime.nowpayments.request(202,second)
        self.assertEqual(one['amount_units'],two['amount_units'])
        self.assertNotEqual(one['payment_id'],two['payment_id'])
        self.assertNotEqual(one['recipient'],two['recipient'])
        self.assertIsNone(runtime.attempts.get(202,first))
        self.assertIsNone(runtime.nowpayments.request(202,first))
        await runtime.drain()
        self.assertEqual({(s[0],s[2]) for s in runtime.sent},{(101,first),(202,second)})
        self.assertEqual(len(runtime.rows('payment_receipts')),2)
        self.assertEqual(runtime.rows('wallet_movements'),[])

    async def test_foreign_callback_cannot_query_another_buyers_invoice(self):
        runtime=self.demo()
        _,attempt_id=await self.opened(runtime,user=101)
        session=runtime.fixture.session(101)
        foreign=runtime.fixture.update('demo:status:'+session.token,user_id=202,message=session.anchor)
        runtime.state(attempt_id,'finished')
        calls=len(runtime.http_calls)
        await runtime.handlers.callback(foreign,runtime.fixture.context)
        self.assertEqual(len(runtime.http_calls),calls)
        self.no_checkout_effects(runtime)

    async def test_two_same_owner_orders_do_not_mix_delivery_context(self):
        runtime=self.demo()
        _,first=await self.paid(runtime,provider='canboso')
        _,second=await self.paid(runtime,provider='bite_store')
        await runtime.drain()
        self.assertEqual({s[2] for s in runtime.sent},{first,second})
        for user,screen,attempt_id,message_id in runtime.sent:
            job=next(row for row in runtime.rows('purchase_jobs') if row['attempt_id']==attempt_id)
            self.assertEqual(job['user_id'],user)
            self.assertEqual(job['telegram_message_id'],message_id)
        self.assertEqual({call[0] for call in runtime.supplier_calls},{'canboso','bite_store'})

    async def test_small_prices_010_077_and_dynamic_minimum_use_existing_pricing(self):
        for cost,price,minimum,allowed in (('0.075','0.10','0.01',True),('0.075','0.10','0.20',False),
                                           ('0.59','0.77','0.01',True),('0.59','0.77','1.00',False)):
            with self.subTest(price=price,minimum=minimum):
                runtime=self.demo()
                runtime.minimum=Decimal(minimum)
                product=runtime.fixture.first.products.return_value[0]
                runtime.fixture.first.products.return_value=(replace(product,cost=Money(Decimal(cost),'USD')),)
                update=await runtime.select()
                await runtime.quantity('1')
                self.assertEqual(runtime.fixture.session().quoted_total.amount,Decimal(price))
                if allowed:
                    await runtime.choose(update,'USDT (BEP20)')
                    attempt_id=runtime.fixture.session().attempt_id
                    runtime.state(attempt_id,'finished',ipn=True)
                    await runtime.click(update,'status')
                    self.assertEqual(len(runtime.sent),1)
                else:
                    # La excepción atraviesa los handlers igual que en producción;
                    # el estado de la interacción vuelve a payment, sin POST.
                    with self.assertRaises(ValueError):
                        await runtime.choose(update,'USDT (BEP20)')
                    self.assertFalse(any(method=='POST' for method,path in runtime.http_calls))
                    self.no_checkout_effects(runtime)

    async def test_unknown_fees_and_unprofitable_processing_block_request_creation(self):
        for changes in ({'percent':None},{'percent':Decimal('1')},{'settlement_usd':Decimal('1')},
                        {'withdrawal_usd':Decimal('1')}):
            with self.subTest(changes=changes):
                runtime=self.demo()
                runtime.fee_overrides=changes
                update=await runtime.select()
                await runtime.quantity('1')
                with self.assertRaises(ValueError):
                    await runtime.choose(update,'USDT (BEP20)')
                self.assertEqual(runtime.rows('nowpayments_requests'),[])
                self.assertFalse(any(method=='POST' for method,path in runtime.http_calls))
                self.no_checkout_effects(runtime)

    async def test_cancelled_or_expired_quote_never_dispatches_late_finished_payment(self):
        for kind in ('cancel','quote'):
            with self.subTest(kind=kind):
                runtime=self.demo()
                update,attempt_id=await self.opened(runtime)
                if kind=='cancel':
                    await runtime.click(update,'cancel')
                else:
                    runtime.advance(251)
                runtime.state(attempt_id,'finished',ipn=True)
                await runtime.poll()
                self.assertNotEqual(runtime.attempts.get(101,attempt_id).status,'paid')
                self.no_checkout_effects(runtime)

    async def test_restart_after_financial_commit_recovers_single_queued_purchase(self):
        runtime=self.demo()
        _,attempt_id=await self.paid(runtime)
        self.assertEqual(runtime.rows('purchase_jobs')[0]['state'],'queued')
        self.assertEqual(runtime.supplier_calls,[])
        runtime.restart()
        await runtime.drain()
        runtime.restart()
        await runtime.drain()
        self.assertEqual(runtime.rows('purchase_jobs')[0]['delivery_state'],'sent')
        self.assertEqual(len(runtime.supplier_calls),1)
        self.assertEqual(len(runtime.sent),1)

    async def test_provider_timeout_and_uncertain_purchase_are_not_repeated(self):
        for fault,remote_count in (('timeout_before_accept',0),('timeout_after_accept',1)):
            with self.subTest(fault=fault):
                runtime=self.demo()
                await self.paid(runtime)
                runtime.provider_fault=fault
                await runtime.drain()
                runtime.restart()
                await runtime.drain()
                self.assertEqual(runtime.rows('purchase_jobs')[0]['state'],'review')
                self.assertEqual(len(runtime.remote_orders),remote_count)
                self.assertEqual(len(runtime.supplier_calls),1)
                self.assertEqual(runtime.sent,[])

    async def test_stock_or_price_change_after_payment_blocks_supplier_dispatch(self):
        for change in ({'stock':Decimal('0')},{'cost':Money(Decimal('7'),'USD')},{'market_current':False}):
            with self.subTest(change=change):
                runtime=self.demo()
                await self.paid(runtime)
                old=runtime.fixture.first.products.return_value[0]
                runtime.fixture.first.products.return_value=(replace(old,**change),)
                await runtime.drain()
                self.assertEqual(runtime.rows('purchase_jobs')[0]['state'],'review')
                self.assertEqual(runtime.supplier_calls,[])
                self.assertEqual(runtime.sent,[])
                self.assertEqual(runtime.rows('wallet_movements'),[])

    async def test_definitely_not_sent_can_retry_without_duplicate_delivery(self):
        runtime=self.demo()
        await self.paid(runtime)
        runtime.telegram_fault='known_not_sent_once'
        await runtime.drain()
        self.assertEqual(runtime.telegram_attempts,2)
        self.assertEqual(len(runtime.sent),1)
        self.assertEqual(runtime.rows('purchase_jobs')[0]['delivery_state'],'sent')
        self.assertEqual(sum(r['outcome']=='known_not_sent' for r in runtime.rows('demo_pipeline_audit')),1)

    async def test_definitely_not_sent_retries_are_bounded(self):
        runtime=self.demo()
        await self.paid(runtime)
        runtime.telegram_fault='known_not_sent_always'
        await runtime.drain()
        runtime.restart()
        await runtime.drain()
        self.assertEqual(runtime.telegram_attempts,2)
        self.assertEqual(runtime.sent,[])
        self.assertEqual(runtime.rows('purchase_jobs')[0]['delivery_state'],'review')

    async def test_telegram_timeout_after_acceptance_remains_uncertain_after_restart(self):
        runtime=self.demo()
        await self.paid(runtime)
        runtime.telegram_fault='timeout_after_accept'
        await runtime.drain()
        runtime.restart()
        await runtime.drain()
        self.assertEqual(runtime.telegram_attempts,1)
        self.assertEqual(len(runtime.sent),1)
        job=runtime.rows('purchase_jobs')[0]
        self.assertEqual(job['delivery_state'],'review')
        self.assertIsNone(job['telegram_message_id'])

    async def test_restart_during_supplier_call_preserves_uncertainty(self):
        runtime=self.demo()
        _,reference=await self.paid(runtime)
        receipts=runtime.rows('payment_receipts')
        movements=runtime.rows('wallet_movements')
        self.assertEqual(len(receipts),1)
        entered=asyncio.Event()
        release=asyncio.Event()
        async def blocked(request):
            entered.set()
            await release.wait()
        runtime.before_supplier=blocked
        task=asyncio.create_task(runtime.drain())
        try:
            await asyncio.wait_for(entered.wait(),5)
            # La llamada al proveedor ya comenzo: no se retuvo antes de entrar.
            self.assertEqual(runtime.rows('purchase_jobs')[0]['state'],'claimed')
            self.assertEqual(len(runtime.supplier_calls),1)
        finally:
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
        # CancelledError se retiene ahora antes de reiniciar: el proveedor pudo
        # recibir la compra y no existe un resultado verificable para repetirla.
        self.assertEqual(runtime.rows('purchase_jobs')[0]['state'],'review')
        attempted=list(runtime.supplier_calls)
        runtime.restart()
        await runtime.drain()
        await runtime.drain()
        self.assertEqual(runtime.rows('purchase_jobs')[0]['state'],'review')
        self.assertEqual(len(runtime.supplier_calls),1)
        self.assertEqual(runtime.supplier_calls,attempted)
        self.assertEqual(len(runtime.rows('orders')),1)
        self.assertEqual(runtime.rows('payment_receipts'),receipts)
        self.assertEqual(runtime.rows('wallet_movements'),movements)
        self.assertEqual(runtime.attempts.get(101,reference).status,'paid')
        self.assertEqual(runtime.telegram_attempts,0)
        self.assertEqual(runtime.sent,[])

    async def test_restart_during_telegram_call_does_not_resend(self):
        runtime=self.demo()
        await self.paid(runtime)
        entered=asyncio.Event()
        release=asyncio.Event()
        async def blocked(user,screen):
            entered.set()
            await release.wait()
        runtime.before_delivery=blocked
        task=asyncio.create_task(runtime.drain())
        try:
            await asyncio.wait_for(entered.wait(),5)
        finally:
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
        self.assertEqual(runtime.rows('purchase_jobs')[0]['delivery_state'],'sending')
        runtime.restart()
        await runtime.drain()
        self.assertEqual(runtime.rows('purchase_jobs')[0]['delivery_state'],'review')
        self.assertEqual(runtime.telegram_attempts,1)

    async def test_slow_provider_does_not_block_second_buyers_delivery(self):
        runtime=self.demo()
        _,first=await self.paid(runtime,provider='canboso',user=101)
        _,second=await self.paid(runtime,provider='bite_store',user=202)
        entered=asyncio.Event()
        delivered=asyncio.Event()
        release=asyncio.Event()
        async def supplier(request):
            if request.provider_id=='canboso':
                entered.set()
                await release.wait()
        async def telegram(user,screen):
            if user==202:
                delivered.set()
        runtime.before_supplier=supplier
        runtime.before_delivery=telegram
        task=asyncio.create_task(runtime.drain())
        try:
            await asyncio.wait_for(entered.wait(),5)
            await asyncio.wait_for(delivered.wait(),5)
            self.assertFalse(task.done())
        finally:
            release.set()
            await task
        self.assertEqual({sent[2] for sent in runtime.sent},{first,second})

    async def test_wallet_topup_is_credited_once_and_never_creates_purchase_job(self):
        runtime=self.demo()
        operation=runtime.wallet.request_topup(202,Decimal('8'),'demo-topup')
        attempt=runtime.attempts.create(202,'usdt_bep20',Money(Decimal('8'),'USD'),'topup',operation['id'],'demo-topup')
        await runtime.nowpayments.create_request(202,attempt.id,runtime.fees())
        runtime.state(attempt.id,'finished',ipn=True)
        await runtime.poll()
        runtime.restart()
        await runtime.poll()
        self.assertEqual(runtime.wallet.available(202).amount,Decimal('8.00'))
        self.assertEqual(runtime.wallet.available(101).amount,Decimal('0.00'))
        self.assertEqual(len(runtime.rows('wallet_movements')),1)
        self.assertEqual(len(runtime.rows('payment_credits')),1)
        self.assertEqual(runtime.rows('purchase_jobs'),[])
        self.assertEqual(runtime.supplier_calls,[])
        self.assertEqual(runtime.sent,[])

    async def test_restart_after_purchase_before_delivery_recovers_without_buying_again(self):
        runtime=self.demo()
        _,attempt_id=await self.paid(runtime)
        await runtime.purchase.fulfill(101,attempt_id)
        self.assertEqual(runtime.rows('purchase_jobs')[0]['delivery_state'],'ready')
        runtime.restart()
        await runtime.drain()
        self.assertEqual(len(runtime.supplier_calls),1)
        self.assertEqual(len(runtime.sent),1)

    async def test_metrics_record_real_mock_durations_without_invented_recovered_origin(self):
        runtime=self.demo()
        _,attempt_id=await self.paid(runtime)
        await runtime.drain()
        report=runtime.latencies()
        for stage in ('authorization_to_delivery','purchase','telegram'):
            self.assertEqual(report[stage]['samples'],1)
            self.assertGreaterEqual(Decimal(report[stage]['p95_ms']),Decimal('0'))
            self.assertEqual(report[stage]['p50_ms'],report[stage]['p95_ms'])
        audit=runtime.rows('demo_pipeline_audit')
        self.assertIn('observed',[r['outcome'] for r in audit])
        self.assertTrue(all(r['source']=='simulation' for r in audit))
        self.assertNotIn('synthetic-complete-demo-key',repr(audit))
        self.assertNotIn('SIN VALOR',repr(audit))
        self.assertEqual(runtime.rows('demo_pipeline_latency')[0]['attempt_id'],attempt_id)

    async def test_restart_after_payment_commit_before_ack_recovers_without_duplicate_effects(self):
        runtime=self.demo()
        _,attempt_id=await self.opened(runtime)
        runtime.state(attempt_id,'finished',ipn=True)
        original=runtime.nowpayments._finish
        def fail_ack(reference,token,state,reason,**options):
            if state=='done':
                raise RuntimeError('synthetic_crash_after_commit')
            return original(reference,token,state,reason,**options)
        with patch.object(runtime.nowpayments,'_finish',side_effect=fail_ack):
            with self.assertRaises(RuntimeError):
                await runtime.check(101,attempt_id)
        self.assertEqual(runtime.attempts.get(101,attempt_id).status,'paid')
        self.assertEqual(runtime.rows('nowpayments_queue')[0]['state'],'checking')
        runtime.restart()
        runtime.advance(31)
        await runtime.poll()
        self.assertEqual(runtime.rows('nowpayments_queue')[0]['state'],'done')
        self.assertEqual(len(runtime.rows('payment_receipts')),1)
        self.assertEqual(len(runtime.supplier_calls),1)
        self.assertEqual(len(runtime.sent),1)
        self.assertEqual(runtime.latencies()['authorization_to_delivery']['samples'],0)
        self.assertIsNone(runtime.rows('demo_pipeline_latency')[0]['authorized_ns'])

    async def test_cli_default_never_constructs_demo_or_touches_database(self):
        from scripts import run_complete_demo
        output=StringIO()
        with patch.object(run_complete_demo,'execute_demo') as execute,redirect_stdout(output):
            self.assertEqual(run_complete_demo.main([]),0)
            execute.assert_not_called()
        self.assertIn('DEMO desactivada',output.getvalue())

    async def test_percentiles_use_full_samples_and_have_no_values_without_measurements(self):
        from tests.complete_demo_support import summarize_latencies
        values=list(range(1,21))
        report=summarize_latencies({'fixture':[value*1000000 for value in values],'empty':[]})
        self.assertEqual(Decimal(report['fixture']['p50_ms']),Decimal('10'))
        self.assertEqual(Decimal(report['fixture']['p95_ms']),Decimal('19'))
        self.assertEqual(report['fixture']['samples'],20)
        self.assertEqual(report['empty'],{'samples':0,'p50_ms':None,'p95_ms':None})


if __name__=='__main__':
    unittest.main()
