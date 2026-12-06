# Auditoría del estado real de JV Supply

## Alcance y fecha de la evidencia

Auditoría del 4 de noviembre de 2026 en Honduras. Las fechas técnicas siguientes
son UTC del **5 de noviembre**, salvo indicación contraria. La inspección de SQLite
comenzó a las **00:38:50 UTC** (18:38:50 de Honduras). El corte cuantitativo del
informe es **00:44:39 UTC**. Son fotografías temporales, no constantes del sistema.

No se inició, detuvo ni reinició JV Supply. No se ejecutaron comandos de Telegram,
getUpdates, compras, verificaciones financieras externas ni envíos de prueba. No
se modificaron código de producción, configuración, tareas, QR, precios ni datos
comerciales. Las escrituras de inventario y notificaciones observadas pertenecen
al bot que ya estaba funcionando.

Método: revisión de fuentes, consultas `node:sqlite` con `readOnly:true`,
`PRAGMA query_only=ON`, transacciones cortas de lectura y cierre de conexiones.
No se ejecutó `Database.initialize()`, que sí podría migrar/escribir. Las claves
solo se leyeron en memoria para seleccionar el ámbito correcto de los proveedores
y para dos intentos GET autorizados. No se publican claves, direcciones, nombres
de usuarios, productos, IDs de chats, mensajes ni referencias financieras.

La configuración informada procede de `.env` y del entorno del diagnóstico,
respetando precedencia del entorno. **No se pudo inspeccionar el entorno ni el
código ya cargado en la memoria del bot manual**. La revisión de archivos describe
el código del disco; la actividad persistida aporta la evidencia de ejecución.

## Matriz de resultados

