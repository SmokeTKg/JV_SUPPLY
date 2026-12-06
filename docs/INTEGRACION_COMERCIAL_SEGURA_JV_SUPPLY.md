# Preparación de integración comercial segura

Fecha: 5 de noviembre de 2026. **Preparación y ensayos aislados; sin activación
comercial, despliegue o migración.**

## Estado y evidencia

El propietario informó 1,515 pruebas generales previas, 20 pruebas IPN E2E y una
regresión conjunta de 87 pruebas aprobadas. Son antecedentes comunicados por el
propietario; no una ejecución nueva de esta fase.

Se añadió una interfaz común `CheckoutIntegration`, apagada por defecto. Reutiliza
los coordinadores existentes y se conecta únicamente desde `CompleteDemo`, nunca
desde el arranque comercial. Se añadieron 18 pruebas: **1,553 métodos definidos
por recuento estático**, pendientes de descubrimiento y ejecución de esta versión.
No se borró, omitió o relajó ninguna prueba anterior.

Se intentó ejecutar la regresión focalizada de 105 métodos desde Codex. El launcher
de `.venv` devolvió «Acceso denegado» al acceder a su Python base 3.13, antes de
importar unittest: **0 pruebas Python ejecutadas en esta fase**. No se insistió
con otros intérpretes. El control léxico de cadenas/delimitadores pasó en los
tres archivos Python nuevos/modificados; no es compilación ni ejecución Python.

## 1. Mapa de conexiones reales

```mermaid
flowchart TD
    TG[Telegram: producto y cantidad] --> H[BotHandlers y PurchaseConversations]
    H --> MENU[Wallet / USDT BEP20]
    MENU --> W0[Bot comercial: muestra saldo; wallet_payments=None]
    MENU --> B0[Bot comercial: Bep20Deposits y checkout DEMO existente]
    H -. Solo inyección del arnés temporal .-> PORT[CheckoutIntegration]
    PORT --> W[WalletPayments y WalletVerifier]
    PORT --> N[DemoNowPaymentsFlow y cliente MockTransport]
    IPN[POST firmado ASGI en memoria] --> IN[ReceiverInbox: inbox y cola persistentes]
    IN --> N
    N --> V[Consulta payment_id + verificación BEP20 simulada]
    W --> E[PaymentReconciliation y ledger existentes]
    V --> E
    E --> J[purchase_jobs: recibo y pago autorizado]
    J --> PORT
    PORT --> D[Despachador existente del arnés]
    D --> PF[Preflight: stock, precio y costo actuales simulados]
    PF --> F[FulfillmentCoordinator y OrderRepository]
    F --> P[Canboso / Bite Store simulados]
    P --> O[orders + order_details + checkout_fulfillments]
    O --> OUT[DeliveryCoordinator y Telegram simulado]
```

Las líneas continuas que parten de PORT describen el ensayo, no conexiones
comerciales habilitadas. No se añadieron handlers, comandos públicos, polling,
jobs automáticos o importaciones de este módulo a `bot.py` o `__main__.py`.

| Tramo | Implementación encontrada | Conexión en esta fase |
| --- | --- | --- |
| Producto, descripción, cantidad y total | `BotHandlers`, `PurchaseConversations`, catálogo, `Money` | Sin cambios visuales ni de precios |
| Selección de método | Wallet / USDT (BEP20), callbacks con sesión y propietario | Sin métodos nuevos; Binance Pay sigue retirado |
| Wallet comercial | `WalletRepository`, ledger y consulta de saldo | `wallet_payments=None`; no débito comercial |
| Wallet del ensayo | `WalletPayments` sobre `PaymentReconciliation` | Puerto `open/pay` de la nueva interfaz; saldo exclusivamente temporal |
| BEP20 comercial | `Bep20Deposits.open_checkout()` y renderizador existente | Sigue sin crear pagos NOWPayments |
| BEP20 del ensayo | `DemoNowPaymentsFlow.create_request()` | Puerto `open_usdt` con intención y cotización congeladas |
| IPN | `ReceiverApplication` y `ReceiverInbox` | Mismo receptor, firma y cola; ASGI local sin publicar |
| Verificación y conciliación | `DemoNowPaymentsFlow.check/process_pending`, `UsdtBep20Verifier`, `PaymentReconciliation` | Puertos `check/process_pending`; sin aceptar TXID como autorización |
| Compra | `FulfillmentCoordinator`, normalizadores Canboso/Bite Store | Se reutiliza el despachador del arnés, no un nuevo motor |
| Entrega | `DeliveryCoordinator` y estados persistentes de purchase_jobs | Remitente simulado; contenido privado no se registra |
| Reinicio | Cola, intentos, recibos, jobs y recuperación del arnés | Reconstrucción sobre la misma SQLite temporal; interfaz anterior invalidada |

