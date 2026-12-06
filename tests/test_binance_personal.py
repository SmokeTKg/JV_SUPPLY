"""Solo respuestas oficiales simuladas, claves ficticias y SQLite temporal."""

import asyncio
from contextlib import redirect_stdout
from dataclasses import replace
from decimal import Decimal
import hashlib
import hmac
import io
import logging
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs

import httpx

from jv_supply.binance_personal import (PAY_HISTORY_URL, ACCOUNT_IDENTITY_URL, MAX_RESPONSE_BYTES, PersonalPayConfig, PersonalPayError,
    PersonalPayHistoryClient, PersonalPayHistoryVerifier, PersonalPayUsage, diagnose_error, diagnose_history,
    hmac_signature, parse_pay_history, parse_account_identity)
from jv_supply.db.database import Database
from jv_supply.money import Money
from jv_supply.payment_verification import EvidenceRejected, SettlementTerms
from jv_supply.payments import PaymentAttempts, PaymentReconciliation
from jv_supply.users import UserRepository
from jv_supply.wallet import WalletRepository, FinancialOperationsDisabled
from scripts import check_binance_pay_history as diagnostic


KEY, SECRET, UID = "fixture-personal-key", "fixture-personal-secret", "76543210"
STAMP = 1_700_000_001_000
REFERENCE = "M_P_FIXTURE_0001"


def row(**changes):
    result = {"orderType": "C2C", "transactionId": REFERENCE, "transactionTime": STAMP,
              "amount": "13.00000000", "currency": "USDT",
              "receiverInfo": {"binanceId": UID, "name": "PRIVATE-NAME", "email": "private@example.invalid"},
              "payerInfo": {"name": "PRIVATE-PAYER"}}
    result.update(changes)
    return result


def payload(rows=None):
    return {"code": "000000", "success": True, "message": "success", "data": [row()] if rows is None else rows}