| COMPONENTE | ESTADO | EVIDENCIA | PROBLEMA | ACCIÓN RECOMENDADA |
| --- | --- | --- | --- | --- |
| Una sola instancia de JV Supply | NO VERIFICADO | CIM devuelve acceso denegado | No hay evidencia suficiente de cantidad de instancias | Consultar procesos desde la cuenta del propietario, sin iniciar otro bot |
| Respuesta interactiva de Telegram | NO VERIFICADO | El propietario informa que responde; no se enviaron comandos | No se comprobó directamente polling/comandos | Revisar manualmente una consulta inocua en Telegram |
| Persistencia de sincronización Canboso | VERIFICADO EN VIVO | Revisiones 925→929 y nuevas horas de éxito | Ningún fallo persistido en los cortes examinados | Mantener observación y frecuencia actual |
| Persistencia de sincronización Bite Store | VERIFICADO EN VIVO | Revisiones 732→735, pausa local y recuperación | Un ciclo no consultó por `provider_cooldown` | Revisar coordinación entre planificador y límite local |
| GET independiente a proveedores | NO VERIFICADO | Un intento por proveedor terminó en `EACCES`, sin respuesta HTTP | Restricción de red de Codex | Si hace falta contrastar respuestas crudas, repetir lectura desde PowerShell local |
| Integridad de catálogo/caché/inventario | VERIFICADO EN VIVO | 287 productos de fotografía; cero diferencias de stock conocido con inventario | Hay registros históricos ausentes y cuatro stocks desconocidos | No convertir ausencias o incertidumbre en cero |
| Nueva reposición durante la auditoría | NO VERIFICADO | No apareció un evento nuevo ni un aumento entre fotografías comparadas | No ocurrió un caso observable | Mantener cobertura simulada y observar el próximo caso natural |
| Disminución de stock Bite Store | VERIFICADO EN VIVO | Una disminución entre muestras, sin nuevo evento de reposición | Ninguno observado en ese caso | Conservar la separación entre aumentos y bajadas |
| Notificaciones privadas | VERIFICADO EN VIVO | Cuatro nuevas entregas con acuse persistido entre los cortes | Cola pendiente antigua; recepción visual no inspeccionada | Revisar latencia y planificación por destinatario |
| Canal de notificaciones | DESHABILITADO INTENCIONALMENTE | `RESTOCK_CHANNEL_ENABLED=false`; entregas registradas de tipo privado | No es un fallo de envío al canal | No habilitarlo durante esta auditoría |
| Duplicados de evento/destinatario | VERIFICADO EN VIVO | Cero claves duplicadas y cero entregas sent sin acuse | Esto no demuestra ausencia de duplicados visuales externos | Conservar UNIQUE, reservas y tratamiento de incertidumbre |
| Entregas inciertas | VERIFICADO EN VIVO | Cinco, todas sin acuse y con un intento | Una es más reciente que las cuatro históricas | Conservar estados; revisión administrativa sin reenvío ciego |
| Categorías, búsqueda, páginas y botones | VERIFICADO CON PRUEBAS | Código existente y suite histórica de 1,495 pruebas OK | No se recorrieron esas pantallas en vivo | Validación manual desde la cuenta del propietario |
| Precios guardados de checkout | VERIFICADO EN VIVO | 19/19 coinciden con costo ×1.30 y ROUND_HALF_UP a centavos | No se contrastó el texto actualmente visible en Telegram | Mantener precios; contrastar una ficha manualmente |
| SQLite e integridad referencial | VERIFICADO EN VIVO | Esquema 17, WAL, quick_check=ok, cero fallos FK | No prueba ausencia de futuros bloqueos | Conservar respaldos y consultas breves |
| Usuarios, Wallet y contabilidad existentes | VERIFICADO EN VIVO | Registro/Wallet presentes; cero movimientos monetarios y sin duplicados contables | Casos reales de débito/crédito no evaluables con un ledger vacío | No crear movimientos para probar en producción |
| Mi Cuenta, saldo e historial visual | VERIFICADO CON PRUEBAS | Renderizadores existentes y suite histórica | Sin recorrido de Telegram durante esta auditoría | Revisar manualmente sin alterar datos |
| Compra con Wallet y recarga automática | DESHABILITADO INTENCIONALMENTE | Interfaz DEMO y conciliación limitada a simulación temporal | No es un circuito de dinero real habilitado | Mantener bloqueos hasta validación y autorización explícitas |
| Verificador BEP20 y atribución | VERIFICADO CON PRUEBAS | Pruebas simuladas existentes; 39 comprobaciones SQL en memoria aprobadas ahora | Dirección compartida no prueba propiedad del depósito | Exigir atribución independiente y fuente real confiable |
| RPC y cotización real BEP20 | DESHABILITADO INTENCIONALMENTE | Lectura RPC false, sin endpoint ni tasa USD/USDT configurados | No hay importe real exigible validado | No presentar USD=USDT ni activar recepción comercial |
| QR y dirección copiable | VERIFICADO CON PRUEBAS | Imagen configurada presente; lector y validación de destino en el código | No se pudo decodificar de nuevo desde Python | Mantener validación existente y advertencia DEMO |
| NOWPayments / recepción IPN real | DESHABILITADO INTENCIONALMENTE | Cinco banderas comerciales false, IPN false; componentes separados del bot | No existe evidencia de endpoint comercial publicado/operativo | Ensayo staging antes de cualquier activación |
| Purchase jobs / entrega de productos | DESHABILITADO INTENCIONALMENTE | Cero jobs/pedidos; coordinadores restringidos a simulación | No hay compra o entrega comercial validada | No activar proveedores ni entrega real |
| Python ejecutable desde Codex | ERROR CONFIRMADO | El launcher no puede acceder al Python base: Acceso denegado | Impide importar dependencias y ejecutar unittest aquí | Ejecutar validación desde PowerShell del propietario |
| Tarea JVSupply-Autostart desactivada | NO VERIFICADO | Consulta ScheduledTasks/CIM denegada | No se confirmó Enabled ni conflicto con supervisor | Consultar todas las tareas coincidentes desde Windows |

