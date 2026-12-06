# Stock confirmado, productos nuevos y detalles organizados

## Diagnóstico previo y decisión de publicación

Antes de esta corrección, `RestockStore.record` registraba cualquier ID nuevo como
evento `new`, incluso con cantidad cero o desconocida. `pending` admitía un `new`
con cero y `announcement` / `RestockAnnouncer.publish` solo exigían stock positivo
para reposiciones. Por eso era posible enviar honestamente «NUEVO PRODUCTO / Stock
actual: 0». Había incluso pruebas que exigían ese comportamiento. El problema era
la política de publicación, no una conversión automática de valores nulos a cero.

**Decisión documentada antes de modificar esa política:** un producto descubierto
con stock confirmado cero permanece en el catálogo como agotado, y su evento `new`
se conserva internamente con estado `suppressed`, sin envío comercial. Cuando una
respuesta posterior verificada confirme cero → positivo, se genera el evento
`restocked` habitual, con su diferencia real. No se reactiva el `new` anterior, para
evitar dos avisos por la misma llegada de unidades. Una subida positiva posterior
continúa produciendo un evento independiente, como antes.

Si el producto nuevo tiene stock desconocido, se conserva el evento pendiente sin
publicarlo. Su primera cantidad positiva verificada permite el aviso de producto
nuevo, sin inventar unidades añadidas. Si antes confirma cero, se suprime aquel
`new`; la posterior llegada desde cero se anuncia como reposición. Una cantidad
desconocida en la primera referencia del monitor no genera retrospectivamente un
aviso al confirmarse: se conserva la regla de primera sincronización silenciosa.

La cola, los destinatarios, los intervalos, Retry-After, los identificadores y los
eventos de reposiciones positivas no se sustituyen. Se añaden barreras de publicación
para `new` sin unidades. Al procesar respuestas frescas se suprimen también los
`new` pendientes incompatibles con esta política; nunca se reenvían ni se borran
eventos ya enviados, fallidos o inciertos. Las entregas pendientes correspondientes
se concilian mediante el mecanismo de supresión existente.

## Evidencia disponible de las APIs

Se revisaron capturas locales históricas; **no son una consulta actual, no se
importan al monitor y no generan eventos ni anuncios**:

| Captura | Productos | Cero | Positivo | Nulo | Ausente/inválido |
| --- | ---: | ---: | ---: | ---: | ---: |
| Canboso `.runtime/canboso-products-live.json` | 124 | 4 | 116 | 4 | 0 |
| Bite Store páginas 1 y 2 | 147 | 31 | 116 | 0 | 0 |

Los dos nombres Elevenlab comunicados no aparecen en estas capturas. Sin su
respuesta/evento de aquel momento no se puede atribuir su stock al proveedor ni
afirmar qué devolvió exactamente para esos dos casos.

Canboso expone `availability.available` como cantidad y `availability.sold` como
ventas. En la captura, `available: null` es distinto de `available: 0`. El contrato
de Buyer API usado por el adaptador y las pruebas conserva esa diferencia.
La documentación oficial está en <https://canboso.com/api/swagger/>; la versión
indexada consultada muestra 2.1.0 y no permite confirmar aquí todos los campos
del esquema que utiliza la integración existente, basada en el contrato 2.2.0.

Bite Store expone `stock` y el booleano `inStock`; en las 147 ofertas capturadas
coinciden: cero/false o positivo/true. El OpenAPI público guardado en
`.runtime/bite-openapi-live.json` documenta `/v1/products` como inventario real y
paginado, pero deja vacío el esquema de respuesta 200: no documenta expresamente
el significado de nulos o campos ausentes. No se inventa esa garantía contractual.
Las páginas oficiales <https://reseller.bite-store.com/docs> y
<https://reseller.bite-store.com/api-docs/> no pudieron releerse con el navegador
de este entorno; se utilizaron sus copias públicas locales y la captura real.

También se intentó una lectura actual de ambos endpoints GET, sin ejecutar el
monitor: el entorno devolvió `EACCES` para los dos, sin respuesta HTTP. Por tanto,
no se afirma verificación en vivo de su inventario actual. El resumen sin claves
está en `.runtime/stock-live-review.json`. El inspector independiente no importa
el bot ni abre SQLite; puede repetirse desde PowerShell para contrastar los dos
nombres indicados, sin provocar eventos.

## Tratamiento conservado por los adaptadores

- Canboso: cero numérico → `Decimal(0)` y no disponible; positivo → cantidad y
  disponible; `availability.available` ausente o nulo → `None`. Una estructura
  `availability` inválida o una cantidad inválida rechaza el producto; no produce cero.
- Bite Store: cero numérico con `inStock=false` → agotado; positivo con
  `inStock=true` → disponible; stock nulo → cantidad desconocida, aunque exista
  booleano. Stock ausente, inválido o contradictorio rechaza la consulta completa,
  conservando la referencia anterior. No convierte ausencia en cero.
- Ambos rechazan booleanos, cadenas numéricas, negativos y valores no finitos
  como cantidades. Los decimales JSON se leen sin pérdida mediante `Decimal`.
- El catálogo considera disponible/agotado únicamente una cantidad verificada.
  Datos guardados o cantidades desconocidas muestran «Por confirmar» y quedan fuera
  de ambos filtros. Nombres, precios, moneda y recargo del 30 % no se modifican.

