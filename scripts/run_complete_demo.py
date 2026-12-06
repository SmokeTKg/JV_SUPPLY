"""Recorrido aislado sin red ni datos comerciales; activación --run-demo obligatoria.

Ejecutar desde la raíz: python -m scripts.run_complete_demo --run-demo --samples 20
"""

import argparse
import asyncio
import json


async def execute_demo(samples):
    # Dependencia deliberada del arnés de tests; el bot nunca importa este módulo.
    from tests.complete_demo_support import CompleteDemo, summarize_latencies
    measurements={method:{'authorization_to_delivery':[],'purchase':[],'telegram':[]} for method in ('Wallet','USDT (BEP20)')}
    delivered=0
    for index in range(samples):
        for method in measurements:
            runtime=CompleteDemo(enabled=True)
            try:
                update=await runtime.select('canboso' if index%2==0 else 'bite_store')
                await runtime.quantity('1')
                if method=='Wallet':
                    runtime.seed_wallet(101,runtime.fixture.session().quoted_total.amount)
                await runtime.choose(update,method)
                if method=='Wallet':
                    await runtime.click(update,'walletpay')
                else:
                    attempt_id=runtime.fixture.session().attempt_id
                    runtime.state(attempt_id,'finished',ipn=True)
                    await runtime.click(update,'status')
                jobs=runtime.rows('purchase_jobs')
                if (len(jobs)!=1 or jobs[0]['delivery_state']!='sent'
                        or len(runtime.supplier_calls)!=1 or len(runtime.sent)!=1
                        or runtime.sent[0][0]!=101 or runtime.rows('payment_credits')):
                    raise RuntimeError('demo_end_to_end_not_completed')
                delivered+=1
                for name,values in runtime.latency_samples().items():
                    measurements[method][name].extend(values)
            finally:
                runtime.close()
    return {'environment':'SIMULATED_ONLY','completed':delivered,'samples_per_method':samples,
            'latencies_ms':{method:summarize_latencies(values) for method,values in measurements.items()},
            'limitations':'Mocks y SQLite temporal. No mide APIs, blockchain ni Telegram reales.'}


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run-demo',action='store_true',help='Activa únicamente fixtures aislados, sin red.')
    parser.add_argument('--samples',type=int,default=20,help='Recorridos por método, entre 1 y 100 (20 por defecto).')
    args=parser.parse_args(argv)
    if not args.run_demo:
        print('DEMO desactivada. Usa --run-demo para ejecutar simulaciones aisladas.')
        return 0
    if not 1<=args.samples<=100:
        parser.error('--samples debe estar entre 1 y 100.')
    try:
        report=asyncio.run(execute_demo(args.samples))
    except Exception:
        # No exponer excepciones de transportes, datos de entrega ni configuración.
        print('DEMO: ERROR. Ejecuta tests.test_complete_demo para localizar el fallo con fixtures.')
        return 1
    print(json.dumps(report,ensure_ascii=False,indent=2))
    return 0


if __name__=='__main__':
    raise SystemExit(main())
