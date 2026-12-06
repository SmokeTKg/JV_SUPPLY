# Fase 4: avisos privados automáticos de JV Supply

Estado actual de la ampliación: [Canboso y Bite Store](INTEGRACION_PROVEEDORES.md).
El contrato de Bite Store se verificó con documentación oficial y capturas completas;
ambos proveedores reutilizan la cola persistente y sus referencias independientes.

La detección, los eventos y la cola persistente del motor existente se reutilizan.
Al recibir `/start` en privado se registra el `chat_id` del cliente en SQLite.
Información y `/ayuda` explican los avisos de reposiciones y productos nuevos. No hay botón
Notificaciones, pantallas de suscripción ni preferencias de productos. El canal
es opcional. Los chats antiguos con evidencia de interacción privada se recuperan
mediante la migración a esquema 5, sin otro `/start`. Compras, recargas y pagos
siguen desactivados.

**Estado actual: `RESTOCK_ENABLED=true` y `RESTOCK_PRIVATE_ENABLED=true`.** Se
conserva esa configuración. La [verificación del monitor](DIAGNOSTICO_RESTOCK.md)
observa el proceso existente sin generar eventos ni iniciar otro polling.

## Comportamiento del cliente

- `/start`: registra el chat privado y muestra únicamente la bienvenida original.
- `/ayuda` o `/help`: explica los avisos automáticos y sus comandos, también disponibles en Información.
- `/silenciar`: detiene los avisos y cancela sus entregas pendientes o reintentables.
- `/reanudar`: restablece los avisos para eventos futuros.

Repetir `/start`, incluso desde el enlace de un producto o después de reiniciar,
no deshace `/silenciar` ni desbloquea automáticamente un destinatario. Después de
un bloqueo hay que desbloquear el bot y enviar `/reanudar`. Una solicitud que ya
está en curso en Telegram no puede retirarse.

Los grupos y canales no crean destinatarios privados. Tampoco basta con estar en
la tabla `users` después de la migración, consultar ayuda o pulsar botones antiguos.
`/reanudar` requiere un chat registrado por `/start` o por la migración histórica;
en otro caso indica que primero se inicie el bot.
Los comandos actúan sobre el usuario del chat, sin aceptar destinatarios ajenos.
Los callbacks antiguos de notificaciones solo muestran cómo usar los comandos y
volver al menú; no activan alertas ni abren selectores.

La bienvenida conserva su texto original y los siete botones actuales, sin párrafos
adicionales sobre avisos ni su estado. Si `/start` es un enlace a un producto,
abre únicamente la ficha existente, sin un mensaje informativo previo. La explicación
de avisos está en Información y Ayuda; no se altera el registro ni el silencio elegido.

## Configuración

Los valores predeterminados de `.env.example` conservan los envíos apagados:

```dotenv
RESTOCK_ENABLED=false
RESTOCK_PRIVATE_ENABLED=false
RESTOCK_CHANNEL_ENABLED=false
RESTOCK_CHANNEL_ID=
RESTOCK_INTERVAL_SECONDS=60
```

| Variable | Función |
| --- | --- |
| `RESTOCK_ENABLED` | Habilita detección y distribución; requiere `CANBOSO_API_KEY`. |
| `RESTOCK_PRIVATE_ENABLED` | Habilita envíos a chats privados registrados y no silenciados/bloqueados. |
| `RESTOCK_CHANNEL_ENABLED` | Habilita adicionalmente los envíos al canal; es independiente. |
| `RESTOCK_CHANNEL_ID` | ID negativo o `@nombre_publico`; obligatorio solo si se habilita el canal. |
| `RESTOCK_INTERVAL_SECONDS` | Intervalo inicial y mínimo: 60 segundos. |
| `ADMIN_IDS` | Administradores autorizados para los comandos privados de estado. |

La instalación actual, activada por el propietario, utiliza:

```dotenv
RESTOCK_ENABLED=true
RESTOCK_PRIVATE_ENABLED=true
RESTOCK_CHANNEL_ENABLED=false
RESTOCK_CHANNEL_ID=
RESTOCK_INTERVAL_SECONDS=60
```

Reiniciar el mismo proceso existente; no lanzar un segundo polling. Los clientes
se registran al enviar `/start` a `@JVSupplyBot`, sin activar alertas manualmente.
Los antiguos recuperados con evidencia privada no necesitan volver a enviarlo.
El canal no es necesario. Para añadirlo después, configurar su ID, dar al bot
permisos de publicación en él y activar además `RESTOCK_CHANNEL_ENABLED`.
Las variables del entorno del proceso prevalecen sobre `.env`.

