-- Caché pública por proveedor/cuenta. No establece referencias de restock.
CREATE TABLE IF NOT EXISTS provider_catalog_cache (
    provider_id TEXT NOT NULL,
    scope TEXT NOT NULL,
    verified_at REAL NOT NULL,
    products_json TEXT NOT NULL,
    PRIMARY KEY(provider_id,scope)
);
