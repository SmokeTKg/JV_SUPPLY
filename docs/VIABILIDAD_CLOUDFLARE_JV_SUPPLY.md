# Viabilidad gratuita de JV Supply en Cloudflare Workers + D1

Fecha de consulta: **4 de noviembre de 2026**. Alcance: análisis y documentación.

## 1. Decisión técnica

**NO RECOMENDABLE como migración del JV Supply actual al plan exclusivamente
gratuito de Workers + D1.** No se puede subir el proyecto y ejecutar
`python -m jv_supply` como en un VPS. Hay incompatibilidades de ejecución,
persistencia y transacciones, además de un exceso calculable de escrituras al
trasladar literalmente la sincronización actual.

Una versión reformulada por eventos sería **posible con cambios importantes**, pero
no está demostrada su viabilidad dentro de Free: faltan pruebas del runtime, CPU,
dependencias, consumo D1 e integridad financiera. No recomiendo reescribir Wallet
y notificaciones para prometer alojamiento gratuito antes de superar esas pruebas.

Workers sí puede atender HTTP y tareas programadas con la computadora apagada.
Eso no equivale a un proceso Python residente ni garantiza disponibilidad
ininterrumpida: cuotas, fallos externos y límites pueden detener el procesamiento.

**Opción preferida para conservar el proyecto:** evaluar primero una VM Linux
Oracle Cloud Always Free, condicionada a elegibilidad y capacidad real. Conserva
Python, polling, SQLite y las protecciones existentes. No garantiza continuidad:
Oracle puede recuperar instancias o no tener capacidad gratuita. Si esa alternativa
no está disponible, no hay en esta auditoría un alojamiento gratuito demostrado
que conserve la arquitectura actual y ofrezca continuidad comercial garantizada.

## 2. Evidencia y límites de esta auditoría

Se revisaron código, DDL y documentación del proyecto, más documentación oficial
actual de Cloudflare, Telegram, Oracle y Render. **No se abrió la base comercial,
no se leyó `.env`, no se consultaron APIs de la tienda y no se exportaron datos.**
No se instalaron herramientas, crearon cuentas, Workers, bases D1 ni servicios.
No se modificó Python ni se detuvo/reinició el bot.

Las 1,495 pruebas aprobadas son el estado comunicado por el propietario. No se
repitieron: no hay cambios ejecutables que validar en esta fase. Tampoco se midió
CPU, RAM, latencia, tamaño de la SQLite ni tráfico real. Los cálculos posteriores
son escenarios explícitos, no métricas de producción ni benchmarks Cloudflare.

## 3. Arquitectura actual encontrada

| Componente | Implementación actual | Requisito para Workers |
| --- | --- | --- |
| Arranque | `__main__.py`: carga Settings, inicializa SQLite y llama a `Application.run_polling`. | Otro entrypoint HTTP; no ejecutar el programa residente. |
| Telegram | `bot.py`: comandos/callbacks; `concurrent_updates(False)` en una Application local. | Webhook autenticado, deduplicación por `update_id` y concurrencia entre instancias. |
| Conversaciones | `PurchaseConversations._sessions` y otras vistas conservan estado en memoria, tokens, anclas y reloj monotónico. | Persistencia de sesión/TTL; otra petición puede llegar a otro isolate. No persistir un reloj monotónico local como tiempo global. |
| Canboso | Cliente HTTP y lector fresco; monitor propio. | Invocaciones acotadas e identidad independiente del proveedor. |
| Bite Store | Cliente HTTP con comprobación de paginación/coherencia y separación entre páginas. | Preservar cobertura completa y presupuesto de subrequests; no comparar páginas parciales como catálogo completo. |
| Monitoreo | `RestockService._run()` y `_deliver()` son bucles asyncio distintos; `create_task`, eventos y sleeps. | `scheduled()` por ciclo y outbox persistente. No queda un bucle vivo entre invocaciones. |
| Caché | Memoria, `provider_catalog_cache` y SQLite persistente; coalescencia mediante locks de proceso. | D1 y versionado; locks locales no coordinan isolates. |
| Stock/eventos | `RestockStore`: fotografía, revisión, token de consulta, eventos estables por proveedor/producto/revisión. | Mantener transiciones y reservas atómicas en el nuevo repositorio. |
| Avisos | Cola SQLite, leases y estados enviados/suprimidos/inciertos; envío separado de consultas. | Portar outbox y recuperación. No reenviar automáticamente un envío incierto. |
| Wallet | Ledger e importes exactos; balance reconstruido de movimientos bajo transacciones SQLite. | Rediseño auditado de unidades atómicas D1, sin perder historial ni protecciones. |
| Pagos | Intentos, bindings, recibos y jobs existentes. NOWPayments está en DEMO y exige transportes simulados. | Migrar almacenamiento no habilita operaciones reales ni elimina los guards. |
| IPN | `IpnApplication` y `ipn_server.py`, ruta `/payments/nowpayments/ipn`; staging dedicado, no base comercial. | Adaptador HTTP/ASGI y repositorio D1; conservar firma, límites, ACK tras commit y consulta posterior. |
| Compra/entrega | `FulfillmentCoordinator`, `DeliveryCoordinator` y purchase jobs; demostración temporal autorizada. | Trabajos acotados, reconciliación ante incertidumbre y control de destinatario; ninguna habilitación en esta fase. |
| Archivos | QR PNG local, manifests JSON, logos, cachés; catálogo de captura opcional `piggyai.sqlite3`. | Assets empaquetados u otro almacenamiento persistente; D1 no es una carpeta con SQLite. |

