"""Preferencias por usuario, sin cambiar audiencias ni preferencias de restock."""

import json


class UserPreferences:
    def __init__(self, database):
        self.database = database

    def language(self, user_id):
        with self.database.connect() as connection:
            row = connection.execute("SELECT language FROM user_ui_settings WHERE user_id=?", (user_id,)).fetchone()
        return row[0] if row else "en"

    def set_language(self, user_id, language):
        if language not in ("es", "en"):
            raise ValueError("Idioma no admitido.")
        with self.database.connect() as connection:
            connection.execute("INSERT INTO user_ui_settings(user_id,language) VALUES(?,?) "
                               "ON CONFLICT(user_id) DO UPDATE SET language=excluded.language", (user_id, language))

    def state(self, user_id):
        with self.database.connect() as connection:
            row = connection.execute("SELECT store_state FROM user_ui_settings WHERE user_id=?", (user_id,)).fetchone()
        try:
            state = json.loads(row[0]) if row else {}
            return state if isinstance(state, dict) else {}
        except (ValueError, TypeError):
            return {}

    def remember(self, user_id, key, value):
        with self.database.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute("SELECT store_state FROM user_ui_settings WHERE user_id=?", (user_id,)).fetchone()
            try:
                state = json.loads(row[0]) if row else {}
            except (ValueError, TypeError):
                state = {}
            if not isinstance(state, dict):
                state = {}
            state[key] = value
            connection.execute("INSERT INTO user_ui_settings(user_id,store_state) VALUES(?,?) "
                               "ON CONFLICT(user_id) DO UPDATE SET store_state=excluded.store_state",
                               (user_id, json.dumps(state)))
