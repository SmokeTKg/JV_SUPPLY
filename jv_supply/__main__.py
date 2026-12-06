"""Inicio del bot o comprobación local sin credenciales ni red."""

import argparse
import asyncio
import logging

from .config import Settings
from .db.database import Database
from .pricing import PricingRules, calculate_price
from .providers.base import ProviderRegistry
from .providers.demo import DemoProvider
from .security import configure_logging


def main() -> int:
    parser = argparse.ArgumentParser(description="JV Supply — bot de productos digitales")
    parser.add_argument("--check", action="store_true", help="Validar configuración, SQLite y precios sin conectarse a Telegram.")
    arguments = parser.parse_args()
    try:
        settings = Settings.load()
        configure_logging(settings.log_level, settings.token, settings.canboso_api_key, settings.bite_store_api_key)
        if not arguments.check:
            settings.require_token()
        database = Database(settings.database_path)
        database.initialize()
        if arguments.check:
            registry = ProviderRegistry((DemoProvider(),))
            products = asyncio.run(registry.get("demo").products())
            quote = calculate_price(products[0].cost, PricingRules(global_markup=settings.global_markup))
            print(f"Comprobación local correcta. SQLite inicializado. Precio de prueba: {quote.sale_price}.")
            print("No se realizaron solicitudes externas ni transacciones.")
            return 0
        from .bot import build_application

        application = build_application(settings, database)
        logging.getLogger(__name__).info("Iniciando JV Supply.")
        application.run_polling(allowed_updates=["message", "callback_query", "pre_checkout_query"])
        return 0
    except ValueError as error:
        print(f"Configuración inválida: {error}")
        return 1
    except Exception as error:
        print(f"No se pudo iniciar JV Supply ({type(error).__name__}). Revisa el entorno y la configuración.")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
