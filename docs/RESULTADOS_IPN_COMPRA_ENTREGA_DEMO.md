# IPN ASGI → compra → entrega en DEMO

## Resultado de esta implementación

Se preparó una prueba integral que une los módulos existentes sobre **una misma
SQLite temporal de staging**, desde un POST ASGI firmado hasta pedido completado
y entrega privada simulada. No se modificó código de `jv_supply/`, ni se conectó
esta prueba al bot comercial.

**Estado: implementado para validación desde PowerShell; ejecución Python nueva
pendiente.** El intérprete de Codex devolvió «Acceso denegado» antes de ejecutar
unittest. No se declara que los 20 casos nuevos hayan pasado.

La base anterior informada por el propietario es de 1,515 pruebas generales y
34 del arnés DEMO aprobadas. Se mantienen esas pruebas y se añaden **20 métodos**:
el recuento estático total queda en **1,535**, pendiente de descubrimiento y
ejecución efectivos en la terminal del propietario.

## Conexión implementada

```mermaid
sequenceDiagram
    participant T as Prueba aislada
    participant H as httpx ASGITransport
    participant R as ReceiverApplication
    participant DB as SQLite temporal de staging
    participant W as Worker DEMO existente
    participant N as NOWPayments MockTransport
    participant P as Proveedor simulado
    participant G as Telegram simulado
    T->>DB: Checkout e invoice individual mediante el flujo existente
    T->>H: POST con cuerpo sintético y firma HMAC SHA-512
    H->>R: Solicitud ASGI, sin sockets
    R->>DB: Firma y contexto válidos; commit inbox y cola
    R-->>T: HTTP 200 después del commit, sin comprar
    T->>W: Procesar cola persistida
    W->>N: Consultar payment_id, validar finished y contexto
    W->>W: Verificar evidencia blockchain simulada y rentabilidad
    W->>DB: Recibo, paid y job único, transaccionalmente
    W->>P: Revalidar stock/precio y efectuar una compra simulada
    P-->>W: Unidades ficticias completas
    W->>DB: Pedido completado y entrega preparada
    W->>G: Envío privado al comprador correcto
    G-->>W: Acuse simulado
    W->>DB: Entrega sent y acuse persistido
```

No se marca paid desde la prueba mediante SQL. Cambiar `runtime.state()` solo
modifica la respuesta remota del simulador: el pago local sigue pendiente hasta
que el worker consulta y concilia. Recibir un IPN, aunque diga finished y tenga
firma válida, no compra ni acredita dentro del webhook.

## Base única e inicialización segura

El helper existente `CompleteDemo` admite ahora `ipn_staging=True`, solo como
booleano y con `enabled=True`. No admite rutas externas ni claves comerciales.

Antes de crear pagos o coordinadores:

1. El fixture original crea su TemporaryDirectory y base inicial sintética.
2. Se clona únicamente esa base inicial al nombre exigido por el receptor:
   `nowpayments-ipn-staging.sqlite3`, dentro del mismo directorio privado temporal.
3. El destino se reserva de forma exclusiva; no se sobrescribe ningún archivo.
4. Se conserva la guardia exacta `staging_only_no_finance`. No se elimina ni
   relaja `staging_path()` ni `check_staging()`.
5. Todos los repositorios/coordinadores posteriores usan el archivo de staging.
   El path queda fijado como base propia del arnés antes de ejecutar su guardia.

El archivo inicial no contiene los pagos del ensayo y no participa en su
conciliación. Una prueba lo abre en modo lectura y exige cero intentos allí.
No se hace una copia después del IPN ni se procesan dos bases financieras en
paralelo para fingir continuidad. Receptor, PaymentAttempts, Wallet, órdenes,
worker y coordinadores de compra/entrega comparten el mismo path autorizado.

La marca «no finance» mantiene la frontera del receptor: este solo autentica y
persiste. El worker separado utiliza únicamente la conciliación **simulada** que
ya admitían los tests de staging. No se permite dinero real en esa base.

La ruta se canonicaliza dentro del temporal para conservar compatibilidad con
aliases 8.3 de Windows y con Linux. No se modifican rutas ni permisos comerciales.

## Aislamiento y transportes

- Solicitud IPN: `httpx.AsyncClient` con `httpx.ASGITransport`, host ficticio `.invalid`,
  sin puertos ni servidor público, sin proxies del entorno.
- NOWPayments: cliente existente con `httpx.MockTransport`, clave y secreto
  sintéticos específicos del modo staging E2E.
- Canboso/Bite Store: proveedores y adaptadores de compra del arnés existente;
  unidades marcadas como simuladas, sin valor comercial.
- Blockchain: recibo sintético del adaptador existente; ninguna consulta RPC real.
- Telegram: remitente simulado y AsyncMock; no token ni polling.
- Red: los tests bloquean DNS y connect/connect_ex/create_connection. También
  comprueban que nadie intentó usarlos, incluso si una capa capturó la excepción.
- Se bloquea el atajo `runtime.ipn()` en estos casos para que no pueda sustituir
  silenciosamente el receptor ASGI.

