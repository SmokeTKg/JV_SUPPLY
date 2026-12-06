# Inventario y notificaciones: revisión de continuidad

## Diagnóstico real de actividad después de las 1255 pruebas

Se observaron dos fotografías SQLite de solo lectura separadas por **72,504 s**,
sin iniciar el bot, consultar APIs ni enviar mensajes. En ambas se usó readOnly y
query_only; no se inicializó ni migró la base comercial.

| Proveedor | Revisión inicial → final | Último intento avanzó | Último éxito avanzó | Resultado final |
| --- | --- | --- | --- | --- |
| Canboso | 736 → 737 | Sí | Sí | Sin error |
| Bite Store | 563 → 564 | Sí | Sí | Sin error |

Canboso tenía 122 productos en la caché actual y 145 registros de inventario
conservados; Bite Store, 170 y 177 respectivamente. Los registros históricos o
ausentes no son productos obtenidos en la última consulta. En la primera lectura,
Bite Store mostraba `provider_cooldown`: el ciclo esperaba la puerta local de
peticiones, sin afirmar que hubiera realizado una consulta HTTP. En la segunda
había completado una nueva lectura. El intervalo intento → verificación observado
fue aproximadamente 3,77 s para Canboso y 2,87 s para Bite Store; incluye coordinación
y acceso local, por lo que no equivale a latencia pura de la API.

**Conclusión de esa observación:** ambos monitores progresaron; no había evidencia
de detención durante la ventana medida. No prueba disponibilidad continua futura.
Con nivel INFO, el silencio es normal cuando no hay avisos nuevos: las consultas
correctas y su próxima programación ya se registran en DEBUG. Los errores reales
conservan WARNING/ERROR. No se añade un heartbeat periódico ni se cambia `.env`.

El comando administrativo privado existente `/restock_status` (también
`/notifications_status`) conserva sus marcas persistentes y ahora añade:

- Salud del monitor: iniciando, consultando, esperando, activo, detenido, fallido
  o retrasado. Un retraso es una alerta de tiempo, no prueba definitiva de bloqueo.
- Resultado de la última consulta: éxito con número de avisos nuevos, pausa local,
  rate limit, error o interrupción. Cero avisos no significa necesariamente que
  todos los datos sean idénticos: también puede haber bajadas de stock.
- Duración de la consulta coordinada y cantidad de productos de la última lectura
  exitosa. Antes de medir, muestra `?`; una pausa local no se presenta como HTTP.
- Última verificación/actualización persistida del inventario, estado de la tarea
  de entrega y tipo de excepción si la tarea terminó con error, sin su contenido.

La duración y el resultado detallado son métricas del proceso; no se inventan
mediciones históricas después de reiniciar. SQLite conserva intentos, éxitos,
revisionado, próxima consulta, errores y verificaciones de stock. La verificación
se actualiza aunque el stock no cambie: no se presenta como una reposición.
El diagnóstico lee esos datos sin consultar proveedores ni modificar inventario.
El handler ya no registra el perfil al consultar, evitando crear una Wallet como
efecto secundario. Conserva autorización de administrador y chat privado.

Se añadieron siete pruebas: éxito sin avisos, monitor detenido/retrasado/recuperado,
fallo de tarea sin filtrar el mensaje, 429 y recuperación, consulta en curso y
retrasada, consultas repetidas sin efectos y comando sin registro de usuarios.
**Total estático: 1262 métodos definidos**. El primer intento Python falló antes
de arrancar con «Acceso denegado»: **0 pruebas Python ejecutadas**. No se insistió.
Pasó solo el control léxico auxiliar de cinco archivos, que no sustituye unittest.

