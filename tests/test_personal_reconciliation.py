"""Servicio real de lectura simulado y motor financiero existente en temporales."""

import asyncio
from dataclasses import replace
from decimal import Decimal
import unittest
from unittest.mock import AsyncMock, patch

import httpx

from jv_supply.binance_personal import PersonalPayConfig, PersonalPayHistoryClient, parse_account_identity, parse_pay_history
from jv_supply.db.database import Database, SCHEMA_VERSION
from jv_supply.fulfillment import (BITE_DELIVERY_FORMATS, DeliveryCoordinator, FulfillmentCoordinator,
                                  canboso_delivery, parse_bite_delivery)
from jv_supply.payment_verification import EvidenceRejected, SettlementTerms, VerifiedReceipt
from jv_supply.payments import PaymentReconciliation
from jv_supply.personal_reconciliation import PersonalPayReconciler
from jv_supply.wallet import FinancialOperationsDisabled, WalletRepository
from tests import test_binance_personal as fixtures
from tests import test_checkout_flow as checkout_fixtures
from tests.ui_assertions import require_callback, visible_html


class PersonalReviewTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.flow = fixtures.PersonalPayVerifierTests()
        self.flow.addCleanup = self.addCleanup
        self.flow.setUp()
        self.now = self.flow.now
        self.calls = []
        self.body = fixtures.payload()
        self.config = PersonalPayConfig(fixtures.KEY, fixtures.SECRET, fixtures.UID)
        self.service = self.make_service()

    def make_service(self, handler=None, enabled=True):
        def answer(request):
            self.calls.append(request.url.path)
            if request.url.path == "/api/v3/account":
                return httpx.Response(200, json={"uid": int(fixtures.UID)})
            return httpx.Response(200, json=self.body)
        callback = handler or answer
        return PersonalPayReconciler(self.flow.attempts, read_enabled=enabled, config_factory=lambda: self.config,
            client_factory=lambda config: PersonalPayHistoryClient(config, transport=httpx.MockTransport(callback), clock=lambda: self.now[0]),
            clock=lambda: self.now[0])

    def evaluate(self, trade):
        context = object()
        history = replace(parse_pay_history(fixtures.payload([trade])), authenticated_context=context)
        identity = parse_account_identity({"uid": int(fixtures.UID)}, context)
        return self.service._evaluate(self.flow.attempt, fixtures.REFERENCE, self.flow.usage(), history, identity, self.config)

    async def test_disabled_default_has_no_io_or_credential_read(self):
        service = PersonalPayReconciler(self.flow.attempts)
        with patch.object(Database, "connect", side_effect=AssertionError("No database")), \
                patch.object(PersonalPayConfig, "from_environment", side_effect=AssertionError("No credentials")):
            result = await service.review(101, self.flow.attempt.id)
        self.assertEqual(result.reason, "read_disabled")
        self.assertFalse(result.can_confirm or result.can_enqueue)

    async def test_valid_incoming_exact_amount_is_pending_without_official_receipt_mapping(self):
        result = await self.service.review(101, self.flow.attempt.id)
        self.assertEqual(result.state, "pending_verification")
        self.assertEqual(result.reason, "receipt_equivalence_not_documented")
        self.assertTrue(result.income_observed)
        self.assertEqual(result.recipient_evidence, "official_field")
        self.assertEqual(self.calls, ["/api/v3/account", "/sapi/v1/pay/transactions"])
        with self.flow.database.connect() as connection:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM payment_receipts").fetchone()[0], 0)
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM purchase_jobs").fetchone()[0], 0)
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM wallet_movements").fetchone()[0], 0)

    async def test_optional_receiver_can_use_authenticated_context_without_fabricating_uid(self):
        result = self.evaluate(fixtures.row(receiverInfo={}))
        self.assertTrue(result.income_observed)
        self.assertEqual(result.recipient_evidence, "authenticated_context")
        self.assertEqual(result.state, "pending_verification")
        self.assertFalse(result.can_confirm)

    async def test_negative_wrong_amount_currency_receiver_type_and_time_are_not_accepted(self):
        cases = ({"amount": "-13.00"}, {"amount": "12.99999999"}, {"currency": "BNB"},
                 {"receiverInfo": {"binanceId": "22222222"}}, {"orderType": "PAY_REFUND"},
                 {"transactionTime": self.flow.attempt.created_at * 1000 - 1},
                 {"receiverInfo": {"binanceId": int(fixtures.UID)}}, {"payerInfo": {"binanceId": fixtures.UID}})
        for changes in cases:
            with self.subTest(changes=changes):
                result = self.evaluate(fixtures.row(**changes))
                self.assertFalse(result.income_observed or result.can_confirm or result.can_enqueue)
                self.assertEqual(result.state, "pending_verification")

    async def test_wrong_authenticated_account_does_not_query_pay_history(self):
        def wrong_owner(request):
            self.calls.append(request.url.path)
            return httpx.Response(200, json={"uid": 22222222})
        result = await self.make_service(wrong_owner).review(101, self.flow.attempt.id)
        self.assertEqual(result.reason, "authenticated_account_not_matched")
        self.assertEqual(self.calls, ["/api/v3/account"])

    async def test_incomplete_and_ambiguous_history_are_persisted_without_receipts(self):
        self.body = fixtures.payload([fixtures.row(), fixtures.row(transactionTime=None)])
        result = await self.service.review(101, self.flow.attempt.id)
        self.assertEqual(result.reason, "history_incomplete_or_truncated")
        duplicate = self.evaluate(fixtures.row())
        self.assertFalse(duplicate.can_confirm)
        context = object()
        history = replace(parse_pay_history(fixtures.payload([fixtures.row(), fixtures.row()])), authenticated_context=context)
        identity = parse_account_identity({"uid": int(fixtures.UID)}, context)
        result = self.service._evaluate(self.flow.attempt, fixtures.REFERENCE, self.flow.usage(), history, identity, self.config)
        self.assertEqual((result.state, result.reason), ("ambiguous", "ambiguous_transaction"))

    async def test_same_attempt_concurrent_events_make_at_most_one_pay_request(self):
        results = await asyncio.gather(self.service.review(101, self.flow.attempt.id),
                                       self.make_service().review(101, self.flow.attempt.id))
        self.assertEqual(self.calls.count("/sapi/v1/pay/transactions"), 1)
        self.assertTrue(all(not result.can_confirm for result in results))

    async def test_restart_and_repeated_event_use_persistent_result_without_network(self):
        first = await self.service.review(101, self.flow.attempt.id)
        count = len(self.calls)
        restarted = self.make_service()
        second = await restarted.review(101, self.flow.attempt.id)
        self.assertEqual((first.state, first.reason), (second.state, second.reason))
        self.assertEqual(len(self.calls), count)

    async def test_controlled_retry_after_cooldown_never_creates_a_purchase(self):
        await self.service.review(101, self.flow.attempt.id)
        self.now[0] += 301
        result = await self.make_service().review(101, self.flow.attempt.id, retry=True)
        self.assertEqual(result.state, "pending_verification")
        self.assertEqual(self.calls.count("/sapi/v1/pay/transactions"), 2)
        with self.flow.database.connect() as connection:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM purchase_jobs").fetchone()[0], 0)

    async def test_different_orders_share_a_persistent_account_rate_gate(self):
        await self.service.review(101, self.flow.attempt.id)
        other = self.flow.attempts.create(202, "binance_pay", self.flow.attempt.amount, "checkout", "other", "other")
        self.flow.attempts.submit_client_reference(202, other.id, "SECOND_REFERENCE")
        result = await self.make_service().review(202, other.id)
        self.assertEqual(result.reason, "account_read_cooldown")
        self.assertEqual(self.calls.count("/sapi/v1/pay/transactions"), 1)

    async def test_rate_limit_respects_retry_after_across_restarts(self):
        def limited(request):
            self.calls.append(request.url.path)
            if request.url.path == "/api/v3/account":
                return httpx.Response(200, json={"uid": int(fixtures.UID)})
            return httpx.Response(429, headers={"Retry-After": "900"}, json={"code": -1003, "msg": "PRIVATE"})
        result = await self.make_service(limited).review(101, self.flow.attempt.id)
        self.assertEqual((result.state, result.reason), ("api_error", "personal_rate_limit"))
        self.now[0] += 301
        result = await self.make_service().review(101, self.flow.attempt.id, retry=True)
        self.assertEqual(result.reason, "account_read_cooldown")
        self.assertEqual(self.calls.count("/sapi/v1/pay/transactions"), 1)

    async def test_connection_failure_keeps_attempt_unpaid_and_pending(self):
        def broken(request):
            if request.url.path == "/api/v3/account":
                return httpx.Response(200, json={"uid": int(fixtures.UID)})
            raise httpx.ReadTimeout("PRIVATE-TRANSPORT-TEXT", request=request)
        result = await self.make_service(broken).review(101, self.flow.attempt.id)
        self.assertEqual((result.state, result.reason), ("api_error", "personal_read_failed"))
        self.assertNotIn("PRIVATE", repr(result))
        self.assertEqual(self.flow.attempts.get(101, self.flow.attempt.id).status, "verifying")

    async def test_cancelled_read_persists_pending_and_releases_lease(self):
        entered = asyncio.Event()
        async def interrupted(request):
            if request.url.path == "/api/v3/account":
                return httpx.Response(200, json={"uid": int(fixtures.UID)})
            entered.set()
            await asyncio.Event().wait()
        task = asyncio.create_task(self.make_service(interrupted).review(101, self.flow.attempt.id))
        await asyncio.wait_for(entered.wait(), 3)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        with self.flow.database.connect() as connection:
            review = connection.execute("SELECT state,reason FROM personal_pay_reviews").fetchone()
            gate = connection.execute("SELECT lease_until,owner_token FROM personal_pay_read_gates").fetchone()
        self.assertEqual(tuple(review), ("pending_verification", "personal_read_interrupted"))
        self.assertEqual(tuple(gate), (0, None))

    async def test_known_used_transaction_rejects_topup_without_credit_or_query(self):
        with self.flow.database.connect() as connection:
            connection.execute("INSERT INTO payment_receipts VALUES(?,?,?,?,?,?,?)",
                               (self.flow.attempt.id, "binance_pay", fixtures.REFERENCE, "a" * 64, int(self.now[0]), 999, "simulation"))
        _, topup = self.flow.attempts.request_topup(self.flow.wallet, 202, "binance_pay", Decimal("13.00"), "fixture-topup")
        self.flow.attempts.submit_client_reference(202, topup.id, fixtures.REFERENCE)
        result = await self.service.review(202, topup.id)
        self.assertEqual(result.state, "reused")
        self.assertEqual(self.calls, [])
        self.assertEqual(self.flow.attempts.get(202, topup.id).status, "failed")
        with self.flow.database.connect() as connection:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM wallet_movements").fetchone()[0], 0)

    async def test_other_user_cannot_query_or_change_an_attempt(self):
        result = await self.service.review(202, self.flow.attempt.id)
        self.assertEqual(result.state, "closed")
        self.assertEqual(self.calls, [])
        with self.flow.database.connect() as connection:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM personal_pay_reviews").fetchone()[0], 0)

    async def test_migration_from_twelve_is_additive_and_idempotent(self):
        with self.flow.database.connect() as connection:
            names = [row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'personal_pay_%'")]
            before = {name: [tuple(row) for row in connection.execute('SELECT * FROM "' + name + '"')] for name in names}
            connection.execute("DROP TABLE personal_pay_reviews")
            connection.execute("DROP TABLE personal_pay_read_gates")
            connection.execute("PRAGMA user_version=12")
        self.flow.database.initialize()
        self.flow.database.initialize()
        with self.flow.database.connect() as connection:
            after = {name: [tuple(row) for row in connection.execute('SELECT * FROM "' + name + '"')] for name in names}
            self.assertEqual(before, after)
            self.assertEqual(connection.execute("PRAGMA user_version").fetchone()[0], SCHEMA_VERSION)
            self.assertEqual(connection.execute("PRAGMA foreign_key_check").fetchall(), [])


class SyntheticPersonalAuthorization:
    """Fuente de prueba: nunca es una respuesta o capacidad atribuida a Binance."""
    async def verify(self, attempt, terms, *, notification=None):
        if (attempt.method != 'binance_pay' or terms.method != 'binance_pay' or terms.reference != attempt.id
                or terms.network != 'binance_pay' or terms.recipient != fixtures.UID or terms.asset != 'USDT'):
            raise EvidenceRejected('synthetic_authorization_mismatch')
        await asyncio.sleep(0)
        return VerifiedReceipt("binance_pay", "SYNTHETIC_VERIFIED_TX", "b" * 64)


class PersonalCheckoutIntegrationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.setup = checkout_fixtures.CheckoutSupport()
        self.setup.addCleanup = self.addCleanup
        self.setup.setUp()
        self.flow = self.setup.flow

    async def authorize_synthetic(self, provider="bite_store"):
        item = next(item for item in await self.flow.items() if item.provider_id == provider)
        await self.setup.begin(item=item)
        session = self.flow.session()
        attempts = self.flow.handlers.payment_attempts
        attempt = attempts.get(101, session.attempt_id)
        self.flow.handlers.users.register(999, "Synthetic admin", None)
        engine = PaymentReconciliation(attempts, WalletRepository(self.flow.database, frozenset((999,))),
            {"binance_pay": SyntheticPersonalAuthorization()}, simulation=True, actor_id=999)
        terms = SettlementTerms("binance_pay", attempt.id, "USDT", "binance_pay", fixtures.UID, "", int(attempt.amount.amount * 100), 2)
        engine.bind(101, attempt.id, terms)
        attempts.submit_client_reference(101, attempt.id, "SYNTHETIC_RECEIPT")
        paid = await engine.reconcile(101, attempt.id)
        with self.flow.database.connect() as connection:
            connection.execute("INSERT OR IGNORE INTO providers(id,name) VALUES(?,?)", (provider, "Synthetic"))
            connection.execute("INSERT OR IGNORE INTO products(provider_id,external_id,name,original_cost,currency) VALUES(?,?,?,?,?)",
                               (provider, item.product.external_id, item.product.name, str(item.product.cost.amount), item.product.cost.currency))
        return engine, paid

    async def test_telegram_edits_same_card_verifying_then_pending_without_approving(self):
        update, _, screen = await self.setup.begin()
        await self.flow.click(update, require_callback(screen["reply_markup"], text="Pay ID"))
        self.flow.handlers.personal_pay = PersonalPayReconciler(self.flow.handlers.payment_attempts, read_enabled=True,
            config_factory=lambda: PersonalPayConfig(fixtures.KEY, fixtures.SECRET, fixtures.UID),
            client_factory=lambda config: PersonalPayHistoryClient(config, clock=lambda: 1700000001,
                transport=httpx.MockTransport(lambda request: httpx.Response(200, json={"uid": int(fixtures.UID)}
                    if request.url.path == "/api/v3/account" else fixtures.payload()))), clock=lambda: 1700000001)
        await self.flow.type_text(fixtures.REFERENCE)
        edits = self.flow.bot.edit_message_text.await_args_list
        self.assertEqual(len(edits), 2)
        self.assertIn("Verificando pago", visible_html(edits[0].kwargs["text"]))
        self.assertIn("Pendiente de verificación", visible_html(edits[1].kwargs["text"]))
        self.assertEqual(edits[0].kwargs["message_id"], edits[1].kwargs["message_id"])
        self.assertEqual(self.setup.rows("payment_receipts"), [])
        self.assertEqual(self.setup.rows("purchase_jobs"), [])

    async def test_simulated_personal_confirmation_uses_atomic_receipt_and_existing_job(self):
        engine, paid = await self.authorize_synthetic()
        self.assertEqual(paid.status, "paid")
        results = await asyncio.gather(engine.reconcile(101, paid.id), engine.reconcile(101, paid.id))
        self.assertTrue(all(result.status == "paid" for result in results))
        self.assertEqual(len(self.setup.rows("payment_receipts")), 1)
        self.assertEqual(len(self.setup.rows("purchase_jobs")), 1)
        other = self.flow.handlers.payment_attempts.create(202, "binance_pay", paid.amount, "checkout", "other", "other")
        engine.bind(202, other.id, replace(self.flow.handlers.payment_attempts.settlement_terms(101, paid.id), reference=other.id))
        duplicate = await engine.reconcile(202, other.id)
        self.assertEqual(duplicate.status, "failed")
        self.assertEqual(len(self.setup.rows("payment_receipts")), 1)

    async def test_two_simultaneous_orders_cannot_reserve_the_same_verified_transaction(self):
        item = (await self.flow.items())[0]
        self.flow.handlers.users.register(999, "Synthetic admin", None)
        attempts = self.flow.handlers.payment_attempts
        first = attempts.create_checkout(101, "binance_pay", item.sale_price.rounded(), item, 1, "simultaneous-one")
        second = attempts.create_checkout(202, "binance_pay", item.sale_price.rounded(), item, 1, "simultaneous-two")
        engine = PaymentReconciliation(attempts, WalletRepository(self.flow.database, frozenset((999,))),
            {"binance_pay": SyntheticPersonalAuthorization()}, simulation=True, actor_id=999)
        for attempt in (first, second):
            engine.bind(attempt.user_id, attempt.id, SettlementTerms("binance_pay", attempt.id, "USDT", "binance_pay",
                fixtures.UID, "", int(attempt.amount.amount * 100), 2))
        results = await asyncio.gather(engine.reconcile(101, first.id), engine.reconcile(202, second.id))
        self.assertEqual(sorted(result.status for result in results), ["failed", "paid"])
        self.assertEqual(len(self.setup.rows("payment_receipts")), 1)
        self.assertEqual(len(self.setup.rows("purchase_jobs")), 1)
        self.assertEqual(self.setup.rows("wallet_movements"), [])

    async def test_simulated_purchase_delivery_and_restart_do_not_repeat_external_actions(self):
        _, paid = await self.authorize_synthetic()
        adapter, sender = AsyncMock(), AsyncMock()
        adapter.fulfill.side_effect = lambda request: parse_bite_delivery({"ok": True, "orderId": "SYNTHETIC-BITE",
            "amount": request.maximum_cost.amount, "status": "delivered", "deliveredKeys": ["SYNTHETIC PRIVATE UNIT"]}, request, format_id="raw_text")
        sender.send_private.return_value = 707
        def purchasing():
            return FulfillmentCoordinator(self.flow.handlers.orders, {"bite_store": adapter}, simulation=True,
                                          actor_id=999, admin_ids=frozenset((999,)))
        def delivery():
            return DeliveryCoordinator(self.flow.handlers.orders, sender, simulation=True, actor_id=999, admin_ids=frozenset((999,)))
        completed = await purchasing().fulfill(101, paid.id)
        self.assertEqual(completed["status"], "completed")
        self.assertTrue(await delivery().deliver(101, paid.id))
        await purchasing().fulfill(101, paid.id)
        self.assertFalse(await delivery().deliver(101, paid.id))
        self.assertEqual(adapter.fulfill.await_count, 1)
        self.assertEqual(sender.send_private.await_count, 1)
        self.assertEqual(len(BITE_DELIVERY_FORMATS), 13)

    async def test_canboso_uses_its_existing_independent_delivery_parser(self):
        _, paid = await self.authorize_synthetic("canboso")
        adapter = AsyncMock()
        adapter.fulfill.side_effect = lambda request: canboso_delivery(request, "SYNTHETIC-CANBOSO", ("SYNTHETIC UNIT",))
        engine = FulfillmentCoordinator(self.flow.handlers.orders, {"canboso": adapter}, simulation=True,
                                       actor_id=999, admin_ids=frozenset((999,)))
        self.assertEqual((await engine.fulfill(101, paid.id))["status"], "completed")

    async def test_uncertain_purchase_is_not_retried_after_restart(self):
        _, paid = await self.authorize_synthetic()
        adapter = AsyncMock()
        adapter.fulfill.side_effect = TimeoutError("Synthetic uncertain purchase")
        for _ in range(2):
            engine = FulfillmentCoordinator(self.flow.handlers.orders, {"bite_store": adapter}, simulation=True,
                                           actor_id=999, admin_ids=frozenset((999,)))
            await engine.fulfill(101, paid.id)
        self.assertEqual(adapter.fulfill.await_count, 1)
        self.assertEqual(self.setup.rows("purchase_jobs")[0]["state"], "review")

    async def test_missing_delivery_units_do_not_complete_or_send_a_delivery(self):
        _, paid = await self.authorize_synthetic()
        adapter = AsyncMock()
        adapter.fulfill.side_effect = lambda request: parse_bite_delivery({"ok": True, "orderId": "SYNTHETIC-INCOMPLETE",
            "amount": request.maximum_cost.amount, "status": "delivered", "deliveredKeys": []}, request)
        engine = FulfillmentCoordinator(self.flow.handlers.orders, {"bite_store": adapter}, simulation=True,
                                       actor_id=999, admin_ids=frozenset((999,)))
        order = await engine.fulfill(101, paid.id)
        self.assertNotEqual(order["status"], "completed")
        sender = AsyncMock()
        delivery = DeliveryCoordinator(self.flow.handlers.orders, sender, simulation=True, actor_id=999, admin_ids=frozenset((999,)))
        self.assertFalse(await delivery.deliver(101, paid.id))
        sender.send_private.assert_not_called()

    async def test_real_confirmation_purchase_and_delivery_gates_remain_disabled(self):
        _, paid = await self.authorize_synthetic()
        adapter, sender = AsyncMock(), AsyncMock()
        with self.assertRaises(FinancialOperationsDisabled):
            await PaymentReconciliation(self.flow.handlers.payment_attempts, self.flow.handlers.wallet).reconcile(101, paid.id)
        with self.assertRaises(FinancialOperationsDisabled):
            await FulfillmentCoordinator(self.flow.handlers.orders, {"bite_store": adapter}).fulfill(101, paid.id)
        with self.assertRaises(FinancialOperationsDisabled):
            await DeliveryCoordinator(self.flow.handlers.orders, sender).deliver(101, paid.id)
        adapter.fulfill.assert_not_called()
        sender.send_private.assert_not_called()
