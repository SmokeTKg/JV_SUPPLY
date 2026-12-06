# Fase 3: restock automático

La [fase 4](NOTIFICACIONES.md) amplía estos mismos eventos y remitente con entregas
privadas automáticas a quienes envían `/start` y un canal opcional. Consulta ese
documento para la configuración independiente, la migración a versión 5 y los
resultados actuales de validación. No existen pantallas de suscripción.

La instalación actual tiene **detección y privados activados**. La
[verificación real y los registros de terminal](DIAGNOSTICO_RESTOCK.md) describen
las observaciones del proceso existente. No se inicia otro polling ni se fabrican
eventos. Las pruebas automatizadas usan SQLite temporal y APIs simuladas.

## Configuración inicial segura

El ejemplo distribuido conserva estos valores predeterminados; la instalación
actual mantiene `RESTOCK_ENABLED=true` y `RESTOCK_PRIVATE_ENABLED=true`:

```dotenv
RESTOCK_ENABLED=false
RESTOCK_CHANNEL_ENABLED=false
RESTOCK_PRIVATE_ENABLED=false
RESTOCK_CHANNEL_ID=
RESTOCK_INTERVAL_SECONDS=60
```

`CANBOSO_API_KEY` conserva su función y no se copia a los eventos ni a los enlaces.
El entorno del proceso tiene precedencia sobre `.env`, igual que en la configuración
existente: evita definir `RESTOCK_ENABLED=true` en el entorno durante esta etapa.

## Canal opcional y activación, únicamente después de autorizar los anuncios

Para avisos privados basta con `RESTOCK_ENABLED=true` y `RESTOCK_PRIVATE_ENABLED=true`,
manteniendo el canal desactivado. La instalación actual ya conserva ambos valores
en `true`; el ejemplo distribuido sigue usando `false` por defecto. El registro
requiere `/start` privado; `/silenciar` detiene los avisos y `/reanudar` los restablece.
Para publicar además en un canal:

1. Crea o elige un canal en Telegram. La Bot API no crea canales.
2. Agrega el mismo bot de JV Supply como administrador con permiso para publicar.
3. Configura `RESTOCK_CHANNEL_ID` con el ID del canal, por ejemplo
   `-1001234567890`, o con su nombre público, por ejemplo `@jvsupply_anuncios`.
   No incluyas una URL ni un token.
4. Conserva `RESTOCK_ENABLED=false` hasta autorizar la publicación. Después cambia
   ese valor y `RESTOCK_CHANNEL_ENABLED` a `true` para publicar al canal y reinicia **el proceso existente**, deteniéndolo antes si
   estaba activo. No abras una segunda instancia de `run_polling`.
5. Consulta `/restock_status` desde un chat privado con un ID incluido en
   `ADMIN_IDS`. No se habilitan compras, recargas ni pagos.

Desactivar requiere volver a `RESTOCK_ENABLED=false` y reiniciar el mismo proceso.
Con el sistema desactivado no se inicia el trabajo periódico, no se consulta la API
para restock y no se vacía la bandeja de anuncios pendientes. El catálogo continúa
funcionando con su configuración habitual.

## Consultas y verificación

La tarea se inicia con el ciclo de vida de la aplicación de Telegram existente y
se cancela al detenerla. No usa un segundo polling ni necesita JobQueue.

Consulta `GET https://canboso.com/api/v2/telegram-buyer/products` con `key` tomado
de `CANBOSO_API_KEY`. El intervalo inicial es 60 segundos y no se admiten intervalos
inferiores. Catálogo y restock comparten un coordinador de peticiones HTTP cuando
restock está activado: separa los inicios al menos 2,01 segundos y comparte
`Retry-After`. El restock además persiste en SQLite la próxima consulta permitida,
incluidas las esperas por HTTP 429, para respetarlas después de reiniciar.