```powershell
.\.venv\Scripts\python.exe -m unittest tests.test_restock_diagnostics tests.test_restock_integration tests.test_inventory_reliability -v
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

Cambios: `jv_supply/restock.py`, `jv_supply/restock_store.py`, el handler de
diagnóstico en `jv_supply/bot.py`, `tests/test_restock_diagnostics.py`,
`tests/test_restock_integration.py` y este documento. No se modifica el esquema,
intervalos, pagos, Wallet, QR, checkout ni datos comerciales. No se reinicia el bot.
La instancia actual mantiene su código cargado; puede usar el diagnóstico que ya
tenía, pero los campos añadidos requieren cargar esta versión en una ejecución
posterior autorizada. La suite completa y la observación sostenida quedan pendientes.

## Limpieza del registro de caducidad después de las 1250 pruebas

Se inspeccionó la base configurada con una conexión SQLite **readOnly**,
`query_only=ON` y una transacción de lectura, sin inicializar ni migrar nada.
La fotografía consultada contenía 559 eventos con 559 IDs distintos y cero
grupos duplicados por proveedor, ámbito, producto y revisión. Había 52 eventos
suprimidos de Canboso y 33 de Bite Store, todos con identidades distintas. Ninguna
entrega pendiente o en retry dependía de un evento suprimido. Los estados enviados
e inciertos también se conservaron; no se modificaron registros durante la consulta.

Esto demuestra que hay múltiples eventos históricos distintos, pero **no permite
atribuir cada línea antigua a un ID**: el mensaje anterior no lo incluía y
`suppressed` también se usa para otros descartes legítimos. No se afirma que todos
esos 85 eventos caducaran por tiempo ni que las líneas antiguas prueben duplicados.
La revisión del código confirma que `pending()` selecciona solo eventos pendientes,
con `BEGIN IMMEDIATE`, y solo registraba aquellos cuyo UPDATE afectaba una fila.
Un evento suprimido y confirmado no vuelve a esa selección.

El ruido procedía de un INFO por fila. Además, se emitía antes del commit: un fallo
que revirtiera la transacción podía anunciar descartes todavía no persistidos.
Ahora se acumulan únicamente los IDs que cambiaron y, después del commit, se emite:

```text
[RESTOCK] Canboso | 25 avisos caducados descartados
[RESTOCK] Bite Store | 18 avisos caducados descartados
```

Si no hay descartes nuevos, no se emite resumen. En DEBUG queda una línea por ID
con proveedor y motivo `event_expired`, sin datos de usuarios ni credenciales.
No cambian TTL, reservas, reintentos, recuperación de envíos inciertos, intervalos
mínimos de 60 s, precios ni formato de las notificaciones. No se borra ni agrupa
ningún evento: la agrupación afecta únicamente al registro informativo.

Se añaden cinco pruebas con bases temporales: lotes caducados simultáneos de ambos
proveedores y sus IDs, segundo ciclo y reinicio sin reprocesamiento, reposición
válida posterior, conservación íntegra de entregas enviadas/inciertas y rollback
sin registro falso de éxito. Se conservan las 1250 anteriores: **1255 métodos
definidos** por recuento estático. El primer intento focalizado falló antes de
arrancar Python con «Acceso denegado»: **0 pruebas Python ejecutadas**. No se
insistió. Pasó el control léxico auxiliar de los dos archivos Python, que no
sustituye compilación ni unittest.

```powershell
.\.venv\Scripts\python.exe -m unittest tests.test_inventory_reliability tests.test_restock_store tests.test_notifications tests.test_restock_diagnostics -v
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

Archivos cambiados: `jv_supply/restock_store.py`,
`tests/test_inventory_reliability.py` y este documento. `.env`, QR, Mi Cuenta y
módulos financieros no se modifican. No se reinicia el bot ni se envían mensajes.
Quedan pendientes la ejecución Python y observar los resúmenes en una ejecución
posterior autorizada; el proceso que ya está abierto conserva el código cargado.

## Auditoría final posterior a las 1246 pruebas aprobadas

El propietario confirmó la suite anterior de 1246 pruebas y funcionamiento en
Telegram. Esta revisión conserva esa base y añade cuatro regresiones para un
problema nuevo identificado en la caché compartida.

### Problema encontrado y corrección

