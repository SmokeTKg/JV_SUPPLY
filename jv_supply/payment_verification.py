"""Adaptadores sin transporte real. Solo evidencia obtenida por un servidor confiable.

No hay endpoints, claves, direcciones predeterminadas, conversion USD/USDT ni RPC
configurado. Las implementaciones de transporte y certificados siguen pendientes.
"""

import hashlib
import re
import time
from dataclasses import dataclass
from decimal import Decimal, localcontext
from typing import Protocol

from .wallet import FinancialOperationsDisabled


class EvidenceRejected(ValueError):
    """Solo codigos internos fijos; nunca se registran cuerpos o credenciales."""


class BlockchainEvidenceUnavailable(OSError):
    """Respuesta incompleta/contradictoria: conservar pendiente, nunca aprobar."""


class MerchantOrderNotFound(LookupError):
    pass


def parse_merchant_order(payload):
    """Respuesta de Query Order Merchant, no historial de transferencias C2C.

    El transporte autorizado debe autenticar la comunicacion y decodificar
    numeros JSON con Decimal; no se aceptan floats ni IDs del cliente como orden.
    """
    if isinstance(payload, dict) and payload.get('code') == '400202':
        raise MerchantOrderNotFound('merchant_order_not_found')
    if not isinstance(payload, dict) or payload.get('status') != 'SUCCESS' or payload.get('code') != '000000':
        raise EvidenceRejected('merchant_query_failed')
    data = payload.get('data')
    if not isinstance(data, dict):
        raise EvidenceRejected('merchant_query_invalid')
    merchant = data.get('merchantId')
    if type(merchant) is int:
        merchant = str(merchant)
    amount = data.get('totalFee')
    if type(amount) is int:
        amount = Decimal(amount)
    elif isinstance(amount, str) and re.fullmatch(r'[0-9]+(?:\.[0-9]+)?', amount):
        amount = Decimal(amount)
    if (not isinstance(merchant, str) or not re.fullmatch(r'[0-9]{1,32}', merchant)
            or not isinstance(data.get('merchantTradeNo'), str)
            or not re.fullmatch(r'[A-Za-z0-9]{1,32}', data['merchantTradeNo'])
            or not isinstance(data.get('prepayId'), str) or not re.fullmatch(r'[A-Za-z0-9]{1,19}', data['prepayId'])
            or not isinstance(data.get('currency'), str) or not isinstance(data.get('status'), str)
            or not isinstance(amount, Decimal) or not amount.is_finite() or amount <= 0):
        raise EvidenceRejected('merchant_query_invalid')
    transaction = data.get('transactionId', '')
    if not isinstance(transaction, str):
        raise EvidenceRejected('merchant_query_invalid')
    return BinanceOrder(merchant, data['merchantTradeNo'], transaction, data['currency'], amount, data['status'], data['prepayId'])


@dataclass(frozen=True)
class SettlementTerms:
    method: str
    reference: str
    asset: str
    network: str
    recipient: str
    token_contract: str
    amount_units: int
    decimals: int

    def __post_init__(self):
        if (self.method not in ('binance_pay', 'usdt_bep20', 'wallet')
                or type(self.amount_units) is not int or not 0 < self.amount_units < 2**256
                or type(self.decimals) is not int or not 0 <= self.decimals <= 36
                or any(not isinstance(value, str) or not re.fullmatch(r'[A-Za-z0-9:_-]{1,128}', value)
                       for value in (self.reference, self.asset, self.network, self.recipient))
                or not isinstance(self.token_contract, str)):
            raise ValueError('Condiciones de liquidacion invalidas.')


@dataclass(frozen=True)
class VerifiedReceipt:
    method: str
    transaction_key: str
    evidence_hash: str


@dataclass(frozen=True)
class BinancePayConfig:
    merchant_id: str = ''
    # La configuracion de claves/certificados pertenece al futuro transporte seguro.
    max_notification_age_seconds: int = 300


@dataclass(frozen=True)
class BinanceOrder:
    merchant_id: str
    merchant_trade_no: str
    transaction_id: str
    asset: str
    amount: Decimal
    status: str
    prepay_id: str | None = None


class BinancePayTransport(Protocol):
    async def create_order(self, merchant_trade_no: str, terms: SettlementTerms): ...
    async def query_order(self, merchant_trade_no: str) -> BinanceOrder: ...
    async def verify_signature(self, certificate_sn: str, payload: bytes, signature: str) -> bool: ...