No se ha abierto ni modificado la base comercial, cambiado `.env`, iniciado el bot,
consultado compras o enviado anuncios. Las comprobaciones nuevas usan mocks,
capturas de solo lectura y SQLite temporal. No se requiere una migración de esquema.

## Organizador universal de detalles

`detail_sections.py` se aplica al texto de todos los productos, de ambos proveedores.
Reconoce encabezados explícitos de descripción, instrucciones/activación/instalación,
enlaces, condiciones/advertencias y garantía, en español e inglés. Utiliza una copia
interna normalizada para reconocerlos; el texto mostrado conserva exactamente sus
caracteres, orden, emojis, saltos de línea, espacios y enlaces. No traduce condiciones,
reconstruye instrucciones ni inventa garantías.

Cuando hay varias secciones, Ver detalles muestra su contenido por separado, con
botones de sección en dos columnas y ✅ para la sección actual. Los encabezados
originales se mantienen dentro del contenido. Los botones propios se traducen
localmente al idioma del cliente. Las páginas y secciones siguen usando los mismos
callbacks existentes y su contexto de catálogo, categoría o aviso privado.

Los enlaces aislados pueden formar una sección; los que pertenecen a instrucciones
o garantías permanecen junto a ese contexto. Sin límites fiables, o con encabezados
que reaparecen de manera ambigua, se conserva un bloque completo paginado. No se
intenta adivinar la intención del texto. Ningún encabezado técnico de proveedor se
añade a la pantalla.

Cada página respeta 4096 unidades UTF-16 con el nombre original completo. Un enlace
que cabe en una página pasa entero a la siguiente si cruza el límite; el contenido
total no se recorta ni reescribe. Un enlace que por sí mismo exceda el límite de
Telegram debe dividirse, conservando todos sus caracteres. Descripciones vacías
mantienen el mensaje neutral habitual, sin pestañas ni garantías inventadas.

## Pruebas y resultados

Se conservan los 475 métodos anteriores, adaptando las dos expectativas que exigían
anuncios nuevos con cero y la comprobación que exigía toda una descripción con
garantía en una sola pantalla. Se agregan **28 pruebas**, para **503 definidas**:

- `tests/test_stock_policy.py`: 15 métodos para mapeo de cero/positivo/nulo/ausente/
  inválido, coherencia de disponibilidad, nombres, precios, catálogo agotado,
  canal/chat privado, desconocido→positivo, desconocido→cero→positivo, aumentos
  consecutivos, reinicios, historial enviado, pendientes antiguos y guardas de envío.
- `tests/test_detail_sections.py`: 13 métodos para secciones bilingües de ambos
  proveedores, conservación exacta de las 123 descripciones originales, texto
  ambiguo, garantías, enlaces, Unicode, paginación, regreso contextual, edición
  desde avisos y descripción ausente.

Se intentaron el grupo afectado y la suite completa. El Python base de `.venv`
sigue bloqueado con «Acceso denegado» en este entorno: **cero pruebas Python
ejecutadas aquí**. No se afirma que las 503 hayan aprobado.

Controles independientes ejecutados: SQL de producción compilado en memoria,
supresión limitada a proveedor/cuenta/producto y únicamente novedades pendientes,
conciliación de entregas pendientes/reintentos sin tocar confirmadas, integridad de
la instantánea original, análisis de capturas y huellas de 15 componentes ajenos
al cambio. Incluyen adaptadores, precios, cola, destinatarios, configuración y
esquema. Un control léxico de Python no sustituye ejecutar Python.

El verificador anterior `guard-restock-ui.cjs` conserva la huella del motor anterior
a este cambio autorizado de política; no debe utilizarse para aprobar esta fase.
`check-stock-policy.cjs` comprueba las nuevas sentencias SQL y conserva la comparación
de los componentes que deben permanecer intactos, sin regenerar la referencia.

Desde la raíz del proyecto, en PowerShell y sin iniciar el bot:

```powershell
.\.venv\Scripts\python.exe -m unittest tests.test_stock_policy tests.test_detail_sections tests.test_restock_store tests.test_notifications tests.test_public_catalog_ui -v
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
.\.venv\Scripts\python.exe -m jv_supply.verify_catalog_capture
node .runtime/check-stock-policy.cjs
node .runtime/check-bite-capture.cjs
```

Inspección GET opcional, sin inventario SQLite ni anuncios:

```powershell
node .runtime/inspect-stock-live.cjs
```

El código tomará efecto cuando el propietario actualice y arranque su único proceso
habitual, después de comprobar la suite. No se ejecutan migraciones sobre datos
comerciales durante esta intervención ni hace falta cambiar la configuración.

## Archivos

Producción: `jv_supply/restock_store.py`, `jv_supply/restock.py` (solo barreras para
novedades sin unidades), `jv_supply/detail_sections.py` (nuevo),
`jv_supply/catalog_ui.py` y `jv_supply/i18n.py`.

Pruebas nuevas: `tests/test_stock_policy.py`, `tests/test_detail_sections.py`.
Pruebas adaptadas: `tests/test_restock_store.py`, `tests/test_notifications.py`,
`tests/test_public_catalog_ui.py`. Documentación: este archivo, README,
`docs/RESTOCK.md` y `docs/NOTIFICACIONES.md`. Inspectores/verificadores locales:
`.runtime/inspect-stock-contract.cjs`, `.runtime/inspect-stock-live.cjs`,
`.runtime/check-stock-policy.cjs` y el informe agregado `.runtime/stock-live-review.json`.
