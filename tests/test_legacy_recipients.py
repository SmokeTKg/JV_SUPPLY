"""Migración de chats privados antiguos: SQLite temporal y ninguna publicación."""

import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from jv_supply.bot import BotHandlers
from jv_supply.config import Settings
from jv_supply.db.database import Database
from jv_supply.notifications_store import NotificationStore
from jv_supply.restock_store import RestockStore
from jv_supply.users import UserRepository
from tests.test_restock_store import verified


class LegacyRecipientTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "legacy-recipients.sqlite3"
        root = Path(__file__).parents[1] / "jv_supply/db"
        with closing(sqlite3.connect(self.path)) as connection:
            with connection, closing(connection.cursor()) as cursor:
                cursor.executescript("\n".join((root / name).read_text(encoding="utf-8") for name in
                                              ("schema.sql", "restock.sql", "notifications.sql", "operational_chats.sql")))
                cursor.execute("PRAGMA user_version=4")
        self.database = Database(self.path)
        self.users = UserRepository(self.database)
        self.settings = Settings()  # RESTOCK_ENABLED=false, sin red ni envíos.
        self.restock = RestockStore(self.database, "canboso", "legacy-test")
        self.store = NotificationStore(self.restock, self.settings)

    def add_user(self, user_id=101):
        self.users.register(user_id, "Cliente de prueba", None)

    def profile(self, user_id, *, enabled=0, blocked=0, enabled_at=900):
        with self.database.connect() as connection:
            connection.execute("INSERT INTO notification_preferences(user_id,enabled,blocked,enabled_at,updated_at) VALUES(?,?,?,?,950)",
                               (user_id, enabled, blocked, enabled_at))

    def report(self):
        with self.database.connect() as connection:
            return dict(connection.execute("SELECT * FROM recipient_backfill_runs WHERE migration=5").fetchone())

    def test_old_private_user_is_registered_without_another_start(self):
        self.add_user()
        self.database.initialize()
        state = self.store.chat(101)
        self.assertEqual(state["chat_id"], 101)
        self.assertTrue(state["enabled"])
        self.assertFalse(state["blocked"])
        self.assertEqual((self.report()["eligible_chats"], self.report()["migrated_chats"]), (1, 1))

    def test_any_previous_disabled_preference_stays_silenced(self):
        self.add_user()
        self.profile(101, enabled=0, enabled_at=0)
        self.database.initialize()
        self.assertFalse(self.store.chat(101)["enabled"])
        self.assertEqual(self.report()["muted_chats"], 1)
        self.assertEqual(self.report()["eligible_chats"], 0)
        self.assertTrue(self.store.set_enabled(101, True))  # /reanudar no requiere /start.

    def test_blocked_legacy_user_is_registered_disabled(self):
        self.add_user()
        self.profile(101, enabled=1, blocked=1)
        self.database.initialize()
        self.assertEqual((self.store.chat(101)["enabled"], self.store.chat(101)["blocked"]), (0, 1))
        self.assertEqual(self.report()["blocked_chats"], 1)
        self.assertEqual(self.store.statistics()["active_chats"], 0)

    def add_forbidden_delivery(self, enabled_at=900):
        self.add_user()
        self.profile(101, enabled=1, enabled_at=enabled_at)
        with self.database.connect() as connection:
            connection.execute("INSERT INTO restock_events VALUES('blocked','canboso','legacy-test','0',1,'increase','1','2',1000,'failed',NULL)")
            connection.execute("INSERT INTO notification_deliveries(id,event_id,recipient_kind,recipient_id,user_id,status,created_at,last_error) "
                               "VALUES('blocked-delivery','blocked','private','101',101,'failed',1000,'telegram_forbidden')")

    def test_private_forbidden_delivery_is_evidence_of_blocking(self):
        self.add_forbidden_delivery()
        self.database.initialize()
        self.assertTrue(self.store.chat(101)["blocked"])
        self.assertFalse(self.store.chat(101)["enabled"])

    def test_explicit_legacy_resume_after_forbidden_is_respected(self):
        self.add_forbidden_delivery(enabled_at=1100)
        self.database.initialize()
        self.assertTrue(self.store.chat(101)["enabled"])
        self.assertFalse(self.store.chat(101)["blocked"])

    def test_existing_operational_silence_and_resume_are_never_overwritten(self):
        for user_id in (101, 202):
            self.add_user(user_id)
            self.store.register_start(user_id, user_id)
        self.store.set_enabled(101, False)
        self.store.set_enabled(202, True)
        before = [self.store.chat(user_id) for user_id in (101, 202)]
        self.database.initialize()
        self.assertEqual([self.store.chat(user_id) for user_id in (101, 202)], before)
        self.assertEqual((self.report()["already_registered"], self.report()["migrated_chats"]), (2, 0))

    def test_group_channel_and_out_of_range_ids_are_not_migrated(self):
        with self.database.connect() as connection:
            connection.execute("PRAGMA ignore_check_constraints=ON")
            for invalid in (-123, -1001234567890, 0, 1099511627776):
                connection.execute("INSERT INTO users(telegram_id,first_name) VALUES(?,'Registro inválido')", (invalid,))
        self.database.initialize()
        self.assertEqual(self.report()["not_migrated_chats"], 4)
        self.assertEqual(self.report()["verified_chats"], 0)
        self.assertEqual(self.store.statistics()["active_chats"], 0)

    def test_missing_or_inconsistent_interaction_timestamps_are_not_migrated(self):
        for user_id in (101, 202, 303):
            self.add_user(user_id)
        with self.database.connect() as connection:
            connection.execute("UPDATE users SET created_at='sin evidencia' WHERE telegram_id=101")
            connection.execute("UPDATE users SET updated_at='2000-01-01' WHERE telegram_id=202")
            connection.execute("UPDATE users SET created_at='2999-01-01',updated_at='2999-01-01' WHERE telegram_id=303")
        self.database.initialize()
        self.assertEqual(self.report()["not_migrated_chats"], 3)
        self.assertIsNone(self.store.chat(101))

    def test_restart_does_not_duplicate_or_unmute_migrated_chats(self):
        self.add_user()
        self.database.initialize()
        self.store.set_enabled(101, False)
        state, report = self.store.chat(101), self.report()
        Database(self.path).initialize()
        self.assertEqual(self.store.chat(101), state)
        self.assertEqual(self.report(), report)
        with self.database.connect() as connection:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM operational_chats").fetchone()[0], 1)

    def test_migration_is_one_time_and_new_users_still_register_via_start(self):
        self.database.initialize()
        self.add_user()
        self.database.initialize()
        self.assertIsNone(self.store.chat(101))
        self.assertTrue(self.store.register_start(101, 101))
        self.assertFalse(self.store.register_start(101, 101))
        self.assertEqual(self.report()["total_users"], 0)

    def test_historical_events_are_not_sent_to_migrated_recipients(self):
        self.add_user()
        self.database.initialize()
        cutoff = self.store.chat(101)["enabled_at"]
        token = self.restock.claim_poll(cutoff - 120, 60)
        self.restock.record(token, (verified(),), cutoff - 120)
        token = self.restock.claim_poll(cutoff - 60, 60)
        self.restock.record(token, (verified(stock="3"),), cutoff - 60)
        self.store.settings = Settings(restock_private_enabled=True)
        self.store.prepare(cutoff)
        self.assertEqual(self.store.ready(), [])
        token = self.restock.claim_poll(cutoff + 60, 60)
        self.restock.record(token, (verified(stock="4"),), cutoff + 60)
        self.store.prepare(cutoff + 60)
        self.assertEqual(len(self.store.ready()), 1)
        self.assertEqual(self.store.ready()[0]["recipient_id"], "101")
        self.assertFalse(self.settings.restock_enabled)

    def test_migration_failure_rolls_back_and_releases_sqlite(self):
        self.add_user()
        read_text = Path.read_text
        def failing_script(path, *args, **kwargs):
            content = read_text(path, *args, **kwargs)
            return content + "\nINVALID SQL;" if path.name == "legacy_recipients.sql" else content
        with patch.object(Path, "read_text", failing_script), self.assertRaises(sqlite3.OperationalError):
            self.database.initialize()
        with self.database.connect() as connection:
            self.assertEqual(connection.execute("PRAGMA user_version").fetchone()[0], 4)
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM operational_chats").fetchone()[0], 0)
        self.database.initialize()
        self.assertTrue(self.store.chat(101)["enabled"])
        self.path.unlink()  # Comprueba liberación real antes de TemporaryDirectory.


class PrivateInteractionGuardTests(unittest.IsolatedAsyncioTestCase):
    async def test_group_interactions_never_enter_the_legacy_users_source(self):
        from types import SimpleNamespace
        from unittest.mock import AsyncMock
        with tempfile.TemporaryDirectory() as directory:
            database = Database(Path(directory) / "private-guard.sqlite3")
            database.initialize()
            handlers = BotHandlers(Settings(), database)
            for chat_type in ("group", "supergroup", "channel"):
                update = SimpleNamespace(effective_chat=SimpleNamespace(type=chat_type, id=-100123),
                                         effective_user=SimpleNamespace(id=101, first_name="Cliente", username=None),
                                         effective_message=SimpleNamespace(reply_text=AsyncMock()))
                self.assertFalse(await handlers._register(update))
            with database.connect() as connection:
                self.assertEqual(connection.execute("SELECT COUNT(*) FROM users").fetchone()[0], 0)
