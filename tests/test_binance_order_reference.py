"""Cotejo de referencias con datos sintéticos y SQLite temporal. Nunca dinero real."""

from dataclasses import replace
from decimal import Decimal
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs

import httpx

from jv_supply.binance_personal import (IdentifierRelation, PersonalPayConfig, PersonalPayError,
    PersonalPayMatchResult, PersonalPayMatchStatus as Status, PersonalPayUsage, check_personal_pay_reference,
    compare_personal_pay_ids, parse_account_identity, parse_pay_history)
from jv_supply.db.database import Database
from scripts import check_binance_pay_history as diagnostic
from tests import test_binance_personal as fixtures


def authenticated_history(rows=None):
    return replace(parse_pay_history(fixtures.payload(rows)), authenticated_context=object())


class ReferenceCheckTests(unittest.TestCase):
    def setUp(self):
        # Reutilizar fixtures sin importar una clase TestCase al namespace del módulo.
        self.flow = fixtures.PersonalPayVerifierTests()
        self.flow.addCleanup = self.addCleanup
        self.flow.setUp()
        self.history = authenticated_history()
        self.identity = parse_account_identity({"uid": int(fixtures.UID)}, self.history.authenticated_context)

    def arguments(self, **changes):
        arguments = dict(buyer_reference=fixtures.REFERENCE, expected_amount=Decimal("13.00"),
                         expected_currency="USDT", order_id=self.flow.attempt.id, buyer_id=101,
                         attempt_created_at=self.flow.attempt.created_at, history=self.history,
                         account_uid=fixtures.UID, identity=self.identity, attempt=self.flow.attempt,
                         usage=self.flow.usage(), now=self.flow.now[0])
        arguments.update(changes)
        return arguments

    def check(self, **changes):
        return check_personal_pay_reference(**self.arguments(**changes))

    def trade(self, **changes):
        return replace(self.history, trades=parse_pay_history(fixtures.payload([fixtures.row(**changes)])).trades)

    def test_matching_receipt_id_is_not_documented_equivalence_or_verified_payment(self):
        result = self.check()
        self.assertTrue(result.literal_match)
        self.assertEqual(result.status, Status.INFORMACION_INSUFICIENTE)
        self.assertIn("receipt_order_id_equivalence_not_documented", result.blockers)
        self.assertIn("final_status_not_documented", result.blockers)
        self.assertIn("authenticated_buyer_order_binding_missing", result.blockers)
        self.assertFalse(result.can_confirm or result.can_enqueue)

    def test_documented_api_transaction_id_matches_but_other_commercial_evidence_is_missing(self):
        result = self.check(identifier_kind="api_transaction_id")
        self.assertTrue(result.literal_match)
        self.assertEqual(result.status, Status.INFORMACION_INSUFICIENTE)
        self.assertNotIn("receipt_order_id_equivalence_not_documented", result.blockers)
        self.assertIn("authenticated_buyer_order_binding_missing", result.blockers)

    def test_nonmatching_api_id_and_unknown_receipt_id_have_different_scopes(self):
        api = self.check(buyer_reference="NOT_IN_HISTORY", identifier_kind="api_transaction_id")
        receipt = self.check(buyer_reference="NOT_IN_HISTORY")
        self.assertEqual(api.status, Status.NO_COINCIDE)
        self.assertEqual(receipt.status, Status.INFORMACION_INSUFICIENTE)
        self.assertEqual(api.reason, "identifier_not_observed_in_window")

    def test_account_identifiers_are_not_transaction_identifiers_even_if_text_is_equal(self):
        history = self.trade(transactionId=fixtures.UID)
        for kind in ("binance_uid", "binance_pay_id", "merchant_prepay_id"):
            result = self.check(buyer_reference=fixtures.UID, history=history, identifier_kind=kind)
            self.assertEqual(result.status, Status.NO_COINCIDE)
            self.assertEqual(result.reason, "different_identifier_namespace")

    def test_outgoing_or_zero_is_not_a_received_payment(self):
        for amount in ("-13.00", "0"):
            result = self.check(history=self.trade(amount=amount))
            self.assertEqual((result.status, result.reason), (Status.NO_COINCIDE, "not_incoming"))

    def test_amount_is_exact_without_rounding(self):
        for amount in ("12.99999999", "13.00000001"):
            result = self.check(history=self.trade(amount=amount))
            self.assertEqual((result.status, result.reason), (Status.NO_COINCIDE, "amount_mismatch"))

    def test_wrong_currency_is_not_converted(self):
        result = self.check(history=self.trade(currency="BNB"))
        self.assertEqual((result.status, result.reason), (Status.NO_COINCIDE, "asset_mismatch"))

    def test_missing_recipient_stays_insufficient_despite_verified_account(self):
        result = self.check(history=self.trade(receiverInfo={}))
        self.assertEqual(result.status, Status.INFORMACION_INSUFICIENTE)
        self.assertEqual(result.reason, "recipient_not_independently_demonstrated")

    def test_wrong_recipient_is_rejected(self):
        result = self.check(history=self.trade(receiverInfo={"binanceId": "22222222"}))
        self.assertEqual(result.status, Status.NO_COINCIDE)

    def test_id_already_used_is_not_available_for_another_order(self):
        result = self.check(usage=replace(self.flow.usage(), already_used=True))
        self.assertEqual(result.status, Status.YA_UTILIZADO)

    def test_duplicate_api_records_are_ambiguous(self):
        history = replace(self.history, trades=self.history.trades * 2)
        result = self.check(history=history)
        self.assertEqual(result.status, Status.AMBIGUO)
        self.assertFalse(result.can_confirm or result.can_enqueue)

    def test_two_claims_for_one_transaction_are_ambiguous(self):
        usage = replace(self.flow.usage(), claim_owners=frozenset(((101, self.flow.attempt.id), (202, "b" * 32))))
        self.assertEqual(self.check(usage=usage).status, Status.AMBIGUO)

    def test_equal_amount_orders_do_not_replace_id_and_buyer_binding(self):
        other = self.flow.attempts.create(202, "binance_pay", self.flow.attempt.amount, "checkout", "second", "second")
        self.flow.engine.bind(202, other.id, replace(self.flow.terms, reference=other.id))
        self.flow.attempts.submit_client_reference(202, other.id, "SECOND_REFERENCE")
        other = self.flow.attempts.get(202, other.id)
        rows = [fixtures.row(), fixtures.row(transactionId="SECOND_REFERENCE")]
        history = replace(self.history, trades=parse_pay_history(fixtures.payload(rows)).trades)
        with self.flow.database.connect() as connection:
            usage = PersonalPayUsage.read(connection, "SECOND_REFERENCE")
        first = self.check(history=history)
        second = self.check(buyer_reference="SECOND_REFERENCE", history=history, attempt=other, usage=usage,
                            order_id=other.id, buyer_id=202, attempt_created_at=other.created_at)
        wrong_buyer = self.check(buyer_reference="SECOND_REFERENCE", history=history, attempt=other, usage=usage,
                                 order_id=other.id, buyer_id=101, attempt_created_at=other.created_at)
        self.assertEqual((first.status, second.status), (Status.INFORMACION_INSUFICIENTE,) * 2)
        self.assertEqual(wrong_buyer.status, Status.NO_COINCIDE)
        self.assertFalse(first.can_enqueue or second.can_enqueue or wrong_buyer.can_enqueue)

    def test_payment_before_attempt_creation_is_rejected(self):
        result = self.check(history=self.trade(transactionTime=self.flow.attempt.created_at * 1000 - 1))
        self.assertEqual((result.status, result.reason), (Status.NO_COINCIDE, "transaction_outside_attempt"))

    def test_incomplete_or_truncated_history_never_gives_a_verified_match(self):
        for history in (replace(self.history, potentially_truncated=True), replace(self.history, incomplete_records=1)):
            result = self.check(history=history)
            self.assertEqual(result.status, Status.INFORMACION_INSUFICIENTE)
            self.assertFalse(result.can_confirm)

    def test_api_failure_is_explicit_and_does_not_return_original_message(self):
        result = self.check(api_error=PersonalPayError("PRIVATE-ERROR-TEXT"))
        self.assertEqual(result.status, Status.ERROR_API)
        self.assertNotIn("PRIVATE", repr(result))

    def test_unauthenticated_history_or_identity_cannot_be_a_verified_match(self):
        for changes in ({"history": replace(self.history, authenticated_context=None)}, {"identity": None}):
            self.assertEqual(self.check(**changes).status, Status.INFORMACION_INSUFICIENTE)

    def test_no_server_order_context_cannot_prove_unique_association_or_previous_uses(self):
        result = self.check(attempt=None, usage=None)
        self.assertEqual((result.status, result.reason), (Status.INFORMACION_INSUFICIENTE, "server_order_context_missing"))
        self.assertEqual(self.check(attempt=replace(self.flow.attempt, purpose="topup")).status, Status.NO_COINCIDE)
        self.assertEqual(self.check(usage=object()).status, Status.INFORMACION_INSUFICIENTE)
        self.assertEqual(self.check(usage=replace(self.flow.usage(), bound_terms=object())).status, Status.INFORMACION_INSUFICIENTE)

    def test_invalid_expectations_do_not_use_float_or_guess(self):
        for changes in ({"expected_amount": 13.0}, {"expected_amount": Decimal("NaN")}, {"buyer_id": True},
                        {"attempt_created_at": 0}, {"expected_currency": "usdt"}):
            self.assertEqual(self.check(**changes).status, Status.NO_COINCIDE)

    def test_function_has_no_io_and_leaves_all_business_tables_unchanged(self):
        arguments = self.arguments()
        with self.flow.database.connect() as connection:
            before = "\n".join(connection.iterdump())
            connection.execute("PRAGMA query_only=ON")
            connection.execute("BEGIN")
            arguments["usage"] = PersonalPayUsage.read(connection, fixtures.REFERENCE)
            with patch.object(Database, "connect", side_effect=AssertionError("No SQLite IO")), \
                    patch("httpx.AsyncClient", side_effect=AssertionError("No network")):
                result = check_personal_pay_reference(**arguments)
            self.assertEqual(before, "\n".join(connection.iterdump()))
            self.assertFalse(result.can_confirm or result.can_enqueue)

    def test_reserved_match_status_still_cannot_enable_commercial_actions(self):
        self.assertEqual({value.value for value in Status}, {"MATCH_VERIFICABLE", "NO_COINCIDE", "AMBIGUO",
                         "INFORMACION_INSUFICIENTE", "YA_UTILIZADO", "ERROR_API"})
        result = PersonalPayMatchResult(Status.MATCH_VERIFICABLE, "reserved_not_emitted_by_personal_adapter")
        self.assertFalse(result.can_confirm or result.can_enqueue)