El monitor y el catálogo escribían `provider_catalog_cache` sin condición de
antigüedad. Si una escritura se retrasaba, podía reemplazar stock más reciente
con datos anteriores. Además, una consulta lenta se fechaba al terminar y podía
devolver su resultado anterior aun cuando el monitor ya había confirmado otro.

Las dos escrituras ahora actualizan solo si la fecha recibida es igual o posterior
a la guardada, dentro de la propia sentencia SQLite. La lectura del catálogo usa
su inicio como fecha conservadora y vuelve a consultar la caché después de guardar;
devuelve la fotografía posterior si existe y conserva la marca de desactualizado
ante un fallo posterior conocido del monitor. No cambia importes ni descripciones.

La reserva del aviso también espera si la caché pública tiene una verificación
posterior a la del inventario del monitor. El evento permanece pendiente hasta
otra fotografía válida; no se detectan reposiciones a partir de la caché. Esto
evita publicar un valor que ya se sabe anterior al mostrado al abrir el producto.
Un cambio del proveedor después de iniciar el envío sigue siendo posible.

### Controles conservados

- Los coordinadores HTTP, ámbitos de cuenta, inventarios y monitores son distintos
  por proveedor. Solo el caudal de Telegram comparte la pausa global de envío.
- `RESTOCK_INTERVAL_SECONDS` y `BITE_STORE_INTERVAL_SECONDS` conservan sus valores
  predeterminados de 60 s y validación mínima de 60 s. No se modifica `.env`.
  Canboso conserva la separación HTTP de 2,01 s; Bite Store, la puerta de escaneos
  configurada y separación de 2,01 s entre páginas. Son controles locales; no se
  presentan como cuotas oficiales verificadas en esta auditoría.
- HTTP 429 respeta Retry-After y el monitor persiste la próxima consulta; los
  timeouts no escriben cero. Bite Store rechaza paginación incompleta. Canboso
  puede omitir registros inválidos sin que el inventario los elimine.
- Los eventos y sus destinatarios se reservan transaccionalmente. Las consultas
  repetidas y reinicios mantienen identidades únicas. Reposiciones distintas
  siguen siendo eventos distintos, sin cambiar precios ni el margen.
- El envío está separado de las consultas. Los avisos caducados se suprimen sin
  borrarlos; los envíos en curso conservan su confirmación. Un envío interrumpido
  queda incierto al expirar su lease y no se reenvía automáticamente.
- Los logs de errores no incluyen cuerpos externos o credenciales. No se encontró
  código prescindible cuya eliminación se justificara; no se eliminan módulos,
  migraciones, eventos ni historial.

### Límites y validación de esta revisión

Se intentó consultar la documentación pública de ambos proveedores. Bite Store
no fue accesible desde esta herramienta y Canboso no expuso documentación legible.
La copia OpenAPI local anterior de Bite Store describe webhooks de pedidos, sin
un webhook de inventario documentado. No se confirma aquí su vigencia ni cuotas
oficiales nuevas. El sistema sigue consultando periódicamente: un cambio ocurrido
entre consultas puede tardar hasta otro ciclo, más la consulta y la cola; no es
instantáneo. Tampoco se garantiza igualdad de stock entre un aviso y una apertura
posterior, ni entrega exactamente una vez frente a Telegram.

Se conservan las 1246 pruebas y se añaden cuatro: escritura atrasada del catálogo,
commit del monitor frente a una caché más reciente, respuesta lenta concurrente y
éxito retrasado después de un fallo. Cubren ambos proveedores donde corresponde,
con mocks y SQLite temporal. **Total estático: 1250 métodos definidos.** El primer
intento focalizado devolvió «Acceso denegado» antes de arrancar Python:
**0 pruebas Python ejecutadas**; no se insistió. Pasaron ocho comprobaciones de
las sentencias SQL actuales en SQLite en memoria y el control léxico auxiliar de
tres archivos; no sustituyen la suite ni la observación real de proveedores.

