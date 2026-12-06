# Binance Pay personal: diagnóstico de solo lectura

## Integración operativa de lectura, sin activación comercial

`PersonalPayReconciler` enlaza el ID registrado en `payment_claims` con la lectura oficial y persiste su revisión en la SQLite existente. `BotHandlers` lo invoca después de registrar el ID **solo si** `BINANCE_PERSONAL_READ_ENABLED` está activado expresamente; por defecto es falso. No se modificó `.env` ni se habilitó esa opción en esta sesión. El interruptor autoriza únicamente lecturas: no habilita confirmaciones, cobros públicos, créditos, compras o entregas. El bot que ya está ejecutándose no se reinició.

En ese modo controlado se edita la misma tarjeta aprobada: primero «Verificando pago» y luego «Pendiente de verificación», o «Comprobante ya utilizado» si existe uso conocido. Se conservan producto, importe, descripción ausente del checkout, advertencia DEMO y botones existentes; USDT no cambia. El estado visible pendiente corresponde a `pending_verification` de la revisión, no a un nuevo estado financiero. El intento continúa sin pagar en los estados ya existentes. No se registra ningún `VerifiedReceipt` a partir del ID enviado por el cliente.

La revisión valida usuario/intento, claim inmutable, vigencia y ausencia de usos conocidos. Comprueba primero la identidad de la API Key contra el UID del propietario y consulta el historial Pay solo si coincide. Reutiliza `PersonalPayHistoryClient`: GET firmados oficiales, sin endpoints privados, scraping, Merchant o transferencias blockchain. La revisión admite únicamente ingresos C2C/PAY positivos y coteja ID literal, Decimal exacto, moneda, fecha y condiciones de liquidación del servidor. No asigna por igualdad de importe/hora. Una ventana incompleta, un registro contradictorio o una referencia ambigua permanece sin confirmar.

**Receptor opcional:** el servicio distingue `official_field` de `authenticated_context`. Si el registro trae un UID receptor válido, debe coincidir. Si no lo trae, se puede observar un ingreso en el historial de la cuenta cuya identidad se contrastó con el mismo cliente autenticado; no se rellena el campo ausente ni se equipara Pay ID con UID. Un campo de receptor presente pero contradictorio o de formato no admitido no se convierte en prueba por contexto. Esta observación contextual no resuelve comprador, referencia oficial al pedido o estado definitivo, y no genera confirmación comercial. Los cotejos estrictos anteriores conservan sus contratos para no tratar una evidencia parcial como `MATCH_VERIFICABLE`.