class IdentifierComparisonTests(unittest.TestCase):
    def test_literal_equality_is_observed_but_general_equivalence_is_not_documented(self):
        result = compare_personal_pay_ids(fixtures.REFERENCE, authenticated_history())
        self.assertTrue(result.literal_match)
        self.assertEqual(result.relation, IdentifierRelation.NO_DEMOSTRADA)

    def test_different_selected_literal_pair_is_contradicted_only_for_that_pair(self):
        result = compare_personal_pay_ids("RECEIPT_OTHER", authenticated_history(), historical_transaction_id=fixtures.REFERENCE)
        self.assertFalse(result.literal_match)
        self.assertEqual(result.relation, IdentifierRelation.CONTRADICHA)
        self.assertEqual(result.reason, "selected_literal_pair_differs")

    def test_selector_not_in_history_does_not_prove_global_nonpayment_or_id_equivalence(self):
        result = compare_personal_pay_ids("RECEIPT_OTHER", authenticated_history(), historical_transaction_id="UNOBSERVED")
        self.assertEqual(result.relation, IdentifierRelation.NO_DEMOSTRADA)
        self.assertEqual(result.reason, "identifier_not_observed_in_window")

    def test_no_prefix_stripping_or_numeric_coercion_is_performed(self):
        for value in ("FIXTURE_0001", 12345, " " + fixtures.REFERENCE):
            self.assertIsNot(compare_personal_pay_ids(value, authenticated_history()).literal_match, True)


