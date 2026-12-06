"""Diagnóstico Pay personal independiente. Sin --run no lee claves ni usa red."""

import asyncio
import logging
import os
import sys


def _options(arguments):
    if not arguments or arguments[0] != "--run":
        return None
    days, verify_account, compare_ids, seen, index = 90, False, False, set(), 1
    while index < len(arguments):
        flag = arguments[index]
        if flag in seen:
            return None
        seen.add(flag)
        if flag == "--verify-account":
            verify_account = True
        elif flag == "--compare-ids":
            compare_ids = True
        elif flag == "--days" and index + 1 < len(arguments):
            index += 1
            value = arguments[index]
            if not value.isascii() or not value.isdigit() or len(value) > 2 or not 1 <= int(value) <= 90:
                return None
            days = int(value)
        else:
            return None
        index += 1
    return days, verify_account, compare_ids


def synthetic_identifier_check():
    """Solo objetos sintéticos: sin entorno, red, SQLite, claves o proveedores."""
    from dataclasses import replace
    from decimal import Decimal
    from jv_supply.binance_personal import (PersonalPayIdDiagnostic, PersonalPayUsage, check_personal_pay_reference,
                                           compare_personal_pay_ids, parse_account_identity, parse_pay_history)
    from jv_supply.money import Money
    from jv_supply.payments import PaymentAttempt
    from jv_supply.payment_verification import SettlementTerms
    context, uid, reference, order = object(), "70000001", "SYNTHETIC_TRANSACTION", "f" * 32
    history = replace(parse_pay_history({"code": "000000", "success": True, "data": [{
        "transactionId": reference, "transactionTime": 1700000001000, "amount": "13.00", "currency": "USDT",
        "orderType": "C2C", "receiverInfo": {"binanceId": uid}, "payerInfo": {"name": "Synthetic"}}]}),
        authenticated_context=context)
    identity = parse_account_identity({"uid": int(uid)}, context)
    # Condiciones explícitas de simulación: no es una cotización USD/USDT del bot.
    attempt = PaymentAttempt(order, 101, "binance_pay", "checkout", "synthetic", Money(Decimal("13.00"), "USD"),
                             "verifying", "synthetic", 1700000000, 1700000600)
    terms = SettlementTerms("binance_pay", order, "USDT", "binance_pay", uid, "", 1300, 2)
    usage = PersonalPayUsage(reference, frozenset(((101, order),)), False, terms)
    result = check_personal_pay_reference(reference, Decimal("13.00"), "USDT", order, 101, 1700000000,
                                          history=history, account_uid=uid, identity=identity, attempt=attempt,
                                          usage=usage, now=1700000002)
    return PersonalPayIdDiagnostic(compare_personal_pay_ids(reference, history), synthetic=True, status=result.status,
                                    observations="Solo datos sintéticos. Igualdad literal observada; equivalencia oficial del comprobante no demostrada. No aprueba pagos ni entregas.")


def historical_identifier_report(reference, history, selected=None):
    from jv_supply.binance_personal import (IdentifierRelation, PersonalPayIdDiagnostic, PersonalPayMatchStatus,
                                           compare_personal_pay_ids)
    comparison = compare_personal_pay_ids(reference, history, historical_transaction_id=selected)
    if comparison.relation == IdentifierRelation.CONTRADICHA:
        observation = "La igualdad literal del par seleccionado está contradicha; no demuestra una relación general entre tipos de ID."
    elif comparison.literal_match:
        observation = "Igualdad literal observada en el historial; no demuestra equivalencia oficial con el comprobante del comprador."
    elif comparison.ambiguous:
        observation = "El identificador aparece repetido; no puede seleccionarse una operación inequívoca."
    else:
        observation = "No se demostró la correspondencia en esta ventana; no equivale a demostrar ausencia de pago."
    return PersonalPayIdDiagnostic(comparison,
                                    status=PersonalPayMatchStatus.AMBIGUO if comparison.ambiguous else PersonalPayMatchStatus.INFORMACION_INSUFICIENTE,
                                    observations=observation + " Sin contexto comercial ni comprobación de usos previos. No aprueba pagos ni entregas.")


def identifier_error_report(observation, *, api_error=False):
    from jv_supply.binance_personal import PersonalPayIdComparison, PersonalPayIdDiagnostic, PersonalPayMatchStatus
    return PersonalPayIdDiagnostic(PersonalPayIdComparison(),
                                    status=PersonalPayMatchStatus.ERROR_API if api_error else PersonalPayMatchStatus.INFORMACION_INSUFICIENTE,
                                    observations=observation)