class BinancePayVerifier:
    method = 'binance_pay'

    def __init__(self, config=None, transport=None, *, clock=time.time):
        self.config, self.transport, self.clock = config or BinancePayConfig(), transport, clock

    def _configured(self):
        if not self.transport or not self.config.merchant_id:
            raise FinancialOperationsDisabled('Binance Pay no tiene transporte oficial habilitado.')

    def order_request(self, attempt, terms):
        self._terms(attempt, terms)
        # El UUID existente cumple merchantTradeNo: 32 caracteres alfanumericos.
        with localcontext() as context:
            context.prec = 100
            amount = format(Decimal(terms.amount_units).scaleb(-terms.decimals), 'f')
        return {'merchantTradeNo': attempt.id, 'currency': terms.asset, 'orderAmount': amount}

    async def create_order(self, attempt, terms):
        raise FinancialOperationsDisabled('La creacion de ordenes externas sigue desactivada.')

    def _terms(self, attempt, terms):
        if (attempt.method != self.method or terms.method != self.method or terms.reference != attempt.id
                or terms.recipient != self.config.merchant_id or terms.network != 'binance_pay'
                or terms.token_contract):
            raise EvidenceRejected('binding_mismatch')

    async def verify(self, attempt, terms=None, *, notification=None):
        self._configured()
        self._terms(attempt, terms)
        if notification is not None:
            body, headers = notification
            headers = {key.lower(): value for key, value in headers.items()}
            try:
                stamp, nonce = headers['binancepay-timestamp'], headers['binancepay-nonce']
                cert, signature = headers['binancepay-certificate-sn'], headers['binancepay-signature']
                if (not isinstance(body, bytes) or len(body) > 65536 or not stamp.isascii() or not stamp.isdigit()
                        or len(stamp) > 16 or not re.fullmatch(r'[A-Za-z0-9_-]{1,64}', nonce)
                        or not cert or not signature or type(self.config.max_notification_age_seconds) is not int
                        or not 1 <= self.config.max_notification_age_seconds <= 300
                        or abs(self.clock()-int(stamp)/1000) > self.config.max_notification_age_seconds):
                    raise ValueError
                payload = stamp.encode()+b'\n'+nonce.encode()+b'\n'+body+b'\n'
                authenticated = await self.transport.verify_signature(cert, payload, signature)
                if authenticated is not True:
                    raise ValueError
            except (KeyError, ValueError, TypeError, AttributeError):
                raise EvidenceRejected('unverifiable_notification') from None
        # Una firma o una captura nunca sustituyen la consulta autorizada de la orden.
        try:
            order = await self.transport.query_order(attempt.id)
            if isinstance(order, dict):
                order = parse_merchant_order(order)
        except MerchantOrderNotFound:
            return None
        if (not isinstance(order, BinanceOrder) or order.merchant_id != self.config.merchant_id
                or order.merchant_trade_no != attempt.id or order.asset != terms.asset):
            raise EvidenceRejected('identity_or_asset_mismatch')
        if not isinstance(order.amount, Decimal) or not order.amount.is_finite():
            raise EvidenceRejected('invalid_amount')
        with localcontext() as context:
            context.prec = 100
            expected = Decimal(terms.amount_units).scaleb(-terms.decimals)
            if order.amount != expected:
                raise EvidenceRejected('amount_mismatch')
        if order.status in ('INITIAL', 'PENDING'):
            return None
        if order.status != 'PAID' or not re.fullmatch(r'[A-Za-z0-9_-]{1,32}', order.transaction_id):
            raise EvidenceRejected('unconfirmed_order')
        digest = hashlib.sha256(repr(order).encode()).hexdigest()
        return VerifiedReceipt(self.method, order.transaction_id, digest)


@dataclass(frozen=True)
class Bep20Config:
    token_contract: str = ''
    recipient: str = ''
    decimals: int = 18
    minimum_confirmations: int = 15
    chain_id: int = 56


@dataclass(frozen=True)
class TokenTransfer:
    contract: str
    recipient: str
    amount_units: int
    log_index: int
    sender: str | None = None  # Observacion del log; no demuestra identidad Telegram.


@dataclass(frozen=True)
class ChainReceipt:
    transaction_hash: str
    chain_id: int
    successful: bool
    block_number: int
    block_hash: str
    canonical_block_hash: str
    head_number: int
    finalized_number: int
    block_time: int
    transfers: tuple[TokenTransfer, ...]


class Bep20Transport(Protocol):
    # Debe consultar chainId, recibo, bloque canonico y finalizado y decodificar logs
    # Transfer del contrato autorizado. Ningun dato proviene del cliente Telegram.
    async def transaction(self, transaction_hash: str) -> ChainReceipt | None: ...


