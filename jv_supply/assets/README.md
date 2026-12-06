# Logos oficiales autorizados

`official_logos.json` registra correspondencias exactas, no búsquedas por nombres
ni imágenes generadas. Comienza vacío: aún no se han revisado fuentes y permisos
de nuevos logos para los productos sin imagen.

Guarda el archivo aprobado dentro de `logos/` y añade una entrada con:

- `provider_id`: `canboso`.
- `product_id`: identificador original exacto.
- `brand`: marca comprobada para ese producto.
- `path`: ruta relativa dentro de `logos/`.
- `sha256`: hash SHA-256 del archivo autorizado.
- `source_url`: página HTTPS oficial que acredita procedencia y autorización.
- `verified`: `true` únicamente tras revisar marca, producto y permiso de uso.

No añadas entradas provisionales como verificadas. Dos productos pueden compartir
un logo solo con asociaciones revisadas para ambos IDs. Las entradas duplicadas o
incompletas se rechazan; una URL válida no demuestra la titularidad. No se leen
archivos fuera de `logos/` ni se descargan marcas automáticamente.

Los originales de `data/extraction/images/` no se copian ni modifican. Se leen
mediante instantánea → posición → productId → evidencia → SHA-256 y se priorizan
frente a cualquier logo alternativo.