`VERIFICADO CON PRUEBAS` distingue evidencia de simulaciones de operación real.
Donde se menciona la suite Python, la evidencia es histórica; no se ha vuelto a
ejecutar en esta sesión. No se atribuye un fallo del proveedor a un bloqueo local.

## RESTOCK EN VIVO — CANBOSO Y BITE STORE

### Actividad e intervalos observados

Las revisiones crecen por fotografía aceptada, incluso sin cambios; no son el
número de reposiciones. La siguiente secuencia procede de lecturas de la base
activa. Los tiempos de consulta son `last_success-last_attempt`: incluyen acceso
coordinado, HTTP, paginación y persistencia; **no son mediciones puras de HTTP**.

| Proveedor | Inicio de intento UTC | Éxito UTC / resultado | Duración observada |
| --- | --- | --- | ---: |
| Canboso | 00:40:18.526 | 00:40:25.117 | 6.591 s |
| Canboso | 00:41:18.540 | 00:41:23.942 | 5.401 s |
| Canboso | 00:42:18.541 | 00:42:22.583 | 4.042 s |
| Canboso | 00:43:18.544 | 00:43:21.971 | 3.427 s |
| Canboso | 00:44:18.552 | 00:44:22.709 | 4.158 s |
| Bite Store | 00:40:18.553 | 00:40:25.417 | 6.864 s |
| Bite Store | 00:41:18.554 | 00:41:27.057 | 8.503 s |
| Bite Store | 00:42:18.554 | provider_cooldown; próxima oportunidad 00:43:18.565 | Sin consulta HTTP atribuible a ese intento |
| Bite Store | 00:43:18.567 | 00:43:19.760 | 1.193 s |
| Bite Store | 00:44:18.568 | 00:44:21.826 | 3.259 s |

Canboso tuvo separaciones de inicio de 60.001–60.014 s en esta muestra. Bite Store
también intentó sincronizar cada minuto, pero entre los inicios de dos lecturas
exitosas hubo un tramo de **120.013 s** por la pausa local. Su inventario alcanzó
90 s de edad en una lectura intermedia; después volvió a actualizarse. Canboso
siguió avanzando durante esa pausa: no se observó bloqueo entre proveedores.

Configuración local: ambos intervalos 60 s, timeouts 15 s, restock y privadas true,
canal false, vida máxima del evento 3,600 s. No se modificó ningún intervalo.
El código usa una espera global de 3 s entre reservas Telegram y 60 s por destino
privado, compartidos entre proveedores. La frecuencia configurada no garantiza
que todas las consultas terminen cada 60 s.

**Hallazgo de coordinación:** Bite Store usa `FreshProducts` con intervalo 60 y
`wait_for_slot=False`. Ante cupo local ocupado, `run_once()` guarda una pausa de
`max(intervalo,retry_after)`: un retraso local pequeño puede aplazar otro minuto.
Competencia con navegación o desfases entre el inicio de la reserva SQLite y la
consulta son explicaciones compatibles. No se registró el origen exacto del cupo
ocupado y no se asegura cuál ocurrió. No confundir `provider_cooldown` con HTTP
429 del proveedor. La cadencia real tuvo una discontinuidad comprobada.

### Productos examinados y coherencia

| Medida al corte | Canboso | Bite Store |
| --- | ---: | ---: |
| Registrados históricamente en restock_inventory | 150 | 180 |
| Productos de última fotografía | 124 | 163 |
| IDs únicos en esa fotografía | 124 | 163 |
| Históricos ausentes de la fotografía | 26 | 17 |
| Stock positivo | 102 | 123 |
| Agotados confirmados | 18 | 40 |
| Stock desconocido | 4 | 0 |
| Diferencias de stock conocido caché/inventario | 0 | 0 |
| Inconsistencias disponibilidad/stock en fotografía | 0 | 0 |
| Última sincronización exitosa UTC | 00:44:22.709 | 00:44:21.826 |