class IdentifierDiagnosticTests(unittest.IsolatedAsyncioTestCase):
    def environment(self, order=fixtures.REFERENCE, transaction=fixtures.REFERENCE):
        return {"BINANCE_PERSONAL_API_KEY": fixtures.KEY, "BINANCE_PERSONAL_API_SECRET": fixtures.SECRET,
                "BINANCE_PERSONAL_ACCOUNT_UID": fixtures.UID, "BINANCE_PERSONAL_DIAGNOSTIC_ORDER_ID": order,
                "BINANCE_PERSONAL_DIAGNOSTIC_TRANSACTION_ID": transaction}

    async def test_synthetic_mode_never_reads_credentials_network_or_sqlite(self):
        with patch.object(PersonalPayConfig, "from_environment", side_effect=AssertionError("No keys")), \
                patch("httpx.AsyncClient", side_effect=AssertionError("No network")), \
                patch.object(Database, "initialize", side_effect=AssertionError("No database")):
            result, code = await diagnostic.run(["--synthetic"])
        self.assertEqual(code, 0)
        self.assertTrue(result.synthetic)
        self.assertTrue(result.comparison.literal_match)
        self.assertEqual(result.status, Status.INFORMACION_INSUFICIENTE)
        self.assertIn("SINTÉTICO SIN RED", result.render())
        self.assertEqual(len(result.render().splitlines()), 5)
        self.assertNotIn("SYNTHETIC_TRANSACTION", result.render())

    async def test_historical_mode_is_single_read_without_identifier_query_parameters_or_database(self):
        seen = []
        def answer(request):
            seen.append(request)
            self.assertEqual(request.method, "GET")
            self.assertEqual(request.url.path, "/sapi/v1/pay/transactions")
            self.assertEqual(set(parse_qs(request.url.query.decode())), {"startTime", "endTime", "limit", "recvWindow", "timestamp", "signature"})
            return httpx.Response(200, json=fixtures.payload())
        with patch.object(Database, "connect", side_effect=AssertionError("No commercial DB")):
            result, code = await diagnostic.run(["--run", "--compare-ids", "--days", "1"],
                                                environ=self.environment(), transport=httpx.MockTransport(answer))
        self.assertEqual((code, len(seen)), (0, 1))
        self.assertTrue(result.comparison.literal_match)
        self.assertEqual(result.comparison.relation, IdentifierRelation.NO_DEMOSTRADA)
        for private in (fixtures.KEY, fixtures.SECRET, fixtures.UID, fixtures.REFERENCE, "PRIVATE-NAME"):
            self.assertNotIn(private, result.render())

    async def test_historical_pair_difference_does_not_claim_global_non_equivalence(self):
        result, code = await diagnostic.run(["--run", "--compare-ids"], environ=self.environment(order="DIFFERENT_ORDER_ID"),
            transport=httpx.MockTransport(lambda request: httpx.Response(200, json=fixtures.payload())))
        self.assertEqual(code, 0)
        self.assertEqual(result.comparison.relation, IdentifierRelation.CONTRADICHA)
        self.assertIn("par seleccionado", result.observations)
        self.assertEqual(result.status, Status.INFORMACION_INSUFICIENTE)

    async def test_missing_historical_reference_does_not_read_credentials_or_call_binance(self):
        with patch.object(PersonalPayConfig, "from_environment", side_effect=AssertionError("No credentials")):
            result, code = await diagnostic.run(["--run", "--compare-ids"], environ={})
        self.assertEqual(code, 2)
        self.assertEqual(result.comparison.relation, IdentifierRelation.NO_DEMOSTRADA)

    async def test_empty_historical_window_is_not_proof_of_nonpayment(self):
        result, code = await diagnostic.run(["--run", "--compare-ids"], environ=self.environment(),
            transport=httpx.MockTransport(lambda request: httpx.Response(200, json=fixtures.payload([]))))
        self.assertEqual(code, 0)
        self.assertEqual(result.status, Status.INFORMACION_INSUFICIENTE)
        self.assertIn("no equivale a demostrar ausencia de pago", result.observations)

    async def test_historical_api_failure_is_redacted_and_not_retried(self):
        seen = []
        def answer(request):
            seen.append(request)
            return httpx.Response(429, headers={"Retry-After": "60"}, json={"code": -1003, "msg": fixtures.SECRET})
        result, code = await diagnostic.run(["--run", "--compare-ids"], environ=self.environment(), transport=httpx.MockTransport(answer))
        self.assertEqual((code, len(seen), result.status), (1, 1, Status.ERROR_API))
        self.assertNotIn(fixtures.SECRET, result.render())

    async def test_synthetic_mode_cannot_be_combined_with_live_activation(self):
        with patch.object(PersonalPayConfig, "from_environment", side_effect=AssertionError("No credentials")):
            result, code = await diagnostic.run(["--run", "--synthetic"], environ=self.environment())
        self.assertEqual(code, 2)