## 2. Identificadores y contratos

No se añade una segunda arquitectura de pedidos ni una nueva base financiera.

- La sesión efímera de Telegram contiene propietario, producto, cantidad y total.
  El intento persistente congela producto/cantidad/precio/costo en `checkout_items`.
- `payment_attempts.id` es la referencia interna de pago. En el contrato actual
  NOWPayments DEMO se envía como `order_id`; no es el entero `orders.id`.
- `payment_id` identifica la factura remota simulada y queda asignado de forma
  única en `nowpayments_requests`. La cantidad y dirección asignadas son inmutables.
- La orden comercial local se crea después del pago, al reclamar la compra.
  `checkout_fulfillments` relaciona intento y `orders.id`. El comprador real de la
  orden está en `orders.user_id`; `OrderRepository.detail()` filtra por comprador
  pero no incluye ese campo en su vista. Se conserva la corrección previa E2E.
- La referencia de compra externa es `checkout:<attempt_id>`. La evidencia de
  pago, el payment_id, el TXID entrante y el identificador de pedido del proveedor
  son conceptos distintos; no se intercambian.

### Interfaz preparada

`jv_supply/checkout_integration.py` no realiza IO en el constructor y no inicializa
esquemas. Todas sus operaciones exigen `simulation=True` explícito; `1`, texto
`true` o configuración de entorno no habilitan la interfaz.

| Puerto | Contrato | Efecto permitido en ensayo |
| --- | --- | --- |
| `open(user_id, total, item, quantity, key)` | Puerto síncrono compatible con Wallet del handler; Money USD y producto validado por motor existente | Congelar intento/binding, sin debitar aún |
| `pay(user_id, attempt_id)` | Intento Wallet del propietario | Conciliar mediante WalletPayments y ledger, sin despachar por sí solo |
| `open_usdt(..., fees, ttl=600)` | Total, producto, cantidad, clave idempotente y FeeEvidence existente | Crear intento y solicitud NOWPayments simulada; creación incierta no se repite |
| `check(user_id, attempt_id)` | Solo intento USDT BEP20 propio | Consultar y verificar; no acepta importe, estado ni TXID del cliente como prueba |
| `process_pending()` | Mismo scope y motor vigentes | Procesar la cola persistente con sus límites y leases existentes |
| `dispatch_paid(user_id, attempt_id)` | Checkout paid, recibo simulation y job del comprador | Reanudar el despachador existente; el retorno no certifica una entrega |

`scope()` es una dependencia interna de confianza: el arnés comprueba que posee
la base temporal y devuelve su motor actual. La interfaz exige identidad de
motor, repositorio y base entre Wallet/NOWPayments. Tras reconstruir el arnés,
la interfaz antigua ya no corresponde al motor vigente y se rechaza.

Se mantienen las guardias internas de administrador, ruta temporal y
`httpx.MockTransport`. No se acepta un transporte NOWPayments operativo.
`dispatch(user_id, attempt_id)` es el despachador de simulación ya existente,
con preflight y coordinadores separados. La inyección no es un sandbox contra
código Python malicioso: los futuros adaptadores reales necesitarán revisión
explícita, no sustituir callbacks de prueba por funciones comerciales.

## 3. Integridad, estados y recuperación

La interfaz no mantiene una máquina de estados adicional ni ejecuta SQL UPDATE,
INSERT o migraciones. Sus lecturas de elegibilidad se complementan con la
revalidación transaccional de los coordinadores; la lectura previa no sustituye
la reserva exclusiva del job.

| Capa | Estados existentes relevantes | Regla conservada |
| --- | --- | --- |
| Intento | pending, verifying, paid, failed, expired, cancelled | Solo el conciliador verifica; el usuario no fija paid |
| Solicitud NOWPayments | creating, created, uncertain, review, reconciled | Referencia inmutable; no repetir creación incierta |
| Cola financiera | pending, checking, done, review | Lease persistente, generación, backoff y límite de intentos |
| Estado externo | waiting, confirming, confirmed, finished, parcialmente pagado, fallido/vencido | confirmed no autoriza; finished requiere evidencia y validaciones adicionales |
| Orden | processing, completed, failed/cancelled y demás estados del esquema | Se crea tras pago y se vincula al intento |
| Compra | queued, claimed, completed, review | Claimed o resultado incierto no se recompra al reiniciar |
| Entrega | ready, sending, sent, review | Sending interrumpido o respuesta incierta requiere revisión, sin reenvío ciego |