Con la detección desactivada no se inicia el trabajo de restock ni se envía su
cola. La detección con ambos destinos desactivados registra inventario y eventos
sin difundirlos retroactivamente al habilitar un destino. Las entregas ya encoladas
antes de pausar un destino se conservan y requieren otra verificación para enviarse.
El registro de `/start` y los comandos funcionan aunque el envío esté pausado.

## Detección y contenido

Se consulta el endpoint de productos de Canboso mediante el proveedor existente,
compartiendo el límite de peticiones con el catálogo y respetando HTTP 429 y
`Retry-After`. Solo una respuesta exitosa y verificada actualiza el inventario y
permite publicar. Una caché, una instantánea histórica o una consulta fallida nunca
sirven para vaciar la cola.

La primera sincronización fija la referencia sin anunciar los 123 productos.
Después, cada aumento respecto al último stock verificado genera un evento nuevo,
identificado por proveedor, ámbito de cuenta, `productId` original y revisión.
Las unidades añadidas son la diferencia decimal exacta de ambos stocks. Las
bajadas y agotamientos actualizan la referencia sin inventar reposiciones.

Cada incremento usa este formato individual (las cantidades son ejemplos):

```text
JV SUPPLY | RESTOCK

Nombre original del producto

➕ Añadidas: 30
Stock actual: 35
Precio: $8.00 USD
```

Cada identificador nuevo después de la referencia inicial genera:

```text
JV SUPPLY | NUEVO PRODUCTO

Nombre original del producto

Stock actual: 35
Precio: $8.00 USD
```

Un producto nuevo no tiene cantidad anterior: su aviso no incluye Añadidas. Si su
stock actual es desconocido espera confirmación; un cero verificado permanece
en el catálogo como agotado y su novedad se registra sin publicarse. Cuando llegue
stock positivo desde cero, se envía RESTOCK sin duplicar la novedad anterior.
La [política detallada y su diagnóstico](STOCK_Y_DETALLES.md) documentan el cambio.
Un incremento posterior genera su propio aviso RESTOCK. Si un producto
falta en la respuesta, su aviso espera; una reposición pendiente se suprime cuando
se verifica que el producto está agotado.

Se conserva exactamente el nombre recibido, incluidos emojis, mayúsculas,
minúsculas y símbolos. El precio utiliza las reglas actuales de JV Supply, con
recargo global configurado del 30 %, sin alterar el costo ni convertir monedas.
En privado, cada aviso incluye `Ver producto` con callback al producto, sin generar
`/start`. En canales conserva el enlace:

```text
https://t.me/JVSupplyBot?start=restock_<clave-de-producto>
```

Abre la ficha, sin iniciar compras. Los 123 productos mantienen orden, páginas de
diez, fichas breves y detalles. Los nuevos pueden abrir su ficha desde el inventario
verificado guardado, sin insertarse ni reordenar la lista original. Se mantienen
las imágenes originales del catálogo. Para restock se exige además revisión de
contenido por proveedor, ID, URL y hash; sin ella se publica texto. Véase la
[corrección de imágenes y botones](CORRECCION_AVISOS_RESTOCK.md).

## Cola, bloqueos y reintentos

La audiencia de cada evento se fija una sola vez. La restricción única
`(event_id, recipient_kind, recipient_id)` evita entregas duplicadas al reiniciar.
Los chats que empiezan o reanudan después del evento no reciben ese evento antiguo.
Antes de reclamar una entrega se vuelven a comprobar el registro, el silencio y
los bloqueos en una transacción SQLite. No se reabren entregas canceladas.

Se conserva la cola existente: máximo diez intentos por consulta, separados al
menos tres segundos globalmente y un minuto por chat privado. La ventana de envío
es de 60 segundos desde la respuesta verificada; lo restante espera otra consulta.
Estas pausas y el `Retry-After` se guardan para sobrevivir a reinicios.

- Un 429 de Telegram pausa la cola según `Retry-After` y permite reintento seguro.
- Una conexión fallida antes de enviar permite reintentar después de verificar stock.
- `Forbidden` en privado desactiva ese chat y cancela lo pendiente para él.
- Un timeout ambiguo o reinicio durante el envío queda sin confirmar y no se
  reenvía automáticamente: Telegram no proporciona claves de idempotencia para
  `sendMessage`. Así se evitan reenvíos a ciegas; puede requerir revisión manual.
- Un rechazo permanente queda fallido, sin bucle de reintentos.

Una entrega solo se marca `sent` después de recibir el ID del mensaje de Telegram.
El evento global solo consta enviado cuando se confirmaron todas sus entregas.
Los mensajes de error y las estadísticas no exponen credenciales ni clientes.

## Persistencia y administración