El restock consulta directamente el proveedor HTTP: no utiliza CachedProvider,
LiveSnapshotCatalogProvider ni instantáneas para detectar cambios. Solo admite
productos marcados como verificados en la respuesta actual. Una consulta fallida
no reemplaza inventario, no inventa cantidades y no dispara anuncios pendientes.

## Inventario, eventos y precios

La migración automática a SQLite versión 2 añade `restock_sync`,
`restock_inventory`, `restock_events` y `restock_batches`. No cambia los registros
existentes de productos, usuarios, pedidos o movimientos. No se ejecuta esta
migración contra la base real hasta iniciar la aplicación o su comprobación local.

La identidad del inventario incluye proveedor, ámbito de la cuenta y `productId`
original. El ámbito es un hash de la clave, no la clave. La primera respuesta válida
establece la referencia sin anunciar los 123 productos. Después se detectan:

- Paso de cero a una cantidad positiva.
- Incremento respecto a la última cantidad verificada.
- Identificadores de producto nuevos, con aviso `JV SUPPLY | NUEVO PRODUCTO`.

Las bajadas y agotamientos actualizan la referencia sin anunciar reposición. Un
producto nuevo establece su propia referencia y genera un aviso de novedad, sin
unidades añadidas: falta una cantidad anterior verificada para calcularlas. El aviso
requiere un stock actual verificado positivo; si es desconocido, espera una
confirmación. Una novedad con cero confirmado se conserva como agotada en el catálogo
y su evento queda registrado como `suppressed`; cuando reciba unidades se publica
una reposición normal. Véase [decisión y revisión de stock](STOCK_Y_DETALLES.md).
La primera sincronización nunca anuncia los productos existentes. Una cantidad
desconocida no se convierte en cero ni reemplaza la última cantidad verificada.

Los eventos tienen identificadores únicos persistidos dentro de la misma
transacción que actualiza el inventario. Cada aumento real es un evento diferente,
incluidos aumentos consecutivos sin agotamiento intermedio. Las respuestas repetidas
y los reinicios no repiten eventos ya detectados. La cola conserva todos los
incrementos pendientes del mismo producto y no los combina ni los sustituye.

Cada aviso utiliza el nombre original, el precio final calculado por las mismas
reglas del catálogo —30 % global por defecto, respetando las reglas particulares—
y el stock de la respuesta actual. No modifica el costo del proveedor. Las unidades
añadidas son la diferencia decimal exacta entre el stock nuevo y el anterior del
evento, ambos recibidos en respuestas verificadas. Si el aviso esperó en cola,
`Añadidas` conserva esa diferencia y `Stock actual` muestra la cantidad de la nueva
consulta verificada. Si el producto se agotó, se suprime el aviso pendiente; si la
cantidad es desconocida o falta el producto, espera una confirmación posterior.

## Avisos individuales, cola y enlaces

Cada incremento confirmado genera un mensaje independiente con este formato
—el nombre y los números siguientes son únicamente un ejemplo—:

```text
JV SUPPLY | RESTOCK

Nombre original del producto

➕ Añadidas: 30
Stock actual: 35
Precio: $8.00 USD
```

En USD se incluye `$` y se conservan los dos decimales. Las demás monedas conservan
su código y precisión, sin conversiones ni un símbolo de dólar incorrecto.

La cola FIFO utiliza los eventos pendientes en SQLite. Se envían como máximo diez
mensajes individuales por consulta y se separan los intentos al menos tres segundos.
La separación también se comprueba dentro de la transacción que reclama cada envío
y sobrevive a los reinicios. No se combinan productos ni reposiciones distintas.
Se detiene el envío si pasan 60 segundos desde la respuesta verificada: los avisos
restantes esperan la siguiente consulta. No se envían desde una instantánea o caché
sin volver a verificar el inventario. Los nombres y números no se recortan.

