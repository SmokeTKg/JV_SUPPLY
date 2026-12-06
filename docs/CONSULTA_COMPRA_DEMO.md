# Consulta privada de compra, sin operaciones reales

Buy Now de un aviso existente conserva su callback privado y abre la oferta exacta
por proveedor e ID original. No genera /start ni abre el listado general. Los
enlaces de canales externos conservan su comportamiento y abren también la ficha.
Consultar compra, desde una ficha del catálogo, permite iniciar el mismo recorrido
con su categoría, filtro y página originales.

La ficha conserva nombre, precio final, stock confirmado, vendidos cuando existen
y descripción original completa en una cita HTML escapada. Debajo indica:

```text
✏️ Introduce la cantidad que deseas comprar (1–N):
```

Solo se aceptan unidades enteras positivas dentro del stock numérico verificado.
Los errores permiten reintentar. Cero, stock desconocido o disponibilidad sin
verificación actual no abren la recepción de cantidades. La información se obtiene
del servicio actual del catálogo, respetando su caché y límites existentes; no se
fuerzan consultas nuevas a las APIs ni se reserva inventario.

La ficha se envía como un **mensaje nuevo**, sin botones inline ni navegación de
tienda. No modifica el anuncio original ni elimina mensajes del cliente. Utiliza
ReplyKeyboardRemove para ocultar teclados persistentes antiguos; el menú nativo
de comandos de BotFather permanece intacto. JV Supply utiliza actualmente botones
inline y no genera ReplyKeyboardMarkup en su menú.

Una cantidad válida recalcula el total con Decimal, precio final actual y moneda
de la oferta, y envía directamente un **segundo mensaje nuevo**:

```text
Selecciona el método de pago

Total: $8.00 USD
```

El importe es un ejemplo. Únicamente aparecen dos botones:

- Pagar con saldo.
- Pagar con USDT (BEP20).

Son demostraciones, sin direcciones de depósito, facturas ni interfaces de cobro.
Ambos reemplazan ese segundo mensaje por **Las compras y los pagos todavía no
están disponibles.**, retirando los botones. El flujo no consulta
ni modifica el saldo, no crea pedidos, no ejecuta pagos o entregas y no llama a
operaciones de compra de proveedores. El stock y la cotización se comprueban al
recibir la cantidad. Texto, decimales, cantidades negativas y excesivas producen
una explicación breve en un mensaje nuevo sin botones y permiten reintentar.

## Navegación y estado

La ficha inicial y el total se conservan como mensajes separados. Solo la elección
del método edita el mensaje del total. No hay pantallas intermedias de resumen,
menús repetidos, cancelación visible, filtros o detalles dentro del checkout.
Una descripción que no cabe junto a los datos y la instrucción se conserva íntegra
en un único adjunto UTF-8, sin recortes ni división en secciones. Si incluso el
límite numérico fuese demasiado extenso para el pie del adjunto, se indica que el
límite completo está en ese archivo, donde se conserva sin recortar.

Los métodos usan tokens aleatorios vinculados a usuario, chat y al mensaje del
total. Cambiar de producto invalida los tokens anteriores. Repetir Buy Now del
mismo aviso durante una consulta activa no duplica la ficha. No se reenvía un
mensaje automáticamente ante un timeout: la consulta queda descartada o cerrada.
Los callbacks antiguos de cantidad, resumen y pago abren la entrada limpia.
El callback normal notice:show sigue siendo una visualización de producto, sin
iniciar un checkout. La navegación de tienda continúa independiente.

Salir a otra pantalla o usar los comandos nativos descarta la consulta, sin borrar
las preferencias de categoría, filtro y página. Las fichas normales conservan sus
regresos y detalles habituales. Se mantiene la cancelación segura de callbacks
antiguos, pero no se genera ningún botón de cancelar dentro del checkout nuevo.

Los estados existen solamente en memoria, duran diez minutos y se eliminan al
acceder de nuevo después de caducar. Hay un máximo de 2048 consultas en memoria;
reiniciar el proceso las descarta. No hay migraciones, tablas nuevas, tareas
programadas ni cambios de configuración. Las preferencias existentes siguen en
SQLite. El monitor, destinatarios, eventos y cola de restock permanecen intactos.

El receptor de texto solo procesa mensajes privados de la consulta activa.
Ignora comandos, mensajes editados, reenviados, enviados mediante otro bot,
respuestas a otros mensajes y cantidades ya procesadas. Otros usuarios y chats
no pueden reutilizar sus tokens.

## Pruebas y validación desde PowerShell

Se conservan los **679 métodos anteriores** y se añaden **12 regresiones**, para
un total definido de **691**. Se adaptan las expectativas antiguas de edición,
pantallas intermedias y navegación del checkout, conservando los controles de
inventario, proveedores, contenido completo, permisos, idiomas y ausencia de pagos.

Se intentaron las pruebas específicas y la suite completa en el entorno de
desarrollo. Python devolvió Acceso denegado antes de ejecutar las pruebas. No se
afirma que hayan pasado. El control léxico de cadenas y delimitadores es una
comprobación estática; no sustituye la ejecución de Python.

```powershell
& .\.venv\Scripts\python.exe -m unittest tests.test_purchase_conversation tests.test_quoted_products_preview tests.test_restock_presentation tests.test_restock_integration tests.test_store_navigation tests.test_public_catalog_ui tests.test_notifications_ui -v
& .\.venv\Scripts\python.exe -m unittest discover -s tests -q
if ($LASTEXITCODE -ne 0) { throw 'No iniciar el bot: hay pruebas pendientes o fallidas.' }
```

Después de validar y arrancar el bot desde tu terminal:

1. Abre Buy Now de un aviso real ya recibido, o Tienda → producto disponible →
   Consultar compra. No hace falta publicar un aviso ni provocar una reposición.
2. Comprueba la descripción original y la instrucción de cantidad.
3. Prueba texto, -1, 1.5 y una cantidad superior a N: debe explicar el error y
   permitir reintentar. Después introduce 1.
4. Comprueba que llega un segundo mensaje con el total correcto y exactamente los
   dos botones Pagar con saldo y Pagar con USDT (BEP20).
5. Elige cualquiera: debe mostrar Las compras y los pagos todavía no están
   disponibles., sin cargos ni pedidos y sin otro teclado.
6. Ejecuta /tienda o /cuenta para salir del flujo y comprobar que los menús normales
   siguen funcionando. Una cantidad escrita fuera de la consulta debe ignorarse.

No es necesario modificar .env ni activar compras o pagos. No se inició el bot,
no se enviaron avisos reales y no se abrió SQLite de producción durante esta tarea.