class PersonalPaySigningTests(unittest.TestCase):
    def test_hmac_matches_independent_rfc4231_vector(self):
        self.assertEqual(hmac_signature("\x0b" * 20, "Hi There"),
                         "b0344c61d8db38535ca8afceaf0bf12b881dc200c9833da726e9376c2e32cff7")

    def test_configuration_reads_only_personal_names_and_hides_credentials(self):
        config = PersonalPayConfig.from_environment({"BINANCE_PERSONAL_API_KEY": KEY,
            "BINANCE_PERSONAL_API_SECRET": SECRET, "BINANCE_PERSONAL_ACCOUNT_UID": UID,
            "TELEGRAM_BOT_TOKEN": "must-not-be-used", "BINANCE_API_SECRET": "must-not-be-used"})
        self.assertEqual(config.api_key, KEY)
        self.assertEqual(config.api_secret, SECRET)
        self.assertNotIn(KEY, repr(config))
        self.assertNotIn(SECRET, repr(config))
        self.assertEqual(PersonalPayConfig.from_environment({"BINANCE_API_KEY": KEY}).api_key, "")

    def test_missing_or_invalid_credentials_and_uid(self):
        for config in (PersonalPayConfig(), PersonalPayConfig(KEY), PersonalPayConfig(KEY + "\n", SECRET),
                       PersonalPayConfig(KEY, SECRET, "pay-id")):
            with self.subTest(config=config), self.assertRaises(PersonalPayError):
                config.require_credentials()

    def test_empty_history_is_not_proof_of_a_working_verifier(self):
        result = diagnose_history(parse_pay_history(payload([])), UID)
        self.assertTrue(result.access)
        self.assertEqual(result.incoming, "SIN DATOS")
        self.assertEqual(result.fields, "INSUFICIENTES")
        self.assertIn("no demuestra", result.observations.lower())
        self.assertEqual(result.case, "C")

    def test_direction_and_receiver_are_independent_of_payer_name(self):
        for trade, expected in ((row(), "SÍ"), (row(amount="-13.00"), "NO"),
                                (row(receiverInfo={"binanceId": "22222222"}), "SÍ"),
                                (row(receiverInfo={}), "SÍ")):
            with self.subTest(expected=expected):
                self.assertEqual(diagnose_history(parse_pay_history(payload([trade])), UID).incoming, expected)
        self.assertEqual(diagnose_history(parse_pay_history(payload()), "").fields, "INSUFICIENTES")

    def test_case_d_only_outgoing_or_zero_does_not_assert_whole_account_history(self):
        for amount in ("-13.00", "0"):
            result = diagnose_history(parse_pay_history(payload([row(amount=amount)])), UID)
            self.assertEqual((result.case, result.incoming), ("D", "NO"))
            self.assertIn("registros evaluados", result.observations)

    def test_receiver_cases_report_each_failure_without_identifiers(self):
        cases = ((row(), "", "falta el UID esperado", "C"),
                 (row(receiverInfo={"accountId": UID}), UID, "no equivale al UID", "C"),
                 (row(receiverInfo={"binanceId": "22222222"}), UID, "distinto", "D"),
                 (row(payerInfo={"binanceId": UID}), UID, "autopagos", "D"),
                 (row(orderType="PAY_REFUND"), UID, "tipos distintos", "D"))
        for trade, configured, reason, case in cases:
            with self.subTest(reason=reason):
                result = diagnose_history(parse_pay_history(payload([trade])), configured)
                self.assertEqual((result.case, result.incoming, result.fields), (case, "SÍ", "INSUFICIENTES"))
                self.assertIn(reason, result.observations)
                for private in (UID, REFERENCE, "PRIVATE", "22222222"):
                    self.assertNotIn(private, result.render())

    def test_incomplete_records_are_not_reported_as_empty_or_api_permission_failure(self):
        for trade, incoming in ((row(currency=None), "SÍ"), (row(transactionId=None), "SÍ"),
                                (row(amount=None), "SIN DATOS"), (None, "SIN DATOS")):
            with self.subTest(incoming=incoming):
                history = parse_pay_history(payload([trade]), allow_incomplete=True)
                result = diagnose_history(history, UID)
                self.assertEqual(history.record_count, 1)
                self.assertEqual((result.case, result.incoming), ("D", incoming))
                self.assertTrue(result.access)
                self.assertEqual(len(result.render().splitlines()), 5)

    def test_case_a_proves_recipient_field_only_never_final_confirmation(self):
        history = replace(parse_pay_history(payload()), authenticated_context=object())
        result = diagnose_history(history, UID)
        self.assertEqual((result.case, result.incoming), ("A", "SÍ"))
        self.assertEqual(result.fields, "INSUFICIENTES")
        self.assertIn("receiverInfo.binanceId", result.observations)
        self.assertIn("bloqueada", result.observations)
        self.assertIn("CASO A:", result.render())

    def test_partial_and_duplicate_histories_cannot_prove_recipient(self):
        histories = (parse_pay_history(payload(), limit=1), parse_pay_history(payload([row(), row()])),
                     parse_pay_history(payload([row(), row(transactionId=None)]), allow_incomplete=True))
        for history in histories:
            with self.subTest(history=history):
                self.assertEqual(diagnose_history(history, UID).case, "D")

    def test_missing_receiver_uid_reports_field_presence_and_never_copies_pay_id(self):
        cases = ((None, "receiver_info_missing", "receiverInfo ausente"),
                 ({}, "uid_missing", "no incluye binanceId"),
                 ({"accountId": UID}, "pay_id_only", "Solo hay accountId"),
                 ({"binanceId": int(UID)}, "uid_unusable", "formato no documentado"),
                 ([], "receiver_info_invalid", "formato no admitido"))
        for info, state, note in cases:
            history = replace(parse_pay_history(payload([row(receiverInfo=info)])), authenticated_context=object())
            result = diagnose_history(history, UID)
            self.assertEqual(history.trades[0].recipient_field_state, state)
            self.assertIsNone(history.trades[0].recipient_uid)
            self.assertEqual(result.case, "B")
            self.assertIn(note, result.observations)
            self.assertNotIn(UID, result.render())

    def test_verified_account_does_not_manufacture_missing_transaction_recipient(self):
        context = object()
        history = replace(parse_pay_history(payload([row(receiverInfo={})])), authenticated_context=context)
        identity = parse_account_identity({"uid": int(UID), "balances": [{"asset": "PRIVATE"}]}, context)
        result = diagnose_history(history, UID, identity=identity)
        self.assertEqual(result.case, "B")
        self.assertIn("identidad autenticada y coincidente", result.observations)
        self.assertIn("receptor no demostrado", result.observations)
        self.assertIsNone(history.trades[0].recipient_uid)
        self.assertEqual(result.fields, "INSUFICIENTES")
        self.assertEqual(set(identity.__dict__), {"uid", "authenticated_context"})
        self.assertNotIn(UID, repr(identity) + result.render())

    def test_account_identity_cannot_be_obtained_from_pay_id_or_malformed_uid(self):
        for body in ({}, {"accountId": int(UID)}, {"uid": True}, {"uid": UID}, {"uid": 0}):
            with self.assertRaises(PersonalPayError) as caught:
                parse_account_identity(body, object())
            self.assertEqual(caught.exception.code, "identity_unavailable")

    def test_identity_requires_same_authenticated_context_and_expected_uid(self):
        context = object()
        history = replace(parse_pay_history(payload()), authenticated_context=context)
        identities = (parse_account_identity({"uid": int(UID)}, object()),
                      parse_account_identity({"uid": 22222222}, context))
        for identity in identities:
            result = diagnose_history(history, UID, identity=identity)
            self.assertEqual(result.case, "D")
            self.assertEqual(result.fields, "INSUFICIENTES")

    def test_account_identity_not_requested_is_not_reported_verified(self):
        context = object()
        history = replace(parse_pay_history(payload()), authenticated_context=context)
        result = diagnose_history(history, UID)
        self.assertEqual(result.case, "A")
        self.assertIn("identidad no contrastada", result.observations)
        self.assertNotIn("identidad autenticada y coincidente", result.observations)

    def test_fields_without_authenticated_history_do_not_prove_recipient(self):
        result = diagnose_history(parse_pay_history(payload()), UID)
        self.assertEqual(result.case, "C")
        self.assertIn("falta un contexto autenticado", result.observations)

    def test_decimal_precision_and_personal_fields_are_discarded(self):
        history = parse_pay_history(payload([row(amount="13.00000001")]))
        self.assertEqual(history.trades[0].amount, Decimal("13.00000001"))
        self.assertNotIn("PRIVATE", repr(history.trades))
        self.assertNotIn("private@example", str(history.trades[0].__dict__))
        self.assertNotIn("name", history.trades[0].__dict__)

    def test_malformed_or_missing_fields_fail_closed(self):
        for changes in ({"amount": 13.0}, {"amount": "NaN"}, {"amount": "1.000000001"},
                        {"transactionId": None}, {"transactionTime": True}, {"currency": None}):
            with self.subTest(changes=changes), self.assertRaises(PersonalPayError):
                parse_pay_history(payload([row(**changes)]))
        for value in ({"code": "000000", "success": True}, payload([None])):
            with self.assertRaises(PersonalPayError):
                parse_pay_history(value)

    def test_full_window_is_reported_as_potentially_truncated(self):
        result = diagnose_history(parse_pay_history(payload([row()]), limit=1), UID)
        self.assertIn("truncada", result.observations)
        self.assertEqual(len(result.render().splitlines()), 5)