Se compararon por identificador los **287 productos** de las fotografías, sin
mezclar proveedores ni publicar IDs. Los históricos ausentes no fueron eliminados
ni marcados como cero. En los cuatro stocks desconocidos de Canboso, una cantidad
histórica conservada no equivale a disponibilidad recién confirmada.

Se compararon además fotografías durante 130.5 s, entre 00:41:51 y 00:44:01:

- Canboso: cero altas, ausencias, aumentos, bajadas o cambios de costo observados.
- Bite Store: **una bajada de stock**, sin altas, ausencias, aumentos ni cambios de
  costo. No se creó un evento de reposición por esa bajada.
- Ningún evento nuevo en ninguno de los dos proveedores en ese intervalo.

**No se observó una reposición natural durante la auditoría.** No se inventó ni
provocó una. La persistencia de nuevas fotografías prueba actividad de los
monitores; no prueba por sí sola cada escenario de transición posible.

### Conectividad, autenticación y cobertura API

Se intentaron exclusivamente estos GET, con credenciales locales y sin mostrarlas:

- Canboso: su endpoint existente `/api/v2/telegram-buyer/products`.
- Bite Store: su endpoint existente `/v1/products`.

Ambos intentos terminaron con error local de red **EACCES**, sin código HTTP ni
cuerpo recibido. No hubo reintentos, compras, reservas ni llamadas de escritura.
No se puede afirmar a partir de ello que las claves estén mal o las APIs caídas.
Las fotografías recientes aceptadas por los monitores constituyen evidencia
indirecta de comunicación funcional del bot, no una segunda comprobación HTTP
independiente realizada por Codex.

Canboso valida `success/products` pero puede omitir filas inválidas o duplicadas.
La caché no guarda total original/metadatos de totalidad: no se demuestra cobertura
completa comercial. Bite Store recorre páginas y valida count/page/perPage/total,
IDs únicos y ventana máxima de 60 s; la evidencia actual es que su lector aceptó
las fotografías, no una nueva auditoría de páginas crudas.

No se pudo acceder a la documentación pública de Bite Store con la herramienta
web. No se certifican aquí cuotas oficiales vigentes ni webhooks de inventario.
Se mantiene el polling existente; no se presenta como instantáneo ni se propone
acelerarlo sin confirmar límites. En el código, HTTP 429 respeta Retry-After,
timeouts/errores conservan cantidades anteriores y no se convierten en stock cero.
Los errores previos pueden dejar de aparecer al siguiente éxito: `last_error`
no sustituye un historial completo de incidentes.

## Notificaciones: avance, demora e incertidumbre

Entre 00:40:44 y 00:44:39 se observaron:

| Estado de eventos / entregas del ámbito activo | Canboso inicial→final | Bite Store inicial→final |
| --- | ---: | ---: |
| Enviados con acuse persistido | 245→246 | 259→262 |
| Pendientes | 11→10 | 28→25 |
| Inciertos | 2→2 | 3→3 |
| Eventos suprimidos | 54→54 | 34→34 |
| Fallidos o en envío en los cortes | 0→0 | 0→0 |

Hay evidencia de **cuatro nuevas confirmaciones de envío** persistidas por el bot,
sin que el diagnóstico enviara mensajes. No se inspeccionaron los chats para
comprobar lectura/visualización. Los timestamps de los lotes son del intento,
no de la recepción por Telegram, así que no se inventan latencias de entrega.

Al corte quedan **35 avisos pendientes** (10 + 25), todos con producto presente y
stock positivo. Los más antiguos tienen unos **2,418 s / 40.3 minutos**. No son
avisos vencidos bajo la política actual de una hora, pero sí existe demora real.
El límite privado de un aviso por minuto para un mismo destinatario compite entre
proveedores; la audiencia observada tiene un solo usuario registrado. No hay
evidencia de justicia/equidad garantizada entre colas: puede favorecerse un
proveedor durante varios ciclos. Revisar esta política antes de prometer rapidez.

