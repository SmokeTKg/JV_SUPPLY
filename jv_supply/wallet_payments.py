"""Compras Wallet sobre PaymentReconciliation y el ledger existentes, solo simulación."""

import hashlib
from .payment_verification import EvidenceRejected, SettlementTerms, VerifiedReceipt
from .wallet import usd_cents


class WalletVerifier:
    async def verify(self, attempt, terms, *, notification=None):
        if (notification is not None or attempt.method != 'wallet' or attempt.purpose != 'checkout'
                or terms.method != 'wallet' or terms.reference != attempt.id or terms.asset != 'USD'
                or terms.network != 'wallet' or terms.recipient != 'user:'+str(attempt.user_id)
                or terms.decimals != 2 or terms.amount_units != usd_cents(attempt.amount.amount) or terms.token_contract):
            raise EvidenceRejected('wallet_binding_mismatch')
        return VerifiedReceipt('wallet', attempt.id, hashlib.sha256(('wallet:'+attempt.id+':'+str(terms.amount_units)).encode('ascii')).hexdigest())


class WalletPayments:
    def __init__(self, engine):
        self.engine = engine
        self.attempts, self.wallet = engine.attempts, engine.wallet
        engine.adapters['wallet'] = WalletVerifier()

    def open(self, user_id, total, item, quantity, key):
        self.engine._authorize()
        with self.attempts.database.connect() as connection:
            connection.execute('BEGIN IMMEDIATE')
            attempt = self.attempts.create_checkout(user_id, 'wallet', total, item, quantity, key, _connection=connection)
            if attempt.status == 'pending':
                self.engine.bind(user_id, attempt.id, SettlementTerms('wallet', attempt.id, 'USD', 'wallet', 'user:'+str(user_id), '', usd_cents(total.amount), 2), _connection=connection)
            return attempt

    async def pay(self, user_id, attempt_id):
        self.engine._authorize()
        attempt = self.attempts.get(user_id, attempt_id)
        if attempt is None or attempt.method != 'wallet':
            return None
        return await self.engine.reconcile(user_id, attempt_id)

    def refund_before_dispatch(self, user_id, attempt_id):
        self.engine._authorize()
        with self.attempts.database.connect() as connection:
            connection.execute('BEGIN IMMEDIATE')
            paid = connection.execute('SELECT p.*,o.amount_cents FROM payment_attempts p JOIN wallet_payment_links l ON l.attempt_id=p.id '
                'JOIN wallet_operations o ON o.id=l.operation_id WHERE p.id=? AND p.user_id=?', (attempt_id,user_id)).fetchone()
            if paid is None:
                return None
            previous = connection.execute('SELECT operation_id FROM wallet_purchase_refunds WHERE attempt_id=?', (attempt_id,)).fetchone()
            if previous:
                return previous[0]
            job = connection.execute('SELECT state FROM purchase_jobs WHERE attempt_id=?', (attempt_id,)).fetchone()
            if job is None or job[0] != 'queued':
                raise ValueError('Compra reclamada o incierta: requiere revisión antes de devolver saldo.')
            from .wallet import cents_money
            credit = self.wallet.admin_adjustment(self.engine.actor_id, user_id, cents_money(paid['amount_cents']).amount,
                'credit', 'wallet-refund:'+attempt_id, reason='wallet_refund_before_dispatch_simulation', _connection=connection)
            connection.execute('INSERT INTO wallet_purchase_refunds VALUES(?,?)', (attempt_id,credit['id']))
            connection.execute("UPDATE purchase_jobs SET state='claimed' WHERE attempt_id=?", (attempt_id,))
            connection.execute("UPDATE purchase_jobs SET state='review' WHERE attempt_id=?", (attempt_id,))
            return credit['id']
