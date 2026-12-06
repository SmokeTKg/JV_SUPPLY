# Tienda disponible y separación estricta del stock

Tienda y `/tienda` abren el listado general de **Disponibles**, en su primera
página. El mensaje muestra título breve, página y filtro; por ejemplo:

```text
JV Supply | Productos
Página 3/13
✅ Disponibles
```

La fracción es un ejemplo: se calcula con el conjunto filtrado actual. Se mantienen
diez productos por página, en botones verticales, con nombre, precio de JV Supply
y stock confirmado. Primera página: ➡️; intermedias: ⬅️ y ➡️ juntas; última: ⬅️;
una sola página: sin flechas. No hay contador como botón.

Los filtros **✅ Disponibles** y **❌ Agotados** comparten una fila, también dentro
de categorías. El activo añade `▸`, visible incluso sin colores. Cambiar de filtro
siempre abre su primera página. No se ofrece Todos.

## Causa encontrada y selección estricta

Los filtros s/z anteriores ya comparaban stock verificado. La vía que permitía
mezclar era a (Todos), que omitía esa selección. Los callbacks antiguos de listado
y refresh lo abrían y las categorías podían recuperar ese modo guardado.

Ahora todas las entradas públicas de listado pasan por una única selección:

| Stock | Disponibles | Agotados |
| --- | --- | --- |
| Decimal finito, verificado y mayor que cero | Sí | No |
| Decimal finito, verificado e igual a cero | No | Sí |
| Nulo, ausente, inválido o sin verificación actual | No | No |

Los adaptadores existentes normalizan los números válidos a Decimal. Canboso lee
`availability.available`; Bite Store lee `stock` y valida su relación con `inStock`.
No se modifican: los números inválidos se rechazan, no se convierten en cero. Un
booleano de disponibilidad por sí solo no sustituye al stock numérico.

Las capturas guardadas contienen ceros en ambos proveedores y cuatro nulos en
Canboso. Esta inspección local no confirma stock vigente, no actualiza inventario
y no se utiliza para detectar ni publicar restock.

Los agotados y desconocidos permanecen en los datos originales del servicio y en
sus cachés. Un enlace existente a un producto desconocido conserva la ficha con
Stock por confirmar. La vista interna completa sigue resolviendo fichas y permite
las comprobaciones independientes del catálogo original.

Las rutas antiguas a se normalizan a s antes de seleccionar productos. También
`menu:products` y `catalog:list/refresh` pasan por Disponibles. No se reescribe el
stock para normalizar una ruta.

## Categorías y regresos

El listado general ofrece Categorías y Menú principal. Tienda es ese propio
listado, por lo que no se añade un regreso redundante a la misma entrada.
La cuadrícula conserva todas las categorías reales, su orden y nombres, en dos
columnas; Otros ocupa una fila completa. No se pagina.

Se incluyen las categorías con productos agotados o desconocidos. Escoger una
categoría abre siempre sus disponibles, en la primera página, aunque antes se
hubiera visitado su filtro de agotados. Ese filtro sigue accesible dentro de la
categoría, sin mezclarse con los disponibles.

El regreso de la cuadrícula conserva el último filtro y página del listado
general. El listado de categoría ofrece Volver a categorías y Menú principal.
Ficha, detalles y consulta desactivada conservan categoría, filtro y página en sus
callbacks. Si cambia el stock y el producto deja de pertenecer a esa vista, se
informa y se vuelve al mismo listado; no se cambia automáticamente de filtro.
Las páginas se ajustan al último índice válido si disminuye el conjunto.

Los antiguos `shop:cats:<índice>` abren la cuadrícula completa. `_grid` no se borra
ni migra. Permanecen intactos los callbacks privados de Buy Now y los enlaces de
canales. Solo se traducen textos propios; nombres y descripciones originales no.

## Archivos y pruebas

Producción modificada:

- `jv_supply/store_ui.py`: entrada disponible, selección estricta, dos filtros,
  encabezado y regreso contextual.
- `jv_supply/bot.py`: una línea del router antiguo cambia a por s. Registro de
  comandos, permisos y ciclo de vida permanecen iguales.
- `jv_supply/i18n.py`: página, filtros y aviso de vista sin stock confirmado.

`catalog_ui.py`, fichas, citas, proveedores, precios, recargo, inventario, ventas,
esquema SQLite, restock, destinatarios, colas, anuncios y Buy Now no cambian.
Compras, pagos y recargas siguen desactivados. No se modifica .env.

Se añaden **19 métodos** en `tests/test_strict_stock_navigation.py` para entrada,
categorías, encabezados, flechas, ambos proveedores, stock desconocido o inválido,
cambios de stock, errores de API y caché, filtros, regresos, idiomas, estilos,
límites, callbacks antiguos y conservación de datos.

Se adaptan los mismos métodos anteriores de `test_storefront.py`,
`test_public_catalog_ui.py`, `test_category_navigation.py`,
`test_compact_pagination.py`, `test_store_navigation.py`,
`test_category_pagination.py`, `test_native_commands.py`, `test_languages.py`,
`test_compact_catalog.py`, `test_description_presentation.py`,
`test_detail_sections.py`, `test_restock_integration.py` y
`test_restock_presentation.py`. También se actualizan README y la referencia de
la documentación de navegación anterior.

Se mantienen los **622 métodos anteriores**, incluidos los controles
independientes de las 123 ofertas originales y del catálogo completo. Algunos
nombres históricos mencionan Todos o la entrada anterior: sus verificaciones se
adaptan al contrato solicitado, sin eliminar ni desactivar métodos.

## Validación

Hay **641 pruebas definidas**. Se intentaron la prueba nueva y la suite completa,
pero Python devuelve **Acceso denegado** antes de arrancar. No se ejecutó ninguna
prueba Python y no se afirma que pasen.

Sí finalizaron las comprobaciones auxiliares: revisión léxica (sin compilar ni
ejecutar Python), comparación de 63 huellas protegidas y conservación de todos los
métodos anteriores. Coinciden proveedores, precios, esquemas, configuración,
catálogo base, fichas, restock y bot.py salvo la línea autorizada del router.

Desde la carpeta del proyecto, con el bot detenido:

```powershell
.\.venv\Scripts\python.exe -m unittest tests.test_strict_stock_navigation tests.test_storefront tests.test_public_catalog_ui tests.test_category_navigation tests.test_compact_pagination -v
if ($LASTEXITCODE -ne 0) { throw "Revisar stock y navegación antes de iniciar JV Supply" }

.\.venv\Scripts\python.exe -m unittest discover -s tests -v
if ($LASTEXITCODE -ne 0) { throw "No iniciar JV Supply: la suite falló" }
```

Las pruebas usan APIs/Telegram simulados y SQLite temporal. Durante el desarrollo
no se inició el bot, no se publicaron avisos y no se abrió la base comercial. La
comprobación visual real queda pendiente del propietario tras validar y arrancar
manualmente.
