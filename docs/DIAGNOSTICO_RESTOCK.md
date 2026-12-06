# Verificación del monitor automático de RESTOCK

Actualización multiproveedor: [estado y verificaciones actuales](INTEGRACION_PROVEEDORES.md).
INFO registra inicio, cambios, envíos y errores; los ciclos sin novedades y sus
estadísticas se ven con DEBUG. Las observaciones fechadas de este documento son
históricas y no prueban que el proceso siga activo ahora.

La instalación actual conserva `RESTOCK_ENABLED=true` y
`RESTOCK_PRIVATE_ENABLED=true`, con intervalo configurado de 60 segundos y logs
en nivel INFO. No se cambiaron `.env`, credenciales, catálogo, precios, fichas,
menú, compras ni pagos. No se inició otra instancia de polling de Telegram.

## Lo observado en el proceso real

Se leyeron instantáneas de SQLite en modo de solo lectura mientras el proceso
existente seguía funcionando. La observación no llama APIs ni actualiza stock,
eventos o entregas. El ámbito consultado corresponde a la clave configurada, sin
mostrarla ni mostrar identificadores de clientes.

Entre las observaciones de 2026-10-31, de 19:42 a 19:52 UTC, la revisión pasó de
11 a 22. Los inicios de consulta registrados pasaron de 19:41:37.510 a
19:52:37.559 UTC: aproximadamente 60 segundos por revisión. Las muestras tenían
una consulta exitosa reciente, la referencia inicial establecida y ningún error
registrado. Hay un destinatario privado habilitado, sin silencio ni bloqueo.

No había entregas registradas ni duplicados, y los últimos ciclos observados
tenían cero novedades y cero reposiciones. **No se produjo una entrega real que
permitiera comprobar la recepción en Telegram durante esta observación.** No se
fabricaron eventos ni se enviaron mensajes de prueba para forzar ese resultado.

El inventario histórico del monitor guarda 124 identificadores. En una muestra,
120 tenían stock verificado en la última respuesta; los demás pueden estar
ausentes o sin cantidad confirmada en ella. Esto no equivale al tamaño exacto de
la respuesta. El nuevo log cuenta los productos de la respuesta recibida y nunca
fija 123 artificialmente. La instantánea original conserva sus 123 productos y orden;
el catálogo actual incluye los IDs presentes en la API y las ofertas de Bite Store.

Las lecturas agregadas están en `.runtime/restock-live-observations.jsonl`.
Para observar de nuevo sin abrir otro bot:

```powershell
node .runtime/restock-live-status.cjs
```

Debe avanzar `revision`, actualizarse `lastAttempt`/`lastSuccess` y desplazarse
`nextPoll`. Los totales son agregados y no muestran nombres, IDs ni credenciales.
Una consulta atrasada o un `lastSuccess` antiguo requiere revisar la terminal.

## Cómo reconocer los nuevos registros

El arranque ya estaba conectado a `Application.post_init`. El monitor utiliza una
sola tarea `jv-supply-restock`; llamar a start otra vez conserva esa tarea. Ahora
informa si está desactivado o no tiene proveedor, en lugar de aparentar actividad.

Los cambios de código se cargan al reiniciar **el proceso existente**. En su
terminal, detenerlo normalmente con Ctrl+C y volver a usar el comando habitual:

```powershell
.\.venv\Scripts\python.exe -m jv_supply
```

No ejecutar ese comando en otra terminal mientras el bot anterior siga activo.
No fue posible reiniciar el proceso desde este entorno: su intérprete de Python
devuelve acceso denegado. La actividad real anterior se verificó leyendo SQLite;
no se afirma haber visto ya estos nuevos logs en el proceso que estaba en memoria.

Al arrancar, buscar `[RESTOCK] Monitor iniciado`. Con DEBUG, después de cada respuesta válida
aparecen estos campos (formato ilustrativo, no una reposición generada):

```text
[RESTOCK] Monitor iniciado | Intervalo mínimo: 60 s | Privadas: activadas | Canal: desactivado
[RESTOCK] Consulta completada | Productos: <cantidad real de la respuesta>
[RESTOCK] Productos nuevos: 0 | Reposiciones: 0
[RESTOCK] Destinatarios elegibles: 1
[RESTOCK] Mensajes enviados: 0
[RESTOCK] Próxima consulta en: <segundos restantes>
```

