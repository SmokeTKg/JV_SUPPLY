"""Instantáneas y proyecciones sin alterar la base de datos comercial."""

import os
import sqlite3
import uuid
from contextlib import contextmanager
from pathlib import Path

from ..providers.canboso import PRODUCTS_URL
from .documents import clean_document, encode_document, parse_document


def scalar(value: object) -> str | None:
    return str(value) if value is not None and not isinstance(value, (dict, list, bool)) else None


class ExtractionStore:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.path = root / "piggyai.sqlite3"

    @contextmanager
    def connect(self, *, read_only: bool = False):
        connection = sqlite3.connect(self.path.resolve().as_uri() + "?mode=ro", uri=True, timeout=5) if read_only else sqlite3.connect(self.path, timeout=5)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys=ON")
        try:
            with connection:
                yield connection
        finally:
            connection.close()

    def initialize(self) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        with self.connect() as connection:
            version = connection.execute("PRAGMA user_version").fetchone()[0]
            if version > 1:
                raise ValueError("Versión del archivo de extracción no compatible.")
            if version == 0:
                schema = Path(__file__).with_name("schema.sql").read_text(encoding="utf-8")
                connection.executescript("BEGIN IMMEDIATE;\n" + schema + "\nPRAGMA user_version=1; COMMIT;")

    def claim(self, scope: str, now: float) -> tuple[bool, str | None, float]:
        with self.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute("SELECT * FROM sync_state WHERE scope=?", (scope,)).fetchone()
            global_row = connection.execute("SELECT next_request_at FROM sync_state WHERE scope='global_requests'").fetchone()
            deadline = max(row["next_request_at"] if row else 0, global_row[0] if global_row else 0)
            if deadline > now:
                return False, row["snapshot_id"] if row else None, deadline - now
            for identity in (scope, "global_requests"):
                connection.execute(
                    "INSERT INTO sync_state(scope,next_request_at) VALUES(?,?) "
                    "ON CONFLICT(scope) DO UPDATE SET next_request_at=excluded.next_request_at", (identity, now + 60),
                )
            return True, row["snapshot_id"] if row else None, 60

    def defer(self, scope: str, deadline: float) -> None:
        with self.connect() as connection:
            connection.execute("UPDATE sync_state SET next_request_at=MAX(next_request_at,?) WHERE scope IN (?, 'global_requests')", (deadline, scope))

    def save(self, scope: str, document: str, now: float, *, secrets: tuple[str, ...], origin: str = "api") -> str:
        document, redactions = clean_document(document, secrets)
        payload = parse_document(document)
        if not isinstance(payload, dict) or payload.get("success") is not True or not isinstance(payload.get("products"), list):
            raise ValueError("La respuesta no contiene un catálogo válido.")
        snapshot_id = uuid.uuid4().hex
        with self.connect() as connection:
            connection.execute(
                "INSERT INTO snapshots(id,scope,created_at,origin,endpoint,document,redactions) VALUES(?,?,?,?,?,?,?)",
                (snapshot_id, scope, now, origin, PRODUCTS_URL, document, redactions),
            )
            for position, raw in enumerate(payload["products"]):
                product = raw if isinstance(raw, dict) else {}
                price = product.get("price") if isinstance(product.get("price"), dict) else {}
                availability = product.get("availability") if isinstance(product.get("availability"), dict) else {}
                values = [scalar(product.get(key)) for key in ("productId", "name", "description", "productType")]
                connection.execute(
                    "INSERT INTO extracted_products VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (snapshot_id, position, *values, scalar(price.get("amount")), scalar(price.get("currency")),
                     scalar(availability.get("available")), scalar(product.get("image")),
                     encode_document(product.get("promotions")), encode_document(product.get("purchaseRequirements")), encode_document(raw)),
                )
            connection.execute("UPDATE sync_state SET snapshot_id=? WHERE scope=?", (snapshot_id, scope))
        self.export(snapshot_id)
        return snapshot_id

    def snapshot(self, snapshot_id: str) -> dict:
        with self.connect() as connection:
            row = connection.execute("SELECT * FROM snapshots WHERE id=?", (snapshot_id,)).fetchone()
        if row is None:
            raise ValueError("Instantánea no encontrada.")
        return dict(row)

    def latest(self, scope: str) -> dict | None:
        with self.connect(read_only=True) as connection:
            row = connection.execute("SELECT * FROM snapshots WHERE scope=? ORDER BY created_at DESC, rowid DESC LIMIT 1", (scope,)).fetchone()
        return dict(row) if row else None

    def export(self, snapshot_id: str) -> None:
        row = self.snapshot(snapshot_id)
        directory = self.root / "snapshots"
        directory.mkdir(exist_ok=True)
        path = directory / f"{snapshot_id}.json"
        temporary = path.with_suffix(".part")
        with temporary.open("w", encoding="utf-8", newline="\n") as stream:
            stream.write(row["document"])
            stream.flush()
            os.fsync(stream.fileno())
        temporary.replace(path)
        with self.connect() as connection:
            connection.execute("UPDATE snapshots SET exported=1 WHERE id=?", (snapshot_id,))

    def repair_exports(self) -> None:
        with self.connect() as connection:
            pending = connection.execute("SELECT id FROM snapshots WHERE exported=0").fetchall()
        for row in pending:
            self.export(row["id"])

    def images(self, snapshot_id: str) -> list[dict]:
        with self.connect() as connection:
            return [dict(row) for row in connection.execute("SELECT * FROM image_evidence WHERE snapshot_id=? ORDER BY position", (snapshot_id,))]

    def cached_image(self, url: str, now: float) -> dict | None:
        with self.connect() as connection:
            row = connection.execute(
                "SELECT * FROM image_evidence WHERE source_url=? AND "
                "((status='imagen_publica_del_proveedor' AND checked_at>?) OR "
                "(status='no_disponible_o_no_decodificable' AND checked_at>?)) "
                "ORDER BY checked_at DESC LIMIT 1", (url, now - 3600, now - 120),
            ).fetchone()
        return dict(row) if row else None

    def save_image(self, snapshot_id: str, position: int, status: str, url: str | None,
                   digest: str | None, path: str | None, now: float) -> None:
        with self.connect() as connection:
            connection.execute("INSERT OR REPLACE INTO image_evidence VALUES(?,?,?,?,?,?,?)",
                               (snapshot_id, position, status, url, digest, path, now))