Los intervalos predeterminados y mínimos del código son 60 s:
`RESTOCK_INTERVAL_SECONDS` y `BITE_STORE_INTERVAL_SECONDS`. No se inspeccionaron sus
valores privados actuales. Las puertas HTTP locales usan 2.01 s entre solicitudes
en los casos revisados; deben conservarse Retry-After y pausas persistentes.
Ni cron ni polling hacen instantáneo un cambio de stock: influyen duración de
respuesta, paginación, backoff y cola de Telegram.

## 4. Python Workers: qué puede reutilizarse

Workers Python usa **Pyodide, CPython compilado a WebAssembly**, dentro del runtime
Workers; no es un contenedor Linux con venv/systemd. La entrada es un
`WorkerEntrypoint` con handlers como `fetch` o `scheduled`.
[Ejecución Python](https://developers.cloudflare.com/workers/languages/python/how-python-workers-work/),
[entrada Python](https://developers.cloudflare.com/workers/languages/python/).

La compatibilidad ha avanzado: Python Workers pasó a GA en septiembre de 2026 y
Cloudflare anuncia mejoras para clientes como HTTPX y soporte ASGI. **No corresponde
afirmar que HTTPX o Python sean incompatibles en general.** Falta certificar las
versiones y patrones concretos de JV Supply en una fecha de compatibilidad fijada.
[Anuncio oficial de GA](https://blog.cloudflare.com/python-workers-ga/).

| Dependencia actual | Evaluación |
| --- | --- |
| Python `>=3.12` | El runtime viene dado por compatibilidad/Pyodide, no por copiar el venv Windows. Verificar versión exacta y APIs usadas. |
| `python-telegram-bot==22.8` | Candidato a reutilizar modelos/renderizado y parte de handlers; polling, ciclo de vida y estado global necesitan adaptación. Importación, transporte y CPU no probados aquí. |
| `httpx==0.28.1` | Hay soporte moderno de networking; validar transporte, timeouts, cancelación y streaming de esta versión, no asumir que todos sus usos se comportan igual. |
| `python-dotenv==1.2.2` | El paquete no resuelve configuración desplegada. Usar bindings/secrets; no subir `.env`. |
| `Pillow==13.0.0` | Depende de código nativo. No se confirmó una rueda compatible de esta versión exacta para el runtime elegido. Normalizar imágenes/QR por petición también consume CPU. |
| `zxing-cpp==3.1.1` opcional | Extensión C++; compatibilidad WebAssembly exacta no demostrada. No quitar la validación del QR para sortear este bloqueo. |
| `uvicorn==0.54.0` opcional | En Workers no se arranca su servidor ni Caddy/systemd: usar integración ASGI del runtime, conservando las garantías del receptor. |
| `sqlite3`, pathlib, backup SQLite | Un archivo accesible en un filesystem del runtime no equivale a persistencia D1. Sustituir repositorios, no solo el nombre del archivo. |
| `asyncio.to_thread` | El código lo utiliza ampliamente; la documentación de stdlib marca `threading` como no funcional. Debe retirarse ese supuesto o demostrarse soporte en la versión elegida. |

Cloudflare admite paquetes Python puros y compilaciones compatibles PyEmscripten/
Pyodide; una rueda Windows/Linux nativa no basta.
[Paquetes](https://developers.cloudflare.com/workers/languages/python/packages/).
La documentación de stdlib permite Decimal y enumera las limitaciones de threads.
[Biblioteca estándar](https://developers.cloudflare.com/workers/languages/python/stdlib/).

Las reglas puras —Decimal, precios, normalización, textos, deduplicación y política
de estados— son las piezas con mayor posibilidad de reutilización. No se propone
reescribirlas gratuitamente en JavaScript ni convertir dinero a float.

## 5. Límites gratuitos verificados

Foto documental a la fecha de consulta; revisar de nuevo antes de una decisión.

| Recurso | Workers/D1 Free |
| --- | --- |
| Invocaciones/solicitudes Workers | 100,000/día por cuenta |
| CPU HTTP y cron | 10 ms por invocación |
| Memoria Worker | 128 MB |
| Subrequests externos | 50 por invocación; conexiones salientes simultáneas: 6 |
| Cron Triggers | 5 por cuenta |
| Bundle Worker sin comprimir | 64 MiB según el límite vigente consultado |
| Lecturas D1 | 5,000,000 filas/día |
| Escrituras D1 | 100,000 filas/día |
| Bases D1 / almacenamiento | 10 bases; 500 MB por base y 5 GB totales |
| Consultas D1 por invocación | 50; un batch cuenta como una consulta según la documentación actual |
| Parámetros / SQL / fila D1 | 100 parámetros por sentencia; SQL 100 KB; fila/string/BLOB 2 MB |
| Recuperación D1 Free | Time Travel: 7 días |

Fuentes: [límites Workers](https://developers.cloudflare.com/workers/platform/limits/),
[precio Workers](https://developers.cloudflare.com/workers/platform/pricing/),
[límites D1](https://developers.cloudflare.com/d1/platform/limits/),
[precio D1](https://developers.cloudflare.com/d1/platform/pricing/).

**CPU no es tiempo de red:** esperar una respuesta HTTP no consume ese presupuesto
de CPU. Un cron tiene hasta 15 minutos de duración de pared, pero Free sigue con
10 ms de CPU. `waitUntil` después de HTTP tiene una ventana acotada, de hasta 30 s;
no convierte tareas en procesos permanentes. Estos límites no prueban que el JSON,
Decimal, SQL y tratamiento de imágenes del bot entren en presupuesto.
[Límites de ejecución](https://developers.cloudflare.com/workers/platform/limits/).

El cron `* * * * *` admite una planificación cada minuto. Los 60 s **no están
prohibidos por el plan**; faltan recursos y mediciones para demostrar que todo el
trabajo termine correctamente a ese ritmo. Usar UTC, leases y detección de atrasos;
no asumir intervalos exactos ni ausencia de solapamientos.
[Cron oficial](https://developers.cloudflare.com/workers/configuration/cron-triggers/).

Las cuotas diarias son compartidas por la cuenta: crear más Workers o dividir
tablas en varias D1 no multiplica gratuitamente el presupuesto diario. Al superar
las cuotas Free se producen errores/interrupción, no una ampliación gratuita. En
finanzas hay que fallar cerrado, conservar evidencia y alertar; nunca interpretar
el fallo como pago o stock cero.
[Cuotas D1](https://developers.cloudflare.com/d1/platform/pricing/),
[cuotas Workers](https://developers.cloudflare.com/workers/platform/limits/).

## 6. Estimación de consumo: solicitudes y subrequests

### Supuestos y fórmula

Sin tráfico medido, se adopta un ejemplo: 2,000 updates Telegram/día, 500 avisos,
20 compras y 100 IPN. No son números observados. Se presupone una página por
proveedor, sin errores ni reintentos, únicamente para calcular un mínimo.

- Un proveedor cada minuto: **1,440 consultas/día**.
- Dos proveedores: **2,880 consultas/día**, 86,400 en 30 días.
- Con `p` páginas Bite Store: `HTTP_inventario = 1440 × (1 + p)`; sumar aperturas
  de producto, revisiones de stock/precio, reintentos y consultas adicionales.
- Solicitudes Workers: `1440 × K + U + W + J`, con `K` tareas periódicas, `U`
  updates, `W` IPN y `J` invocaciones adicionales de despacho/recuperación.

Ejemplo futuro con cinco cron (dos inventario, avisos, conciliación y jobs),
`U=2000`, `W=100`, `J=100`: **9,400 invocaciones/día**. Con solo dos cron de
inventario: 5,080 contando los mismos U/W/J. Esto parece compatible con la cuota
de solicitudes, pero no demuestra compatibilidad con CPU, D1 o picos por ejecución.

| Actividad | Volumen ilustrativo diario | Observación |
| --- | ---: | --- |
| Lecturas de catálogo proveedor | >=2,880 HTTP | Aumentan con páginas y verificaciones al abrir/comprar. |
| Telegram para interacción | ~4,000 HTTP | Supuesto de dos operaciones por update, no medición de los handlers. |
| Avisos privados | >=500 HTTP | Una entrega por destinatario/evento; más si medios/reintentos seguros. |
| Entregas | >=20 HTTP | Solo futuro autorizado; respuesta incierta exige revisión. |
| Consultas de pago | >=100 HTTP | Ejemplo; IPN es distinto de consulta oficial posterior. |
| Compras a proveedores | >=20 HTTP | Solo futuro, tras autorización; nunca reintentar ciegamente. |

Estas llamadas salientes no son automáticamente otras tantas solicitudes
**entrantes** facturables a Workers, pero sí consumen sus límites por invocación.
No se suman a los 100,000/día como si fueran webhooks nuevos.
[Modelo de solicitudes](https://developers.cloudflare.com/workers/platform/pricing/).

Un envío a muchos usuarios debe paginarse. El código actual limita a diez intentos
por ciclo y mantiene cadencia global; portar ese código requiere contar también
lecturas/escrituras de reserva, idioma, auditoría y confirmación. No enviar un
fanout completo ignorando el límite de subrequests ni cambiar límites Telegram.

## 7. El bloqueo medible de D1: inventario reescrito cada minuto

`restock_store.py`, método `record`, ejecuta un UPSERT por **cada producto**:
reescribe stock, `verified_at` y JSON aunque no hayan cambiado. También actualiza
el estado del proveedor y su caché. Esto es correcto para su SQLite local; es
costoso si se traslada literalmente a D1 Free.

Sea `P` el total de productos recibidos de ambos proveedores. Con 1,440 ciclos:

`escrituras mínimas solo de filas de inventario = 1440 × P`

| Productos totales de ejemplo | Filas de inventario escritas/día |
| ---: | ---: |
| 50 | 72,000 |
| 69 | 99,360 |
| 70 | 100,800 |
| 291 | 419,040 |

El escenario de 291 corresponde a 122 + 169, cifras históricas del contexto;
**no se verificó que sigan siendo los tamaños actuales**. Con ese escenario el
presupuesto se agotaría aproximadamente a las **5 h 44 min**, incluso antes de
contar cualquier otra escritura: `100000 / 291 ≈ 343.6 ciclos`. El momento real
sería anterior al añadir el resto y depende del volumen verdadero.

Esto no es consumo D1 medido ni un fallo actual de SQLite: es el resultado de
aplicar el límite publicado al patrón comprobado del código.

Otros efectos del port literal: un SELECT previo por producto; updates de poll,
éxito y caché; eventos; notificaciones; registros financieros e índices. Un batch
reduce llamadas y viajes de red, **no elimina las filas escritas**. Los índices
también pueden ampliar el contador de escritura.
[Contabilidad D1](https://developers.cloudflare.com/d1/platform/pricing/).

### Presupuesto ilustrativo más amplio

Los coeficientes de las filas comerciales son supuestos de planificación. No se
han perfilado queries; no se incluyen todas las amplificaciones de índices/triggers.

| Grupo | Supuesto | Lecturas/día | Escrituras lógicas/día |
| --- | --- | ---: | ---: |
| Inventario | 291 productos × 1,440 ciclos | 419,040 SELECT de fotografía anterior | 419,040 |
| Sync/caché | 3 operaciones equivalentes × 2,880 | ~8,640 | ~8,640 |
| Clientes | 2,000 × 50 lecturas / 3 escrituras | ~100,000 | ~6,000 |
| Avisos | 500 × 10 lecturas / 8 escrituras | ~5,000 | ~4,000 |
| IPN | 100 × 5 lecturas / 5 escrituras | ~500 | ~500 |
| Pagos/pedidos | 20 × 30 lecturas / 25 escrituras | ~600 | ~500 |
| **Total del escenario** | Parcial, no medición | **~533,780** | **~438,680** |

Las lecturas parecen holgadas solo bajo esos supuestos. Consultas sin índice o
sumar historiales extensos de Wallet pueden multiplicarlas; D1 mide filas
examinadas, no únicamente filas devueltas. La caché JSON por proveedor también
puede acercarse al tamaño máximo de una fila si crecen descripciones/catálogos.

Para intentar Free preservando 60 s, haría falta **otro diseño de persistencia**:
frescura por fotografía/proveedor y actualizaciones por producto solo cuando
cambien datos, sin perder verificación de stock ni detección de cambios. Como
escenario, 300 cambios/día en vez de 419,040 UPSERT dejarían unas 19,940 escrituras
lógicas en el mismo presupuesto. No es un resultado demostrado: habría que medir
`rows_read`/`rows_written`, eventos e índices, y reservar margen suficiente.
[Metadatos D1](https://developers.cloudflare.com/d1/worker-api/return-object/).

## 8. SQLite → D1: estructura candidata y cambios necesarios

La inspección de los **19 archivos SQL** de `jv_supply/db` encontró 48 nombres
distintos de tablas y 84 nombres de triggers. Incluyen versiones históricas y
esquemas DEMO; **no representan un conteo de tablas activas en producción**. La
versión local de migración es 17. No se ejecutó ningún SQL sobre datos reales.

| Grupo | Elementos | Tratamiento futuro |
| --- | --- | --- |
| Usuarios/catálogo | users, providers, categories, products, preferencias, chats | Tipos SQLite y claves candidatas a conservar; adaptar acceso y sesiones. |
| Inventario | restock_sync/inventory/events/batches, provider_catalog_cache | Mantener identidad de proveedor, revisiones y tokens; reducir escrituras y acotar tamaños. |
| Avisos | notification_events/deliveries/preferences/products | Preservar unicidad usuario/evento y estados inciertos; outbox durable. |
| Wallet | wallets, wallet_movements/operations/audit y enlaces/reembolsos | Conservar historia, importes y trazabilidad; revisar cada operación atómica. |
| Pagos | payment_attempts/events/bindings/receipts/credits | Conservar UNIQUE, CHECK, inmutabilidad y relación con finalidad/propietario. |
| Pedido | checkout_items/fulfillments, orders/details, purchase_jobs | Preservar autorización única y estados de compra/entrega; no reactivar incertidumbres. |
| BEP20/NOWPayments | depósitos, claims, observaciones, requests/inbox/queue/audit/runtime | No convertir source=simulation en dinero real por una migración. |
| Históricos personales | personal_pay_* y payment_claims | No se ofrecen como método. Mantener referencias históricas sin reconstruir Binance Pay. |

D1 utiliza SQLite y admite gran parte de su SQL. PK, UNIQUE, CHECK, índices,
relaciones y triggers son candidatos a conservación, **no DDL ya validado en D1**.
Probar especialmente los 84 triggers, `RAISE(ABORT)`, auditoría, funciones SQL y
orden de instalación antes de concluir equivalencia.
[Compatibilidad SQL](https://developers.cloudflare.com/d1/sql-api/sql-statements/).

### Diferencia transaccional decisiva

Los repositorios actuales usan `sqlite3.Connection`, `BEGIN IMMEDIATE`, consultas,
decisiones Python y escritura dentro del mismo lock. D1 se accede mediante bindings
asíncronos y auto-commit; `batch()` permite una transacción de sentencias preparadas,
con rollback de todo el lote si una sentencia falla. No se puede reemplazar el
context manager por varios `await` independientes y asumir la misma atomicidad.
[API D1](https://developers.cloudflare.com/d1/worker-api/d1-database/).

Las guardas financieras actuales también exigen simulación y una ruta temporal
autorizada. No se debe inventar una ruta `/tmp` para engañarlas al introducir D1:
un futuro backend necesita autorización equivalente, manteniendo operaciones
comerciales desactivadas hasta otra fase explícita.

En Wallet, la comprobación de saldo se realiza en Python sobre el ledger. En un
port esa comprobación y el débito deben permanecer indivisibles. Un UPDATE que
afecte cero filas no es automáticamente una excepción que revierta un batch:
validaciones condicionales e invariantes deben implementarse y probarse dentro de
la unidad atómica, sin acreditaciones/debitos compensatorios improvisados.

No mantener una transacción D1 abierta durante una compra HTTP. Persistir claim
antes del efecto externo y resultado después; si hay timeout, conservar revisión.
Las APIs externas y Telegram no forman una transacción distribuida con D1.

### Migraciones y precisión

- No trasladar tal cual WAL, busy_timeout, conexiones locales, backups de archivo,
  rutas temporales autorizadas, `lastrowid`, `rowcount` ni el inicializador v17.
- D1 tiene FKs obligatorias en sus transacciones implícitas; migraciones que usan
  `foreign_keys=OFF` requieren otra estrategia con restricciones diferidas y pruebas
  de cascadas. No eliminar FKs para facilitar la importación.
  [Claves foráneas](https://developers.cloudflare.com/d1/sql-api/foreign-keys/).
- El importador espera SQL adaptado, no copiar `.sqlite3` como un archivo desplegado.
  Sus instrucciones eliminan BEGIN/COMMIT explícitos. Aquí no se generó ningún dump.
  [Importación/exportación](https://developers.cloudflare.com/d1/best-practices/import-export-data/).
- Los importes BEP20 de 18 decimales se conservan como unidades enteras canónicas
  en TEXT; pueden exceder el entero seguro de JavaScript. No convertirlos en Number.
  Los centavos Wallet actuales tienen un límite inferior a ese rango, pero deben
  preservarse y comprobarse también las conversiones por FFI y exportación.
  [Tipos y resultados D1](https://developers.cloudflare.com/d1/worker-api/return-object/).
- Las sesiones D1 ayudan a consistencia secuencial si se usan réplicas; no sustituyen
  una transacción financiera. Elegir lecturas primarias/bookmarks conscientemente.
  [Sesiones](https://developers.cloudflare.com/d1/worker-api/d1-database/).

Un port ingenuo de un `execute` por query supera fácilmente 50 llamadas en el ciclo
de inventario. La documentación actual cuenta un batch como una consulta para ese
límite; siguen aplicándose límites por sentencia y presupuesto de filas. No afirmar
que batch vuelve gratis o ilimitada la sincronización.
[Límites de batch](https://developers.cloudflare.com/d1/platform/limits/).

## 9. Telegram, IPN y recuperación en una arquitectura por eventos

Telegram admite webhooks HTTPS con `secret_token` y reintenta entregas fallidas.
No se puede usar `getUpdates` simultáneamente con el webhook del mismo bot.
Una futura prueba debe usar otro token y deduplicar `update_id` persistentemente,
sin conectar por accidente el token productivo a dos recorridos.
[Bot API oficial](https://core.telegram.org/bots/api#setwebhook).

Para IPN, preservar HMAC-SHA512, canonicalización, comparación constante, tamaño,
asociación inequívoca y ACK solo tras commit. Un fallo de cuota D1 debe impedir ACK
de un evento no guardado. La recuperación necesita consultas oficiales posteriores;
un webhook, TXID o importe coincidente no autoriza por sí mismo una compra.

Los tokens y mensajes de conversaciones actuales no sobreviven automáticamente
entre isolates. Deben persistirse propietario, chat, mensaje, sesión, etapa y TTL
sin alterar los controles de autorización. Tampoco el `asyncio.Lock` local evita
que dos Workers compren o notifiquen simultáneamente: la reserva tiene que ser D1.

Inventario, avisos y compra/entrega necesitan checkpoints. Un cron atrasado no debe
publicar eventos vencidos ni reproducir todo el catálogo como nuevo. Si se interrumpe
un envío después de que Telegram pudo aceptarlo, se conserva `uncertain`/revisión:
no es posible garantizar envío exactamente una vez únicamente con una transacción
de base. Las cuatro entregas históricas inciertas no se resuelven migrándolas.

Una cola con recuperación por cron cada minuto puede añadir hasta un ciclo de
espera normal, más atrasos. Para futura entrega rápida haría falta un disparo
inmediato separado tras autorización, con job persistente y cron de recuperación;
`waitUntil` por sí solo no es garantía de compra ni entrega completadas.

## 10. Copias y continuidad financiera

D1 ofrece Time Travel y exportación, pero no equivalen a una copia externa de
largo plazo. Restaurar la base cancela operaciones en curso y puede retroceder
el registro de un pago, compra o mensaje ya ejecutado fuera de Cloudflare.
Antes de reanudar hay que reconciliar efectos externos; nunca relanzar jobs solo
porque reaparecen como pendientes en un respaldo.
[Time Travel](https://developers.cloudflare.com/d1/reference/time-travel/).

Si algún día se autoriza migrar datos: copia consistente cifrada de SQLite,
manifiesto de integridad, importación de ensayo, comparación de movimientos/saldos,
IDs y estados, prueba de restauración y un corte con **un único escritor financiero**.
Nada de dual-write improvisado ni borrado de SQLite/historial para caber en Free.

## 11. Comparación de opciones

| Opción | PC apagada | Costo y continuidad | Cambio requerido | Seguridad/operación | Evaluación |
| --- | --- | --- | --- | --- | --- |
| A. Todo Workers + D1 | Sí, si se completa el port | $0 solo dentro de cuotas; Free puede interrumpirse | Muy alto: repositorios, sesiones, scheduling, archivos, transacciones | Revalidación integral financiera y recuperación distribuida | No recomendable como migración actual; prototipo futuro condicionado. |
| B. Workers Telegram/IPN + backend alojado | Sí, solo si backend también está alojado | Suma de ambas plataformas; gratuidad total no demostrada | Medio/alto: fronteras HTTP y autenticación servicio-a-servicio | Separación útil, pero añade doble infraestructura y coordinación | No simplifica el alojamiento gratuito de los monitores/SQLite. |
| C. Workers receptor + bot Windows actual | **No** | Puede recibir eventos con PC apagada, pero no procesar la tienda completa | Medio para un inbox seguro | Cola pendiente, retención limitada y backend ausente | No cumple el objetivo de independencia total. |
| D. VM Linux Always Free + SQLite | Sí, mientras la VM permanezca disponible | $0 si todos los recursos son elegibles; sin promesa de continuidad | Bajo/medio: entorno, servicio, backups y ensayo Linux | Conserva transacciones y arquitectura; exige administración y monitoreo | Primera alternativa a evaluar para reutilizar JV Supply. |
| E. Render Free manteniendo SQLite | No garantiza continuidad de monitores | Suspensión y filesystem efímero | Cambiar DB/scheduling para compensarlo | Riesgo incompatible con SQLite financiero local | Descartado para conservar esta arquitectura. |

### Alternativa gratuita verificable: Oracle Always Free

La oferta consultada incluye E2.1.Micro AMD (1 GB RAM) y Ampere A1 (equivalente
2 OCPU/12 GB, no los antiguos 4 OCPU/24 GB). No hay capacidad gratuita garantizada.
Oracle puede recuperar instancias consideradas inactivas durante siete días;
un bot de carga baja está expuesto. No generar carga artificial para eludirlo.
[Recursos y condiciones oficiales](https://docs.oracle.com/en-us/iaas/Content/FreeTier/freetier_topic-Always_Free_Resources.htm).

Antes de usar una VM, medir RAM/CPU del bot y receptor, validar espacio persistente
y ensayar respaldo externo/restauración. No se demostró que una forma de 1 GB baste
para todas las cargas de este proyecto.

Distinguir Always Free de créditos de prueba que vencen. Registro, tarjeta/identidad,
región y admisión del propietario desde Honduras siguen sin comprobarse. No se creó
cuenta ni se asegura que vaya a ser aceptada; revisar etiquetas gratuitas y límites
sin contratar recursos pagados.
[Free Tier oficial](https://docs.oracle.com/en-us/iaas/Content/FreeTier/freetier.htm).

Render documenta suspensión tras 15 minutos sin tráfico entrante y pérdida de
archivos locales en reinicio/redeploy; Free no ofrece disco persistente y su
Postgres gratuito expira. Mantener artificialmente despierto el proceso no resuelve
persistencia ni convierte el plan en servicio financiero continuo.
[Limitaciones oficiales Render](https://render.com/docs/free).

## 12. Costos que podrían aparecer

- Workers Paid tiene suscripción mínima publicada de USD 5/mes más consumo adicional;
  adoptar ese plan incumpliría el requisito de usar exclusivamente Free.
  [Precio oficial](https://developers.cloudflare.com/workers/platform/pricing/).
- Dominio propio, si se decide utilizarlo; `workers.dev` permite pruebas sin comprar
  dominio, aunque Cloudflare recomienda dominio/ruta propios para uso crítico.
  [workers.dev](https://developers.cloudflare.com/workers/configuration/routing/workers-dev/).
- Otros productos de almacenamiento, colas o coordinación, si se añaden: no están
  presupuestados ni son una solución gratuita asumida en esta auditoría.
- Respaldos externos, almacenamiento que crece, monitorización, administración y
  desarrollo del port; un plan de cómputo a $0 no elimina ese costo de trabajo.
- Recursos no elegibles o excesos en una cuenta VM pagada. No presupuestar créditos
  temporales como alojamiento gratuito permanente.
- Comisiones de pago, red/liquidación y costo de productos siguen existiendo aunque
  el hosting sea gratuito. No cambian precios ni el margen actual del 30 %.

## 13. Plan por etapas, sin ejecutar en esta fase

1. **Decidir ruta:** para conservar código y reducir riesgo, comprobar primero
   elegibilidad/capacidad y condiciones de una VM gratuita. Si no resulta aceptable,
   decidir conscientemente si se financiará un hosting o el desarrollo del port.
2. **Si se elige VM:** futuro ensayo Linux aislado con DB temporal y token de pruebas,
   dependencias exactas (ARM si corresponde), servicio y backups. Mantener dinero
   real apagado. No mover ni duplicar el bot productivo hasta una aprobación posterior.
3. **Si se insiste en Workers Free:** autorizar primero un prototipo aislado, sin
   datos comerciales ni pagos. Probar dependencias y un ciclo completo de inventario
   sintético de ambos proveedores dentro del límite de CPU, incluyendo catálogo grande.
4. Diseñar repositorios D1 y unidades atómicas; persistir sesiones y leases. Validar
   esquema/trigger/FK y todos los casos financieros con datos falsos.
5. Reducir escrituras repetidas de inventario con una fotografía/frescura coherente;
   medir cuotas reales durante varios días y en picos, preservando los 60 s y sin
   reducir seguridad de stock. No confundir un promedio bajo con ausencia de picos.
6. Añadir webhook de bot de prueba e IPN simulado, outbox y jobs recuperables. Medir
   CPU p95/p99, RAM, filas D1, subrequests, antigüedad de stock y retrasos de cola.
7. Solo tras pasar puertas de aceptación, elaborar una migración de datos/corte/
   rollback separada. Cualquier activación comercial requiere otra autorización.

### Pruebas mínimas futuras

- Importar todas las dependencias exactas y verificar assets/QR sin retirar validación.
- Conservar los 1,495 casos y adaptar su backend sin eliminar comprobaciones; las
  pruebas CPython/SQLite actuales no certifican automáticamente Pyodide/D1.
- Dos consumidores del mismo update/job/depósito; saldo insuficiente concurrente;
  batch que falla al final; callback repetido y fuera de orden; respuesta de pago
  antigua; misma evidencia para recarga y compra; ninguna entrega a otro usuario.
- Corte de isolate antes/después de compras, commit y envío; reinicio con mensajes
  inciertos; una reposición válida posterior; polling de un proveedor mientras falla otro.
- 429/Retry-After, API lenta, páginas incompletas, respuestas fuera de orden, stock
  cambiado al comprar, imágenes/JSON grandes y ráfagas de destinatarios.
- Alcanzar cuotas Free en un ensayo controlado: no pérdida de IPN confirmado ni
  falsa aprobación; restaurar y reconciliar efectos externos sin repetir compras.
- Migración/restauración sintéticas con igualdad de movimientos, saldos y estados.

## 14. Qué falta para poder demostrar viabilidad

No se verificaron: tamaño/datos comerciales actuales; tráfico de clientes y
suscriptores; páginas reales por consulta; CPU/RAM del runtime Workers; ruedas
exactas de Pillow/zxing; cambios diarios de inventario; amplificación de índices;
acceso de proveedores desde IPs Cloudflare; política de IP y región de servicios
financieros; disponibilidad de cuenta/capacidad gratuita para el propietario.

La falta de esas mediciones no borra los bloqueos ya comprobados: el programa
residente necesita otro ciclo de vida, los repositorios no hablan D1 y el UPSERT
por producto/minuto supera el presupuesto con más de 69 productos antes de otros
usos. Por ello **no hay autorización técnica para trasladar hoy la tienda a
Workers + D1 Free**, y no se puede prometer 24/7 a costo cero con este código.

## 15. Entrega de esta fase

Único archivo creado: `docs/VIABILIDAD_CLOUDFLARE_JV_SUPPLY.md`.
Sin cambios de Python, `.env`, pruebas, SQLite, Wallet, QR, checkout, proveedores,
precios o notificaciones. Sin servicios desplegados ni operaciones comerciales.
No fue necesario ejecutar Python ni la suite para este cambio documental.
