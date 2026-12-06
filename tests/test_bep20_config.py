"""Configuración sin .env real, RPC externos, saldos ni pedidos comerciales."""

import tempfile
import unittest
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from unittest.mock import AsyncMock, patch

from jv_supply.bep20 import BSC_CHAIN_ID, USDT_BSC_CONTRACT, USDT_BSC_DECIMALS
from jv_supply.bep20_rpc import BscReadOnlyRpc
from jv_supply.bot import BotHandlers
from jv_supply.config import Settings
from jv_supply.db.database import Database
from jv_supply.wallet import FinancialOperationsDisabled


class Bep20ConfigTests(unittest.IsolatedAsyncioTestCase):
    def load(self, values):
        with tempfile.TemporaryDirectory() as directory, patch.dict('os.environ',values,clear=True):
            return Settings.load(Path(directory)/'missing.env')

    def test_defaults_keep_read_and_commerce_disabled_without_fake_quote_or_destination(self):
        settings=self.load({})
        self.assertEqual(settings.bep20_rpc_url,'')
        self.assertFalse(settings.bep20_rpc_read_enabled)
        self.assertEqual(settings.bep20_min_confirmations,15)
        self.assertIsNone(settings.bep20_usdt_per_usd)
        self.assertEqual(settings.payment_verification_mode,'disabled')
        self.assertEqual((BSC_CHAIN_ID,USDT_BSC_CONTRACT,USDT_BSC_DECIMALS),
            (56,'0x55d398326f99059ff775485246999027b3197955',18))
        with self.assertRaises(ValueError):
            BscReadOnlyRpc.from_settings(settings)

    def test_explicit_rpc_and_decimal_rate_are_loaded_without_exposing_rpc_access_token(self):
        # URL y tasa sintéticas: nunca se publican como configuración real.
        settings=self.load({'BEP20_RPC_URL':'https://rpc.invalid/SYNTHETIC-ACCESS',
            'BEP20_RPC_READ_ENABLED':'true','BEP20_MIN_CONFIRMATIONS':'20',
            'BEP20_USDT_PER_USD':'1.000000000000000001'})
        self.assertEqual(settings.bep20_usdt_per_usd,Decimal('1.000000000000000001'))
        self.assertEqual(settings.bep20_min_confirmations,20)
        self.assertNotIn('SYNTHETIC-ACCESS',repr(settings))
        self.assertEqual(settings.payment_verification_mode,'disabled')

    def test_rpc_rejects_non_https_credentials_fragments_whitespace_and_invalid_port(self):
        for endpoint in ('http://rpc.invalid','https://user:secret@rpc.invalid','https://@rpc.invalid','https://rpc.invalid/#secret',
                'https://rpc.invalid/a b','https://rpc.invalid:99999','https://[invalid','file:///rpc'):
            with self.subTest(endpoint_kind=endpoint.split(':',1)[0]),self.assertRaises(ValueError) as error:
                self.load({'BEP20_RPC_URL':endpoint})
            self.assertNotIn(endpoint,str(error.exception))
        with self.assertRaises(ValueError):
            self.load({'BEP20_RPC_READ_ENABLED':'true'})

    def test_invalid_switch_or_weakened_confirmation_floor_is_rejected(self):
        for name,value in (('BEP20_RPC_READ_ENABLED','yes'),('BEP20_MIN_CONFIRMATIONS','0'),
                ('BEP20_MIN_CONFIRMATIONS','14'),('BEP20_MIN_CONFIRMATIONS','1.5'),('BEP20_MIN_CONFIRMATIONS','NaN')):
            with self.subTest(name=name,value=value),self.assertRaises(ValueError):
                self.load({name:value})
        for settings in (replace(Settings(),bep20_rpc_read_enabled=1),replace(Settings(),bep20_min_confirmations=True)):
            with self.assertRaises(ValueError):
                settings.validate_bep20()

    def test_invalid_rate_is_rejected_without_converting_float(self):
        for value in ('0','-1','NaN','Infinity','1e0','1.0000000000000000001','1000000000000'):
            with self.subTest(value=value),self.assertRaises(ValueError):
                self.load({'BEP20_USDT_PER_USD':value})
        with self.assertRaises(ValueError):
            replace(Settings(),bep20_usdt_per_usd=1.0).validate_bep20()

    async def test_constructing_rpc_makes_no_call_and_disabled_read_stays_blocked(self):
        settings=self.load({'BEP20_RPC_URL':'https://rpc.invalid'})
        with patch('httpx.AsyncClient.send',new=AsyncMock()) as network:
            rpc=BscReadOnlyRpc.from_settings(settings)
            self.assertFalse(rpc.enabled)
            with self.assertRaises(FinancialOperationsDisabled):
                await rpc.transaction('0x'+'a'*64)
            network.assert_not_awaited()

    async def test_read_settings_do_not_install_allocator_monitor_or_financial_engine(self):
        settings=self.load({'BEP20_RPC_URL':'https://rpc.invalid','BEP20_RPC_READ_ENABLED':'true',
            'BEP20_MIN_CONFIRMATIONS':'20','BEP20_USDT_PER_USD':'1.00'})
        with tempfile.TemporaryDirectory() as directory, patch('httpx.AsyncClient.send',new=AsyncMock()) as network:
            database=Database(Path(directory)/'configuration.sqlite3')
            database.initialize()
            handlers=BotHandlers(settings,database)
            self.assertEqual(handlers.bep20.confirmations,20)
            self.assertIsNone(handlers.bep20.engine)
            self.assertIsNone(handlers.bep20.allocator)
            self.assertIsNone(handlers.bep20.transport)
            self.assertIsNone(handlers.wallet_payments)
            self.assertIsNone(handlers.personal_amount_monitor)
            network.assert_not_awaited()
        with self.assertRaises(ValueError):
            self.load({'PAYMENT_VERIFICATION_MODE':'enabled','BEP20_RPC_URL':'https://rpc.invalid',
                'BEP20_RPC_READ_ENABLED':'true'})

    def test_example_configuration_loads_with_no_address_quote_or_read_enabled(self):
        example=Path(__file__).resolve().parents[1]/'.env.example'
        with patch.dict('os.environ',{},clear=True):
            settings=Settings.load(example)
        self.assertEqual(settings.bep20_rpc_url,'')
        self.assertIsNone(settings.bep20_usdt_per_usd)
        self.assertFalse(settings.bep20_rpc_read_enabled)
        self.assertEqual(settings.payment_verification_mode,'disabled')
        self.assertEqual(settings.global_markup,Decimal('30'))