```powershell
.\.venv\Scripts\python.exe -m unittest tests.test_inventory_reliability tests.test_multiprovider tests.test_restock tests.test_restock_store tests.test_notifications tests.test_restock_diagnostics -v
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

Archivos de esta auditoría: `jv_supply/providers/persistent_cache.py`,
`jv_supply/restock_store.py`, `tests/test_inventory_reliability.py` y este documento.
No se modifica el esquema, la configuración, Mi Cuenta ni módulos financieros.
No se abre la base comercial, se envían mensajes ni se reinicia el bot. Quedan
pendientes la ejecución Python y la observación autorizada de latencias, cuotas
vigentes y comportamiento sostenido de ambos proveedores.

## Corrección de la carrera entre sincronización y entrega

La siguiente validación del propietario registró 1242 pruebas en 264.841 s y
un único error: timeout al esperar el envío lento simulado. El consumidor podía
capturar el snapshot inicial con stock cero y quedar suspendido antes de leer
SQLite. Mientras tanto, el productor guardaba stock positivo y creaba un evento.
Al continuar, `pending()` evaluaba ese evento nuevo con el stock cero del snapshot
anterior y lo suprimía. Así nunca se alcanzaba el envío. Era una carrera real,
no una necesidad de ampliar el timeout de cinco segundos.

`RestockService.dispatch_once()` ahora pasa el instante de verificación del
snapshot a `RestockStore.pending()`. Dentro de `BEGIN IMMEDIATE`, antes de leer
o modificar eventos, se comprueba que coincide con `restock_sync.last_success`
y que no se ha registrado un error posterior. Un snapshot reemplazado no modifica
la cola. La señal pendiente permite al consumidor procesar la fotografía nueva;
se conserva también la revalidación existente al reservar el envío.

La prueba original usa eventos de sincronización para reproducir ese orden en
ambos proveedores y el distribuidor real con Telegram simulado. Comprueba que el
envío queda `sending` y que otra consulta confirma stock 8 mientras ese envío sigue
bloqueado. Una prueba adicional verifica que la fotografía antigua no suprime la
reposición nueva. No se añaden sleeps ni se amplía el timeout.

Recuento estático actual: **1243 métodos definidos**. El primer intento de las dos
pruebas focalizadas devolvió «Acceso denegado» del Python base antes de arrancar:
**0 pruebas Python ejecutadas**. No se insistió ni se inició otra ejecución de la
suite completa; ambas validaciones quedan pendientes en PowerShell. El control
léxico auxiliar de los tres archivos Python pasó, sin compilar ni ejecutar Python.

```powershell
.\.venv\Scripts\python.exe -m unittest tests.test_inventory_reliability -v
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

Archivos de esta corrección: `jv_supply/restock.py`, `jv_supply/restock_store.py`,
`tests/test_inventory_reliability.py` y este documento. No se modifica el esquema,
`.env`, el log de validación ni datos comerciales. No se reinicia el bot ni se
envían notificaciones reales.

## Corrección de la validación del lease (3 de noviembre de 2026)

El log del propietario registra 1241 pruebas en 295.901 s y un único fallo,
en `test_restart_during_send_becomes_uncertain_only_after_lease_and_is_not_resent`.
El escenario de Canboso dejaba un lote con `created_at=1060`. El escenario
posterior de Bite Store reutilizaba esa misma hora en la misma base temporal.
La pausa global existente exige esperar hasta 1063, incluso si el lote anterior
ya quedó incierto. Por eso `claim()` devolvía `None` y la entrega permanecía
pendiente: no se había adquirido una reserva que pudiera recuperarse al reiniciar.
La prueba no comprobaba ese requisito previo.

Se corrige únicamente el test para avanzar el reloj entre proveedores y verificar
la reserva, el commit desde otra conexión, el estado antes/después de los 300 s y
la imposibilidad de volver a reservar la entrega. Se añade una regresión que
mantiene deliberadamente la misma hora para ambos proveedores y comprueba el
bloqueo hasta 1063, su persistencia después de recrear el repositorio y la reserva
permitida al terminar la pausa. No se modifica la implementación de producción.

