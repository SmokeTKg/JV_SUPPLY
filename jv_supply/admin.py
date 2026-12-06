"""Puntos de entrada administrativos protegidos en el servidor."""

from .db.database import Database
from .security import require_admin
from .i18n import tr


ADMIN_SECTIONS = {
    "providers": "Gestionar proveedores",
    "pricing": "Configurar precios y márgenes",
    "users": "Consultar usuarios",
    "orders": "Revisar pedidos",
    "profits": "Consultar ganancias",
    "products": "Gestionar productos",
}


class AdminService:
    def __init__(self, database: Database, admin_ids: frozenset[int]) -> None:
        self.database = database
        self.admin_ids = admin_ids

    def overview(self, actor_id: int, language="es") -> str:
        require_admin(actor_id, self.admin_ids)
        with self.database.connect() as connection:
            users = connection.execute("SELECT COUNT(*) FROM users").fetchone()[0]
            orders = connection.execute("SELECT COUNT(*) FROM orders").fetchone()[0]
        return tr(language,"Administración JV Supply\nUsuarios: {users}\nPedidos: {orders}\nSeleccione una sección.", users=users, orders=orders)

    def section(self, actor_id: int, section: str, language="es") -> str:
        require_admin(actor_id, self.admin_ids)
        if section not in ADMIN_SECTIONS:
            raise ValueError("Sección administrativa desconocida.")
        return tr(language,ADMIN_SECTIONS[section]) + "\n\n" + tr(language,"Esta función administrativa se implementará en la siguiente fase.")