async def run(arguments, *, environ=None, transport=None):
    from jv_supply.binance_personal import (PersonalPayConfig, PersonalPayDiagnostic, PersonalPayError,
                                           PersonalPayHistoryClient, diagnose_error, diagnose_history)
    if '--precision' in arguments:
        # Una consulta explícita, independiente del bot y sin abrir SQLite.
        from jv_supply.binance_personal import diagnose_pay_precision, PersonalPayPrecisionDiagnostic
        reduced = [flag for flag in arguments if flag != '--precision']
        options = _options(reduced)
        if arguments.count('--precision') != 1 or options is None or options[2]:
            return PersonalPayDiagnostic(observations='Use --run --precision [--days 1..90] [--verify-account]. No se hizo ninguna consulta.'), 2
        days, verify_account, _ = options
        try:
            config = PersonalPayConfig.from_environment(environ)
            client = PersonalPayHistoryClient(config, transport=transport)
            identity = await client.account_identity(authorized=True) if verify_account else None
            if identity is not None and identity.uid != config.account_uid:
                raise PersonalPayError('identity_unavailable', connected=True)
            history = await client.history(authorized=True, days=days)
            return diagnose_pay_precision(history), 0
        except PersonalPayError as error:
            return PersonalPayPrecisionDiagnostic(history_error=True, failure_note=diagnose_error(error).observations), 1
    if not arguments or arguments == ["--help"]:
        return PersonalPayDiagnostic(), 0
    if arguments == ["--synthetic"]:
        return synthetic_identifier_check(), 0
    options = _options(arguments)
    if options is None:
        return PersonalPayDiagnostic(observations="Usa --synthetic sin red, o --run [--days N] [--verify-account] [--compare-ids].", case="E"), 2
    days, verify_account, compare_ids = options
    reference, selected = None, None
    if compare_ids:
        import re
        source = os.environ if environ is None else environ
        reference = source.get("BINANCE_PERSONAL_DIAGNOSTIC_ORDER_ID", "")
        selected = source.get("BINANCE_PERSONAL_DIAGNOSTIC_TRANSACTION_ID", "") or None
        if (not isinstance(reference, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", reference)
                or (selected is not None and (not isinstance(selected, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", selected)))):
            return identifier_error_report("Falta un identificador histórico válido en las variables locales de diagnóstico; no se hizo ninguna consulta."), 2
    try:
        config = PersonalPayConfig.from_environment(environ)
        client = PersonalPayHistoryClient(config, transport=transport)
        history = await client.history(authorized=True, days=days)
        identity = None
        if verify_account:
            try:
                identity = await client.account_identity(authorized=True)
            except PersonalPayError as error:
                if compare_ids:
                    return identifier_error_report("Falló la lectura de identidad. " + diagnose_error(error).observations, api_error=True), 1
                return diagnose_history(history, config.account_uid, identity_error=error), 1
        if compare_ids:
            if identity is not None and (identity.uid != config.account_uid
                                         or identity.authenticated_context is not history.authenticated_context):
                return identifier_error_report("La identidad autenticada no coincide o no es contrastable con la cuenta esperada; no se acepta la comparación comercial."), 1
            return historical_identifier_report(reference, history, selected), 0
        return diagnose_history(history, config.account_uid, identity=identity), 0
    except PersonalPayError as error:
        if compare_ids:
            return identifier_error_report(diagnose_error(error).observations, api_error=True), 1
        return diagnose_error(error), 1


def main(arguments=None):
    # Proceso independiente: ningún log HTTP puede revelar cabeceras o URL firmada.
    logging.disable(logging.CRITICAL)
    try:
        from jv_supply.binance_personal import PersonalPayDiagnostic
    except Exception:
        print("CONEXIÓN: ERROR\nACCESO AL HISTORIAL PAY: NO\nTRANSFERENCIAS ENTRANTES IDENTIFICABLES: SIN DATOS\n"
              "CAMPOS PARA CONCILIACIÓN: INSUFICIENTES\nOBSERVACIONES: CASO E: No se pudieron cargar las dependencias del diagnóstico.")
        return 1
    try:
        result, code = asyncio.run(run(sys.argv[1:] if arguments is None else arguments))
    except Exception:
        result, code = PersonalPayDiagnostic(observations="El diagnóstico no pudo completarse; no se confirmó ningún pago.", case="E"), 1
    print(result.render())
    return code


if __name__ == "__main__":
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    raise SystemExit(main())
