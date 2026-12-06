# Limpieza pública, filtros, navegación y estilos

Esta intervención cambia presentación y navegación. El motor de restock, su
frecuencia, destinatarios, cola, detección, reintentos y prevención de duplicados
se conservan. No se inició el bot, no se publicaron avisos ni se realizaron compras,
pagos o recargas. No se modificaron `.env`, las dependencias ni SQLite.

## Problemas encontrados

- El render añadía el proveedor tanto al botón como a fichas y detalles. También
  añadía títulos y contadores de inventario y secciones, mezclados con la descripción.
- Los filtros ya seleccionaban por stock verificado, pero no mostraban la opción
  activa. La reconstrucción de botones descartaba propiedades visuales del original.
- La apertura del aviso utilizaba la misma ficha genérica que el catálogo; su
  regreso siempre apuntaba al listado clásico, sin conservar el origen del aviso.
- Las versiones anteriores de las pruebas validaban encabezados que ahora se han
  retirado por petición del propietario. Se actualizan esas expectativas sin quitar
  los controles de datos, orden, precio, paginación y permisos.

## Pantallas públicas

El catálogo muestra solamente:

```text
JV Supply | Productos

Selecciona un producto para ver sus detalles.
```

El contador dinámico se mantiene en botones inferiores, como `2/27`. Las categorías
no muestran recuentos de ofertas. La ficha comienza por el nombre original completo,
seguido de precio de JV Supply, stock verificado, ventas fiables si existen y estado.
Un stock desconocido o no verificado muestra Por confirmar y no recibe color de
disponible o agotado. Las ventas se muestran cuando la respuesta es verificada,
incluido cero; sus datos históricos permanecen intactos internamente.

Se retiran del render público nombres de proveedores añadidos, índices de producto,
totales internos, información de caché y encabezados Descripción del proveedor o
Detalle 1 de 1. Los detalles muestran `nombre + dos saltos + descripción original`.
Una descripción larga conserva todos los caracteres y añade navegación de secciones
y contador únicamente en el teclado. No se añaden fotos ni logos.

**No se borran palabras dentro de los datos comerciales originales.** Si una
descripción contiene nombres, enlaces, condiciones o instrucciones que mencionan
a un proveedor, ese contenido sigue intacto. La limpieza se realiza al construir
la interfaz, no sustituyendo texto dentro de la descripción recibida.

Los IDs de proveedor y producto, claves compuestas, coste y precio final permanecen
en los modelos internos. `CatalogScreen` conserva posición, total y páginas como
metadatos internos, sin interpolarlos en la ficha pública. Así se siguen probando
las 123 fichas originales y los totales variables sin publicarlos como encabezados.

## Filtros y regreso

Todos incluye todas las ofertas. Disponibles requiere stock verificado mayor que
cero; Agotados requiere stock verificado igual a cero. Desconocidos, guardados o
sin verificación no se convierten en agotados. Cada render vuelve a seleccionar
sobre la instantánea válida del catálogo; no guarda una lista de resultados por filtro.
Se conserva la política de caché y límites de API existente, sin forzar consultas
adicionales al cambiar de filtro ni alterar la frecuencia del monitor.

El filtro activo muestra ✅, incluso si Telegram no dibuja colores. Los tres
controles siguen disponibles, también cuando no hay resultados. Cambiar de filtro
utiliza página cero y recalcula páginas para ese conjunto. Las fichas y detalles
de tienda conservan categoría, filtro y página en sus callbacks.

El botón privado de los avisos mantiene exactamente
`catalog:show:<clave-compuesta>`, sin URL ni `/start`. Al resolver esa ruta sin
página se conserva el contexto de aviso; las siguientes secciones usan rutas
`notice:show` / `notice:details`. Ofrecen Menú principal y Explorar tienda, en lugar
de un regreso automático a la vista clásica. También funciona al abrir un aviso
anterior que ya tuviera ese callback, sin editar su teclado históricamente.

Los enlaces profundos de canal permanecen iguales y abren la misma ficha contextual.
La navegación privada usa edición de texto y el manejo existente de mensajes sin
cambios. Para mensajes con fotos antiguas se conserva la alternativa existente de
ficha de texto y retirada del teclado anterior. Los productos desaparecidos ofrecen
regreso seguro; un inventario histórico no se presenta como stock actualizado.

## Colores comprobados