La terminal conserva el formato JSON de logging existente; las líneas anteriores
aparecen dentro de `message`, acompañadas de fecha, nivel y módulo. Con nivel
WARNING o ERROR no se verán los registros normales de INFO.

El intervalo se cuenta desde el inicio de la consulta. Si la API tarda dos
segundos, puede indicar unos 58 segundos restantes. Un 429 prolonga la espera:
no significa que el monitor haya dejado de funcionar.

## Qué significan los contadores

- `Productos`: productos verificados de esa respuesta, sin recurrir a caché.
- `Productos nuevos` y `Reposiciones`: eventos creados en ese ciclo; no son totales
  acumulados ni avisos fabricados. La primera sincronización establece referencia.
- `Destinatarios elegibles`: chats privados habilitados, no bloqueados y registrados
  antes de la respuesta. Si los privados están apagados, indica cero.
- `Mensajes enviados`: intentos de este ciclo persistidos como enviados con ID de
  mensaje confirmado por Telegram. No cuenta eventos, reintentos ni entregas inciertas.

Una reposición real se compara con el último inventario verificado, crea su evento
persistente y entra en la cola por destinatario. No depende de otro `/start` ni de
una acción manual. Un envío confirmado produce `[RESTOCK] Entrega confirmada por
Telegram` y aumenta `Mensajes enviados`. También puede haber mensajes de una cola
pendiente aunque los nuevos eventos del ciclo sean cero.

Si el proceso reinicia, las claves únicas y los estados persistentes impiden
recrear entregas enviadas. Un resultado incierto no se reenvía a ciegas. No se hizo
un reinicio real controlado durante la observación ni se inventó una entrega para
probarlo; la suite contiene pruebas de esos casos con Telegram simulado.

## Errores y límites

El monitor usa GET de productos a través del proveedor HTTP directo. Conserva el
intervalo mínimo de 60 segundos, la coordinación compartida con el catálogo
(inicios separados al menos 2,01 segundos) y la espera persistida de `Retry-After`.

- `Canboso limitado (429)`: muestra la espera antes del siguiente intento.
- `Error de consulta a Canboso`: conserva inventario y reintenta; no vacía la cola
  con una respuesta histórica.
- `Respuesta no verificable o inválida`: no genera anuncios.
- `Telegram limitado (429)`: guarda el reintento y respeta su espera.
- `Conexión de envío fallida`: solo reintenta si se conoce que no se llegó a enviar.
- `Entrega sin confirmar`: no se anuncia como enviada ni se duplica tras reiniciar.
- `Entrega rechazada (403)`: el destinatario no está disponible; en privado la cola
  existente desactiva al usuario bloqueado.

Los logs usan mensajes fijos, cantidades y tiempos: no incluyen cuerpos de errores,
URLs autenticadas, claves, nombres de producto o datos de clientes.

## Cambios y validación

Se modificaron `restock.py`, `restock_store.py`, `notifications_delivery.py` y
`notifications_store.py` para registrar diagnósticos agregados. La detección, cola,
precios y enlaces existentes se conservan. El arranque sigue usando el ciclo de
vida del bot actual.

Se añadieron **16 pruebas** en `tests/test_restock_diagnostics.py`: arranque único,
hook real de aplicación con proveedor simulado, espera de 60 segundos, referencia
inicial, contadores por ciclo, elegibilidad, errores de API, 429, confirmación de
Telegram, entregas inciertas, reinicios y ausencia de información sensible.
El total definido es **343 pruebas**. El propietario confirmó que las 327 anteriores
pasaron en su terminal; desde este entorno no pudieron iniciarse las nuevas ni la
suite completa por acceso denegado al intérprete. No se afirma que hayan pasado.

Sí se ejecutaron comprobaciones independientes con Node y SQLite en memoria:
preparación de 64 consultas reales, contadores por cuenta/ciclo, exclusión de
mensajes anteriores, confirmación obligatoria para contar enviados y elegibilidad.
También se verificó el catálogo original de 123 productos, sus campos y su hash.

```powershell
.\.venv\Scripts\python.exe -m unittest tests.test_restock_diagnostics tests.test_restock tests.test_notifications tests.test_restock_integration -v
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
node .runtime/check-restock-diagnostics.cjs
node .runtime/verify-catalog.cjs
```
