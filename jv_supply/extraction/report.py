"""Cobertura basada en evidencia, separada de hipótesis comerciales."""

from collections import Counter, defaultdict
from datetime import UTC, datetime
from decimal import Decimal

from .documents import encode_document, parse_document
from .storage import ExtractionStore


def coverage_report(store: ExtractionStore, snapshot_id: str, cached: bool = False) -> str:
    snapshot = store.snapshot(snapshot_id)
    payload = parse_document(snapshot["document"])
    products = payload["products"]
    fields = Counter(key for product in products if isinstance(product, dict) for key in product)
    structure = defaultdict(Counter)

    def observe(value: object, path: str) -> None:
        kind = "number" if isinstance(value, (int, Decimal)) and not isinstance(value, bool) else type(value).__name__
        structure[path][kind] += 1
        if isinstance(value, dict):
            for key, child in value.items():
                observe(child, f"{path}.{key}")
        elif isinstance(value, list):
            for child in value:
                observe(child, path + "[]")

    observe(payload, "respuesta")
    images = store.images(snapshot_id)
    counts = Counter(image["status"] for image in images)
    timestamp = datetime.fromtimestamp(snapshot["created_at"], UTC).isoformat()
    lines = [
        "# Cobertura PiggyAi / Canboso", "",
        f"Origen de la evidencia: **{snapshot['origin']}**.",
        f"Instantánea: `{snapshot_id}`. Consulta original: {timestamp}.",
        "Resultado reutilizado desde caché; no es una nueva consulta." if cached else "Nueva instantánea de la respuesta recibida.",
        f"Registros en products: {len(products)}. No se filtran ni deduplican.",
        f"Campos de nivel superior conservados: {len(payload)}.",
        f"Nombres de campos de producto observados: {len(fields)}; se conservan también los desconocidos.",
        f"Redacciones de credenciales: {snapshot['redactions']}.",
        "", "## Archivos y significado", "",
        f"JSON: `snapshots/{snapshot_id}.json`. SQLite: `piggyai.sqlite3`.",
        "El documento es la fuente completa; las columnas son una proyección consultable.",
        "La posición es la del array, desde cero. Los importes originales permanecen en su moneda.",
        "No se aplica el recargo al archivo original; JV Supply sigue calculando su precio con sus reglas y 30% global inicial.",
        "", "## Imágenes", "",
        f"Registros con comprobación: {len(images)}. Sin comprobar: {len(products) - len(images)}.",
    ]
    lines.extend(f"- {status}: {count}" for status, count in sorted(counts.items()))
    lines.extend(["", "## Estructura observada en esta respuesta", "", "Ruta | Tipos y ocurrencias", "--- | ---"])
    for path, kinds in sorted(structure.items()):
        label = encode_document(path).replace("|", "\\|").replace("`", "'")
        lines.append(f"`{label}` | " + ", ".join(f"{kind}: {count}" for kind, count in sorted(kinds.items())))
    lines.extend([
        "", "Una imagen válida prueba asociación con product.image y acceso público, no titularidad de marca independiente.",
        "Se guardan los bytes originales y su SHA-256; no se sustituyen por portadas ni otros logos.",
        "", "## Cobertura y lagunas", "",
        "- Productos: respuesta completa del endpoint documentado, únicamente lo visible para la clave propia.",
        "- Páginas adicionales: no se siguen cursores o parámetros no documentados; no se afirma acceso a productos ocultos.",
        "- Saldo: ruta conocida, pendiente de verificar autenticación y esquema. No consultado.",
        "- Historial del proveedor: falta un endpoint y contrato documentados. No consultado.",
        "- Pedidos locales de JV Supply: no representan el historial de Canboso.",
        "- Capturas y menús originales: ninguna evidencia incorporada por este extractor.",
        "- Compras, recargas, pagos y administración del proveedor: excluidos.",
        "", "## Implementación propia reproducible", "",
        "Catálogo, fichas, navegación, consulta de disponibilidad, reglas de precios y actualización periódica son implementación propia.",
        "Promociones y requisitos se conservan como datos; no se interpreta su aplicación sin un contrato suficiente.",
        "Garantías, flujos de compra, textos y jerarquías de menús de PiggyAi no se deducen de nombres ni descripciones.",
        "Para analizar capturas se requiere evidencia proporcionada por el titular; se registrará separada de los datos API.",
    ])
    return "\n".join(lines) + "\n"
