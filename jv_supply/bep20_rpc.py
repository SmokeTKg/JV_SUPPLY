"""Transporte JSON-RPC de solo lectura; no contiene claves, firmas ni envío de TX."""

import asyncio
import re
from urllib.parse import urlsplit
import httpx

from .bep20 import BSC_CHAIN_ID, USDT_BSC_CONTRACT
from .payment_verification import ChainReceipt, TokenTransfer
from .wallet import FinancialOperationsDisabled


TRANSFER_TOPIC = '0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef'


class Bep20RpcError(OSError):
    pass


def number(value):
    if not isinstance(value,str) or not re.fullmatch(r'0x[0-9a-fA-F]{1,64}',value):
        raise Bep20RpcError('invalid_rpc_number')
    return int(value,16)


def hash32(value):
    if not isinstance(value,str) or not re.fullmatch(r'0x[0-9a-fA-F]{64}',value):
        raise Bep20RpcError('invalid_rpc_hash')
    return value.lower()


class BscReadOnlyRpc:
    ALLOWED = frozenset(('eth_chainId','eth_getTransactionReceipt','eth_getBlockByNumber','eth_call'))

    @classmethod
    def from_settings(cls, settings, *, transport=None):
        """Construcción explícita, sin consulta, monitor ni autorización monetaria."""
        settings.validate_bep20()
        if not settings.bep20_rpc_url:
            raise ValueError('Configure BEP20_RPC_URL para preparar el transporte de lectura.')
        return cls(settings.bep20_rpc_url, read_enabled=settings.bep20_rpc_read_enabled, transport=transport)

    def __init__(self, endpoint, *, read_enabled=False, transport=None, min_interval=0.2):
        parsed = urlsplit(endpoint)
        if parsed.scheme != 'https' or not parsed.hostname or parsed.username or parsed.password or parsed.fragment:
            raise ValueError('RPC HTTPS explícito requerido.')
        self.endpoint, self.enabled, self.transport = endpoint, read_enabled is True, transport
        self.interval, self.lock, self.last = max(0.2,float(min_interval)), asyncio.Lock(), 0.0

    async def _call(self, method, params):
        if not self.enabled:
            raise FinancialOperationsDisabled('La lectura RPC está desactivada.')
        if method not in self.ALLOWED:
            raise Bep20RpcError('rpc_method_forbidden')
        async with self.lock:
            loop = asyncio.get_running_loop()
            await asyncio.sleep(max(0,self.last+self.interval-loop.time()))
            self.last = loop.time()
            try:
                async with httpx.AsyncClient(transport=self.transport or httpx.AsyncHTTPTransport(retries=0),
                    timeout=10, follow_redirects=False, trust_env=False) as client:
                    async with client.stream('POST',self.endpoint,json={'jsonrpc':'2.0','id':1,'method':method,'params':params}) as response:
                        raw = bytearray()
                        async for chunk in response.aiter_bytes():
                            raw.extend(chunk)
                            if len(raw)>1_000_000:
                                raise Bep20RpcError('rpc_response_too_large')
                        import json
                        data = json.loads(raw)
                        if (response.status_code != 200 or not isinstance(data,dict) or data.get('jsonrpc')!='2.0'
                                or type(data.get('id')) is not int or data['id']!=1 or 'error' in data or 'result' not in data):
                            raise Bep20RpcError('rpc_unavailable')
                        return data['result']
            except (httpx.HTTPError,ValueError,TypeError):
                raise Bep20RpcError('rpc_unavailable') from None

    async def transaction(self, txid):
        if not isinstance(txid,str) or not re.fullmatch(r'0x[a-f0-9]{64}',txid):
            raise Bep20RpcError('invalid_txid')
        try:
            return await self._transaction(txid)
        except (KeyError,TypeError,AttributeError,ValueError,OverflowError):
            # Solo un codigo fijo; no propagar respuestas ni datos del RPC.
            raise Bep20RpcError('incomplete_rpc_evidence') from None

    async def _transaction(self, txid):
        if number(await self._call('eth_chainId',[])) != BSC_CHAIN_ID:
            raise Bep20RpcError('wrong_chain')
        receipt = await self._call('eth_getTransactionReceipt',[txid])
        if receipt is None:
            return None
        if not isinstance(receipt,dict) or not isinstance(receipt.get('transactionHash'),str) or receipt['transactionHash'].lower()!=txid:
            raise Bep20RpcError('receipt_mismatch')
        if receipt.get('blockNumber') is None:
            return None
        block_number=number(receipt['blockNumber'])
        block_hash=hash32(receipt.get('blockHash'))
        transaction_index=number(receipt.get('transactionIndex'))
        status=number(receipt.get('status'))
        if status not in (0,1):
            raise Bep20RpcError('invalid_receipt_status')
        if number(await self._call('eth_call',[{'to':USDT_BSC_CONTRACT,'data':'0x313ce567'},receipt['blockNumber']])) != 18:
            raise Bep20RpcError('token_precision_mismatch')
        block = await self._call('eth_getBlockByNumber',[receipt['blockNumber'],False])
        head = await self._call('eth_getBlockByNumber',['latest',False])
        finalized = await self._call('eth_getBlockByNumber',['finalized',False])
        if not all(isinstance(value,dict) for value in (block,head,finalized)):
            raise Bep20RpcError('finality_unavailable')
        if number(block.get('number')) != block_number or hash32(block.get('hash')) != block_hash:
            raise Bep20RpcError('block_mismatch')
        head_number,finalized_number=number(head.get('number')),number(finalized.get('number'))
        block_time=number(block.get('timestamp'))
        if (block_number>head_number or finalized_number>head_number
                or block_time>number(head.get('timestamp'))
                or number(finalized.get('timestamp'))>number(head.get('timestamp'))):
            raise Bep20RpcError('inconsistent_finality')
        hash32(head.get('hash'))
        hash32(finalized.get('hash'))
        transfers = []
        log_indexes=set()
        logs = receipt.get('logs')
        if not isinstance(logs,list):
            raise Bep20RpcError('invalid_transfer_logs')
        for event in logs:
            if not isinstance(event,dict):
                raise Bep20RpcError('invalid_transfer_logs')
            if not isinstance(event.get('address'),str) or not re.fullmatch(r'0x[0-9a-fA-F]{40}',event['address']):
                raise Bep20RpcError('invalid_transfer_logs')
            index=number(event.get('logIndex'))
            if (hash32(event.get('transactionHash'))!=txid or hash32(event.get('blockHash'))!=block_hash
                    or number(event.get('blockNumber'))!=block_number
                    or number(event.get('transactionIndex'))!=transaction_index
                    or event.get('removed',False) is not False or index in log_indexes):
                raise Bep20RpcError('log_receipt_mismatch')
            log_indexes.add(index)
            if event['address'].lower()!=USDT_BSC_CONTRACT:
                continue
            topics = event.get('topics')
            if not isinstance(topics,list) or not topics or not isinstance(topics[0],str):
                raise Bep20RpcError('invalid_transfer_logs')
            if topics[0].lower()!=TRANSFER_TOPIC:
                continue
            if (len(topics)!=3 or any(not isinstance(t,str) or not re.fullmatch(r'0x[0-9a-fA-F]{64}',t) for t in topics)
                    or not isinstance(event.get('data'),str) or not re.fullmatch(r'0x[0-9a-fA-F]{64}',event['data']) or event.get('removed',False) is not False
                    or topics[1][2:26]!='0'*24 or topics[2][2:26]!='0'*24):
                raise Bep20RpcError('invalid_transfer_logs')
            transfers.append(TokenTransfer(USDT_BSC_CONTRACT,'0x'+topics[2][-40:].lower(),number(event['data']),index,
                                           '0x'+topics[1][-40:].lower()))
        return ChainReceipt(txid,56,status==1,block_number,block_hash,block_hash,
            head_number,finalized_number,block_time,tuple(transfers))