La consulta tiene un gate persistente por UID: política local de **mínimo 300 segundos** entre lecturas, además de un lease con propietario. Se aplica entre compradores, instancias y reinicios. El timeout global es 25 segundos, inferior al lease de 60. `Retry-After` puede prolongar el plazo. Repetir el mismo evento devuelve la revisión persistida sin consultar; un reintento posterior requiere `retry=True`, respeta el gate y no es un bucle. No se añadió polling ni un monitor. Un fallo o interrupción no confirma el intento y no consume saldos. La política local no sustituye los límites globales de Binance ni controla otros programas que utilicen la cuenta. El [conector oficial](https://binance.github.io/binance-connector-js/classes/_binance_pay.PayRestAPI.RestAPI.html) publica peso UID 3000 para historial y los campos variables de participantes.

### SQLite y protección frente a duplicados

La migración **13** agrega `personal_pay_reviews` y `personal_pay_read_gates` a la misma base. Son metadatos de lectura y auditoría: no otro registro de pedidos o billetera. Guardan razones fijas, timestamps, un digest del ID y un scope opaco de cuenta; no copian el historial, nombres, secretos o cuerpos de Binance. La revisión tiene un propietario inmutable y un registro único por intento. La migración desde v12 no reejecuta DDL financiero ni reescribe saldos/pedidos. Debe verificarse primero sobre una copia aislada antes de cualquier arranque futuro con esta versión; **no se ejecutó contra producción**.

No se duplicó la reserva financiera: `payment_receipts` ya impone `UNIQUE(method,transaction_key)` y un recibo por intento, para compras y recargas. `PaymentReconciliation` inserta ese recibo único, cambia a pagado y genera `purchase_jobs` en un mismo `BEGIN IMMEDIATE`. Así se reserva y confirma la asociación de forma atómica. Un fallo revierte los tres efectos. Las comprobaciones nuevas en memoria verifican también que una transacción usada para compra no pueda reutilizarse para recarga. No se reserva un ingreso real por un ID de comprobante no demostrado: eso permitiría bloquear fondos de otro comprador sin prueba.

Si un recibo o una reclamación ya confirmada indica uso previo, el servicio rechaza el nuevo intento propio sin acreditar ni comprar. Las reclamaciones duplicadas todavía no verificadas quedan ambiguas, sin escoger al primer cliente ni al importe coincidente. La auditoría usa razones fijas y nunca IDs o respuestas privadas en logs.

### Conexión con compras y entregas

La única ruta de confirmación sigue siendo el motor común existente. En la simulación autorizada con SQLite temporal:

`prueba sintética de servidor → PaymentReconciliation → recibo único + paid + purchase_jobs → FulfillmentCoordinator → DeliveryCoordinator → historial`

Las fuentes sintéticas son dobles de prueba explícitos, no campos inventados de Binance ni autorizaciones de clientes. Se ensaya duplicación/concurrencia, reinicio, compra incierta y entrega incompleta. El código real del proveedor y envío permanece desactivado. Bite Store conserva sus 13 formatos y Canboso su parser independiente. Los trabajos inciertos pasan a revisión y no se repiten ciegamente; las entregas no se completan si faltan unidades. El envío privado usa los estados persistentes originales para evitar reenvíos tras reinicio.

### Qué continúa pendiente

El servicio de lectura es reutilizable, pero **no es venta automática finalizada**. No existe en el contrato personal consultado una equivalencia universal y verificable entre el Order ID del comprobante y `transactionId`, ni una vinculación autenticada al comprador/pedido o un estado final documentado para cada operación. Si esos datos faltan, la revisión queda pendiente aunque todo lo demás coincida. Una consulta exitosa no demuestra un pago confirmado. Tampoco se presupone USD=USDT: el cotejo requiere condiciones de liquidación explícitas y seguras; si faltan, registra `settlement_terms_missing`.

Antes de habilitar venta real faltan una fuente oficial que pruebe la asociación, semántica de confirmación definitiva, cotización de liquidación autorizada, validación de condiciones/eligibilidad de Binance, pruebas completas y activación expresa del motor real. Ningún interruptor añadido elimina esos requisitos. No se solicita un pago nuevo para demostrar capacidades.

### Validación de esta fase

Se añaden 24 pruebas en `tests/test_personal_reconciliation.py`; se conservan sin editar las 974 anteriores: **998 métodos definidos**. Cubren ingreso/salida, receptor explícito/contextual, importe/moneda, referencias sin prueba, uso previo incluida recarga, concurrencia, cooldown y Retry-After persistentes, desconexión, cancelación, reinicio, Telegram sin tarjetas duplicadas y compra/entrega simuladas con proveedores separados. Se incluye migración v12→v13 aditiva e idempotente y los bloqueos de operaciones reales.

Resultados reales en esta sesión: **0 pruebas Python ejecutadas**; focalizadas y suite completa intentadas, pero el intérprete termina con código 103 (`Acceso denegado`) antes de unittest. Sí se ejecutaron **19 comprobaciones SQLite en memoria** de `scripts/Validate-PersonalReconciliation.cjs` y **24** del validador SQL existente de checkout, todas correctas. No equivalen a ejecutar la suite Python ni a validar el transporte en vivo. El control de cadenas/delimitadores de ocho archivos Python también es correcto y tampoco equivale a compilarlos.

```powershell
& .\.venv\Scripts\python.exe -B -m unittest tests.test_personal_reconciliation -v
& .\.venv\Scripts\python.exe -B -m unittest discover -s tests -q
node scripts/Validate-PersonalReconciliation.cjs
```

Archivos de esta fase: nuevo coordinador `jv_supply/personal_reconciliation.py`, DDL `jv_supply/db/personal_pay_reviews.sql`, prueba `tests/test_personal_reconciliation.py` y validador SQL `scripts/Validate-PersonalReconciliation.cjs`; cambios en `bot.py`, `config.py`, `payment_ui.py`, `i18n.py`, `binance_personal.py`, `db/database.py` y este documento. No se modificaron `.env`, precios/margen, catálogo, stock, restock, proveedores, billetera ni bases de producción. No se detuvo ni reinició el bot.

---

El resto del documento describe los contratos y diagnósticos previos. Las afirmaciones sobre adaptadores no registrados se refieren a los cotejos estrictos/CLI; la integración actual de lectura es la descrita arriba y conserva su activación deshabilitada por defecto.

Revisión documental: 1 de noviembre de 2026. El usuario informó una conexión real con acceso al historial correcto. Esta sesión no repitió esa consulta ni leyó sus credenciales. La confirmación comercial continúa desactivada; los cotejos estrictos descritos abajo no son una fuente de aprobación. La integración de lectura actual es la descrita al inicio.

## UID del receptor: alcance del resultado real

El último diagnóstico comunicado ya distingue ingresos: hay importes positivos y el adaptador no encontró un UID receptor utilizable. El mensaje anterior agrupaba cuatro situaciones: `receiverInfo` ausente, estructura no admitida, `binanceId` ausente o presente con un formato que no corresponde al esquema. No permite afirmar cuál ocurrió en la cuenta real, porque no se guardaron registros privados. La versión actual identifica esas situaciones mediante metadatos de presencia/formato, sin imprimir sus valores. También distingue que solo exista `accountId` y evita utilizarlo como UID.

Binance describe campos diferentes por tipo y dirección: para C2C recibido indica `payerInfo.name` y `receiverInfo.binanceId`; para PAY recibido añade el nombre del receptor. Para envíos, devoluciones, cajas, remesas y otros tipos los campos cambian. No existe una garantía de que cada objeto contenga todos los campos del ejemplo completo. Aunque para C2C/PAY recibido se describe el UID, su falta real o un formato distinto requieren aclaración del contrato, no fabricación del identificador. [Participantes documentados](https://developers.binance.com/en/docs/catalog/investment-and-services-pay/api/rest-api/~).

Estas comprobaciones son independientes:

| Comprobación | Evidencia disponible | Lo que no demuestra |
| --- | --- | --- |
| Cuenta consultada | `uid` de `GET /api/v3/account`, si la consulta adicional está autorizada | El receptor ausente de una operación concreta. |
| Dirección | Signo de `amount` en el historial Pay | Estado definitivo ni vínculo con un cliente. |
| Receptor | `receiverInfo.binanceId` explícito, cuando existe, comparado con el UID esperado | Que el pagador sea un usuario determinado de Telegram. |
| Comprador | Datos de `payerInfo`, variables según tipo/dirección | Un nombre no autentica al comprador de JV Supply. |
| Pedido | Coincidencia exacta de `transactionId` con la reclamación local | Una referencia del cliente no es una vinculación autenticada por Binance al pedido. |

Identificadores: `binanceId` es UID, `accountId` es Binance Pay ID y `type` solo clasifica USER/MERCHANT. `transactionId` identifica la operación. Ninguno equivale automáticamente a un ID de pedido JV Supply ni de Telegram. La documentación de la API consultada no establece una equivalencia universal entre el Order ID de todos los comprobantes y `transactionId`: se exige igualdad exacta y no se eliminan prefijos ni se buscan coincidencias por importe.

| Caso | Resultado distinguido | Alcance |
| --- | --- | --- |
| A | Receptor por campos oficiales | Ingreso admitido, contexto autenticado y UID receptor explícito coincidente. No confirma pago comercial. |
| B | Ingreso en historial autenticado | Hay ingreso, pero falta prueba independiente del receptor en la operación, incluso si se comprobó la identidad de la cuenta. |
| C | Falta información de receptor | Historial vacío, falta UID esperado o no hay contexto autenticado verificable para los datos suministrados. |
| D | Operación no válida o ambigua | Salida, tipo no admitido, autopago, identidad contradictoria, duplicado, registro incompleto o ventana truncada. |
| E | Error | Conexión, permisos, autenticación, configuración o respuesta inutilizable. |

Se conservan las cinco líneas de salida; `OBSERVACIONES` incluye `CASO A/B/C/D/E` con el significado actualizado de esta tabla. `SÍ` indica presencia de un ingreso por su signo, no confirmación del receptor o de un pedido. Incluso en A, `CAMPOS PARA CONCILIACIÓN` conserva `INSUFICIENTES`: los datos básicos no resuelven los límites de confirmación. La identidad de la cuenta se informa por separado dentro de las observaciones, sin mostrar el UID.

Los registros incompletos se cuentan solo mediante metadatos agregados. El diagnóstico no los convierte en «historial vacío» ni en «permiso denegado». Se descartan sus datos y no pueden usarse para verificar. La lectura estricta sigue rechazándolos y el verificador rechaza cualquier historial incompleto o potencialmente truncado.

## API utilizada y límites

Para historial se utiliza `GET https://api.binance.com/sapi/v1/pay/transactions`, Get Pay Trade History (USER_DATA). Parámetros documentados: `timestamp`, `startTime`, `endTime`, `limit` (máximo 100) y `recvWindow` (máximo 60000 ms). La ventana máxima es de 90 días; la documentación permite consultar los últimos 18 meses. El diagnóstico solicita los últimos 90 días, hasta 100 registros y `recvWindow=5000`. Peso publicado: **3000 por UID**. [Endpoint oficial](https://developers.binance.com/en/docs/catalog/investment-and-services-pay/api/rest-api/~).

La consulta opcional de identidad usa `GET https://api.binance.com/api/v3/account`, Account information (USER_DATA), peso **20**. Está firmada con la misma API Key y requiere lectura, no permisos de trading/retiro/transferencia. Su respuesta documenta `uid` entero. Se envían `timestamp`, `recvWindow=5000` y `omitZeroBalances=true`; esto no elimina todos los saldos de la respuesta. El adaptador descarta saldos/comisiones inmediatamente y conserva solo el UID en memoria, sin imprimirlo. Es información de cuenta, **no historial de trading ni verificación de órdenes Spot**. [Contrato oficial de cuenta](https://github.com/binance/binance-spot-api-docs/blob/master/rest-api.md#account-information-user_data).

Si ambas lecturas se completan con el mismo cliente y credenciales, se puede contrastar el UID autenticado con la configuración. Una identidad de otra instancia/contexto no se acepta. Esto permite afirmar qué cuenta consulta la API Key. Un importe positivo en su historial aporta evidencia contextual de un ingreso para esa cuenta; no crea un `receiverInfo.binanceId` que el registro omitió ni demuestra comprador, estado definitivo o pedido. Por eso se conserva B cuando falta el receptor independiente. Esta separación es una conclusión conservadora del adaptador, no un campo adicional de Binance.

La autenticación usa `X-MBX-APIKEY`, timestamp en milisegundos y firma HMAC-SHA256 de la query exacta. La clave debe permitir lectura USER_DATA. No habilitar trading, retiros ni transferencias para este diagnóstico. No se puede deducir un permiso concreto del error -2015: también puede indicar clave o IP incorrecta. El presupuesto general publicado de SAPI por UID es 180000/minuto; se comparte con otros consumidores aplicables y no justifica consultar continuamente. Ante 429 hay que respetar `Retry-After`. Aquí no hay reintentos, bucles ni scheduler. [Seguridad y límites oficiales de Pay](https://developers.binance.com/en/docs/products/pay/general-info).

Esta API es historial de Pay de la cuenta autorizada. No es Query Order de Binance Pay Merchant ni historial de operaciones de trading Spot. Tampoco se consulta un ID arbitrario mediante parámetro: se busca una coincidencia en los registros de la ventana recibida. Una respuesta con 100 filas puede estar truncada. La información general indica orden ascendente, de antiguo a reciente: una ventana llena no demuestra que se hayan observado los movimientos recientes. Se puede reducir manualmente la ventana, sin paginación automática ni consultas adicionales ocultas. [Orden de los datos](https://developers.binance.com/en/docs/products/pay/general-info).

## Campos y capacidad real

La respuesta documenta un sobre `code`, `success`, `data`. Cada operación incluye `transactionId`, `transactionTime`, `amount`, `currency`, `orderType` e información de participantes. El importe positivo indica ingreso y el negativo gasto; `amount` se interpreta como Decimal exacto, sin float. El esquema distingue `receiverInfo.binanceId` (UID) y `receiverInfo.accountId` (Pay ID). Para comparar al receptor se configura el **UID**, sin imprimirlo. [Modelo oficial de operaciones](https://github.com/binance/binance-connector-python/blob/master/clients/pay/src/binance_sdk_pay/rest_api/models/get_pay_trade_history_response_data_inner.py), [modelo oficial del receptor](https://github.com/binance/binance-connector-python/blob/master/clients/pay/src/binance_sdk_pay/rest_api/models/get_pay_trade_history_response_data_inner_receiver_info.py).

También se documentan `walletType`, `walletTypes` y `fundsDetail`, que no prueban un estado final ni sustituyen la moneda/importe de la operación. Los participantes pueden traer nombre, tipo, correo u otros campos según el tipo y dirección; no se imprimen ni guardan. Para C2C/PAY recibidos la documentación puede limitar al pagador a su nombre: eso no autentica una identidad de Telegram. El esquema revisado no documenta `status` ni `merchantTradeNo`; los campos desconocidos se ignoran y nunca habilitan confirmaciones.

El endpoint enumera PAY, C2C, devoluciones, cajas, operaciones retenidas, PAYOUT y remesas. El análisis comercial preparado admite como candidatos solamente C2C/PAY entrantes para el receptor configurado; rechaza salidas, autopagos, devoluciones y los demás tipos. La detección resumida de ingresos del diagnóstico no equivale a la aceptación comercial de cada tipo. [Tipos y participantes](https://developers.binance.com/en/docs/catalog/investment-and-services-pay/api/rest-api/~).

**Limitación decisiva:** el esquema revisado no documenta estado definitivo ni referencia al pedido JV Supply. No se presupone que aparecer en el historial demuestre irrevocabilidad, ni que un campo desconocido `status=PAID` sea prueba. Esto obliga a mostrar `CAMPOS PARA CONCILIACIÓN: INSUFICIENTES` aunque los campos básicos coincidan. Es una decisión conservadora del adaptador a partir del esquema oficial. También falta comprobar localmente que el Order ID del comprobante coincide exactamente con `transactionId`; no debe asumirse esa equivalencia por el nombre.

## Configuración local y ejecución

Variables leídas, sin valores de ejemplo ni secretos en este documento:

- `BINANCE_PERSONAL_API_KEY`
- `BINANCE_PERSONAL_API_SECRET`
- `BINANCE_PERSONAL_ACCOUNT_UID`

Las dos primeras permiten la consulta. La tercera permite contrastar al receptor; sin ella se puede probar el acceso, pero no identificar ingresos para la cuenta esperada. Debe obtenerse de la cuenta autorizada, de forma independiente de los mensajes del cliente.

Configurar esas variables en la terminal local. Nunca pegar claves en Codex ni introducirlas como argumentos del comando. El script **no lee ni modifica `.env`**, no carga dotenv y no busca aliases Merchant o genéricos. No se creó ningún archivo de credenciales. Si se opta por almacenar secretos privadamente, debe cargarlos el usuario en su entorno por un mecanismo local seguro; los patrones `.env.*` ya están ignorados, pero el diagnóstico no los carga automáticamente.

Desde la raíz del proyecto en PowerShell, sin red ni lectura de claves:

```powershell
& .\.venv\Scripts\python.exe -B .\scripts\check_binance_pay_history.py
```

Para activar expresamente **una única consulta autenticada de lectura**:

```powershell
& .\.venv\Scripts\python.exe -B .\scripts\check_binance_pay_history.py --run
```

Para una ventana menor, por ejemplo un día, manteniendo una sola consulta:

```powershell
& .\.venv\Scripts\python.exe -B .\scripts\check_binance_pay_history.py --run --days 1
```

`--days` admite de 1 a 90. No crea movimientos ni envía mensajes; solo modifica `startTime` de la consulta explícita. No se ejecutó ninguno de esos comandos contra la cuenta real durante esta revisión.

Para solicitar expresamente **dos consultas de lectura**, historial e identidad de cuenta, usando las mismas variables existentes:

```powershell
& .\.venv\Scripts\python.exe -B .\scripts\check_binance_pay_history.py --run --days 1 --verify-account
```

Sin `--verify-account` se conserva una sola consulta Pay. Sin `--run` no se lee configuración ni se usa red. Cada endpoint se consulta como máximo una vez por instancia, sin reintentos. Si la consulta de identidad falla, se muestra E, se conserva el resultado del acceso al historial y no se declara verificada la identidad. Esta revisión no ejecutó ninguna lectura autenticada real. No se añaden variables ni se modifica `.env`.

También puede ejecutarse como módulo: `python -B -m scripts.check_binance_pay_history --run`. No ejecutar con el comando del bot. No hay cambio de hostname, fallback regional, proxy tomado del entorno, redirecciones ni reintentos. Si hay rechazo regional/IP, se informa y se detiene, sin eludir restricciones.

La salida de la herramienta contiene solo estas cinco etiquetas:

```text
CONEXIÓN: OK / ERROR
ACCESO AL HISTORIAL PAY: SÍ / NO
TRANSFERENCIAS ENTRANTES IDENTIFICABLES: SÍ / NO / SIN DATOS
CAMPOS PARA CONCILIACIÓN: DISPONIBLES / INSUFICIENTES
OBSERVACIONES: resumen técnico sin datos sensibles
```

Los valores separados por `/` muestran las opciones del formato; una ejecución imprime solo el valor correspondiente. Esta versión siempre conserva `INSUFICIENTES` para confirmación comercial. El código de salida 0 tras `--run` significa que pudo leer/interpretar el historial, **no que haya un pago confirmado**. Sin `--run`, 0 solo significa que terminó la presentación del modo desactivado. Los errores API/conexión producen 1; argumentos desconocidos, 2. El historial vacío significa ausencia de evidencia en la ventana, no validación completa del verificador.

## Reutilización de la arquitectura actual

`PersonalPayHistoryClient` tiene dos endpoints fijos y permitidos, exige autorización explícita y permite un historial y una identidad opcional por instancia. Reutiliza el transporte firmado existente y mantiene inmutables sus credenciales de configuración. Usa el httpx existente, verifica TLS y limita cada respuesta a 1 MB. Solo conserva campos mínimos normalizados en memoria. No guarda cuerpos, nombres, correo, teléfono, saldos de Binance o historial en disco. El CLI desactiva logs en su propio proceso para evitar URL firmada o cabeceras en consola. No importar su `main()` en el proceso del bot.

`PersonalPayHistoryVerifier.assess()` contrasta ID exacto, ingreso, receptor, moneda, cantidad exacta, ventana del intento y referencia interna. Usa el `SettlementTerms` actual y `PersonalPayUsage.read()` para leer mediante SELECT los `payment_claims`, `payment_bindings` y `payment_receipts` existentes. Exige un único dueño coincidente y condiciones previamente vinculadas; rechaza un ID ya utilizado o reclamado por varios intentos, incluso entre usuarios. Una devolución no puede cubrir un pedido.

El ID del cliente es una búsqueda no confiable, nunca evidencia de pago. El resultado de `assess()` puede indicar coincidencia de datos básicos, pero `can_confirm` siempre es falso. `verify()` conserva la interfaz del motor existente y falla con `FinancialOperationsDisabled`: no produce `VerifiedReceipt` ni accede a red. No se registró este adaptador en Telegram o conciliación. El diagnóstico de consola ni siquiera invoca el lector de SQLite.

`plan(connection, user_id, attempt_id, history)` prepara el enlace de lectura con los motores existentes. Exige una transacción de lectura ya abierta por el servidor, valida al dueño y consulta `payment_attempts`, el ID almacenado en `payment_claims`, las condiciones de `payment_bindings`, los recibos usados y la existencia de `purchase_jobs`. Reutiliza la representación del intento del módulo `payments`; no crea otro sistema de estados. Si hay dos reclamaciones para el mismo ID, rechaza la ambigüedad. Dos pedidos del mismo importe no se asignan comparando el total: se exige coincidencia exacta con la reclamación de cada intento y aun así no se prueba quién realizó el pago.

El plan siempre devuelve `can_confirm=False` y `can_enqueue=False`. No usa `PaymentAttempts.get()`, que podría caducar un intento y escribir auditoría. No modifica estados ni siquiera cuando descubre que un intento ya venció. Un trabajo de compra existente bloquea cualquier preparación repetida. No hay registro del plan en handlers ni workers. Las pruebas usan `PRAGMA query_only=ON` y comparan todas las tablas antes/después para detectar escrituras.

La identidad opcional se puede pasar a `assess()` y `plan()`: si no coincide con el UID esperado o procede de otro contexto autenticado, se rechaza. **No es un fallback del receptor:** aunque la cuenta esté contrastada, una operación sin UID receptor sigue bloqueada por el verificador. Un resultado de identidad correcto tampoco cambia `can_confirm` o `can_enqueue`.

No se implementó otra base, billetera, ledger ni mecanismo de pedidos. La unicidad existente de recibos por método/transacción se conserva. Para una futura confirmación habría que repetir la exclusión de duplicados y la vinculación dentro de la transacción atómica del motor actual; una instantánea de solo lectura no reserva una operación ni evita por sí sola carreras entre confirmadores.

No hay conversión implícita USD/USDT: haría falta una cotización de liquidación autorizada que relacione el precio comercial con el activo recibido. Las pruebas usan condiciones explícitas de simulación. No cambiaron precios, checkout, proveedores, restock ni entregas.

## Qué falta antes de automatizar compras y entregas

1. Ejecutar y validar las pruebas pendientes; después realizar el diagnóstico local autorizado, sin compartir sus secretos ni el historial.
2. Confirmar elegibilidad, permisos de lectura, IP y UID de la cuenta, y observar una entrada preexistente para validar los campos reales. No crear movimientos de dinero para estas pruebas.
3. Acreditar documentalmente un estado definitivo fiable y una asociación inequívoca al pedido y al pagador. El nombre del pagador puede ser insuficiente para identificar a un usuario de Telegram; un ID copiado de otro comprador no demuestra propiedad. Una vinculación local única evita duplicaciones conocidas, pero no crea una vinculación autenticada por Binance entre cliente y pedido.
4. Resolver Order ID frente a `transactionId`, límites/paginación, reversiones y conversión monetaria explícita. Un ID no encontrado puede quedar fuera de la ventana o de la primera página.
5. Solo con esas garantías, diseñar la habilitación expresa usando la conciliación, recibos únicos y trabajos persistentes actuales. Compras, créditos y entregas reales siguen desactivados; no se modifica el esquema ni se simula una confirmación auténtica.

## Order ID del comprobante y transactionId: evidencia disponible

La revisión oficial no encontró una equivalencia documentada del Order ID visible al comprador con `transactionId` para transferencias personales C2C o PAY. Tampoco demuestra que siempre sean diferentes: el contrato consultado simplemente no proporciona ese mapeo. El campo API es una cadena, no un número que se pueda convertir, recortar o comparar por sufijos. Un resultado idéntico en una operación no demuestra una regla para todos los tipos. [Contrato Pay personal](https://developers.binance.com/en/docs/catalog/investment-and-services-pay/api/rest-api/~).

La documentación Merchant sí separa `merchantTradeNo`, `prepayId` y `transactionId`; este último se emite tras un pago exitoso en ese contrato. Son conceptos de Merchant, no una demostración sobre el comprobante de una transferencia personal. No se añadió transporte Merchant ni se utilizó su estado `PAID` para rellenar estados ausentes del historial personal. [Query Order Merchant](https://developers.binance.com/en/docs/products/binance-pay-merchant/api-order-query).

Para cotejo se conservan `transactionId`, `transactionTime`, `amount`, `currency`, `orderType` y los identificadores de `receiverInfo`/`payerInfo` que realmente existan. `binanceId` sigue siendo UID y `accountId`, Pay ID. Los campos de participantes varían con tipo y dirección; nombres, correos o similitud de importes no autentican a un comprador de Telegram. El historial no documenta una referencia al pedido JV Supply ni un estado definitivo por operación. No se inventan esos campos.

### Interfaz independiente de conciliación

`check_personal_pay_reference()` recibe los seis datos solicitados: ID del comprador, importe Decimal esperado, moneda esperada, identificador interno del pedido, comprador interno y creación del intento. Los últimos datos deben proceder del servidor. Antes de comprar, la referencia de pedido utilizada es **`payment_attempts.id`**; no se crea otro pedido ni se usa el Order ID de Binance como ID interno.

Mediante argumentos adicionales recibe evidencia de lectura: historial autenticado, identidad de cuenta, intento actual y `PersonalPayUsage` derivado de las tablas existentes. Es una función sin red, conexión SQLite, reservas o escrituras. Reutiliza `SettlementTerms`, el cotejo del verificador y las restricciones actuales. La moneda/importe esperados son los de liquidación explícitamente vinculados por el servidor, sin presumir USD=USDT.

| Resultado | Alcance actual |
| --- | --- |
| `MATCH_VERIFICABLE` | Reservado; el adaptador personal actual no lo emite porque faltan garantías oficiales necesarias. |
| `NO_COINCIDE` | Datos del candidato incompatibles: importe, moneda, dirección, fecha, contexto del pedido/comprador o tipo de identificador. Un ID declarado explícitamente como `transactionId` también puede no aparecer en la ventana. |
| `AMBIGUO` | Más de un registro para el ID o reclamaciones conocidas de varios intentos. |
| `INFORMACION_INSUFICIENTE` | Falta evidencia, el historial está incompleto, no hay asociación de servidor o solo existe igualdad literal sin prueba comercial completa. |
| `YA_UTILIZADO` | La instantánea del servidor indica que la operación ya tiene recibo utilizado. |
| `ERROR_API` | La capa de lectura comunica un fallo; no se incluyen mensajes/cuerpos privados. |

Un ID de tipo `receipt_order_id` ausente del campo `transactionId` no se trata como demostración de impago: podría faltar el mapeo o la operación en la ventana. `identifier_kind="api_transaction_id"` expresa que se está cotejando el campo API documentado. UID, Pay ID y `prepayId` son tipos distintos y no se aceptan como transacciones aunque sus textos parezcan iguales.

Incluso si todos los controles básicos coinciden, el resultado sigue siendo insuficiente: faltan estado definitivo documentado y asociación autenticada comprador/pedido; para un ID de comprobante también falta el mapeo oficial. Las respuestas sintéticas no añaden esos hechos. Un resultado, incluso el valor reservado `MATCH_VERIFICABLE` construido manualmente, conserva `can_confirm=False` y `can_enqueue=False`. No es un `VerifiedReceipt` y no se conecta a handlers ni workers.

La instantánea de `PersonalPayUsage` debe leerse en una transacción del servidor, junto con el intento y sus condiciones. Esta función no reserva una transacción; una futura habilitación tendría que conservar los recibos únicos y la operación atómica del motor ya existente para evitar carreras. No se añadió otro esquema de pedidos o billetera.

### Diagnóstico de correspondencia sin datos privados

Modo sintético, sin credenciales, entorno privado, red o SQLite:

```powershell
& .\.venv\Scripts\python.exe -B .\scripts\check_binance_pay_history.py --synthetic
```

Utiliza objetos y condiciones de simulación explícitos. Demuestra una igualdad literal y los bloqueos comerciales, no una capacidad real ni una equivalencia documental de Binance.

Modo histórico opcional: el operador configura localmente los identificadores de una operación ya existente mediante estas variables, sin incluir valores en argumentos, documentación o chat:

- `BINANCE_PERSONAL_DIAGNOSTIC_ORDER_ID`
- `BINANCE_PERSONAL_DIAGNOSTIC_TRANSACTION_ID` (opcional; selecciona una transacción concreta conocida)

No se crean esas variables en `.env` ni se piden claves en la terminal. Las credenciales se leen de las variables personales existentes solo al activar `--run`.

```powershell
& .\.venv\Scripts\python.exe -B .\scripts\check_binance_pay_history.py --run --compare-ids --days 1
```

Sin `--verify-account` realiza una consulta de historial; esa opción adicional conserva la lectura explícita de identidad. Los IDs no se envían como parámetros de un endpoint inventado: se comparan en memoria con los registros de la ventana oficial. No se imprimen ni completos ni parcialmente, y no se guardan detalles, importes o respuestas. No es necesario realizar un pago nuevo. No se ejecutó este modo contra una cuenta real durante esta sesión.

La salida diferencia modo, correspondencia del par, igualdad literal, resultado comercial y observaciones. `NO_DEMOSTRADA` puede coexistir con igualdad literal `SÍ`: una igualdad observada no prueba qué representa el ID del comprobante. Si se selecciona un `transactionId` que realmente aparece en el historial y el otro ID difiere, `CONTRADICHA` se limita a **la igualdad literal de ese par**, no a la relación general entre tipos de identificadores. `DEMOSTRADA` queda reservado; no se emite con el contrato actual. Un ID fuera de la ventana no demuestra ausencia de pago.

Este modo histórico no abre la base comercial y por tanto no comprueba contexto del pedido ni usos previos. Lo declara expresamente y nunca comunica un pago verificado. La función independiente sí puede evaluar esos datos cuando se le proporciona una instantánea de servidor. La igualdad de importe nunca decide a qué pedido corresponde una transferencia.

## Pruebas y resultado real

Las 942 pruebas anteriores se conservan sin editar, incluidos los 57 métodos de `tests/test_binance_personal.py`. Se añaden 32 en `tests/test_binance_order_reference.py`: ID API documentado frente a ID del comprobante, coincidencia exacta, tipos distintos, entrada/salida, importe Decimal, moneda, receptor, duplicados, dos pedidos del mismo total, fecha anterior al intento, historial incompleto, registros ambiguos, fallo de API, ausencia de IO/escrituras, diagnóstico sintético sin red e histórico con respuestas simuladas redactadas.

Recuento por métodos definidos: 974. El usuario informó que las 942 anteriores pasaron en su entorno. Desde esta sesión se intentaron las focalizadas y la suite completa; **0 pruebas Python ejecutadas**: el intérprete del virtualenv termina con código 103, `Acceso denegado`, antes de iniciar unittest. El control auxiliar de cadenas/delimitadores de los archivos Python cambiados es correcto, pero no equivale a compilación ni ejecución de pruebas. No se usaron claves, movimientos, proveedores o bases de producción.

Comandos para verificar cuando Python esté disponible:

```powershell
& .\.venv\Scripts\python.exe -B -m unittest tests.test_binance_personal -v
& .\.venv\Scripts\python.exe -B -m unittest tests.test_binance_order_reference -v
& .\.venv\Scripts\python.exe -B -m unittest discover -s tests -q
```

Archivos modificados en esta continuación: `jv_supply/binance_personal.py`, `scripts/check_binance_pay_history.py` y este documento. Archivo añadido: `tests/test_binance_order_reference.py`. No se modificaron las pruebas anteriores, `.env`, SQLite de producción, billetera, checkout ni proveedores. No se detuvo ni reinició JV Supply.

Conclusión: existe evidencia aportada por el usuario de acceso de lectura a Pay. La documentación y los datos resumidos disponibles todavía no bastan para autorizar conciliación comercial automática. Se puede cotejar un ingreso individual si sus campos están disponibles; no se puede convertir ese cotejo en confirmación definitiva y propiedad de un pedido sin resolver los puntos anteriores. No se intenta eludir esa limitación.