El paquete instalado y fijado en `pyproject.toml` es **python-telegram-bot 22.8**.
Su constructor incluye `style`, documentado desde 22.7. Se contrastó el código local
con [PTB 22.8](https://docs.python-telegram-bot.org/en/v22.8/telegram.inlinekeyboardbutton.html)
y la [Bot API oficial](https://core.telegram.org/bots/api#inlinekeyboardbutton).
No se actualizó ninguna dependencia.

| Elemento | Estilo enviado |
| --- | --- |
| Tienda / Explorar tienda / Ver producto | `success`, verde |
| Mi cuenta / Mis pedidos / Mi saldo / Idioma | `primary`, azul |
| Ver detalles | `primary`, azul |
| Producto con stock positivo verificado | `success`, verde |
| Producto agotado verificado | `danger`, rojo |
| Filtro activo Todos / Disponibles / Agotados | `primary` / `success` / `danger`, más ✅ |
| Filtros inactivos, categorías, desconocidos, volver, flechas y contadores | Normal, sin `style` |

Se emplean únicamente `primary`, `success` y `danger`, no los textos `blue`, `green`
o `red`. `buttons.py` comprueba el soporte del constructor y omite estilos cuando
no están disponibles, sin perder texto, callback o URL. También permite copiar un
teclado sin estilos. Los clientes que ignoren el color conservan texto, ✅ y rutas;
no se puede imponer desde el bot cómo dibuja cada versión de Telegram.

Al transformar callbacks se conservan estilo e iconos compatibles ya existentes.
En `restock.py` solo se cambia el constructor del botón del anuncio y su estilo;
el texto, enlaces y callback de Ver producto son idénticos a los anteriores.

## Validación y comandos

El usuario confirmó **457 pruebas aprobadas** antes de esta intervención. Se
conservan esos métodos y se agregan **18**, para **475 pruebas definidas**. Los
nuevos casos están en `tests/test_public_catalog_ui.py`: limpieza pública, contenido
original, descripciones largas, filtros repetidos/vacíos, actualización tras caducidad
normal de caché, stock desconocido, páginas, origen de categoría/clásica/aviso,
estilos y alternativa compatible, edición sin duplicados y avisos sin cambios.

Los fixtures de vistas que representan datos verificados lo indican explícitamente;
los casos desconocidos conservan `False` o `None`. Las pruebas de numeración ahora
comprueban los metadatos internos y el teclado, en vez de exigir datos internos en
el texto público. No se elimina ni desactiva ninguna prueba.

Se intentaron el grupo afectado y la suite completa. Este entorno sigue denegando
el Python base de `.venv`; **no se ejecutaron las pruebas Python aquí** y no se
afirma aprobación de las 475. Sí pasaron controles independientes: 17 componentes
protegidos sin cambios, SQL en memoria, categorías de la captura, configuración
activa y conservación de los 123 originales con su hash. El control léxico auxiliar
de cadenas y delimitadores no sustituye la compilación ni las pruebas Python.

El control de huellas compara, entre otros, cola, destinatarios, configuración,
proveedores, precios y base de datos, además de todo el código desde
`class RestockAnnouncer` hasta el final de `restock.py`. No compara datos de clientes
ni ejecuta el monitor. Su referencia se guardó antes de editar el render.

Desde PowerShell, sin iniciar el bot:

```powershell
.\.venv\Scripts\python.exe -m unittest tests.test_public_catalog_ui tests.test_product_summaries tests.test_storefront tests.test_restock_presentation tests.test_languages -v
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
.\.venv\Scripts\python.exe -m jv_supply.verify_catalog_capture
node .runtime/guard-restock-ui.cjs
```

El validador de capturas usa SQLite temporal, sin API ni anuncios. No hace falta
una migración nueva ni cambios en `.env`. El propietario realizará apagado y arranque
del único proceso habitual tras revisar los resultados de su suite.

## Archivos modificados

Nuevos: `jv_supply/buttons.py`, `jv_supply/notice_ui.py`,
`tests/test_public_catalog_ui.py` y este documento.

Render y navegación: `jv_supply/catalog_ui.py`, `store_ui.py`, `telegram_ui.py`,
`bot.py`, `i18n.py`; `restock.py` únicamente para el estilo del botón.

Pruebas adaptadas: `test_catalog.py`, `test_catalog_pages.py`, `test_catalog_cards.py`,
`test_compact_catalog.py`, `test_extraction.py`, `test_market_freshness.py`,
`test_product_names.py`, `test_product_summaries.py`, `test_multiprovider.py`,
`test_storefront.py`, `test_languages.py`, `test_restock_presentation.py`,
`test_restock_integration.py` y `test_notifications_ui.py`.

Documentación de entrada: README y `docs/TIENDA_BILINGUE.md`. Auxiliares locales:
`.runtime/guard-restock-ui.cjs` y `.runtime/restock-ui-baseline.json`, sin claves ni
contenido del archivo `.env`; solo huellas locales para detectar cambios.
