# Navegación de tienda: categorías juntas y flechas simples

Esta etapa queda sustituida por [Tienda disponible y stock confirmado](TIENDA_STOCK_CONFIRMADO.md).
La entrada actual es el listado disponible y se elimina el filtro Todos.

Tienda y `/tienda` abren directamente todas las categorías disponibles. Se
conservan nombres, orden y clasificación, en dos columnas y con Otros en una
fila completa. Los botones usan `primary` (azul) mediante la fábrica existente;
si el SDK no admite estilos, conserva texto y callbacks sin el color. No cambia
la versión de python-telegram-bot ni se descargan imágenes.

Debajo hay una única fila con Ver todos los productos y Menú principal. No hay
flechas, contadores ni una pantalla intermedia para elegir cómo explorar.

La clasificación configurada admite 38 categorías; su panel completo tiene como
máximo 40 botones incluyendo las dos acciones finales. Los IDs y etiquetas de
categoría siguen procediendo de la clasificación configurada; cada producto se
asigna con las mismas reglas. Solo se
muestran las categorías con productos. Las pruebas verifican el conjunto máximo,
el orden, dos columnas, texto del mensaje dentro de 4096 unidades UTF-16 y
callbacks entre 1 y 64 bytes.

Referencias de compatibilidad: [InlineKeyboardButton en PTB 22.8](https://docs.python-telegram-bot.org/en/v22.8/telegram.inlinekeyboardbutton.html)
y [teclados inline y callback_data de Telegram](https://core.telegram.org/bots/api#inlinekeyboardbutton).
Los estilos conservan la alternativa de `buttons.py` ya instalada.

## Productos y regresos

Se mantienen diez productos por página, nombres y precios originales de la
presentación actual, y las reglas de stock y filtros existentes.

| Página | Botones de navegación |
| --- | --- |
| Única | Ninguno |
| Primera de varias | ➡️ |
| Intermedia | ⬅️ · ➡️ |
| Última | ⬅️ |

Las flechas comparten una sola fila. No hay contador como botón ni frases largas
de navegación. Página, total y número de páginas siguen calculándose y se
conservan como metadatos internos.

El listado general conserva Todos/Disponibles/Agotados en una fila, con ✅ en el
activo; no aparecen en las fichas ni en las categorías. Desde una categoría se
regresa a categorías; desde el catálogo general, a Tienda. Ambos listados
conservan Menú principal. Desde una ficha se vuelve al mismo listado, categoría,
filtro y página. Si el conjunto disminuye, se ajusta la página al último índice
válido de ese conjunto.

`menu:shop`, `shop:categories`, `shop:classic` y los antiguos `shop:cats:<índice>`
abren el panel completo. La preferencia histórica `_grid` no se borra ni migra;
ya no determina qué categorías se ocultan. Los callbacks antiguos de contadores,
refresh, productos y detalles siguen resolviéndose. No se generan callbacks de
relleno. Se mantiene la edición del mismo mensaje.

## Alcance y archivos

Producción modificada solamente:

- `jv_supply/store_ui.py`: panel completo, colores, acceso directo y compatibilidad de rutas.
- `jv_supply/catalog_ui.py`: la función de paginación genera únicamente flechas utilizables.

No se modifica el renderizado de fichas/detalles, precios, proveedores, claves
compuestas, stock, ventas, comandos, avisos, Buy Now, colas, detección o frecuencia
del restock. Compras, pagos y recargas siguen desactivados. No hay migraciones,
cambios de .env ni operaciones sobre la base comercial.

Se añaden **13 pruebas** en `tests/test_store_navigation.py` para el panel completo,
Otros, estilos y alternativa sin color, listados de 1/2/3/muchas páginas,
flechas, filtros, idiomas, callbacks antiguos, fichas y conservación de datos.
Se adaptaron expectativas de los mismos métodos anteriores en:

- `test_catalog_pages.py`, `test_compact_catalog.py`, `test_storefront.py`.
- `test_category_navigation.py`, `test_category_pagination.py`, `test_compact_pagination.py`.
- `test_native_commands.py`, `test_languages.py`, `test_public_catalog_ui.py`.
- `test_restock_integration.py`, `test_restock_presentation.py`.

Los nombres históricos de algunos métodos siguen mencionando paginación de
categorías o contadores: ahora comprueban su ausencia y la compatibilidad de sus
rutas anteriores. No se elimina ni desactiva ningún método de prueba.

También se actualizan README y este documento; `PAGINACION_COMPACTA.md` señala
ahora que describe la etapa anterior. La suite contiene **622 métodos
definidos**, 609 anteriores y 13 nuevos. Se intentaron el grupo afectado y la
suite completa, pero el intérprete devuelve **Acceso denegado** antes de poder
ejecutar Python. No hay resultados de pruebas Python ni comprobación visual real
en Telegram de esta versión.

Sí finalizó la revisión léxica de 93 archivos Python (no es compilación). La
comparación de 64 huellas confirmó que los componentes protegidos y el bloque
completo de renderizado de fichas/detalles permanecen idénticos. Se comprobaron
también las definiciones de los 609 métodos anteriores, sin eliminaciones.

## Validación desde PowerShell

Con el bot detenido, desde la carpeta del proyecto:

```powershell
.\.venv\Scripts\python.exe -m unittest tests.test_store_navigation tests.test_category_pagination tests.test_compact_pagination -v
if ($LASTEXITCODE -ne 0) { throw "Revisar la navegación antes de iniciar JV Supply" }

.\.venv\Scripts\python.exe -m unittest discover -s tests -v
if ($LASTEXITCODE -ne 0) { throw "No iniciar JV Supply: la suite falló" }
```

El desarrollo no inicia el bot ni publica avisos. Tras validar y arrancar
manualmente, comprobar en español e inglés: Tienda → categoría → flechas → ficha
→ detalles → regreso al mismo listado; y Tienda → Ver todos los productos →
filtros → regreso. No fabricar reposiciones ni realizar compras para probarlo.
