"""Registro idempotente del perfil básico de Telegram."""

from .db.database import Database


class UserRepository:
    def __init__(self, database: Database) -> None:
        self.database = database

    def profile(self, user_id):
        with self.database.connect() as connection:
            row = connection.execute("SELECT telegram_id,first_name,username,created_at FROM users WHERE telegram_id=?", (user_id,)).fetchone()
        return dict(row) if row else None

    def register(self, telegram_id: int, first_name: str, username: str | None) -> None:
        if type(telegram_id) is not int or not 0 < telegram_id <= 2**63 - 1:
            raise ValueError("ID de usuario inválido.")
        if not first_name or len(first_name) > 256 or (username and len(username) > 64):
            raise ValueError("Perfil de Telegram inválido.")
        with self.database.connect() as connection:
            connection.execute(
                "INSERT INTO users (telegram_id, first_name, username) VALUES (?, ?, ?) "
                "ON CONFLICT(telegram_id) DO UPDATE SET first_name=excluded.first_name, "
                "username=excluded.username, updated_at=strftime('%Y-%m-%dT%H:%M:%fZ', 'now')",
                (telegram_id, first_name, username),
            )