El motor existente conserva:

- Decimal/Money y unidades enteras, total/costo/cantidad congelados, moneda USD
  interna y contrato/red USDT BSC comprobados por sus verificadores.
- Wallet atómica: débito, movimiento, recibo, pago y job en una transacción;
  saldo insuficiente no crea dinero. No se han cambiado esas operaciones.
- Unicidad de bindings/recibos/transacciones y vínculo único de jobs/órdenes;
  callbacks simultáneos no sustituyen esas restricciones.
- Consulta posterior al IPN: firma válida autentica un mensaje, no autoriza por
  sí sola una compra. Importe, destino, moneda, red, vigencia y beneficio se
  vuelven a validar. La política DEMO actual exige importe recibido exacto;
  parcial/exceso o contradicciones no se autorizan automáticamente.
- Revalidación de stock, precio y costo antes del despacho, seguida de reserva
  transaccional y compra única. Si no puede probarse disponibilidad, revisión.
- Separación de recargas y compras: una recarga puede producir una única
  acreditación temporal y no pasa por `dispatch_paid` como checkout.
- Lectura de comprador en intento, job y orden antes de la entrega privada.
- Ante timeout de proveedor o Telegram, no se presupone rechazo. La compra
  incierta queda en review; la entrega incierta no provoca una segunda compra.

La recuperación usa `CompleteDemo.restart()` en las pruebas. Es reconstrucción
de objetos y clasificación de jobs interrumpidos, no un supervisor comercial ni
un reinicio del proceso real. La cola recupera trabajo aunque se pierda el wake
en memoria. El worker comercial permanente sigue pendiente.

El receptor ACK confirma el commit del inbox/cola, no la finalización de la compra.
Telegram no ofrece atomicidad con SQLite: no se promete exactamente una vez ante
resultados de envío desconocidos. Se conserva la revisión segura.

## 4. Ensayos y resultados de esta fase

Nuevo archivo: `tests/test_checkout_integration.py`, **18 métodos**, sin skips.
Todos usan TemporaryDirectory, base de staging marcada, secretos ficticios,
NOWPayments MockTransport, proveedores/Telegram simulados. Los guardias bloquean
DNS/conexiones y comprueban que nadie intentó utilizarlos incluso si capturó su
excepción. No se lee `.env` ni la SQLite comercial.

Cobertura añadida:

1. Puertos apagados antes de invocar dependencias.
2. Valores truthy no equivalen a activación explícita.
3. Handlers comerciales no construyen ni inyectan la interfaz.
4. Tener dependencias válidas no habilita automáticamente el adaptador.
5. Wallet y NOWPayments de ámbitos diferentes se rechazan.
6. Transporte no simulado bloqueado antes de la consulta.
7. Interfaz antigua invalidada y recuperación con el motor reconstruido.
8. Fixture cerrado no puede reutilizarse.
9. Wallet suficiente y doble clic, ambos proveedores: un débito/compra/entrega.
10. Wallet insuficiente sin créditos ni compras.
11. IPN ASGI firmado, repetido y fuera de orden, ambos proveedores.
12. Estados pendientes, parciales y fallidos sin despacho.
13. Comprador ajeno y método incorrecto rechazados.
14. Recarga separada de compra: un crédito temporal y ningún job de producto.
15. Compra incierta antes/después de posible aceptación, sin repetir al recuperar.
16. Telegram rechazado con certeza o incierto: sin segunda compra.
17. Dos compradores de igual importe con workers concurrentes, sin mezclar entregas.
18. Pérdida de IPN: recuperación por consulta persistente sin recrear el pago.

Los 20 casos E2E y 34 del arnés existentes ahora ejercitan también la interfaz.
Las 33 pruebas del receptor se conservan. Firma inválida, pagos insuficientes,
interrupciones y aislamiento del comprador mantienen sus comprobaciones anteriores.

**Resultado nuevo de todos esos casos: pendiente de ejecutar en PowerShell.**
No se publican resultados aprobados o latencias ficticias.

## 5. Archivos y límites de la modificación