Cuando hay una imagen original local verificada por cuenta, producto, URL y SHA-256,
y su contenido está revisado expresamente para ese producto,
ese producto puede conservar su foto con el mismo texto individual, de hasta 1024
unidades UTF-16. Si el texto no cabe en la foto, se envía como texto completo, hasta
4096 unidades. Si no hay evidencia local válida, se usa texto: no se buscan logos
ni se utilizan imágenes genéricas.

Cada aviso tiene un solo botón `Ver producto`: en privado utiliza un callback del
catálogo; en canales enlaza a `https://t.me/JVSupplyBot?start=restock_<clave-de-producto>`.
Véase la [corrección de imágenes y navegación](CORRECCION_AVISOS_RESTOCK.md).
Los 123 productos existentes abren su ficha y mantienen su posición original.
Los nuevos abren una ficha independiente a partir del inventario guardado, marcada
como guardada hasta una nueva consulta; sus detalles y el retorno al catálogo
funcionan sin insertar ni reordenar productos en la lista principal.

## Envíos, reinicios y duplicados

Cada intento individual y su evento se marcan como `sending` **antes** de solicitar el envío.
Una respuesta exitosa guarda el ID del mensaje y los marca como enviados.

Telegram no ofrece una clave de idempotencia para `sendMessage` o `sendPhoto`.
Por eso, si ocurre un timeout o un reinicio durante el envío, el resultado queda
incierto y **no se reintenta automáticamente**. Esto evita duplicados, pero puede
dejar un aviso sin publicar si el proceso cayó antes de enviarlo. El administrador
debe revisar el canal y los registros antes de decidir una recuperación manual;
no existe un comando que reenvíe indiscriminadamente eventos inciertos.

Un 429 explícito de Telegram permite reintentar después de su `Retry-After`, siempre
tras una nueva verificación del inventario. Un rechazo explícito se registra como
fallido. No se guardan textos de errores externos que puedan contener credenciales.

`/restock_status` muestra activación, tarea, referencia inicial, última consulta,
última consulta exitosa, próxima consulta permitida y eventos pendientes, enviados,
suprimidos, rechazados o sin confirmar. Solo responde a administradores en privado.

## Pruebas

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

Las pruebas de esta fase están en `test_restock_store.py`, `test_restock.py` y
`test_restock_integration.py`. Cubren referencia inicial, subidas, agotados,
productos nuevos, stock desconocido, datos históricos rechazados, HTTP 429,
errores de API, mensajes individuales, diferencias exactas de stock, aumentos
consecutivos, pausas de la cola, fotos verificadas, reinicios, envíos inciertos,
permisos, configuración, migración y enlaces de productos. No usan canales reales.

La suite ampliada actual cuenta con **393 pruebas definidas**. El estado de Bite
Store está detallado en [integración de proveedores](INTEGRACION_PROVEEDORES.md). En esta
sesión se intentaron las pruebas de restock y la suite completa, pero el intérprete
base de `.venv` devolvió «Acceso denegado»: **la suite Python no se ejecutó**.

Como comprobación independiente se ejecutó `.runtime/check-operational-restock.cjs`
con SQLite en memoria: migraciones hasta versión 5 con conservación del historial,
preparación de 38 sentencias reales del repositorio, registro de chats, silencio,
reanudación, bloqueos, unicidad y límites persistentes. También se comprobó en
lectura que la extracción conserva sus 123 productos, orden, precios y stock
originales, con el mismo SHA-256. Estas comprobaciones no sustituyen la suite Python.

En la mejora de avisos individuales también se ejecutaron comprobaciones de las
consultas reales de la cola con SQLite: se conservaron dos incrementos del mismo
producto en orden FIFO, la pausa mínima de tres segundos y el `Retry-After`
persistieron al cerrar y reabrir la base, y se rechazó un identificador de evento
duplicado. Se compararon los SHA-256 de nueve archivos protegidos: catálogo,
fichas, navegación, integración de Canboso y datos originales permanecen intactos.