Se reutilizan `ReceiverApplication`, `ReceiverInbox`, `DemoNowPaymentsFlow`,
`PaymentReconciliation`, el ledger, purchase_jobs, `OrderRepository`,
`FulfillmentCoordinator` y `DeliveryCoordinator`. No hay otro motor financiero,
otra máquina de pagos o una vía pública para simular confirmaciones.

## Comprobaciones antes de comprar y entregar

Antes de cada llamada al adaptador de compra, un hook de prueba exige:

- Intento paid, propósito checkout y propietario esperado.
- Un recibo persistido con source simulation.
- Job claimed del mismo usuario.
- Proveedor y cantidad coincidentes con el pedido.

Antes de la entrega, se comprueban comprador, contexto del intento, job completed,
delivery_state sending y pedido completed. El caso satisfactorio exige también
delivery_state sent y acuse válido: no confunde pedido completado con mensaje
entregado cuando Telegram devuelve un resultado incierto.

Cada POST verifica que el receptor no realizó consultas al cliente NOWPayments,
compras ni envíos dentro de la petición. Un 200 válido se comprueba desde otra
conexión contra el inbox/cola, de modo que el ensayo depende del commit persistido.

## Evidencia de transiciones

Se conservan los eventos automáticos de pagos y auditoría NOWPayments. El arnés
usa su tabla `demo_pipeline_audit` existente para checkpoints adicionales:

- invoice_created: pago pendiente, sin pedido ni entrega.
- ipn_committed: evento persistido, todavía sin autorización financiera.
- before_purchase: paid y job claimed.
- before_delivery: pedido completado y entrega sending.
- delivered: paid, job completed y entrega sent.

Los dos casos satisfactorios imprimen un resumen JSON después de sus aserciones:
proveedor, fases, estados y cantidades de recibos/compras/entregas. No imprimen
IDs de usuario, factura, TXID, destinos, firmas, secretos ni contenido de productos.
No se incluye un resultado JSON inventado en este documento: aparecerá solo si
el caso correspondiente termina correctamente al ejecutarlo.

La firma se calcula sobre la respuesta remota sintética. Para probar un order_id
contradictorio se conserva el payment_id estable al preparar el POST: no se busca
el pago por el order_id que precisamente se está alterando. Así el caso llega a
la revisión de seguridad en lugar de fallar por StopIteration en el fixture.

El caso de firma inválida altera solo el callback a finished y conserva waiting
en la API simulada. Exige HTTP 400 e inbox/cola sin cambios. Así no confunde el
rechazo de un IPN falso con la recuperación legítima por consulta API, que puede
autorizar un pago auténtico incluso cuando falta el IPN.

## Pruebas nuevas

Archivo: `tests/test_ipn_delivery_e2e.py`.

| Caso | Comprobación principal | Resultado nuevo en Codex |
| --- | --- | --- |
| Staging propio y canónico | Todos los componentes comparten base; origen sin pagos; sin path externo | Pendiente: Python bloqueado |
| Canboso satisfactorio | IPN ASGI → verificación → compra única de dos unidades → entrega privada | Pendiente: Python bloqueado |
| Bite Store satisfactorio | Mismo recorrido y normalización existente de su entrega | Pendiente: Python bloqueado |
| IPN duplicado y workers concurrentes | Un inbox, recibo, pedido, compra y entrega tras reinicio | Pendiente: Python bloqueado |
| Firma inválida | HTTP 400; sin inbox, autorización o compra | Pendiente: Python bloqueado |
| waiting/confirming/confirmed | No se consideran autorización comercial | Pendiente: Python bloqueado |
| partially_paid / finished insuficiente | El importe recibido no basta; cero efectos | Pendiente: Python bloqueado |
| IPN finished frente a API waiting | La notificación no sustituye la consulta posterior | Pendiente: Python bloqueado |
| Order ID contradictorio y comprador ajeno | Revisión del conflicto y rechazo de acceso/entrega a otro usuario | Pendiente: Python bloqueado |
| Dos compradores con igual importe | Facturas e intentos separados; entrega a cada propietario | Pendiente: Python bloqueado |
| Reinicio tras commit IPN | Cola recuperada aunque se pierda el evento wake en memoria | Pendiente: Python bloqueado |
| Reinicio después del pago | Se drena el job sin recrear el pago | Pendiente: Python bloqueado |
| Timeout de compra antes/después de posible aceptación | Revisión y ninguna recompra ciega | Pendiente: Python bloqueado |
| Error genérico de proveedor | Excepción distinta de timeout conserva revisión | Pendiente: Python bloqueado |
| Telegram incierto | Posible recepción sin acuse queda review y no se reenvía | Pendiente: Python bloqueado |
| Telegram rechazado con certeza por el simulador | Reintento máximo de dos; sin recomprar | Pendiente: Python bloqueado |
| Stock agotado tras pagar | Preflight impide compra; no genera crédito Wallet automático | Pendiente: Python bloqueado |
| Interrupción durante compra | Job claimed pasa a revisión después del reinicio del arnés | Pendiente: Python bloqueado |
| Interrupción durante entrega | Sending pasa a revisión; no se repite el envío | Pendiente: Python bloqueado |
| Intento cancelado | IPN auténtico tardío no revive el intento | Pendiente: Python bloqueado |