- Nuevo: `jv_supply/checkout_integration.py`, interfaz desacoplada e inactiva.
- Modificado: `tests/complete_demo_support.py`, inyección explícita de la interfaz,
  delegación de puertos y reconstrucción de bindings al recuperar.
- Nuevo: `tests/test_checkout_integration.py`, 18 pruebas aisladas.
- Nuevo: `docs/INTEGRACION_COMERCIAL_SEGURA_JV_SUPPLY.md`, este informe.

No se cambiaron `bot.py`, `__main__.py`, Wallet/ledger, conciliadores, esquemas,
migraciones, cliente NOWPayments, verificador IPN, checkout visual, QR, dirección,
restock, proveedores o precios. No se abrió ni escribió una base comercial. No se
leyó/modificó `.env`, no se actuó sobre procesos o tareas de Windows y las cinco
entregas inciertas comerciales quedaron intactas.

## 6. Bloqueos antes de producción

Existe un bloqueo explícito para conectar dinero real **con el código actual**:
las tablas NOWPayments imponen source=simulation, el receptor exige staging y
los motores financieros/compras/entregas exigen simulación y ruta temporal.
`NowPaymentsConfig` rechaza cualquiera de las banderas reales activada.

No se cambia ese esquema ni se elimina ninguna guardia en esta fase. Una futura
operación real requiere diseño y migración auditados; NO utilizar la base de
staging, cambiar source, eliminar CHECKs o poner todas las banderas a true.

Pendiente de verificar documental y operativamente:

- Contrato real de NOWPayments: moneda usdtbsc habilitada, factura asignada al
  usuario/intento, red, payment_id/order_id, dirección y cantidades inmutables,
  transacción entrante frente a liquidación y significado del neto. Un TXID o
  dirección compartida por sí solos no atribuyen un depósito.
- Mínimos, comisión variable, gastos de red/liquidación/retiro, FX y neto con
  evidencia vigente. Las comisiones cero/paridad del fixture son ficticias.
- Política de cotización y vencimiento: el adaptador conserva ttl máximo actual
  de 600 segundos; el flujo NOWPayments limita también su cotización a 300 y
  FeeEvidence puede vencer antes. No se modifica el texto visual previo de 15
  minutos. Esa discrepancia debe resolverse explícitamente antes de cobrar.
- Pagos tardíos, parciales, excesivos y múltiples: evidencia conservada, revisión
  y reglas de conciliación/reembolso aprobadas; sin atribución por importe/hora.
- Adaptadores comerciales Canboso/Bite Store con contrato oficial, control de
  stock/costo y conciliación de compras inciertas por referencia; no reintento
  ciego. Mantener normalizadores y los 13 formatos Bite Store existentes.
- Transporte privado real y política segura de fallos/revisión, sin credenciales
  de productos en logs. La entrega fallida no puede recrear el purchase job.
- Separación de simulación y dinero real, respaldo/restauración y recuperación
  probados. Las APIs remotas no participan de una transacción SQLite global.

### HTTPS/IPN público

La ruta existente es `/payments/nowpayments/ipn`; el healthcheck es `/healthz`.
No se publicaron. Reutilizar `docs/DESPLIEGUE_HTTPS_IPN.md` para preparar, en una
fase autorizada, dominio y HTTPS válido, reverse proxy, límites de cuerpo,
servicio ASGI separado, firma HMAC SHA-512 con secreto real y comparación
constante, persistencia antes del ACK, worker recuperable y consulta posterior
API. Primero staging aislado; no exponer la computadora ni registrar secretos.

## 7. Activación futura: autorización expresa, no ejecutada

1. Aprobar estas pruebas y regresión completa desde PowerShell.
2. Elegir y validar el contrato comercial NOWPayments, costos y atribución.
3. Aprobar por separado diseño/migración de datos reales y política de estados,
   vencimientos, fallos y devoluciones. No alterar bases históricas en el ensayo.
4. Validar HTTPS/IPN y recuperación con staging y transportes controlados.
5. Revisar adaptadores reales de compra y Telegram, secretos, acceso y respaldos.
6. Solo con autorización posterior, planificar una operación real limitada y
   observada. Habilitar independientemente creación de pagos, conciliación/abono,
   compras y entrega; retiros permanecen fuera del alcance.
7. Conservar revisión manual y capacidad de suspender nuevas operaciones sin
   borrar evidencias o repetir compras/envíos inciertos.

No se autoriza ni programa ninguno de esos pasos mediante este documento.

## 8. Comandos de validación PowerShell

Desde el proyecto, sin arrancar otro bot ni detener el actual:

