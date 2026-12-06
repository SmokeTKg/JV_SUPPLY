# Fichas con cita y consulta de compra desactivada

La ficha muestra nombre original, precio de venta de JV Supply, disponibilidad,
stock y vendidos fiables. Debajo incorpora la descripción **íntegra** en una
cita nativa de Telegram (`<blockquote>`, `parse_mode="HTML"`). No se transforma,
traduce, resume ni reorganiza el contenido recibido. Se escapan `&`, `<` y `>`
solo durante el envío: al interpretar HTML se recupera el texto original,
incluidos enlaces, mayúsculas, espacios, saltos de línea y etiquetas literales.
No se añaden fotografías, logos ni encabezados del proveedor.

Las fichas habituales ya no necesitan abrir otra pantalla de detalles. Los
callbacks antiguos de Ver detalles siguen disponibles para mensajes anteriores,
con el original completo y un único botón de regreso al producto.

## Compatibilidad y límites

Telegram permite hasta 4096 unidades de texto después de interpretar entidades;
el bot comprueba conservadoramente unidades UTF-16. Si datos principales más
descripción no caben pero nombre más descripción sí, conserva Ver detalles como
alternativa necesaria. No crea páginas ni secciones.

Si tampoco cabe la descripción completa en esa pantalla, entrega el original
como `descripcion-original.txt` en UTF-8, generado en memoria, sin recortarlo ni
añadir contenido al archivo. Mantiene los datos principales en el pie del
documento y la navegación contextual. Intenta añadir el documento al mismo
mensaje mediante `edit_message_media`; si Telegram rechaza la edición, responde
una sola vez y retira los botones del mensaje anterior. Al regresar de un
documento a una pantalla de texto, Telegram requiere una respuesta de texto.

Si Telegram rechaza explícitamente el HTML, se reintenta con todo el texto plano
y los mismos botones. Un timeout no dispara un reenvío ciego. La respuesta
«Message is not modified» tampoco genera otro mensaje.

La última captura completa guardada contiene 271 ofertas. Sus descripciones
miden como máximo 1669 unidades UTF-16; una estimación conservadora de ficha más
descripción llega a 2226. No se necesita la alternativa de archivo para esas
capturas. Esta comprobación es local; no confirma datos nuevos de las APIs ni
el resultado visual en Telegram.