Nuevo recuento estático: **1242 métodos definidos**. Las dos pruebas focalizadas y
la suite completa se intentaron, pero el Python base devolvió «Acceso denegado»
antes de arrancar: **0 pruebas Python ejecutadas en esta corrección**. El control
léxico auxiliar del archivo pasó; no sustituye unittest. No se modifica el log
del propietario, `.env`, bases comerciales ni el proceso del bot.

```powershell
.\.venv\Scripts\python.exe -m unittest tests.test_inventory_reliability -v
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

## Registro de la optimización anterior

El cambio reutiliza las tablas y migraciones existentes; no abre ni migra la
base comercial. La versión de esquema no cambia. Antes de cualquier futura
migración debe obtenerse una copia coherente mediante la API de backup de SQLite,
incluyendo el estado WAL; copiar solo el archivo principal en caliente no basta.

- Canboso consulta su catálogo Buyer; Bite Store recorre y valida todas las
  páginas antes de aceptar una fotografía. El primer catálogo no vacío establece
  la referencia sin anunciar todos los productos. Una respuesta parcial no
  elimina los productos ausentes. Una cantidad desconocida no equivale a cero.
- Los intervalos configurados observados son 60 s para Canboso y 60 s para Bite
  Store; los timeouts predeterminados son 15 s. Las peticiones comparten su
  coordinador por proveedor, y las simultáneas que esperan la misma lectura
  pueden compartir el resultado. Las pausas por 429 se persisten y se respetan
  al leer la caché. Fallos repetidos usan espera creciente con dispersión.
- La documentación pública vigente de los proveedores no estuvo accesible en
  este entorno. Una copia local anterior de OpenAPI de Bite Store describe
  webhooks de pedidos, sin documentar eventos de inventario. No se demuestra que
  60 s sea el intervalo más corto permitido: no se reducen límites sin evidencia.
- La detección y la actualización de inventario siguen siendo transaccionales.
  Las identidades incluyen proveedor, cuenta, producto y revisión; las entregas
  son únicas por evento y destinatario. La reserva vuelve a comprobar el stock
  y la fotografía antes de iniciar el envío.
- El monitor y el distribuidor trabajan en tareas separadas. Se limita la
  concurrencia a tres envíos por proveedor y se conserva la separación global
  de tres segundos entre reservas y el límite privado anterior. Un aviso vence
  por defecto después de 3600 s; `RESTOCK_EVENT_MAX_AGE_SECONDS` permite ajustar
  entre 60 y 86400 s. El ajuste de ejemplo no modifica `.env`.
- Un envío que queda en curso más de 300 s se registra como incierto, sin
  reenviarlo automáticamente. Una confirmación ya registrada no vuelve a retry.
  Telegram y SQLite no forman una transacción conjunta: no se garantiza entrega
  exactamente una vez, y los envíos inciertos requieren revisión.
- Los diagnósticos existentes muestran estado, antigüedad, duración de consulta,
  eventos y cola; las métricas de tiempo y duplicados del proceso se reinician con
  él. Los intentos y estados persistentes se conservan en SQLite. No se midió
  latencia real ni capacidad de producción durante esta tarea.

Se añadieron 35 pruebas con proveedores y Telegram simulados y SQLite temporal;
hay 1241 métodos de prueba definidos por recuento estático. El Python del entorno
virtual devolvió «Acceso denegado» antes de arrancar: **0 pruebas Python
ejecutadas**. Se ejecutaron 24 comprobaciones de las sentencias SQL actuales en
SQLite en memoria, todas correctas; no sustituyen la suite Python. Un control
léxico de diez archivos también pasó, sin compilar ni ejecutar Python.

Validación pendiente en PowerShell:

```powershell
.\.venv\Scripts\python.exe -m unittest tests.test_inventory_reliability tests.test_restock tests.test_restock_store tests.test_notifications tests.test_restock_diagnostics tests.test_multiprovider -v
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

No se enviaron notificaciones ni se reinició el bot. El proceso ya en ejecución
no incorpora estos cambios automáticamente. Quedan pendientes la suite completa,
la validación de carga y los límites oficiales vigentes de ambos proveedores.