class UsdtBep20Verifier:
    method = 'usdt_bep20'

    def __init__(self, config=None, transport=None):
        self.config, self.transport = config or Bep20Config(), transport

    async def verify(self, attempt, terms=None, *, notification=None):
        cfg = self.config
        address = r'0x[a-fA-F0-9]{40}'
        if (not self.transport or not re.fullmatch(address, cfg.token_contract)
                or not re.fullmatch(address, cfg.recipient) or cfg.chain_id != 56
                or type(cfg.minimum_confirmations) is not int or cfg.minimum_confirmations < 1
                or type(cfg.decimals) is not int or not 0 <= cfg.decimals <= 36):
            raise FinancialOperationsDisabled('USDT BEP20 no tiene transporte y receptor habilitados.')
        if (attempt.method != self.method or terms.method != self.method or terms.asset != 'USDT'
                or terms.network != 'bsc:56' or terms.decimals != cfg.decimals
                or terms.recipient.lower() != cfg.recipient.lower()
                or terms.token_contract.lower() != cfg.token_contract.lower()
                or not re.fullmatch(r'0x[a-f0-9]{64}', terms.reference)):
            raise EvidenceRejected('network_or_binding_mismatch')
        receipt = await self.transport.transaction(terms.reference)
        if receipt is None:
            return None
        if (not isinstance(receipt,ChainReceipt) or type(receipt.chain_id) is not int
                or type(receipt.successful) is not bool
                or not isinstance(receipt.transaction_hash,str)
                or not re.fullmatch(r'0x[a-fA-F0-9]{64}',receipt.transaction_hash)
                or receipt.transaction_hash.lower()!=terms.reference):
            raise BlockchainEvidenceUnavailable('incomplete_or_mismatched_receipt')
        if receipt.chain_id != cfg.chain_id:
            raise EvidenceRejected('wrong_network')
        if receipt.successful is not True:
            raise EvidenceRejected('reverted_transaction')
        if (any(type(value) is not int or value < 0 for value in (receipt.block_number, receipt.head_number,
                receipt.finalized_number, receipt.block_time))
                or any(not isinstance(value,str) or not re.fullmatch(r'0x[a-fA-F0-9]{64}',value)
                       for value in (receipt.block_hash,receipt.canonical_block_hash))
                or receipt.block_hash.lower() != receipt.canonical_block_hash.lower()
                or receipt.head_number<receipt.block_number or receipt.finalized_number>receipt.head_number):
            raise BlockchainEvidenceUnavailable('inconsistent_block_evidence')
        if not attempt.created_at <= receipt.block_time < attempt.expires_at:
            raise EvidenceRejected('noncanonical_or_old_transaction')
        if (receipt.head_number-receipt.block_number+1 < cfg.minimum_confirmations
                or receipt.finalized_number < receipt.block_number):
            return None
        if (not isinstance(receipt.transfers,tuple) or any(
                not isinstance(transfer,TokenTransfer)
                or any(not isinstance(value,str) or not re.fullmatch(address,value)
                       for value in (transfer.contract,transfer.recipient))
                or (transfer.sender is not None and (not isinstance(transfer.sender,str)
                    or not re.fullmatch(address,transfer.sender)))
                or type(transfer.amount_units) is not int or not 0<=transfer.amount_units<2**256
                or type(transfer.log_index) is not int or transfer.log_index<0
                for transfer in receipt.transfers)
                or len({transfer.log_index for transfer in receipt.transfers})!=len(receipt.transfers)):
            raise BlockchainEvidenceUnavailable('incomplete_or_ambiguous_transfer_logs')
        token_transfers=[transfer for transfer in receipt.transfers if transfer.contract.lower()==cfg.token_contract.lower()]
        if not token_transfers:
            raise EvidenceRejected('wrong_token')
        transfers=[transfer for transfer in token_transfers if transfer.recipient.lower()==cfg.recipient.lower()]
        if not transfers:
            raise EvidenceRejected('wrong_recipient')
        if len(transfers)!=1:
            raise BlockchainEvidenceUnavailable('ambiguous_transfer_logs')
        if transfers[0].amount_units<terms.amount_units:
            raise EvidenceRejected('insufficient_amount')
        if transfers[0].amount_units!=terms.amount_units:
            raise EvidenceRejected('amount_mismatch')
        return VerifiedReceipt(self.method, terms.reference, hashlib.sha256(repr(receipt).encode()).hexdigest())
