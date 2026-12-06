"""JSON sin pérdida de precisión y eliminación de credenciales conocidas."""

import hashlib
import json
from decimal import Decimal
from urllib.parse import quote, quote_plus


def account_scope(api_key: str) -> str:
    return hashlib.sha256(api_key.encode()).hexdigest()


def reject_constant(value: str) -> None:
    raise ValueError("JSON con un número no finito.")


def parse_document(document: str) -> object:
    return json.loads(document, parse_float=Decimal, parse_constant=reject_constant)


def encode_document(value: object) -> str:
    if value is None or isinstance(value, (bool, str, int)):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, Decimal) and value.is_finite():
        return str(value)
    if isinstance(value, list):
        return "[" + ",".join(encode_document(item) for item in value) + "]"
    if isinstance(value, dict):
        return "{" + ",".join(json.dumps(key, ensure_ascii=False) + ":" + encode_document(item)
                               for key, item in value.items()) + "}"
    raise ValueError("Valor incompatible con JSON exacto.")


def clean_document(document: str, secrets: tuple[str, ...]) -> tuple[str, int]:
    count = 0
    variants = {variant for secret in secrets if secret
                for variant in (secret, quote(secret, safe=""), quote_plus(secret, safe=""))}

    def scrub(value: object) -> object:
        nonlocal count
        if isinstance(value, str):
            for secret in sorted(variants, key=len, reverse=True):
                count += value.count(secret)
                value = value.replace(secret, "[REDACTADO]")
            return value
        if isinstance(value, list):
            return [scrub(item) for item in value]
        if isinstance(value, dict):
            result = {}
            for key, item in value.items():
                cleaned_key = scrub(key)
                if cleaned_key in result:
                    raise ValueError("La redacción de credenciales produce claves ambiguas.")
                result[cleaned_key] = scrub(item)
            return result
        return value

    cleaned = scrub(parse_document(document))
    return (encode_document(cleaned) if count else document), count