Telegram recomienda evitar más de un mensaje por segundo por chat; 60 s es una
política local más conservadora, no una cuota mínima impuesta por Telegram. Eso
no autoriza subir el caudal automáticamente ni elimina la necesidad de 429,
control global y preferencias del usuario.
[FAQ oficial de Telegram](https://core.telegram.org/bots/faq#my-bot-is-hitting-limits-how-do-i-avoid-this).

No se observaron eventos pendientes vencidos en los cortes. La recuperación
selecciona pending/retry, reserva transaccionalmente y exige mensaje confirmado
para sent. Los eventos caducados se suprimen persistentemente, no se borran.
Las lecturas repetidas no duplicaron filas: cero duplicados de
proveedor/ámbito/producto/revisión y de evento/destinatario.

Esto **no prueba entrega exactamente una vez**. Telegram y SQLite no comparten
transacción, y tampoco demuestra que nunca haya habido dos mensajes visualmente
parecidos por eventos legítimos sucesivos. No se hizo una prueba de reinicio en
producción. Las pruebas existentes sí cubren reservas, reinicios y envíos ambiguos
con simulaciones; su ejecución nueva quedó bloqueada por Python.

### Quinta entrega incierta

Las cuatro del 1 de noviembre permanecen: una de Canboso y tres de Bite Store.
Se encontró **otra de Canboso**, con intento a las **00:25:27.778 UTC del 5 de
noviembre** (4 de noviembre, 18:25:27 en Honduras), anterior al inicio de esta
auditoría. Las cinco tienen `delivery_unknown`, ningún identificador de mensaje
confirmado y un intento. No se observaron nuevas incertidumbres durante la ventana.

No existe información suficiente para distinguir timeout de otra excepción
ambigua ni para saber si Telegram mostró ese mensaje. No se atribuye al supervisor
sin evidencia. Se conserva el estado y no se autoriza un reenvío automático.
Los acuses nuevos posteriores demuestran que no bloquea toda la cola.

El botón privado existente apunta a `catalog:show:<clave>`; el enlace del canal
usa `/start restock_<clave>` en JV Supply. La clave incluye proveedor e ID original.
Se revisaron los handlers y pruebas de apertura exacta; no se pulsaron botones en
Telegram. Una variación legítima de stock entre aviso y apertura puede cambiar la
disponibilidad: la ficha/cantidad deben volver a pasar por la política de frescura.

## Catálogo, precios, cuentas y datos

El margen local es **30 % de recargo sobre costo**, no 30 % de margen neto sobre
venta. La fórmula es costo × 1.30, con Decimal y ROUND_HALF_UP. No hay reglas
persistidas de precio manual ni recargo particular de producto, categoría o
proveedor. Se contrastaron **19 cotizaciones guardadas** de checkout con costo
guardado y precio unitario: 19 coincidencias, cero diferencias. El cálculo auxiliar
usa enteros BigInt y escala decimal; no float monetario. No se recotizaron ni
reescribieron productos.

Esto no compara las 287 ofertas con una respuesta HTTP independiente, ni prueba
que una pantalla Telegram ya abierta haya refrescado su precio. Los archivos
actuales consultan reglas de SQLite, revalidan stock/precio en cantidad/método y
evitan iniciar compra con stock no verificado. La caché ordinaria admite hasta
60 s; una foto reciente sigue siendo una foto, no una reserva. Fallos reales del
proveedor invalidan frescura sin borrar cantidades. Históricos ausentes y stock
desconocido deben seguir diferenciados de agotados.

Categorías, búsqueda, paginación, idioma, ficha íntegra, cantidades y navegación
tienen pruebas existentes en `test_storefront`, `test_public_catalog_ui`,
`test_purchase_conversation` y afines. No se ejecutó su recorrido interactivo
en vivo. Mi Cuenta toma datos de usuario y Wallet; el saldo de presentación no
genera crédito. No se modificó su diseño.

SQLite activa: **user_version 17**, igual que SCHEMA_VERSION del código; WAL,
quick_check ok, cero violaciones de claves foráneas. Las transacciones cortas de
lectura terminaron sin SQLITE_BUSY. No se realizó un estrés sobre la base real
ni se concluye que nunca se bloquee. Los IDs se compararon en memoria y solo se
reportan agregados.

Hay un usuario y una Wallet, cero movimientos monetarios, dos operaciones Wallet,
cero pedidos, cero purchase jobs y cero recibos de pago. No hay saldos negativos ni
claves financieras duplicadas observables; con tablas monetarias vacías esto no
valida todos los escenarios reales de contabilidad. No se crearon filas de ensayo.

Los intentos conservan historia: 9 Binance Pay y 13 BEP20; **no implica que Binance
Pay siga ofrecido**. El menú normal del código es Wallet / USDT (BEP20), y el modo
histórico se limita a fixtures temporales. Los callbacks retirados tienen pruebas.
Se encontraron 16 intentos aún pending cuya fecha ya pasó: `get()` expira de forma
diferida dentro de transacción. No se llamó a ese método durante la auditoría
porque escribe. No son 16 pagos acreditados: no hay recibos. Al mostrar un estado,
debe aplicarse el vencimiento o etiquetarlo por su fecha, sin borrar historia.

## Pagos y entregas: qué funciona y qué no

- **Wallet en producción:** lectura de saldo/historial y solicitudes persistentes.
  El checkout de compra es DEMO; recibir texto o pulsar un botón no debe producir
  un débito comercial. `PaymentReconciliation._authorize()` exige simulación,
  SQLite temporal y administrador autorizado.
- **Ajustes internos de Wallet:** existe `admin_adjustment`, autorizado por ID y
  transaccional, capaz de escribir si se invoca desde una integración interna.
  No está expuesto por los handlers públicos revisados y no se invocó. No se
  afirma que todo método de bajo nivel sea físicamente incapaz de escribir.
- **BEP20:** dirección compartida y archivo QR presentes; red BSC 56 y verificador
  de contrato/logs/recibo/confirmaciones existentes. Lectura RPC desactivada, sin
  endpoint ni cotización USD/USDT configurados en el diagnóstico. No hay solicitud
  comercial de USDT exigible. No se consultó blockchain ni se decodificó de nuevo
  el QR; el código conserva validación original/derivada y `<code>` para destino.
- **Atribución:** un TXID y una coincidencia de importe a una dirección compartida
  no prueban propiedad ni asociación al pedido. No hay una fuente real activada
  que cierre ese requisito. Recarga y compra directa deben seguir separadas.
- **NOWPayments:** cliente, firma IPN, cola y flujo existen como DEMO. Las cinco
  banderas REAL_CREATE/CREDIT/PURCHASE/DELIVERY/OUTGOING están false; el modelo
  actual rechaza activarlas. La base comercial no tiene nowpayments_requests,
  nowpayments_inbox ni las tablas de atribución DEMO: se preparan en entornos
  exclusivos, no significa una migración comercial fallida.
- **IPN:** ruta en código `/payments/nowpayments/ipn`; HMAC SHA-512 y comparación
  constante, límite 65,536 bytes, persistencia antes del acuse y procesamiento
  diferido. Receptor de staging separado con nombre/guardia de base exclusiva.
  No se verificó un servicio HTTPS publicado ni se abrió ningún puerto. No se
  encontró metadata de uvicorn en este venv; es dependencia opcional pendiente
  de verificar antes de preparar un receptor real.
- **Compra y entrega:** coordinadores restringidos a simulaciones temporales,
  sin despachos ni Telegram comercial reales desde esta auditoría. Falta validar
  autorización de pago real, costos, proveedor, respuesta incierta, recuperación
  y entrega antes de una futura activación explícita. Ningún clic/TXID sustituye
  esa autorización.

## Bot, supervisor y registros

CIM de procesos y ScheduledTasks devuelven acceso denegado. No se verificó una
única instancia, la duración del proceso, su CPU/RAM, el estado Disabled de la tarea
ni que no exista otro supervisor. No se interpreta esa limitación como cero o una
instancia. Varias lecturas exitosas de inventario demuestran actividad, pero un
reinicio también conserva revisiones: no prueban uptime continuo de un mismo PID.

El log de supervisión disponible sigue teniendo solo inicio del supervisor/hijo
a las 00:04 UTC. No proporciona evidencia del estado del bot manual actual. La
configuración de logging de Python usa StreamHandler, no un archivo persistente
de la consola manual. El log `ultima_prueba.log` es de unittest, no del bot vivo:
sus advertencias y excepciones simuladas no deben presentarse como fallos actuales.
No se pudo reconstruir el historial completo de excepciones/reinicios recientes.

El venv declara Python 3.13.16, compatible nominalmente con >=3.12. Se encontraron
metadatos de python-telegram-bot 22.8, httpx 0.28.1, python-dotenv 1.2.2, Pillow
13.0.0 y zxing-cpp 3.1.1. Eso no prueba imports correctos. `python.exe --version`
falló por acceso denegado al intérprete base desde Codex; no se insistió ni se
reinstalaron paquetes. No se ejecutó `python -m jv_supply --check`, pues inicializa
SQLite aun cuando no conecte Telegram.

## Pruebas y verificaciones realmente ejecutadas

1. Varias transacciones de lectura de la base activa, con integridad, FK, stock,
   contadores, precios guardados y ausencia observable de duplicados.
2. Observador de tres muestras durante 130.5 s, sin API ni mensajes; comparación
   por ID en memoria. Detectó una bajada real en Bite Store y recuperación del
   cooldown, sin inventar aumentos.
3. `scripts/check_wallet_bep20_schema.cjs`: **39 comprobaciones SQLite en memoria,
   39 aprobadas**, sin abrir la base comercial ni ejecutar Python.
4. `.runtime/check-restock-diagnostics.cjs`: **78 sentencias SQL preparadas** y
   verificaciones sintéticas de tipos de evento, ámbito/ciclo, elegibilidad y
   acuse obligatorio, terminadas con éxito. No son 78 casos unittest.
5. Dos intentos GET independientes: ambos bloqueados localmente por EACCES.

**Pruebas Python ejecutadas ahora: 0. Nuevas pruebas Python: 0. Total estático
conservado: 1,495.** La suite completa no se ejecutó tras el acceso denegado. El
último `ultima_prueba.log` disponible corresponde al inicio 2026-11-04 22:11:17 UTC:
`Ran 1495 tests in 339.790s`, `OK`, código 0. Es evidencia histórica, no un resultado
de esta auditoría. Los fixtures focalizados revisados usan TemporaryDirectory,
SQLite aislada y HTTP/Telegram simulados. No se certificó ni ejecutó una nueva
ejecución de toda la suite en el contexto del bot manual.

## Acciones recomendadas, sin aplicar

1. **P1: latencia de avisos.** Revisar límite privado de 60 s, antigüedad de una
   hora y equidad entre proveedores. Proponer una política configurable de caudal,
   vigencia y posible consolidación; preservar eventos/auditoría. No bajar límites
   arbitrariamente ni borrar la cola para obtener cero pendientes.
2. **P1: coordinación de Bite Store.** Reproducir con reloj simulado la reserva
   persistente frente al cupo local y a navegación concurrente. Coordinar el
   siguiente inicio con el tiempo permitido real para evitar omitir un minuto por
   un desfase pequeño; conservar cuotas, single-flight y Retry-After. La causa del
   slot ocupado observado necesita esa reproducción/telemetría mínima.
3. **P1: comprobar Windows.** Verificar desde la cuenta del propietario tarea
   desactivada, procesos y hora de inicio antes de considerar estabilidad global.
   No ejecutar ni habilitar la tarea durante esa consulta.
4. **P2: quinto envío incierto.** Conservar delivery_unknown. Revisar evidencia
   administrativa si existe, sin confirmar, borrar o reenviar por suposición.
5. **P2: observabilidad.** Proponer logs persistentes saneados/diagnóstico de solo
   lectura de salud y duración del proceso. No guardar cuerpos, tokens ni datos
   de clientes. Las métricas actuales no reconstruyen incidentes ya sobrescritos.
6. **Antes de dinero real:** mantener bloqueos, cerrar atribución/cotización,
   HTTPS/IPN, rentabilidad, RPC confiable, autorización comercial y ensayo operativo.

## Validación posterior desde PowerShell

Consulta inocua del estado de Windows, desde la cuenta del propietario; no toma
control de procesos ni tareas:

```powershell
Set-Location -LiteralPath 'C:\ruta\a\JV-Supply'
Get-ScheduledTask -TaskName 'JVSupply-Autostart*' |
    Select-Object TaskPath,TaskName,State,@{Name='Enabled';Expression={$_.Settings.Enabled}}
& .\scripts\Supervisar-JVSupply.ps1 -CheckOnly
```

No publicar líneas completas de procesos ni configuración privada. Para observar
desde el propio proceso, el propietario puede usar el diagnóstico administrativo
existente `/restock_status`; esta auditoría no lo envió. Confirmar cada proveedor
y las horas de éxito, no solo que Telegram muestre una respuesta.

Validación aislada, cuando Python sea accesible:

```powershell
& .\.venv\Scripts\python.exe -m unittest tests.test_inventory_reliability tests.test_restock_diagnostics tests.test_multiprovider tests.test_canboso tests.test_bite_store tests.test_restock_integration -v
node --no-warnings scripts/check_wallet_bep20_schema.cjs
# Suite completa solo en el contexto de pruebas aisladas revisado, sin cambiar .env.
& .\scripts\Validar-JVSupply.ps1
```

Diagnósticos de esta auditoría, independientes del bot:

```powershell
node --no-warnings .runtime/audit-live-state-readonly.cjs
node --no-warnings .runtime/audit-live-state-readonly.cjs --observe-readonly
# Opcional: GET una vez por proveedor; Bite recorre hasta cinco páginas con pausa.
# No usar en bucle ni durante una pausa/rate limit conocido.
node --no-warnings .runtime/audit-live-state-readonly.cjs --live-readonly
```

La herramienta puntual no reemplaza los adaptadores de producción: produce solo
agregados y su parseo de .env admite valores simples; rechaza interpolaciones.
La opción GET no crea ni modifica pedidos y no persiste el catálogo. Si la red
está bloqueada, informa el fallo sin mostrar URL autenticada ni cuerpos privados.
Los scripts existentes no fueron modificados ni añadidos al arranque.

## Archivos y conclusión

Se crearon únicamente este informe y `.runtime/audit-live-state-readonly.cjs`
(herramienta local, fuera de Git). No hay correcciones aplicadas a producción.

**JV Supply está activo en la evidencia de inventario y de acuses de avisos, pero
no queda certificada la estabilidad global del proceso ni su instancia única.**
Ambos monitores se actualizan; Bite Store mostró una pausa local recuperada.
Las notificaciones privadas avanzan con demora considerable y cinco incertidumbres
conservadas; el canal está deshabilitado. No se observó una reposición nueva durante
la ventana. La prioridad es reducir demora evitable con una política segura y
revisar la coordinación del cupo local de Bite Store, después de confirmar el
estado de Windows. Pagos, abonos, compras y entregas reales no están validados ni
autorizados para activación.