Referencias: [formato HTML y límites de Telegram](https://core.telegram.org/bots/api#html-style),
[InputMediaDocument en python-telegram-bot 22.8](https://docs.python-telegram-bot.org/en/v22.8/telegram.inputmediadocument.html).
Se conserva la versión instalada; no se cambian dependencias.

## Avisos y recorrido del cliente

Los avisos mantienen su cuerpo breve, sin descripción. Su único botón verde se
llama **Buy Now**, también con la interfaz en español. En privado utiliza el
mismo `catalog:show:<clave>` que ya funcionaba, sin URL ni /start. En canales
conserva el enlace profundo existente. Las claves siguen distinguiendo proveedor
e ID original.

El producto ofrece **Consultar compra** / **Purchase preview**:

1. Cantidad: selección limitada por stock verificado; no reserva unidades.
2. Resumen: cantidad, precio unitario de JV Supply y total estimado en su moneda.
3. Estado de pago: informa que no hay métodos habilitados.

Todas las etapas advierten que compras y pagos están desactivados. No hay botón
de confirmar, método operativo, pago, recarga, pedido ni entrega. El total usa
el precio unitario de venta redondeado según su moneda; conserva el motor de
precios y el recargo configurado. Cada paso vuelve a consultar la oferta mediante
el servicio de catálogo y su caché existente. Sin stock actual confirmado
suficiente, el recorrido queda bloqueado. Esta consulta visual no sustituye las
comprobaciones que necesitará un futuro sistema de compras real.

Categoría, filtro y página se conservan al regresar a ficha/listado. Desde un
aviso se conservan Menú principal y Explorar tienda. Las etiquetas de la interfaz
se traducen localmente a español/inglés; el contenido comercial permanece intacto.

## Archivos modificados

Producción:

- `jv_supply/catalog_ui.py`: ficha unificada, HTML seguro y alternativa íntegra.
- `jv_supply/catalog_delivery.py`: envío/edición con HTML, texto plano o archivo.
- `jv_supply/purchase_preview.py` (nuevo): cálculo y pantallas de consulta sin ejecución comercial.
- `jv_supply/store_ui.py`, `jv_supply/notice_ui.py`: contexto de los pasos nuevos.
- `jv_supply/bot.py`: respuesta de enlaces existentes compatible con HTML/archivo;
  resolución de productos almacenados también para los pasos de consulta.
- `jv_supply/i18n.py`: traducciones locales de los textos propios nuevos.
- `jv_supply/restock.py`: únicamente el rótulo de los dos botones del aviso pasa a Buy Now.

Pruebas nuevas: `tests/test_quoted_products_preview.py` (33 métodos). Cubren citas,
HTML malicioso como texto literal, URLs y contenido exactos, ambos proveedores y
monedas USD/VND/KWD, idioma guardado, originales de Canboso, mensajes largos, archivos
íntegros, fallback, callbacks privados y de categoría, cantidad/resumen/pago
desactivado, stock no confirmado, cambio de precio, importes fuera de rango,
protección en grupos, ausencia de duplicados y conservación de los datos.

Expectativas anteriores adaptadas a la ficha unificada y a Buy Now, sin eliminar
métodos de prueba:

- `tests/test_catalog.py`, `tests/test_catalog_cards.py`, `tests/test_catalog_pages.py`.
- `tests/test_compact_catalog.py`, `tests/test_product_summaries.py`, `tests/test_product_names.py`.
- `tests/test_description_presentation.py`, `tests/test_detail_sections.py`.
- `tests/test_public_catalog_ui.py`, `tests/test_category_navigation.py`, `tests/test_storefront.py`.
- `tests/test_multiprovider.py`, `tests/test_market_freshness.py`, `tests/test_languages.py`.
- `tests/test_restock.py`, `tests/test_restock_integration.py`, `tests/test_restock_presentation.py`.
- `tests/test_notifications.py`, `tests/test_native_commands.py`, `tests/ui_assertions.py`.

El auxiliar de pruebas distingue el HTML enviado de su contenido visible y
ejercita explícitamente callbacks de detalles antiguos. Las pruebas nuevas
recorren los botones realmente presentes en las fichas nuevas.

Documentación: este archivo y `README.md`. Auxiliares locales de comprobación:
`.runtime/check-quoted-products.cjs` y `.runtime/quoted-products-before.json`
(huellas, sin credenciales ni datos personales).

## Validación y PowerShell

Se cuentan **583 métodos de prueba definidos**, 550 anteriores más 33 nuevos.
**No se ejecutó ninguna prueba Python en este entorno**: el intérprete del venv
no puede iniciar porque su Python base devuelve «Acceso denegado». Se intentaron
la prueba nueva y la suite completa; ninguna llegó al descubrimiento de tests.

Sí se ejecutaron comprobaciones auxiliares Node, sin red ni anuncios: revisión
léxica de 90 archivos Python (no es compilación), round-trip de las descripciones
de 271 ofertas guardadas y comparación de 58 huellas protegidas. Permanecen
idénticos los adaptadores, precios, stock, categorías, esquema SQLite, .env,
dependencias, registro de comandos y ciclo de vida del monitor. Desde
`class RestockAnnouncer` hasta el final de `restock.py` no hay cambios: conserva
envío, detección, frecuencia, cola, destinatarios y persistencia. También se
ejecutaron los verificadores auxiliares existentes de capturas, SQL en memoria,
política de stock y diagnósticos. No sustituyen la suite Python.

Desde la carpeta del proyecto, con el bot detenido:

```powershell
.\.venv\Scripts\python.exe -m unittest tests.test_quoted_products_preview -v
if ($LASTEXITCODE -ne 0) { throw "Falló la validación de fichas y consulta" }

.\.venv\Scripts\python.exe -m unittest discover -s tests -v
if ($LASTEXITCODE -ne 0) { throw "No iniciar JV Supply: la suite no terminó correctamente" }
```

Las pruebas usan proveedores y Telegram simulados y SQLite temporal. No requieren
activar compras ni alterar .env. El desarrollo no inició el bot, no envió avisos
ni abrió la base de datos comercial. No necesita migraciones.

Después de que la suite pase y del arranque manual autorizado por el propietario,
comprobar en Telegram: categoría → producto con cita → cantidad → resumen → pago
desactivado → misma ficha → mismo listado. Repetir en inglés y con un aviso real
ya existente; no fabricar reposiciones para validar la interfaz. El rótulo Buy Now
se aplicará a los avisos futuros, sin reescribir los ya enviados.