class PersonalPayClientTests(unittest.IsolatedAsyncioTestCase):
    def client(self, handler, config=None):
        return PersonalPayHistoryClient(config or PersonalPayConfig(KEY, SECRET, UID),
                                        transport=httpx.MockTransport(handler), clock=lambda: STAMP / 1000)

    async def test_one_signed_get_with_only_official_parameters(self):
        requests = []
        def answer(request):
            requests.append(request)
            query, signature = request.url.query.decode().rsplit("&signature=", 1)
            expected = hmac.new(SECRET.encode(), query.encode(), hashlib.sha256).hexdigest()
            self.assertTrue(hmac.compare_digest(signature, expected))
            self.assertEqual(request.headers["X-MBX-APIKEY"], KEY)
            self.assertEqual(str(request.url.copy_with(query=None)), PAY_HISTORY_URL)
            self.assertEqual(request.method, "GET")
            params = parse_qs(query)
            self.assertEqual(set(params), {"timestamp", "startTime", "endTime", "recvWindow", "limit"})
            self.assertEqual(params["timestamp"], [str(STAMP)])
            self.assertEqual(params["recvWindow"], ["5000"])
            self.assertEqual(int(params["endTime"][0]) - int(params["startTime"][0]), 90 * 86400000)
            self.assertFalse(request.content)
            return httpx.Response(200, json=payload())
        client = self.client(answer)
        result = await client.history(authorized=True)
        self.assertEqual(result.trades[0].amount, Decimal("13.00000000"))
        with self.assertRaises(PersonalPayError) as caught:
            await client.history(authorized=True)
        self.assertEqual(caught.exception.code, "already_queried")
        self.assertEqual(len(requests), 1)

    async def test_default_authorization_missing_credentials_and_bad_windows_use_no_network(self):
        def forbidden(request):
            self.fail("No se autorizó ninguna solicitud.")
        for client, arguments in ((self.client(forbidden), {}),
                                  (self.client(forbidden, PersonalPayConfig()), {"authorized": True}),
                                  (self.client(forbidden), {"authorized": True, "days": 91}),
                                  (self.client(forbidden), {"authorized": True, "limit": 101})):
            with self.assertRaises(PersonalPayError):
                await client.history(**arguments)

    async def test_invalid_signature_is_rejected_by_simulated_server(self):
        def answer(request):
            query, signature = request.url.query.decode().rsplit("&signature=", 1)
            expected = hmac.new(SECRET.encode(), query.encode(), hashlib.sha256).hexdigest()
            if not hmac.compare_digest(signature, expected):
                return httpx.Response(400, json={"code": -1022, "msg": "untrusted sensitive text"})
            self.fail("Se esperaba una firma inválida.")
        with self.assertRaises(PersonalPayError) as caught:
            await self.client(answer, PersonalPayConfig(KEY, "wrong-fixture-secret")).history(authorized=True)
        self.assertEqual(caught.exception.code, "signature")

    async def test_permissions_ip_region_clock_and_api_errors_are_sanitized(self):
        for status, code, category in ((400, -2015, "key_ip_permissions"), (401, -1002, "authentication"),
                                      (400, -1002, "permissions"), (403, -1, "ip_or_waf"),
                                      (451, -1, "region"), (400, -1021, "clock"), (500, -1, "api_error")):
            def answer(request):
                return httpx.Response(status, json={"code": code, "msg": SECRET + " PRIVATE-NAME"})
            with self.subTest(category=category), self.assertRaises(PersonalPayError) as caught:
                await self.client(answer).history(authorized=True)
            self.assertEqual(caught.exception.code, category)
            self.assertEqual(diagnose_error(caught.exception).case, "E")
            rendered = diagnose_error(caught.exception).render()
            self.assertEqual(len(rendered.splitlines()), 5)
            self.assertNotIn(SECRET, rendered)
            self.assertNotIn("PRIVATE-NAME", rendered)

    async def test_rate_limit_no_retry_and_retry_after_preserved(self):
        seen = []
        def answer(request):
            seen.append(request)
            return httpx.Response(429, headers={"Retry-After": "60"}, json={"code": -1003})
        with self.assertRaises(PersonalPayError) as caught:
            await self.client(answer).history(authorized=True)
        self.assertEqual((caught.exception.code, caught.exception.retry_after), ("rate_limit", 60))
        self.assertIn("60 segundos", diagnose_error(caught.exception).observations)
        self.assertEqual(len(seen), 1)

    async def test_redirect_is_not_followed(self):
        seen = []
        def answer(request):
            seen.append(str(request.url.host))
            return httpx.Response(302, headers={"Location": "https://example.invalid/steal"})
        with self.assertRaises(PersonalPayError):
            await self.client(answer).history(authorized=True)
        self.assertEqual(seen, ["api.binance.com"])

    async def test_connection_errors_never_include_original_message(self):
        def answer(request):
            raise httpx.ConnectError(SECRET + " signed-url-sensitive", request=request)
        with self.assertRaises(PersonalPayError) as caught:
            await self.client(answer).history(authorized=True)
        self.assertEqual(caught.exception.code, "connection")
        self.assertFalse(caught.exception.connected)
        self.assertNotIn(SECRET, repr(caught.exception))
        self.assertNotIn("signed-url", diagnose_error(caught.exception).render())

    async def test_oversize_or_non_json_response_is_not_exposed(self):
        for content in (b"x" * (MAX_RESPONSE_BYTES + 1), b"private response not JSON"):
            with self.assertRaises(PersonalPayError):
                await self.client(lambda request: httpx.Response(200, content=content)).history(authorized=True)

    async def test_cli_default_never_reads_credentials_or_requests_network(self):
        with patch.object(PersonalPayConfig, "from_environment", side_effect=AssertionError("No claves")):
            result, code = await diagnostic.run([])
        self.assertEqual(code, 0)
        self.assertFalse(result.access)

    async def test_cli_only_emits_five_redacted_lines_and_no_database_access(self):
        environment = {"BINANCE_PERSONAL_API_KEY": KEY, "BINANCE_PERSONAL_API_SECRET": SECRET,
                       "BINANCE_PERSONAL_ACCOUNT_UID": UID}
        def answer(request):
            return httpx.Response(200, json=payload())
        with patch.object(Database, "initialize", side_effect=AssertionError("No SQLite")), \
                patch.object(Database, "connect", side_effect=AssertionError("No SQLite")), \
                patch.object(PaymentAttempts, "create", side_effect=AssertionError("No intentos")), \
                patch.object(WalletRepository, "admin_adjustment", side_effect=AssertionError("No saldos")):
            result, code = await diagnostic.run(["--run"], environ=environment, transport=httpx.MockTransport(answer))
        visible = result.render()
        self.assertEqual(code, 0)
        self.assertEqual(len(visible.splitlines()), 5)
        self.assertIn("CONEXIÓN: OK", visible)
        self.assertIn("TRANSFERENCIAS ENTRANTES IDENTIFICABLES: SÍ", visible)
        self.assertIn("CAMPOS PARA CONCILIACIÓN: INSUFICIENTES", visible)
        for private in (KEY, SECRET, UID, REFERENCE, "PRIVATE-NAME", "private@example"):
            self.assertNotIn(private, visible)

    async def test_cli_narrow_window_makes_one_request_and_accepts_incomplete_history_for_diagnosis_only(self):
        environment = {"BINANCE_PERSONAL_API_KEY": KEY, "BINANCE_PERSONAL_API_SECRET": SECRET,
                       "BINANCE_PERSONAL_ACCOUNT_UID": UID}
        requests = []
        def answer(request):
            requests.append(request)
            params = parse_qs(request.url.query.decode())
            self.assertEqual(int(params["endTime"][0]) - int(params["startTime"][0]), 86400000)
            return httpx.Response(200, json=payload([row(currency=None)]))
        result, code = await diagnostic.run(["--run", "--days", "1"], environ=environment,
                                            transport=httpx.MockTransport(answer))
        self.assertEqual((code, result.case), (0, "D"))
        self.assertTrue(result.access)
        self.assertEqual(len(requests), 1)

    async def test_invalid_cli_window_never_loads_credentials(self):
        with patch.object(PersonalPayConfig, "from_environment", side_effect=AssertionError("No claves")):
            for value in ("0", "91", "-1", "1.5", "bad", "999999999999999999"):
                result, code = await diagnostic.run(["--run", "--days", value])
                self.assertEqual((code, result.case), (2, "E"))

    async def test_optional_account_identity_uses_only_two_signed_read_requests(self):
        seen = []
        environment = {"BINANCE_PERSONAL_API_KEY": KEY, "BINANCE_PERSONAL_API_SECRET": SECRET,
                       "BINANCE_PERSONAL_ACCOUNT_UID": UID}
        def answer(request):
            seen.append(str(request.url.copy_with(query=None)))
            query, signature = request.url.query.decode().rsplit("&signature=", 1)
            self.assertTrue(hmac.compare_digest(signature, hmac.new(SECRET.encode(), query.encode(), hashlib.sha256).hexdigest()))
            self.assertEqual(request.method, "GET")
            self.assertEqual(request.headers["X-MBX-APIKEY"], KEY)
            if request.url.path == "/api/v3/account":
                self.assertEqual(set(parse_qs(query)), {"timestamp", "recvWindow", "omitZeroBalances"})
                self.assertEqual(parse_qs(query)["omitZeroBalances"], ["true"])
                return httpx.Response(200, json={"uid": int(UID), "balances": [{"asset": "PRIVATE-BALANCE", "free": "999"}]})
            return httpx.Response(200, json=payload([row(receiverInfo={})]))
        with patch.object(Database, "connect", side_effect=AssertionError("No SQLite")):
            result, code = await diagnostic.run(["--run", "--days", "1", "--verify-account"], environ=environment,
                                                transport=httpx.MockTransport(answer))
        self.assertEqual(seen, [PAY_HISTORY_URL, ACCOUNT_IDENTITY_URL])
        self.assertEqual((code, result.case), (0, "B"))
        self.assertIn("identidad autenticada y coincidente", result.observations)
        self.assertIn("receptor no demostrado", result.observations)
        self.assertEqual(len(result.render().splitlines()), 5)
        for private in (UID, REFERENCE, KEY, SECRET, "PRIVATE-BALANCE", "999"):
            self.assertNotIn(private, result.render())

    async def test_account_identity_authorization_and_single_use_are_independent_of_pay(self):
        seen = []
        def answer(request):
            seen.append(request.url.path)
            return httpx.Response(200, json={"uid": int(UID)})
        client = self.client(answer)
        with self.assertRaises(PersonalPayError):
            await client.account_identity()
        self.assertEqual(seen, [])
        identity = await client.account_identity(authorized=True)
        self.assertEqual(identity.uid, UID)
        with self.assertRaises(PersonalPayError):
            await client.account_identity(authorized=True)
        self.assertEqual(seen, ["/api/v3/account"])

    async def test_account_identity_failure_preserves_pay_access_but_is_case_e(self):
        environment = {"BINANCE_PERSONAL_API_KEY": KEY, "BINANCE_PERSONAL_API_SECRET": SECRET,
                       "BINANCE_PERSONAL_ACCOUNT_UID": UID}
        for failure in (httpx.Response(400, json={"code": -2015, "msg": SECRET}),
                        httpx.Response(200, json={"balances": [{"asset": "PRIVATE"}]})):
            seen = []
            def answer(request):
                seen.append(request.url.path)
                return failure if request.url.path == "/api/v3/account" else httpx.Response(200, json=payload())
            result, code = await diagnostic.run(["--run", "--verify-account"], environ=environment,
                                                transport=httpx.MockTransport(answer))
            self.assertEqual((code, result.case), (1, "E"))
            self.assertTrue(result.access)
            self.assertEqual(result.incoming, "SÍ")
            self.assertIn("consulta de identidad fallida", result.observations)
            self.assertEqual(len(seen), 2)
            self.assertNotIn(SECRET, result.render())

    async def test_identity_from_another_client_cannot_authenticate_history(self):
        def answer(request):
            return httpx.Response(200, json={"uid": int(UID)}) if request.url.path == "/api/v3/account" else httpx.Response(200, json=payload())
        first, second = self.client(answer), self.client(answer)
        history = await first.history(authorized=True)
        identity = await second.account_identity(authorized=True)
        self.assertEqual(diagnose_history(history, UID, identity=identity).case, "D")

    async def test_account_flag_requires_explicit_run_and_cannot_be_repeated(self):
        with patch.object(PersonalPayConfig, "from_environment", side_effect=AssertionError("No claves")):
            for arguments in (["--verify-account"], ["--run", "--verify-account", "--verify-account"]):
                result, code = await diagnostic.run(arguments)
                self.assertEqual((code, result.case), (2, "E"))


class PersonalPayVerifierTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.database = Database(Path(temporary.name) / "personal-pay.sqlite3")
        self.database.initialize()
        for user in (101, 202, 999):
            UserRepository(self.database).register(user, "Ficticio", None)
        self.now = [STAMP / 1000 + 1]
        self.attempts = PaymentAttempts(self.database, clock=lambda: STAMP / 1000 - 1)
        self.wallet = WalletRepository(self.database, frozenset((999,)))
        self.attempt = self.attempts.create(101, "binance_pay", Money(Decimal("13.00"), "USD"), "checkout", "fixture", "fixture")
        # Cotización de liquidación explícita de la simulación, nunca conversión USD/USDT del bot.
        self.terms = SettlementTerms("binance_pay", self.attempt.id, "USDT", "binance_pay", UID, "", 1300000000, 8)
        self.engine = PaymentReconciliation(self.attempts, self.wallet, actor_id=999, simulation=True)
        self.engine.bind(101, self.attempt.id, self.terms)
        self.attempts.submit_client_reference(101, self.attempt.id, REFERENCE)
        self.attempt = self.attempts.get(101, self.attempt.id)
        self.verifier = PersonalPayHistoryVerifier(UID, clock=lambda: self.now[0])

    def usage(self):
        with self.database.connect() as connection:
            return PersonalPayUsage.read(connection, REFERENCE)

    def assess(self, trade=None, *, usage=None, terms=None, attempt=None):
        history = parse_pay_history(payload([row() if trade is None else trade]))
        return self.verifier.assess(attempt or self.attempt, terms or self.terms, REFERENCE, history,
                                    usage or self.usage())

    def test_matching_incoming_is_candidate_only_and_fake_status_never_confirms(self):
        for kind in ("C2C", "PAY"):
            assessment = self.assess(row(orderType=kind, status="PAID", merchantTradeNo=self.attempt.id))
            self.assertTrue(assessment.basic_checks_passed)
            self.assertFalse(assessment.can_confirm)
            self.assertEqual(assessment.reason, "missing_final_status_and_order_reference")

    def test_outgoing_zero_self_transfer_and_wrong_recipient_are_rejected(self):
        for changes in ({"amount": "-13.00"}, {"amount": "0"}, {"receiverInfo": {}},
                        {"receiverInfo": {"binanceId": "22222222"}}, {"payerInfo": {"binanceId": UID}}):
            with self.subTest(changes=changes), self.assertRaises(EvidenceRejected):
                self.assess(row(**changes))

    def test_wrong_amount_or_asset_is_rejected_without_rounding_or_conversion(self):
        for changes in ({"amount": "12.99999999"}, {"amount": "13.00000001"}, {"currency": "BNB"}, {"currency": "USD"}):
            with self.subTest(changes=changes), self.assertRaises(EvidenceRejected):
                self.assess(row(**changes))

    def test_refunds_boxes_remittances_and_holding_types_cannot_pay_orders(self):
        for kind in ("PAY_REFUND", "CRYPTO_BOX", "CRYPTO_BOX_RF", "PAYOUT", "C2C_HOLDING", "C2C_HOLDING_RF", "REMITTANCE"):
            with self.subTest(kind=kind), self.assertRaises(EvidenceRejected):
                self.assess(row(orderType=kind))

    def test_expired_or_terminal_attempt_and_transaction_outside_window(self):
        for attempt in (replace(self.attempt, expires_at=int(self.now[0])), replace(self.attempt, status="paid")):
            with self.assertRaises(EvidenceRejected):
                self.assess(attempt=attempt)
        for stamp in (self.attempt.created_at * 1000 - 1, self.attempt.expires_at * 1000, int(self.now[0] * 1000) + 1):
            with self.subTest(stamp=stamp), self.assertRaises(EvidenceRejected):
                self.assess(row(transactionTime=stamp))

    def test_missing_transaction_and_repeated_ids_in_same_history(self):
        missing = self.verifier.assess(self.attempt, self.terms, REFERENCE, parse_pay_history(payload([])), self.usage())
        self.assertFalse(missing.basic_checks_passed)
        self.assertFalse(missing.can_confirm)
        with self.assertRaises(EvidenceRejected):
            self.verifier.assess(self.attempt, self.terms, REFERENCE, parse_pay_history(payload([row(), row()])), self.usage())

    def test_used_id_and_ambiguous_claims_are_rejected(self):
        with self.database.connect() as connection:
            connection.execute("INSERT INTO payment_receipts VALUES(?,?,?,?,?,?,?)",
                               (self.attempt.id, "binance_pay", REFERENCE, "a" * 64,
                                int(self.now[0]), 999, "simulation"))
        self.assertTrue(self.usage().already_used)
        with self.assertRaises(EvidenceRejected):
            self.assess()
        other = self.attempts.create(202, "binance_pay", Money(Decimal("13.00"), "USD"), "checkout", "fixture2", "fixture2")
        self.attempts.submit_client_reference(202, other.id, REFERENCE)
        with self.assertRaises(EvidenceRejected) as caught:
            self.assess()
        self.assertEqual(str(caught.exception), "claim_missing_or_ambiguous")
        with self.database.connect() as connection:
            connection.execute("PRAGMA query_only=ON")
            connection.execute("BEGIN")
            plan = self.verifier.plan(connection, 101, self.attempt.id, parse_pay_history(payload()))
            self.assertEqual(plan.reason, "claim_missing_or_ambiguous")
            self.assertFalse(plan.can_enqueue)

    def test_unbound_terms_changed_user_and_claim_mismatch_are_rejected(self):
        for usage in (replace(self.usage(), claim_owners=frozenset()), replace(self.usage(), bound_terms=None),
                      replace(self.usage(), transaction_id="OTHER")):
            with self.assertRaises(EvidenceRejected):
                self.assess(usage=usage)
        with self.assertRaises(EvidenceRejected):
            self.assess(attempt=replace(self.attempt, user_id=202))
        with self.assertRaises(EvidenceRejected):
            self.assess(terms=replace(self.terms, amount_units=1400000000))

    def test_missing_receiver_configuration_never_allows_assessment(self):
        with self.assertRaises(EvidenceRejected):
            PersonalPayHistoryVerifier("").assess(self.attempt, self.terms, REFERENCE,
                                                   parse_pay_history(payload()), self.usage())

    def test_select_only_snapshot_and_checks_leave_every_table_unchanged(self):
        with self.database.connect() as connection:
            before = "\n".join(connection.iterdump())
            connection.execute("PRAGMA query_only=ON")
            usage = PersonalPayUsage.read(connection, REFERENCE)
            self.assertFalse(self.assess(usage=usage).can_confirm)
            with self.assertRaises(FinancialOperationsDisabled):
                asyncio.run(self.verifier.verify(self.attempt, self.terms))
            after = "\n".join(connection.iterdump())
            self.assertEqual(before, after)
            for table in ("orders", "wallet_movements", "payment_receipts", "purchase_jobs"):
                self.assertEqual(connection.execute("SELECT COUNT(*) FROM " + table).fetchone()[0], 0)

    def test_incomplete_or_truncated_history_cannot_hide_a_duplicate(self):
        histories = (parse_pay_history(payload(), limit=1),
                     parse_pay_history(payload([row(), row(transactionTime=None)]), allow_incomplete=True))
        for history in histories:
            with self.assertRaises(EvidenceRejected) as caught:
                self.verifier.assess(self.attempt, self.terms, REFERENCE, history, self.usage())
            self.assertEqual(str(caught.exception), "history_incomplete_or_truncated")

    def test_false_claimed_id_does_not_match_another_payment_with_same_amount(self):
        result = self.assess(row(transactionId="OTHER_SIMULATED_TRANSACTION"))
        self.assertFalse(result.basic_checks_passed)
        self.assertFalse(result.can_confirm)
        self.assertEqual(result.reason, "not_found_in_query_window")

    def test_review_plan_uses_existing_tables_in_read_transaction_without_queue_or_balance_changes(self):
        with self.database.connect() as connection:
            before = "\n".join(connection.iterdump())
            connection.execute("PRAGMA query_only=ON")
            connection.execute("BEGIN")
            plan = self.verifier.plan(connection, 101, self.attempt.id, parse_pay_history(payload()))
            self.assertTrue(plan.basic_checks_passed)
            self.assertFalse(plan.can_confirm)
            self.assertFalse(plan.can_enqueue)
            self.assertFalse(plan.existing_purchase_job)
            self.assertEqual(plan.reason, "missing_final_status_and_order_reference")
            self.assertEqual(before, "\n".join(connection.iterdump()))

    def test_review_plan_requires_snapshot_and_attempt_owner(self):
        with self.database.connect() as connection:
            with self.assertRaises(EvidenceRejected):
                self.verifier.plan(connection, 101, self.attempt.id, parse_pay_history(payload()))
            connection.execute("PRAGMA query_only=ON")
            connection.execute("BEGIN")
            with self.assertRaises(EvidenceRejected) as caught:
                self.verifier.plan(connection, 202, self.attempt.id, parse_pay_history(payload()))
            self.assertEqual(str(caught.exception), "attempt_not_owned")

    def test_equal_amount_orders_are_linked_only_by_unique_claim_not_amount(self):
        other = self.attempts.create(202, "binance_pay", self.attempt.amount, "checkout", "other-product", "other-order")
        other_terms = replace(self.terms, reference=other.id)
        self.engine.bind(202, other.id, other_terms)
        self.attempts.submit_client_reference(202, other.id, "OTHER_CLAIM")
        with self.database.connect() as connection:
            connection.execute("PRAGMA query_only=ON")
            connection.execute("BEGIN")
            first = self.verifier.plan(connection, 101, self.attempt.id, parse_pay_history(payload()))
            second = self.verifier.plan(connection, 202, other.id, parse_pay_history(payload()))
            self.assertTrue(first.basic_checks_passed)
            self.assertFalse(second.basic_checks_passed)
            self.assertEqual(second.reason, "not_found_in_query_window")
            self.assertFalse(first.can_enqueue or second.can_enqueue)

    def test_expired_review_does_not_expire_or_write_the_attempt(self):
        self.now[0] = self.attempt.expires_at
        with self.database.connect() as connection:
            before = "\n".join(connection.iterdump())
            connection.execute("PRAGMA query_only=ON")
            connection.execute("BEGIN")
            plan = self.verifier.plan(connection, 101, self.attempt.id, parse_pay_history(payload()))
            self.assertEqual(plan.reason, "attempt_unavailable")
            self.assertFalse(plan.can_enqueue)
            self.assertEqual(before, "\n".join(connection.iterdump()))

    def test_verified_account_is_not_a_fallback_for_missing_recipient_uid(self):
        context = object()
        history = replace(parse_pay_history(payload([row(receiverInfo={})])), authenticated_context=context)
        identity = parse_account_identity({"uid": int(UID)}, context)
        with self.database.connect() as connection:
            before = "\n".join(connection.iterdump())
            connection.execute("PRAGMA query_only=ON")
            connection.execute("BEGIN")
            plan = self.verifier.plan(connection, 101, self.attempt.id, history, identity=identity)
            self.assertEqual(plan.reason, "recipient_or_direction_mismatch")
            self.assertFalse(plan.can_confirm or plan.can_enqueue)
            self.assertEqual(before, "\n".join(connection.iterdump()))

    def test_wrong_authenticated_identity_blocks_an_otherwise_matching_transaction(self):
        context = object()
        history = replace(parse_pay_history(payload()), authenticated_context=context)
        identity = parse_account_identity({"uid": 22222222}, context)
        with self.assertRaises(EvidenceRejected) as caught:
            self.verifier.assess(self.attempt, self.terms, REFERENCE, history, self.usage(), identity=identity)
        self.assertEqual(str(caught.exception), "authenticated_account_not_matched")

    def test_order_id_is_not_converted_or_fuzzily_matched_to_transaction_id(self):
        other = self.attempts.create(202, "binance_pay", self.attempt.amount, "checkout", "other-product", "different-order-id")
        self.engine.bind(202, other.id, replace(self.terms, reference=other.id))
        # Sufijo similar al transactionId: no se eliminan prefijos ni se buscan coincidencias parciales.
        self.attempts.submit_client_reference(202, other.id, "FIXTURE_0001")
        with self.database.connect() as connection:
            connection.execute("PRAGMA query_only=ON")
            connection.execute("BEGIN")
            plan = self.verifier.plan(connection, 202, other.id, parse_pay_history(payload()))
            self.assertEqual(plan.reason, "not_found_in_query_window")
            self.assertFalse(plan.can_confirm or plan.can_enqueue)

    def test_two_buyers_with_equal_payments_remain_candidates_without_authenticated_buyer_link(self):
        other = self.attempts.create(202, "binance_pay", self.attempt.amount, "checkout", "other-product", "second-payment")
        self.engine.bind(202, other.id, replace(self.terms, reference=other.id))
        self.attempts.submit_client_reference(202, other.id, "SECOND_EXACT_ID")
        context = object()
        history = replace(parse_pay_history(payload([row(), row(transactionId="SECOND_EXACT_ID",
                                                                payerInfo={"name": "SECOND PRIVATE BUYER"})])),
                          authenticated_context=context)
        identity = parse_account_identity({"uid": int(UID)}, context)
        with self.database.connect() as connection:
            before = "\n".join(connection.iterdump())
            connection.execute("PRAGMA query_only=ON")
            connection.execute("BEGIN")
            for owner, reference in ((101, self.attempt.id), (202, other.id)):
                plan = self.verifier.plan(connection, owner, reference, history, identity=identity)
                self.assertTrue(plan.basic_checks_passed)
                self.assertFalse(plan.can_confirm or plan.can_enqueue)
                self.assertEqual(plan.reason, "missing_final_status_and_order_reference")
            self.assertEqual(before, "\n".join(connection.iterdump()))


class PersonalPayConsoleTests(unittest.TestCase):
    def test_console_has_exactly_five_lines_without_traceback(self):
        output = io.StringIO()
        previous = logging.root.manager.disable
        try:
            with redirect_stdout(output):
                code = diagnostic.main([])
        finally:
            logging.disable(previous)
        self.assertEqual(code, 0)
        self.assertEqual(len(output.getvalue().splitlines()), 5)
        self.assertNotIn("Traceback", output.getvalue())