La migración a esquema **4** añadió `operational_chats`, conservando todas las tablas
y datos anteriores. Las tablas históricas de preferencias se conservan por
compatibilidad con las claves foráneas, pero no deciden la audiencia ni filtran
productos. Un silencio o bloqueo antiguo explícito se respeta al volver a iniciar.

El esquema **5** recupera los registros anteriores: en las versiones 1-4 de JV
Supply, la única escritura de `users` desde Telegram estaba protegida por chat
privado. Se valida el rango documentado de ID y la evidencia temporal, respetando
silencios y bloqueos. Los registros operativos existentes se conservan íntegros.
El informe `recipient_backfill_runs` solo contiene totales. Esta migración es única;
las futuras altas continúan usando `/start`. No se reactivan entregas históricas.

La migración local ya se aplicó con respaldo: **1 chat elegible, ya registrado;
0 altas nuevas y 0 imposibles de migrar**. En el momento de esa migración RESTOCK
estaba apagado y no hubo publicaciones. Consulta [criterios y pruebas](DESTINATARIOS_ANTIGUOS.md).

`/restock_status` y `/notifications_status` solo responden en privado a `ADMIN_IDS`.
Muestran activación, última sincronización verificada, eventos, entregas enviadas,
pendientes o sin confirmar y chats activos, sin listar información de clientes.

## Archivos modificados en esta corrección

- `jv_supply/bot.py`, `jv_supply/telegram_ui.py`: registro desde `/start`, aviso,
  comandos y retirada del menú antiguo.
- `jv_supply/notifications_store.py`: destinatarios automáticos y control persistente.
- `jv_supply/notifications_ui.py`: módulo retirado, sin pantallas ni acciones.
- `jv_supply/restock.py`, `jv_supply/restock_store.py`: avisos de productos nuevos.
- `jv_supply/db/database.py`, `jv_supply/db/operational_chats.sql`,
  `jv_supply/db/legacy_recipients.sql`: migraciones hasta versión 5.
- `tests/test_notifications.py`, `tests/test_notifications_ui.py`, `tests/test_bot.py`,
  `tests/test_database.py`, `tests/test_restock.py`, `tests/test_restock_store.py`,
  `tests/test_legacy_recipients.py`.
- `README.md`, `docs/RESTOCK.md`, `docs/NOTIFICACIONES.md`.
- `.runtime/check-operational-restock.cjs`, `.runtime/check-legacy-recipients.cjs`:
  comprobaciones locales adicionales.

La integración de Canboso, el catálogo, sus datos originales, precios y reglas de
compra no se modificaron. `.env.example` conserva valores predeterminados apagados;
la instalación activa mantiene detección y privados en `true`. La verificación
actual no modifica `.env` ni imprime sus valores sensibles.

## Validación de esta sesión

Hay **393 pruebas Python definidas** en la ampliación actual, incluidas 13 para recuperar destinatarios
antiguos y 16 adicionales de arranque y diagnóstico. El propietario confirmó que
las 327 anteriores pasaron en su terminal. Desde este entorno no se pudo ejecutar
la suite ampliada por acceso denegado al intérprete. Se adaptaron
las pruebas de la interfaz retirada al nuevo contrato, conservando la cobertura
de cola, permisos, reinicios y la regresión de liberación de SQLite en Windows.
Se añadieron pruebas de registro automático, mensajes privados sin canal,
productos nuevos, reposiciones sucesivas, monedas, silencio/reanudación y migración.

Se intentó ejecutar la suite Python, pero `.venv` no puede acceder a su intérprete
base en Windows: **Acceso denegado**. No llegó a iniciarse ninguna prueba Python
y no se afirma que hayan pasado.

Sí se ejecutaron estas comprobaciones independientes con Node y SQLite:

```powershell
node .runtime/check-operational-restock.cjs
node .runtime/check-legacy-recipients.cjs
node .runtime/verify-catalog.cjs
```

Pasaron las migraciones SQL hasta versión 5, preparación de 38 sentencias de producción,
identidad de chat privado, silencio y reanudación, bloqueos, unicidad por evento y
destinatario, confirmación obligatoria para `sent`, límites persistentes y los
interruptores apagados. También se verificaron los 123 productos, orden, precios,
stock, cuatro ejemplos reales de nombres y hashes de siete archivos protegidos.
Estas comprobaciones no sustituyen la suite Python ni una prueba real autorizada.

Para ejecutar desde una terminal con acceso al intérprete:

```powershell
.\.venv\Scripts\python.exe -m unittest tests.test_notifications tests.test_notifications_ui tests.test_restock tests.test_restock_store tests.test_restock_integration -v
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```
