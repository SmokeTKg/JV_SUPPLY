"""Billetera y migración con SQLite temporal; ningún pago o servicio externo."""

import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from decimal import Decimal, localcontext
from pathlib import Path
from unittest.mock import patch

from jv_supply.db.database import Database, SCHEMA_VERSION
from jv_supply.money import Money
from jv_supply.users import UserRepository
from jv_supply.wallet import (WalletRepository, WalletIntegrityError, IdempotencyConflict,
                              FinancialOperationsDisabled, parse_topup_amount, usd_cents)


class WalletTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.database = Database(Path(temp.name)/"wallet.sqlite3")
        self.database.initialize()
        self.users = UserRepository(self.database)
        for user_id in (101, 202):
            self.users.register(user_id, "Cliente simulado", None)
        self.wallet = WalletRepository(self.database, frozenset({999}))

    def adjust(self, amount="10.00", kind="credit", key="test", user_id=101):
        return self.wallet.admin_adjustment(999, user_id, Decimal(amount), kind, key, reason="Ajuste sintético")

    def legacy(self, amount, kind="credit", user_id=101, currency="USD", key="legacy"):
        with self.database.connect() as connection:
            connection.execute("INSERT INTO wallet_movements(user_id,currency,amount,kind,idempotency_key) VALUES(?,?,?,?,?)",
                               (user_id, currency, amount, kind, key))

    def counts(self):
        with self.database.connect() as connection:
            return tuple(connection.execute("SELECT COUNT(*) FROM "+name).fetchone()[0]
                         for name in ("wallet_movements", "wallet_operations", "wallet_audit"))

    def test_user_registration_creates_one_wallet_with_zero_without_fake_movements(self):
        self.assertEqual(self.wallet.available(101), Money(Decimal(0), "USD"))
        self.assertEqual(self.wallet.balances(101), ())
        self.assertEqual(self.counts(), (0,0,0))
        self.users.register(101, "Otro nombre", None)
        with self.database.connect() as connection:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM wallets WHERE user_id=101").fetchone()[0],1)

    def test_wallet_has_real_creation_and_update_metadata(self):
        first = self.wallet.account(101)
        self.assertTrue(first["created_at"].endswith("Z"))
        self.assertTrue(first["updated_at"].endswith("Z"))
        self.adjust()
        next_account = self.wallet.account(101)
        self.assertEqual(first["created_at"], next_account["created_at"])
        self.assertGreaterEqual(next_account["updated_at"], first["updated_at"])

    def test_balances_are_isolated_and_other_currencies_are_not_converted(self):
        self.legacy("13.00")
        self.legacy("100.00", currency="HNL", key="lempiras")
        self.assertEqual(str(self.wallet.available(101)), "13.00 USD")
        self.assertEqual(str(self.wallet.available(202)), "0.00 USD")
        self.assertEqual([str(value) for value in self.wallet.balances(101)], ["100.00 HNL","13.00 USD"])

    def test_decimal_addition_is_exact_even_with_low_global_precision(self):
        for index in range(3):
            self.adjust("0.10", key=f"cents-{index}")
        with localcontext() as context:
            context.prec = 4
            self.assertEqual(str(self.wallet.available(101)), "0.30 USD")
        self.assertEqual(self.counts(), (3,3,3))

    def test_admin_authorization_is_required_before_any_adjustment(self):
        for actor in (101, 202, True):
            with self.subTest(actor=actor), self.assertRaises((PermissionError, ValueError)):
                self.wallet.admin_adjustment(actor,101,Decimal("5"),"credit","denied",reason="No autorizado")
        self.assertEqual(self.counts(), (0,0,0))

    def test_default_repository_cannot_create_internal_credits(self):
        with self.assertRaises(PermissionError):
            WalletRepository(self.database).admin_adjustment(999,101,Decimal(1),"credit","bad",reason="No autorizado")
        self.assertEqual(str(self.wallet.available(101)), "0.00 USD")

    def test_duplicate_credit_returns_same_operation_and_never_increases_balance_twice(self):
        first = self.adjust()
        self.assertEqual(self.adjust(), first)
        self.assertEqual(str(self.wallet.available(101)), "10.00 USD")
        self.assertEqual(self.counts(), (1,1,1))

    def test_same_key_with_different_payload_is_rejected(self):
        self.adjust()
        with self.assertRaises(IdempotencyConflict):
            self.adjust("11.00")
        self.assertEqual(str(self.wallet.available(101)), "10.00 USD")
        self.assertEqual(self.counts(), (1,1,1))

    def test_same_request_key_is_independent_for_different_users(self):
        first = self.adjust("1.00")
        second = self.adjust("2.00",user_id=202)
        self.assertNotEqual(first["id"],second["id"])
        self.assertEqual(str(self.wallet.available(101)), "1.00 USD")
        self.assertEqual(str(self.wallet.available(202)), "2.00 USD")

    def test_insufficient_adjustment_rolls_back_every_financial_row(self):
        self.adjust()
        before = self.counts()
        with self.assertRaises(ValueError):
            self.adjust("11.00","debit","overdraft")
        self.assertEqual(self.counts(),before)
        self.assertEqual(str(self.wallet.available(101)), "10.00 USD")
        self.adjust("7.00","debit","valid-debit")
        self.assertEqual(str(self.wallet.available(101)), "3.00 USD")

    def test_audit_failure_rolls_back_credit_and_operation_together(self):
        with self.database.connect() as connection:
            connection.executescript("CREATE TRIGGER fail_audit BEFORE INSERT ON wallet_audit BEGIN SELECT RAISE(ABORT,'Synthetic failure'); END;")
        with self.assertRaises(sqlite3.IntegrityError):
            self.adjust()
        self.assertEqual(self.counts(), (0,0,0))
        self.assertEqual(str(self.wallet.available(101)), "0.00 USD")

    def test_pending_topup_never_creates_money(self):
        row = self.wallet.request_topup(101,Decimal("12.34"),"request")
        self.assertEqual((row["kind"],row["status"],row["amount_cents"],row["movement_id"]), ("topup","pending",1234,None))
        self.assertEqual(len(row["id"]),32)
        self.assertEqual(self.counts(), (0,1,1))
        self.assertEqual(str(self.wallet.available(101)), "0.00 USD")

    def test_pending_request_is_idempotent_and_detects_amount_conflicts(self):
        first = self.wallet.request_topup(101,Decimal("12.34"),"request")
        self.assertEqual(self.wallet.request_topup(101,Decimal("12.34"),"request"), first)
        with self.assertRaises(IdempotencyConflict):
            self.wallet.request_topup(101,Decimal("12.35"),"request")
        self.assertEqual(self.counts(), (0,1,1))

    def test_amounts_reject_nonpositive_float_invalid_and_excess_precision(self):
        for amount in (Decimal(0),Decimal(-1),Decimal("1.001"),Decimal("NaN"),Decimal("Infinity"),True,1.5,"1.00",Decimal("1000000000000")):
            with self.subTest(amount=amount), self.assertRaises(ValueError):
                self.wallet.request_topup(101,amount,"invalid")
        self.assertEqual(self.counts(),(0,0,0))

    def test_input_parser_enforces_configurable_minimum_maximum_and_two_decimal_places(self):
        for text in ("0","-1","0.99","500.01","1.000","1e2","1,000","abc","NaN",None,True):
            with self.subTest(text=text), self.assertRaises(ValueError):
                parse_topup_amount(text,Decimal("1.00"),Decimal("500.00"))
        self.assertEqual(parse_topup_amount(" 12,34 ",Decimal(1),Decimal(500)),Decimal("12.34"))
        self.assertEqual(usd_cents(Decimal("12.34")),1234)

    def test_cancel_is_owned_idempotent_and_does_not_credit(self):
        row = self.wallet.request_topup(101,Decimal(10),"request")
        self.assertIsNone(self.wallet.cancel_topup(202,row["id"]))
        result = self.wallet.cancel_topup(101,row["id"])
        self.assertEqual(result["status"],"cancelled")
        self.assertEqual(self.wallet.cancel_topup(101,row["id"]),result)
        self.assertEqual(self.counts(),(0,1,2))

    def test_rejection_requires_admin_and_terminal_status_is_not_rewritten(self):
        row = self.wallet.request_topup(101,Decimal(10),"request")
        with self.assertRaises(PermissionError):
            self.wallet.reject_topup(202,101,row["id"])
        self.assertEqual(self.wallet.reject_topup(999,101,row["id"])["status"],"rejected")
        with self.assertRaises(ValueError):
            self.wallet.cancel_topup(101,row["id"])
        self.assertEqual(self.counts(),(0,1,2))

    def test_audit_and_confirmed_financial_records_are_immutable(self):
        self.adjust()
        for sql in ("DELETE FROM wallet_audit", "UPDATE wallet_audit SET actor_id=101", "DELETE FROM wallet_operations",
                    "UPDATE wallet_operations SET amount_cents=2000", "UPDATE wallet_movements SET amount='20.00'", "DELETE FROM wallet_movements"):
            with self.subTest(sql=sql), self.assertRaises(sqlite3.IntegrityError), self.database.connect() as connection:
                connection.execute(sql)
        self.assertEqual(str(self.wallet.available(101)), "10.00 USD")

    def test_linked_operation_cannot_claim_another_users_movement(self):
        self.legacy("1.00",user_id=202,key="wallet:"+"a"*32)
        with self.assertRaises(sqlite3.IntegrityError), self.database.connect() as connection:
            connection.execute("INSERT INTO wallet_operations(id,user_id,kind,amount_cents,status,idempotency_key,movement_id,actor_id) VALUES(?,101,'admin_credit',100,'confirmed','forged',1,999)",("a"*32,))
        self.assertEqual(self.counts(),(1,0,0))

    def test_topup_confirmation_is_disabled_in_repository_and_schema(self):
        row = self.wallet.request_topup(101,Decimal(10),"request")
        with self.assertRaises(FinancialOperationsDisabled):
            self.wallet.confirm_topup(999,row["id"])
        with self.assertRaises(sqlite3.IntegrityError), self.database.connect() as connection:
            connection.execute("UPDATE wallet_operations SET status='confirmed' WHERE id=?",(row["id"],))
        self.assertEqual(str(self.wallet.available(101)), "0.00 USD")

    def test_history_has_dates_states_unique_public_references_and_no_double_counting(self):
        self.legacy("5.00",key="PRIVATE-IDEMPOTENCY-KEY")
        adjustment = self.adjust()
        pending = self.wallet.request_topup(101,Decimal(3),"pending")
        rows = self.wallet.history(101)
        self.assertEqual(rows["total"],3)
        self.assertEqual({r["reference"] for r in rows["items"]},{"LEG-1",adjustment["id"],pending["id"]})
        self.assertEqual({r["status"] for r in rows["items"]},{"recorded","confirmed","pending"})
        self.assertNotIn("PRIVATE-IDEMPOTENCY-KEY",str(rows))
        self.assertTrue(all(r["created_at"].endswith("Z") for r in rows["items"]))

    def test_history_pagination_preserves_all_operations_and_never_exposes_other_users(self):
        own = {self.wallet.request_topup(101,Decimal(i+1),f"key-{i}")["id"] for i in range(12)}
        other = self.wallet.request_topup(202,Decimal(99),"other")["id"]
        found=[]
        for page in range(3):
            result=self.wallet.history(101,page)
            self.assertEqual((result["page"],result["pages"],result["total"]),(page,3,12))
            self.assertEqual(len(result["items"]),5 if page<2 else 2)
            found.extend(row["reference"] for row in result["items"])
        self.assertEqual(set(found),own)
        self.assertEqual(len(found),len(set(found)))
        self.assertNotIn(other,found)
        self.assertEqual(self.wallet.history(101,999)["page"],2)

    def test_operation_lookup_and_keys_are_scoped_to_authenticated_owner(self):
        row=self.wallet.request_topup(101,Decimal(10),"own")
        self.assertIsNone(self.wallet.operation(202,row["id"]))
        self.assertIsNone(self.wallet.by_key(202,"own"))
        for value in (0,-1,True,2**64):
            with self.assertRaises(ValueError):
                self.wallet.available(value)

    def test_legacy_invalid_or_negative_usd_balance_fails_closed_without_modifying_history(self):
        for amount,kind in (("-1.00","debit"),("NaN","credit"),("0.001","credit"),("garbage","credit")):
            with self.subTest(amount=amount):
                with self.database.connect() as connection:
                    connection.execute("DELETE FROM wallet_movements")
                self.legacy(amount,kind)
                with self.assertRaises(WalletIntegrityError):
                    self.wallet.available(101)
                with self.assertRaises(WalletIntegrityError):
                    self.wallet.request_topup(101,Decimal(5),"invalid-balance")
                self.assertEqual(self.counts(),(1,0,0))

    def test_concurrent_retries_create_one_credit_and_one_audit_record(self):
        with ThreadPoolExecutor(max_workers=8) as pool:
            rows=list(pool.map(lambda _: self.adjust("0.01"),range(16)))
        self.assertEqual(len({row["id"] for row in rows}),1)
        self.assertEqual(self.counts(),(1,1,1))
        self.assertEqual(str(self.wallet.available(101)),"0.01 USD")

    def test_concurrent_debits_cannot_overdraw_wallet(self):
        self.adjust("15.00")
        def debit(index):
            try:
                self.adjust("10.00","debit",f"debit-{index}")
                return True
            except ValueError:
                return False
        with ThreadPoolExecutor(max_workers=2) as pool:
            results=list(pool.map(debit,range(2)))
        self.assertEqual(sum(results),1)
        self.assertEqual(str(self.wallet.available(101)),"5.00 USD")
        self.assertEqual(self.counts(),(2,2,2))

    def test_concurrent_pending_requests_remain_single_and_unfunded(self):
        with ThreadPoolExecutor(max_workers=8) as pool:
            rows=list(pool.map(lambda _: self.wallet.request_topup(101,Decimal(10),"same"),range(16)))
        self.assertEqual(len({row["id"] for row in rows}),1)
        self.assertEqual(self.counts(),(0,1,1))

    def test_restart_preserves_balance_requests_and_idempotency(self):
        first=self.adjust()
        request=self.wallet.request_topup(101,Decimal(20),"pending")
        self.database.initialize()
        reopened=WalletRepository(Database(self.database.path),frozenset({999}))
        self.assertEqual(reopened.available(101),Money(Decimal(10),"USD"))
        self.assertEqual(reopened.operation(101,request["id"])["status"],"pending")
        self.assertEqual(reopened.admin_adjustment(999,101,Decimal(10),"credit","test",reason="Ajuste sintético"),first)
        self.assertEqual(self.counts(),(1,2,2))

    def test_purchase_funds_interface_is_read_only_and_never_authorizes_payment(self):
        self.adjust()
        before=self.counts()
        funds=self.wallet.purchase_funds(101,Money(Decimal("8.00"),"USD"))
        self.assertTrue(funds.sufficient)
        self.assertFalse(funds.payments_enabled)
        self.assertFalse(funds.can_pay)
        self.assertFalse(self.wallet.purchase_funds(101,Money(Decimal(13),"USD")).sufficient)
        with self.assertRaises(ValueError):
            self.wallet.purchase_funds(101,Money(Decimal(1),"VND"))
        with self.assertRaises(FinancialOperationsDisabled):
            self.wallet.debit_purchase(101,Money(Decimal(8),"USD"),"purchase")
        self.assertEqual(self.counts(),before)


class WalletMigrationTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.database=Database(Path(temp.name)/"legacy.sqlite3")
        root=Path(__file__).parents[1]/"jv_supply/db"
        with closing(sqlite3.connect(self.database.path)) as connection:
            connection.executescript("\n".join((root/name).read_text(encoding="utf-8") for name in
                ("schema.sql","restock.sql","notifications.sql","operational_chats.sql","legacy_recipients.sql","catalog_cache.sql","storefront.sql")))
            connection.execute("PRAGMA user_version=7")
            connection.execute("INSERT INTO users(telegram_id,first_name) VALUES(101,'Antiguo')")
            connection.execute("INSERT INTO wallet_movements(user_id,currency,amount,kind,idempotency_key) VALUES(101,'USD','10.00','credit','original')")
            connection.commit()

    def test_version_seven_migration_is_additive_and_preserves_original_rows(self):
        with self.database.connect() as connection:
            before={name:[tuple(r) for r in connection.execute('SELECT * FROM '+name)]
                    for name in ("users","wallet_movements","orders","restock_events","operational_chats")}
        self.database.initialize()
        self.database.initialize()
        with self.database.connect() as connection:
            self.assertEqual(connection.execute("PRAGMA user_version").fetchone()[0],SCHEMA_VERSION)
            for name,rows in before.items():
                self.assertEqual([tuple(r) for r in connection.execute('SELECT * FROM '+name)],rows)
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM wallets").fetchone()[0],1)
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM wallet_operations").fetchone()[0],0)
        self.assertEqual(str(WalletRepository(self.database).available(101)),"10.00 USD")

    def test_failed_migration_rolls_back_version_and_releases_sqlite_on_windows(self):
        original=Path.read_text
        def invalid(path,*args,**kwargs):
            value=original(path,*args,**kwargs)
            return value+"\nINVALID SQL;" if path.name=="wallet.sql" else value
        with patch.object(Path,"read_text",new=invalid),self.assertRaises(sqlite3.OperationalError):
            self.database.initialize()
        with self.database.connect() as connection:
            self.assertEqual(connection.execute("PRAGMA user_version").fetchone()[0],7)
            self.assertIsNone(connection.execute("SELECT name FROM sqlite_master WHERE name='wallets'").fetchone())
            self.assertEqual(connection.execute("SELECT amount FROM wallet_movements").fetchone()[0],"10.00")
        self.database.initialize()
