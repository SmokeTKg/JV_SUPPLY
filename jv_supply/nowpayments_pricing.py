"""Comparación de rentabilidad en memoria; no cambia precios del catálogo."""

from dataclasses import dataclass, field
from decimal import Decimal, ROUND_CEILING, localcontext

from .nowpayments import decimal_value


@dataclass(frozen=True)
class FeeEvidence:
    percent: Decimal | None = None
    fixed_usd: Decimal | None = None
    processing_usd: Decimal | None = None
    settlement_usd: Decimal | None = None
    withdrawal_usd: Decimal | None = None
    usd_per_usdt: Decimal | None = None
    expires_at: int = 0
    # Solo fixtures del servidor. Una tarifa pública no es prueba de esta cuenta.
    source: str = 'simulation'


@dataclass(frozen=True)
class ConfirmedFeeEvidence(FeeEvidence):
    """Costos aprobados de una cuenta concreta; no es una tarifa inventada por GET.

    origin=test solo para pruebas de transporte, nunca autorización live.
    El coordinador verifica además origen y huella de la credencial vigente.
    """
    source: str = 'account_confirmed'
    origin: str = ''
    account_fingerprint: str = field(default='', repr=False)
    evidence_id: str = field(default='', repr=False)


@dataclass(frozen=True)
class ProfitAssessment:
    allowed: bool
    reason: str
    required_usd: Decimal | None = None
    net_usd: Decimal | None = None


def evaluate_price(cost_usd, sale_usd, evidence, *, now, minimum_usdt, quoted_usdt, method='usdt_bep20'):
    cost, sale = decimal_value(cost_usd,zero=True),decimal_value(sale_usd)
    if method=='wallet':
        with localcontext() as context:
            context.prec=100
            target=cost*Decimal('1.30')
        return ProfitAssessment(sale>=target,'wallet_target_met' if sale>=target else 'wallet_below_target',target,sale)
    confirmed = (isinstance(evidence,ConfirmedFeeEvidence) and evidence.source=='account_confirmed'
        and evidence.origin in ('test','live') and isinstance(evidence.account_fingerprint,str)
        and len(evidence.account_fingerprint)==64 and isinstance(evidence.evidence_id,str)
        and 1<=len(evidence.evidence_id)<=128)
    if method!='usdt_bep20' or not isinstance(evidence,FeeEvidence) or (evidence.source!='simulation' and not confirmed):
        return ProfitAssessment(False,'unverified_costs')
    fields=(evidence.percent,evidence.fixed_usd,evidence.processing_usd,evidence.settlement_usd,
            evidence.withdrawal_usd,evidence.usd_per_usdt)
    if any(value is None for value in fields):
        return ProfitAssessment(False,'unknown_costs')
    percent,fixed,processing,settlement,withdrawal,fx=(decimal_value(value,zero=True) for value in fields)
    if percent>=100 or fx==0 or type(evidence.expires_at) is not int or evidence.expires_at<=now:
        return ProfitAssessment(False,'expired_or_invalid_costs')
    quote,minimum=decimal_value(quoted_usdt),decimal_value(minimum_usdt)
    with localcontext() as context:
        context.prec=100
        target=cost*Decimal('1.30')  # Recargo sobre costo, no margen del 30% sobre venta.
        fees=fixed+processing+settlement+withdrawal
        required=max((target+fees)/(1-percent/100),minimum*fx).quantize(Decimal('0.01'),rounding=ROUND_CEILING)
        net=quote*fx*(1-percent/100)-fees
        if quote<minimum:
            return ProfitAssessment(False,'below_minimum',required,net)
        return ProfitAssessment(net>=target,'profitable' if net>=target else 'unprofitable',required,net)


def compare_product(item, evidence, *, now, minimum_usdt, quoted_usdt):
    """Devuelve diferencias propuestas sin aplicar precios o inventario."""
    if item.product.cost.currency!='USD' or item.sale_price.currency!='USD':
        return {method:ProfitAssessment(False,'currency_unverified') for method in ('wallet','usdt_bep20')}
    return {method:evaluate_price(item.product.cost.amount,item.sale_price.amount,evidence,now=now,
             minimum_usdt=minimum_usdt,quoted_usdt=quoted_usdt,method=method) for method in ('wallet','usdt_bep20')}