```powershell
Set-Location -LiteralPath 'C:\ruta\a\JV-Supply'
& .\.venv\Scripts\python.exe -B -m unittest tests.test_checkout_integration -v
if ($LASTEXITCODE -ne 0) { throw 'Fallaron adaptadores: no activar operaciones reales.' }
```

Regresión focalizada: **105 métodos esperados** (18 + 20 + 34 + 33).

```powershell
& .\.venv\Scripts\python.exe -B -m unittest tests.test_checkout_integration tests.test_ipn_delivery_e2e tests.test_complete_demo tests.test_ipn_server -v
if ($LASTEXITCODE -ne 0) { throw 'Falló la integración aislada.' }
```

Suite completa posterior, esperado por recuento estático: **1,553**.

```powershell
& .\scripts\Validar-JVSupply.ps1
```

Estos comandos de pruebas no publican endpoints, no requieren claves reales,
no habilitan operaciones ni ejecutan polling. No ejecutar `python -m jv_supply`
para validar esta fase. Un OK de simulaciones no sustituye pruebas operativas
autorizadas ni significa que JV Supply esté listo para cobrar dinero real.

## Conexión de los coordinadores existentes

`CheckoutIntegration` admite ahora los puertos `purchase`, `delivery` y
`preflight(attempt_id)` en lugar del callback de despacho del arnés. Exige la
misma base, repositorio, actor de auditoría y ámbito financiero; no acepta mezclar
ambos modos de despacho. Se reutilizan `purchase_jobs`, intentos, recibos y ledger.
No se construyen transportes, tareas, tablas ni otro motor financiero.

- `process_pending()` concilia mediante el flujo existente y, si se conectaron
  esos puertos, reanuda jobs autorizados en el mismo ciclo.
- `resume_orders()` procesa lotes limitados, con concurrencia máxima de tres.
  Solo selecciona checkouts pagados con recibo de la fuente admitida. Compras en
  revisión, envíos inciertos y entregas confirmadas quedan fuera de la selección.
- El preflight se hace antes de reclamar la compra: stock/precio no verificables
  retienen el job sin POST; una excepción temporal conserva el estado queued.
- `recover_purchase(user_id,attempt_id)` obtiene proveedor, ID, coste y cantidad
  del pedido persistido. `FulfillmentCoordinator.recover()` solo usa GET Bite,
  revalida la entrega y la enlaza al pedido. El coordinador privado reclama una
  sola entrega al comprador original. Sin ID no reintenta la compra.
- Canboso no se elimina ni se sustituye por Bite. Sus operaciones comerciales y
  recuperación permanecen bloqueadas por falta de tipos y modelos oficiales.

Todo lo anterior conserva el cierre financiero existente: solo SQLite temporal,
recibos simulation y transportes de prueba autorizados. No hay un modo comercial
nuevo, inyección en el bot activo ni promoción de datos ficticios a reales.
Wallet sigue siendo transaccional e idempotente en ese ámbito. El poller operativo
NOWPayments conserva finished para revisión; aún no autoriza dinero comercial.
Se conserva el recargo coste × 1.30 y el bloqueo por comisiones/neto desconocidos.
La activación pública depende también de las [reglas de Telegram para bienes
digitales](https://core.telegram.org/bots/payments-stars), sin cambiar aquí el checkout.

Se añadieron diez pruebas de conexión a `test_bite_purchase_connection.py`, sin
otra implementación de pagos. Cubren ambos métodos, pago parcial, falta de saldo,
duplicados, reinicios, stock/precio cambiado, GET de recuperación, comprador
incorrecto, transporte live prohibido, fallo de entrega y ausencia de fallback de
Canboso a Bite. Python no se ejecutó. Pasaron 16 controles SQL con Node/SQLite en
memoria y el control léxico de cuatro archivos; no equivalen a aprobar unittest.
No hubo cambios de esquema ni acceso a SQLite comercial.

Regresión enfocada de los módulos compartidos: 127 métodos definidos por recuento
estático, incluidos los diez nuevos; resultado de ejecución pendiente.

```powershell
& .\.venv\Scripts\python.exe -B -m unittest tests.test_canboso tests.test_canboso_purchase_connection tests.test_bite_purchase_connection tests.test_checkout_integration tests.test_complete_demo -q
```

Archivos de esta conexión: `checkout_integration.py`, `fulfillment.py`, `orders.py`,
`tests/test_bite_purchase_connection.py` y este documento.
