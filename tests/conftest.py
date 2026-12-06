"""Pytest configuration.

The suite was written when the bot's default interface language was Spanish.
The production default is now English for users without a stored preference,
so these tests pin the previous default to keep asserting on Spanish texts.
"""
import pytest

from jv_supply import preferences


@pytest.fixture(autouse=True)
def _spanish_default_language(monkeypatch):
    def language(self, user_id):
        with self.database.connect() as connection:
            row = connection.execute(
                "SELECT language FROM user_ui_settings WHERE user_id=?", (user_id,)
            ).fetchone()
        return row[0] if row else "es"

    monkeypatch.setattr(preferences.UserPreferences, "language", language)
    yield