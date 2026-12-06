"""Validación de entorno y protección de credenciales en logs."""

import json
import logging
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from jv_supply.config import Settings
from jv_supply.security import JsonFormatter


class ConfigSecurityTests(unittest.TestCase):
    def load(self, environment: dict[str, str]) -> Settings:
        with tempfile.TemporaryDirectory() as directory, patch.dict("os.environ", environment, clear=True):
            return Settings.load(Path(directory) / "missing.env")

    def test_defaults_work_without_token_for_local_checks(self) -> None:
        settings = self.load({})
        self.assertEqual(settings.global_markup, 30)
        with self.assertRaises(ValueError):
            settings.require_token()

    def test_valid_admin_list(self) -> None:
        self.assertEqual(self.load({"ADMIN_IDS": "123, 456"}).admin_ids, frozenset({123, 456}))

    def test_invalid_environment(self) -> None:
        for key, value in (("ADMIN_IDS", "123,,456"), ("ADMIN_IDS", "-1"), ("GLOBAL_MARKUP_PERCENT", "NaN"), ("GLOBAL_MARKUP_PERCENT", "-1"), ("TELEGRAM_BOT_TOKEN", "invalid"), ("LOG_LEVEL", "no"), ("DATABASE_PATH", "")):
            with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                self.load({key: value})

    def test_token_is_not_in_repr_or_json_logs(self) -> None:
        token = "123456:" + "A" * 35
        self.assertNotIn(token, repr(Settings(token=token)))
        record = logging.LogRecord("test", logging.ERROR, "", 0, "URL /bot%s/getMe", (token,), None)
        rendered = JsonFormatter((token,)).format(record)
        self.assertNotIn(token, rendered)
        self.assertIn("REDACTADO", json.loads(rendered)["message"])

    def test_exception_messages_are_not_logged(self) -> None:
        error = ValueError("contraseña sensible")
        record = logging.LogRecord("test", logging.ERROR, "", 0, "Fallo", (), (ValueError, error, None))
        rendered = JsonFormatter().format(record)
        self.assertNotIn("sensible", rendered)
        self.assertEqual(json.loads(rendered)["error_type"], "ValueError")
