# Ficha de producto: dos botones

> Especificación anterior, sustituida por [Selección directa de productos](SELECCION_PRODUCTO_DIRECTA.md).
> El recorrido público actual abre la cantidad directamente al seleccionar el producto.

Todas las fichas normales utilizan dos filas completas, con un botón por fila:

1. `Comprar ahora`, con el estilo oficial verde `success` cuando el SDK lo admite.
2. `Volver a productos`, con estilo normal.

No se añaden emojis. En inglés aparecen `Buy now` y `Back to products`. Se reutiliza la alternativa compatible existente cuando los estilos no están disponibles.

## Comportamiento conservado

`Comprar ahora` mantiene el callback que antes utilizaba `Consultar compra`. Abre directamente el mensaje nuevo del flujo existente: nombre y datos originales, descripción íntegra en cita HTML y solicitud de cantidad escrita. Una cantidad válida lleva al total y a los dos métodos de demostración, Binance Pay y USDT (BEP20). No se crean pantallas intermedias, pagos, pedidos, acreditaciones ni entregas.

El botón de regreso conserva el callback contextual con categoría, filtro y página. Las fichas antiguas con origen en un aviso, que no tienen listado de origen, ofrecen el mismo regreso simple a la tienda sin añadir Menú principal o Explorar tienda como acciones paralelas. Esto solo afecta a su teclado de ficha: el aviso automático, su texto, el botón `Buy Now` y su callback permanecen intactos.

Las descripciones que caben en el mensaje siguen completas en su cita. Si el texto con los datos del producto supera el límite de Telegram, se conserva la descripción original completa en el adjunto ya utilizado por el proyecto, evitando que aparezca un tercer botón `Ver detalles`. Los callbacks de detalles antiguos siguen funcionando y regresan a la ficha correcta.

No se cambian nombres, precios, recargo, stock, vendidos, datos originales, APIs, esquema SQLite, monitor, eventos ni destinatarios de restock. No se modificó `.env`. No se inició el bot ni se abrió SQLite de producción durante el trabajo.

## Archivos

Producción:

- `jv_supply/catalog_ui.py`: etiquetas, filas y color de los dos botones; adjunto íntegro si la descripción no cabe.
- `jv_supply/notice_ui.py`: teclado de dos acciones en fichas antiguas abiertas desde avisos; conserva callbacks de compra y detalles.
- `jv_supply/i18n.py`: las dos traducciones nuevas.

Pruebas nuevas:

- `tests/test_product_card_buttons.py`: ocho métodos, con proveedores y Telegram simulados y SQLite temporal. Cubren estructura para ambos proveedores e idiomas, contexto de regreso, flujo hasta los métodos de demostración, stock cero/desconocido, descripción extensa, estilo y fallback, avisos intactos y callbacks antiguos.

Expectativas actualizadas por el cambio solicitado, manteniendo sus controles de contenido y navegación:

- `tests/test_catalog_cards.py`
- `tests/test_catalog_pages.py`
- `tests/test_category_navigation.py`
- `tests/test_compact_catalog.py`
- `tests/test_compact_pagination.py`
- `tests/test_description_presentation.py`
- `tests/test_detail_sections.py`
- `tests/test_native_commands.py`
- `tests/test_product_summaries.py`
- `tests/test_public_catalog_ui.py`
- `tests/test_purchase_conversation.py`
- `tests/test_quoted_products_preview.py`
- `tests/test_restock_integration.py`
- `tests/test_restock_presentation.py`
- `tests/test_storefront.py`
- `tests/test_store_navigation.py`
- `tests/test_strict_stock_navigation.py`

Los textos de regreso de la cuadrícula de categorías y de errores por productos desaparecidos se conservan: el cambio de etiquetas se limita a fichas válidas. No se eliminaron ni renombraron métodos de prueba.

## Validación

Se conservaron los 799 métodos anteriores y se añadieron ocho: **807 definidos**.

Se intentaron las pruebas nuevas y las afectadas, y después la suite completa. Ambos intentos quedaron bloqueados antes de ejecutar pruebas por **«Acceso denegado» al Python base**. No se afirma que las 807 hayan pasado. El control léxico de cadenas y delimitadores de los 21 archivos Python modificados/nuevos terminó correctamente; no sustituye a Python ni a unittest.

Para validar desde PowerShell:

```powershell
.\.venv\Scripts\python.exe -m unittest tests.test_product_card_buttons tests.test_purchase_conversation tests.test_quoted_products_preview tests.test_compact_pagination -v
if ($LASTEXITCODE -ne 0) { throw 'Revisar las fichas y el recorrido de compra antes de continuar.' }

& .\scripts\Validar-JVSupply.ps1
if ($LASTEXITCODE -ne 0) { throw 'No iniciar JV Supply: la suite completa no terminó en OK.' }
```

El validador existente conserva el log anterior y guarda el intento completo en `.runtime/ultima_prueba.log`. No inicia el bot.

Después de que el propietario valide y arranque manualmente: Tienda → categoría → producto → comprobar los dos botones → Volver a productos para confirmar página/filtro → abrir otra vez → Comprar ahora → introducir una cantidad válida → seleccionar uno de los dos métodos de demostración. El recorrido debe terminar sin pago. Repetir en inglés y con ofertas de ambos proveedores, sin generar avisos ficticios.

## Revisión al retomar el proyecto — 1 de noviembre de 2026

La implementación de los dos botones ya estaba presente. La revisión del código
confirma el enlace al flujo existente de ficha completa, cantidad escrita y métodos
de demostración, el regreso contextual `shop:l:<categoría>:<filtro>:<página>` y el
regreso seguro `menu:shop` de las fichas sin listado de origen. No fue necesario
modificar código de producción.

Se reforzó el método existente de categoría/filtro/página en
`tests/test_product_card_buttons.py`: ahora abre la ficha y pulsa su regreso a través
de `BotHandlers.callback`, después de abrir otra vista que cambia las preferencias
guardadas. Comprueba el texto y el teclado del listado original, la restauración de
categoría/filtro/página, la ausencia de consulta de compra y que no se envíen mensajes
nuevos. Cubre ambos idiomas, ambos proveedores, Todos y las dos categorías, y los
filtros de disponibles y agotados. Se mantienen **807 métodos definidos**.

Resultado real de esta sesión:

- Las pruebas focalizadas se intentaron con `.venv/Scripts/python.exe -m unittest tests.test_product_card_buttons tests.test_purchase_conversation tests.test_store_navigation tests.test_restock_integration -v`. El intérprete terminó con código **103**, antes de ejecutar pruebas: `Acceso denegado` al Python base `Python313/python.exe`. Registro: `.runtime/revision_botones_focalizadas.log`.
- La suite completa se intentó con `scripts/Validar-JVSupply.ps1`. El intérprete terminó con código **103** por el mismo motivo; el validador informó fallo y salió con código **1**. Registro: `.runtime/ultima_prueba.log`.
- El control auxiliar de cadenas y delimitadores del archivo de pruebas modificado terminó correctamente. No ejecuta Python ni valida el comportamiento.
- Se encontró el registro anterior `.runtime/ultima_prueba.log.err`, con `Ran 807 tests in 101.015s` y `OK`. Es evidencia histórica previa al refuerzo de esta sesión; no equivale a una ejecución actual.

No se reinició ni se detuvo el bot, no se enviaron avisos y no se ejecutaron
operaciones comerciales. No se modificaron `.env`, precios, margen del 30 %, stock,
proveedores, restock, billetera ni SQLite de producción. La carpeta no contiene
metadatos Git, por lo que no se dispone de un diff histórico.
