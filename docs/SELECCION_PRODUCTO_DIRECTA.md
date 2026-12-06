# Selección directa de productos — 1 de noviembre de 2026

Esta especificación sustituye la ficha previa con `Comprar ahora` descrita en
`BOTONES_FICHA_PRODUCTO.md`.

## Recorrido público

1. Pulsar un producto del catálogo general o de una categoría abre directamente
   una sola ficha del flujo de cantidad. Se utiliza el mismo flujo privado de los
   avisos de restock, sin pasar por una ficha intermedia.
2. La ficha contiene nombre original, precio de venta JV Supply, stock verificado,
   vendidos cuando existe el dato y descripción original íntegra. Tras la descripción
   muestra directamente `Introduce la cantidad que deseas comprar (1–N):`, sin
   instrucciones de navegación en ningún idioma. Su teclado retira el teclado
   de respuesta anterior y no introduce botones de compra o navegación.
3. Escribir una cantidad válida envía un mensaje nuevo de texto plano:

   ```text
   Selecciona el método de pago.
   Total: $X.XX USD
   ```

   Tiene dos botones sin emojis, uno por fila: `Binance Pay` y `USDT (BEP20)`.
4. `/tienda` regresa al listado de origen de la consulta activa, con categoría,
   filtro y página, y descarta la consulta. Desde avisos sin listado de origen o
   cuando la consulta ya caducó, abre el catálogo general de disponibles.

Se conservan los límites ya aplicados por Telegram: si la descripción no cabe en
un mensaje, el flujo existente envía **un único documento con la descripción
original íntegra**, con los datos y la solicitud de cantidad en el pie cuando
caben. No divide ni recorta el original y no envía una segunda ficha. El caso
extremo de nombre/stock muy extensos conserva también los datos completos en el
documento y usa el aviso de límite existente.

## Implementación y compatibilidad

- `jv_supply/bot.py`: las selecciones `shop:p`, `catalog:show`, `catalog:item` y
  `notice:show` entran en `_begin_purchase`. Los alias sin página de catálogo se
  normalizan al contexto de aviso, evitando fichas duplicadas por el mismo clic.
  `/tienda` obtiene el origen antes de limpiar el estado efímero.
- `jv_supply/purchase_conversation.py`: solicitud final sin emoji e indicación de
  regreso por comando.
- `jv_supply/payment_ui.py`: selector de pago limitado a las dos líneas solicitadas.
- `jv_supply/i18n.py`: traducciones de los textos nuevos.

Los renderizadores internos de las fichas antiguas y sus callbacks de detalles
permanecen por compatibilidad. El manejador intercepta la selección pública antes
de enviarlos, por lo que no muestra su botón intermedio `Comprar ahora`.

La validación existente de stock/cantidad, recotización del precio, identidad de
proveedor/producto, usuario/chat/mensaje, token, caducidad de diez minutos y
prevención de entradas repetidas se mantiene. Los métodos terminan en demostración
sin pago; se conserva el registro local existente de intentos sin pagar. No se
habilitan cobros, compras, entregas ni recargas reales.

No se modificaron configuración, proveedores, margen del 30 %, inventario, restock,
billetera, esquema SQLite ni archivos de datos de producción. No se detuvo ni se
reinició el bot y no se enviaron notificaciones.

## Pruebas y resultado real

`tests/test_direct_product_selection.py` añade cuatro métodos con proveedores y
Telegram simulados y SQLite temporal:

- Un clic desde catálogo, categorías o avisos produce una ficha completa y permite
  escribir `1` directamente; comprueba el texto exacto y las filas del selector.
  Cubre ambos proveedores e idiomas.
- `/tienda` recupera categoría/filtro/página aunque otra vista haya cambiado las
  preferencias guardadas, y elimina el estado de cantidad.
- Repetir la selección en el mismo mensaje no duplica la ficha ni reinicia una
  cantidad que ya llegó a métodos de pago.
- Los alias de aviso comparten una sola ficha y tienen un regreso seguro.

Se ajustaron únicamente las expectativas y recorridos afectados de las pruebas
existentes. Se mantienen los controles anteriores de seguridad, stock, precio,
descripción íntegra y ausencia de operaciones reales. Total: **811 métodos
definidos**, de los cuales cuatro son nuevos.

Se intentaron las pruebas focalizadas con:

```powershell
.\.venv\Scripts\python.exe -m unittest tests.test_direct_product_selection tests.test_purchase_conversation tests.test_payment_ui tests.test_store_navigation tests.test_native_commands tests.test_restock_integration tests.test_restock_presentation tests.test_quoted_products_preview tests.test_compact_catalog tests.test_product_card_buttons -v
```

La suite completa se intentó con:

```powershell
& .\scripts\Validar-JVSupply.ps1
```

**Ninguna prueba Python pudo ejecutarse en esta sesión.** Ambos intentos quedaron
bloqueados al iniciar el Python base de `.venv`:
`Python313/python.exe: Acceso denegado`, código **103**. El validador completo
informó fallo y salió con código **1**.

Registros: `.runtime/seleccion_directa_focalizadas.log` y
`.runtime/ultima_prueba.log`. El validador archivó el registro anterior.

El control auxiliar de cadenas y delimitadores terminó correctamente para los
14 archivos Python modificados/nuevos. No ejecuta Python, no valida el
comportamiento y no equivale a una suite aprobada. El registro histórico de 807
pruebas en `OK` es anterior a estos cambios y no los valida.

### Ajuste visual posterior: ficha sin instrucciones de navegación

Se eliminó la indicación del comando de las fichas, incluidos los pies y adjuntos
de los casos extensos, y su traducción inglesa. `/tienda` conserva su funcionamiento.
Las pruebas ahora exigen que la descripción vaya seguida directamente de la
solicitud de cantidad en ambos idiomas y que los casos extensos no añadan el comando.

Se intentó `python -m unittest tests.test_direct_product_selection tests.test_purchase_conversation -q`
con el intérprete de `.venv`. No pudo iniciarse Python: **Acceso denegado, código 103**.
Registro: `.runtime/ficha_sin_navegacion_pruebas.log`. El control auxiliar de cadenas
y delimitadores de los cuatro archivos Python modificados terminó correctamente;
no equivale a pruebas ejecutadas. No se detuvo ni se reinició el bot.