Los reinicios son reconstrucciones de los objetos del fixture sobre su base
temporal, después de finalizar/cancelar sus tareas. No reinician el bot comercial
ni dejan tareas ficticias ejecutándose. Las interrupciones exigen CancelledError;
no se ocultan excepciones arbitrarias para conseguir un OK.

## Ejecución realmente realizada

Se intentó una vez:

```powershell
& .\.venv\Scripts\python.exe -B -m unittest tests.test_ipn_delivery_e2e -v
```

El launcher no pudo acceder a su Python base 3.13 y terminó con «Acceso denegado»
antes de importar los tests. **0 pruebas Python ejecutadas; los 20 casos nuevos
no están aprobados todavía.** No se intentó otro intérprete ni se insistió.

Sí se completaron comprobaciones auxiliares:

- Cadenas y delimitadores balanceados en los dos archivos Python cambiados/nuevos.
  Es un control léxico, no una compilación ni ejecución de Python.
- Script existente `check_wallet_bep20_schema.cjs`: **39 comprobaciones SQLite en
  memoria aprobadas**, sin abrir la base comercial. No sustituye los 20 casos E2E.
- Recuento estático: **1,535 métodos**. No se eliminaron, omitieron ni relajaron
  pruebas anteriores.

El arnés se puede conectar sin cambios en la arquitectura de producción. La
limitación actual de validación es el acceso al intérprete desde Codex, no la
ausencia de una conexión implementada entre receptor y worker en los nuevos tests.
Solo su ejecución real desde PowerShell confirmará que pasa el recorrido completo.

## Archivos modificados

- `tests/complete_demo_support.py`: modo interno ipn_staging, selección temprana
  de la base propia y secreto sintético de ese ensayo. El modo anterior conserva
  sus valores y comportamiento por defecto.
- `tests/test_ipn_delivery_e2e.py`: 20 pruebas nuevas, cliente ASGI y guardias de red.
- `docs/RESULTADOS_IPN_COMPRA_ENTREGA_DEMO.md`: este documento.

Se conservó una copia del helper anterior en
`.runtime/ipn-e2e-source-20261105-040859/complete_demo_support.py`. No contiene una
copia de SQLite comercial. No se modificó ningún archivo de producción, .env,
dirección, QR, registro de restock o entrega incierta comercial.

## Comandos exactos para PowerShell

Desde la cuenta del propietario, sin detener el bot:

```powershell
Set-Location -LiteralPath 'C:\ruta\a\JV-Supply'
& .\.venv\Scripts\python.exe -B -m unittest tests.test_ipn_delivery_e2e -v
if ($LASTEXITCODE -ne 0) { throw 'Fallo E2E: conservar el error; no activar operaciones reales.' }
```

Regresión focalizada del helper y del receptor, incluyendo los nuevos casos:
**87 métodos esperados**, si no hay otros cambios de pruebas.

```powershell
& .\.venv\Scripts\python.exe -B -m unittest tests.test_ipn_delivery_e2e tests.test_complete_demo tests.test_ipn_server -v
if ($LASTEXITCODE -ne 0) { throw 'Falló la regresión de staging/DEMO.' }
```

Validación completa posterior cuando corresponda:

```powershell
& .\scripts\Validar-JVSupply.ps1
```

Resultado esperado por recuento: 1,535 pruebas, no una afirmación de que ya se
ejecutaron. Ninguno de estos comandos inicia polling ni necesita claves reales;
las conexiones y movimientos permitidos por los fixtures son exclusivamente de
prueba. No ejecutar `python -m jv_supply` para validar este ensayo.

## Lo que sigue pendiente antes de producción

Un OK de este ensayo demostraría integración de módulos con simuladores, no
recepción de dinero real. Siguen pendientes los requisitos del informe
`ESTADO_PAGOS_ENTREGAS_E2E_JV_SUPPLY.md`:

- Atribución auténtica factura/pago/usuario y contrato real de los campos de
  NOWPayments, incluyendo TXID entrante frente a liquidación.
- HTTPS/IPN real, secretos, firma con evidencia del proveedor y RPC confiable.
- Costos, mínimos, FX y neto/rentabilidad verificables; la paridad y comisiones del
  fixture no son precios ni condiciones reales.
- Política coherente de cotización, vencimiento, pagos parciales/excesivos y tardíos.
- Worker comercial, recuperación, adaptadores reales de compra de ambos proveedores
  y transporte privado, con tratamiento conservador de resultados inciertos.
- Migraciones auditadas y separación simulation/real. No quitar guardias ni usar
  la base marcada de staging para una operación comercial.
- Autorización y activación separadas de creación de pagos, abonos, compras y entregas,
  con pruebas operativas posteriores. No basta cambiar banderas en .env.

No se promete entrega exactamente una vez ante un timeout de Telegram. No se
reenvían automáticamente resultados inciertos ni se manipulan los cinco registros
históricos comerciales. **No se habilitó ninguna operación real.**
