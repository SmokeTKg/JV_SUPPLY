"""Configuración validada desde .env y el entorno del proceso."""

import os
import re
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from pathlib import Path
from urllib.parse import urlsplit

from dotenv import load_dotenv

from .pricing import PricingRules


@dataclass(frozen=True)
class Settings:
    token: str = field(default="", repr=False)
    admin_ids: frozenset[int] = frozenset()
    database_path: Path = Path("data/jv_supply.sqlite3")
    global_markup: Decimal = Decimal("30")
    support_contact: str = "Soporte disponible próximamente."
    log_level: str = "INFO"
    canboso_api_key: str = field(default="", repr=False)
    canboso_timeout: float = 15
    catalog_source: str = "auto"
    extraction_path: Path = Path("data/extraction")
    restock_enabled: bool = False
    restock_channel_id: str = ""
    restock_interval: int = 60
    restock_channel_enabled: bool = False
    restock_private_enabled: bool = False
    bite_store_api_key: str = field(default="", repr=False)
    bite_store_timeout: float = 15
    bite_store_interval: int = 60
    topup_requests_enabled: bool = False
    topup_min_usd: Decimal = Decimal("1.00")
    topup_max_usd: Decimal = Decimal("500.00")
    payment_verification_mode: str = "disabled"
    binance_personal_read_enabled: bool = False
    binance_unique_amount_enabled: bool = False
    binance_unique_precision: int = 6
    # Cotización de simulación explícita; no hay conversión implícita USD/USDT.
    binance_demo_usdt_per_usd: Decimal | None = None
    binance_unique_reminders_enabled: bool = False
    # Campos históricos para herramientas/pruebas; load() no activa Binance.
    binance_checkout_preview: bool = False
    # Preparación de BEP20: no crea asignadores ni habilita conciliación comercial.
    bep20_rpc_url: str = field(default='', repr=False)
    bep20_rpc_read_enabled: bool = False
    bep20_min_confirmations: int = 15
    bep20_usdt_per_usd: Decimal | None = None
    bep20_receive_address: str = field(default='', repr=False)
    bep20_qr_image_path: Path | None = field(default=None, repr=False)
    restock_event_max_age: int = 3600
    binance_pay_id: str = field(default='',repr=False)
    binance_manual_enabled: bool = False
    binance_external_enabled: bool = False  # Enlace a @jvcredt; no procesa recibos ni compra proveedores.

    def validate_bep20(self) -> None:
        if self.bep20_qr_image_path is not None:
            path=self.bep20_qr_image_path
            if (not isinstance(path,Path) or re.match(r'(?i)^https?:[/\\]',str(path))
                    or str(path).startswith(('\\\\','//')) or any(ord(c)<32 for c in str(path))):
                raise ValueError('BEP20_QR_IMAGE_PATH debe ser una ruta local de imagen.')
        if not isinstance(self.bep20_receive_address,str):
            raise ValueError('BEP20_RECEIVE_ADDRESS debe ser una direccion publica EVM.')
        if self.bep20_receive_address:
            from .bep20 import receive_address
            receive_address(self.bep20_receive_address)
        if type(self.bep20_rpc_read_enabled) is not bool:
            raise ValueError('BEP20_RPC_READ_ENABLED debe ser booleano.')
        if type(self.bep20_min_confirmations) is not int or self.bep20_min_confirmations < 15:
            raise ValueError('BEP20_MIN_CONFIRMATIONS debe ser un entero de al menos 15.')
        endpoint = self.bep20_rpc_url
        if not isinstance(endpoint,str):
            raise ValueError('BEP20_RPC_URL debe ser una URL HTTPS.')
        if endpoint:
            try:
                parsed = urlsplit(endpoint)
                valid = (parsed.scheme == 'https' and parsed.hostname and parsed.username is None and parsed.password is None
                         and not parsed.fragment and (parsed.port is None or 1 <= parsed.port <= 65535)
                         and not any(ord(c) <= 32 or ord(c) > 126 for c in endpoint))
            except ValueError:
                valid = False
            if not valid:
                raise ValueError('BEP20_RPC_URL requiere HTTPS sin usuario, contraseña, fragmento ni espacios.') from None
        if self.bep20_rpc_read_enabled and not endpoint:
            raise ValueError('Configure BEP20_RPC_URL antes de habilitar su lectura.')
        rate = self.bep20_usdt_per_usd
        if rate is not None and (not isinstance(rate,Decimal) or not rate.is_finite()
                or not Decimal('0') < rate <= Decimal('999999999999') or rate.as_tuple().exponent < -18):
            raise ValueError('BEP20_USDT_PER_USD requiere una tasa Decimal positiva con hasta 18 decimales.')

    def validate_payments(self) -> None:
        self.validate_bep20()
        # La simulacion se construye explicitamente con una base temporal, nunca
        # mediante credenciales o un interruptor del bot de produccion.
        if self.payment_verification_mode != "disabled":
            raise ValueError("La verificacion real no esta disponible; use el arnes temporal de simulacion.")
        if type(self.binance_personal_read_enabled) is not bool:
            raise ValueError("La lectura personal requiere un booleano explícito.")
        if type(self.binance_checkout_preview) is not bool:
            raise ValueError('La vista previa requiere un booleano explícito.')
        if (type(self.binance_unique_amount_enabled) is not bool or type(self.binance_unique_reminders_enabled) is not bool
                or type(self.binance_unique_precision) is not int or not 1 <= self.binance_unique_precision <= 6):
            raise ValueError('Configuración de importes únicos inválida.')
        rate = self.binance_demo_usdt_per_usd
        if rate is not None and (not isinstance(rate, Decimal) or not rate.is_finite() or not Decimal('0') < rate <= Decimal('1000')):
            raise ValueError('Cotización de demostración inválida.')
        if self.binance_unique_amount_enabled and rate is None and not self.binance_checkout_preview:
            raise ValueError('El checkout de prueba requiere una cotización USDT explícita del servidor.')
        if self.binance_unique_reminders_enabled and not self.binance_unique_amount_enabled:
            raise ValueError('Los recordatorios requieren el checkout de importe único.')

    def validate_wallet(self) -> None:
        self.validate_payments()
        from .wallet import usd_cents
        if type(self.topup_requests_enabled) is not bool:
            raise ValueError("TOPUP_REQUESTS_ENABLED debe ser booleano.")
        if usd_cents(self.topup_min_usd) > usd_cents(self.topup_max_usd):
            raise ValueError("El mínimo de solicitud no puede superar al máximo.")

    def validate_restock(self) -> None:
        if type(self.restock_event_max_age) is not int or not 60 <= self.restock_event_max_age <= 86400:
            raise ValueError('RESTOCK_EVENT_MAX_AGE_SECONDS debe estar entre 60 y 86400.')
        if type(self.restock_enabled) is not bool or type(self.restock_interval) is not int or self.restock_interval < 60:
            raise ValueError("Restock requiere un booleano y un intervalo mínimo de 60 segundos.")
        if self.restock_channel_id and not re.fullmatch(r"(?:-[1-9][0-9]{0,18}|@[A-Za-z][A-Za-z0-9_]{4,31})", self.restock_channel_id):
            raise ValueError("RESTOCK_CHANNEL_ID debe ser un ID negativo o @nombre de canal.")
        if type(self.restock_channel_enabled) is not bool or type(self.restock_private_enabled) is not bool:
            raise ValueError("Los interruptores de canal y mensajes privados deben ser booleanos.")
        if self.restock_enabled and not (self.canboso_api_key or self.bite_store_api_key):
            raise ValueError("Para activar la detección se requiere una clave de proveedor.")
        if not 0 < self.bite_store_timeout <= 120 or type(self.bite_store_interval) is not int or self.bite_store_interval < 60:
            raise ValueError("Bite Store requiere timeout válido e intervalo mínimo de 60 segundos.")
        if self.restock_channel_enabled and not self.restock_channel_id:
            raise ValueError("Para activar el canal se requiere RESTOCK_CHANNEL_ID.")

    @classmethod
    def load(cls, env_file: Path = Path(".env")) -> "Settings":
        load_dotenv(env_file, override=False)
        token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
        if token and not re.fullmatch(r"[0-9]{5,20}:[A-Za-z0-9_-]{20,}", token):
            raise ValueError("TELEGRAM_BOT_TOKEN tiene un formato inválido.")
        raw_ids = os.getenv("ADMIN_IDS", "").strip()
        if raw_ids and not re.fullmatch(r"[1-9][0-9]*(\s*,\s*[1-9][0-9]*)*", raw_ids):
            raise ValueError("ADMIN_IDS debe contener IDs positivos separados por comas.")
        admin_ids = frozenset(int(value.strip()) for value in raw_ids.split(",") if value)
        if any(value > 2**63 - 1 for value in admin_ids):
            raise ValueError("ID de administrador fuera de rango.")
        try:
            markup = Decimal(os.getenv("GLOBAL_MARKUP_PERCENT", "30"))
            PricingRules(global_markup=markup)
        except (ValueError, InvalidOperation) as error:
            raise ValueError("GLOBAL_MARKUP_PERCENT es inválido.") from error
        level = os.getenv("LOG_LEVEL", "INFO").upper()
        if level not in {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}:
            raise ValueError("LOG_LEVEL es inválido.")
        path = os.getenv("DATABASE_PATH", "data/jv_supply.sqlite3").strip()
        if not path or path == ":memory:":
            raise ValueError("DATABASE_PATH debe ser una ruta de archivo.")
        support = os.getenv("SUPPORT_CONTACT", "Soporte disponible próximamente.").strip()
        if not support or len(support) > 300 or any(ord(char) < 32 for char in support):
            raise ValueError("SUPPORT_CONTACT debe contener texto breve en una línea.")
        provider_key = os.getenv("CANBOSO_API_KEY", "").strip()
        if any(ord(char) < 33 or ord(char) > 126 for char in provider_key):
            raise ValueError("CANBOSO_API_KEY contiene caracteres inválidos.")
        try:
            timeout = float(os.getenv("CANBOSO_TIMEOUT_SECONDS", "15"))
            if not 0 < timeout <= 120:
                raise ValueError
        except ValueError:
            raise ValueError("CANBOSO_TIMEOUT_SECONDS debe estar entre 0 y 120.") from None
        source = os.getenv("CANBOSO_CATALOG_SOURCE", "auto").strip().lower()
        if source not in {"auto", "snapshot", "api"}:
            raise ValueError("CANBOSO_CATALOG_SOURCE debe ser auto, snapshot o api.")
        extraction_path = os.getenv("CANBOSO_EXTRACTION_PATH", "data/extraction").strip()
        if not extraction_path:
            raise ValueError("CANBOSO_EXTRACTION_PATH no puede estar vacío.")
        def switch(name: str, default="false") -> bool:
            value = os.getenv(name, default).strip().lower()
            if value not in {"true", "false"}:
                raise ValueError(f"{name} debe ser true o false.")
            return value == "true"
        try:
            interval = int(os.getenv("RESTOCK_INTERVAL_SECONDS", "60"))
            event_max_age = int(os.getenv('RESTOCK_EVENT_MAX_AGE_SECONDS', '3600'))
        except ValueError:
            raise ValueError("RESTOCK_INTERVAL_SECONDS y RESTOCK_EVENT_MAX_AGE_SECONDS deben ser enteros válidos.") from None
        settings = cls(token, admin_ids, Path(path), markup, support, level, provider_key, timeout, source, Path(extraction_path),
                       restock_enabled=switch("RESTOCK_ENABLED"), restock_channel_id=os.getenv("RESTOCK_CHANNEL_ID", "").strip(),
                       restock_interval=interval, restock_channel_enabled=switch("RESTOCK_CHANNEL_ENABLED"),
                       restock_private_enabled=switch("RESTOCK_PRIVATE_ENABLED"),
                       restock_event_max_age=event_max_age,
                       binance_pay_id=os.getenv('BINANCE_PAY_ID','').strip(),
                       binance_manual_enabled=switch('BINANCE_PAY_MANUAL_ENABLED'),
                       binance_external_enabled=switch('BINANCE_PAY_EXTERNAL_ENABLED'),
                       bite_store_api_key=os.getenv("BITE_STORE_API_KEY", "").strip(),
                       bite_store_timeout=cls._bite_timeout(), bite_store_interval=cls._bite_interval(),
                       topup_requests_enabled=switch("TOPUP_REQUESTS_ENABLED", 'true'),
                       topup_min_usd=cls._topup_limit("TOPUP_MIN_USD", "1.00"),
                       topup_max_usd=cls._topup_limit("TOPUP_MAX_USD", "500.00"),
                       payment_verification_mode=os.getenv("PAYMENT_VERIFICATION_MODE", "disabled").strip(),
                       binance_personal_read_enabled=False,
                       binance_unique_amount_enabled=False,
                       binance_unique_precision=int(os.getenv('BINANCE_UNIQUE_PRECISION', '6')),
                       binance_demo_usdt_per_usd=(Decimal(os.environ['BINANCE_DEMO_USDT_PER_USD']) if os.getenv('BINANCE_DEMO_USDT_PER_USD') else None),
                       binance_unique_reminders_enabled=False,
                       binance_checkout_preview=False,
                       bep20_rpc_url=os.getenv('BEP20_RPC_URL','').strip(),
                       bep20_rpc_read_enabled=switch('BEP20_RPC_READ_ENABLED'),
                       bep20_min_confirmations=cls._bep20_confirmations(),
                       bep20_usdt_per_usd=cls._bep20_rate(),
                       bep20_receive_address=os.getenv('BEP20_RECEIVE_ADDRESS','').strip(),
                       bep20_qr_image_path=(Path(os.environ['BEP20_QR_IMAGE_PATH'].strip())
                           if os.getenv('BEP20_QR_IMAGE_PATH','').strip() else None))
        if any(ord(char) < 33 or ord(char) > 126 for char in settings.bite_store_api_key):
            raise ValueError("BITE_STORE_API_KEY contiene caracteres inválidos.")
        if settings.binance_external_enabled:
            if not re.fullmatch(r"[1-9][0-9]{0,31}", settings.binance_pay_id):
                raise ValueError("BINANCE_PAY_ID debe ser un identificador numérico válido para activar Binance Pay.")
            if settings.binance_manual_enabled:
                raise ValueError("Activa solo BINANCE_PAY_EXTERNAL_ENABLED o BINANCE_PAY_MANUAL_ENABLED, no ambos.")
        settings.validate_restock()
        settings.validate_wallet()
        return settings

    @staticmethod
    def _bep20_confirmations():
        raw = os.getenv('BEP20_MIN_CONFIRMATIONS','15').strip()
        if not re.fullmatch(r'[0-9]{1,9}',raw):
            raise ValueError('BEP20_MIN_CONFIRMATIONS debe ser un entero de al menos 15.')
        return int(raw)

    @staticmethod
    def _bep20_rate():
        raw = os.getenv('BEP20_USDT_PER_USD','').strip()
        if not raw:
            return None
        if not re.fullmatch(r'[0-9]{1,12}(?:\.[0-9]{1,18})?',raw):
            raise ValueError('BEP20_USDT_PER_USD requiere una tasa decimal positiva explícita.')
        return Decimal(raw)

    @staticmethod
    def _topup_limit(name, default):
        try:
            return Decimal(os.getenv(name, default))
        except InvalidOperation:
            raise ValueError("Límite de solicitud inválido.") from None

    @staticmethod
    def _bite_timeout() -> float:
        try:
            value = float(os.getenv("BITE_STORE_TIMEOUT_SECONDS", "15"))
            if not 0 < value <= 120:
                raise ValueError
            return value
        except ValueError:
            raise ValueError("BITE_STORE_TIMEOUT_SECONDS debe estar entre 0 y 120.") from None

    @staticmethod
    def _bite_interval() -> int:
        try:
            value = int(os.getenv("BITE_STORE_INTERVAL_SECONDS", "60"))
            if value < 60:
                raise ValueError
            return value
        except ValueError:
            raise ValueError("BITE_STORE_INTERVAL_SECONDS debe ser un entero de al menos 60.") from None

    def require_token(self) -> str:
        if not self.token:
            raise ValueError("Configure TELEGRAM_BOT_TOKEN en .env para iniciar Telegram.")
        return self.token
