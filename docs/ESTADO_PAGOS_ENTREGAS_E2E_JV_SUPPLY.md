# Estado de pagos y entregas de extremo a extremo

Auditoría del 4 de noviembre de 2026, Honduras. Inspección local posterior a la
validación completa de 1,515 pruebas comunicada por el propietario.

**Resultado: ambos recorridos están conectados en un arnés DEMO explícito. No
están conectados como circuito comercial real. La nueva ejecución E2E quedó
bloqueada antes de arrancar Python; no se inventan resultados individuales.**

Se creó solamente este documento. No se modificaron archivos Python, tests,
configuración, QR, inventario, notificaciones ni migraciones. No se abrió SQLite
comercial ni se leyó `.env`; tampoco se inició polling, se activó una tarea o se
envió una petición a NOWPayments, blockchain, Telegram o proveedores. Las cinco entregas
inciertas comerciales permanecieron fuera de esta auditoría.

## Evidencia de ejecución y documentación reutilizada

Se revisaron `FLUJO_COMPLETO_DEMO.md`, `INTEGRACION_FINAL_NOWPAYMENTS.md`,
`AUDITORIA_FINANCIERA.md` y los módulos/fixtures actuales. Los primeros documentos
describen fases y recuentos anteriores; no se trataron sus limitaciones de aquella
fecha como resultados nuevos. No se reconstruyó el sistema.

El archivo local `.runtime/ultima_prueba.log` contiene:

```text
Validación iniciada: 2026-11-05 01:30:42 UTC
python -m unittest discover -s tests -q
Ran 1515 tests in 351.410s
OK
Código de salida: 0
```

Es evidencia **histórica** de la suite completa. No contiene un informe individual
nuevo de esta sesión. El módulo `tests/test_complete_demo.py` define 34 métodos
y no contiene skips; el de IPN define 33. El total estático sigue siendo 1,515.

Tras comprobar el aislamiento de los fixtures se intentó exactamente:

```powershell
& .\.venv\Scripts\python.exe -B -m unittest tests.test_complete_demo -v
```

El launcher devolvió `Acceso denegado` al localizar su intérprete base Python 3.13,
con código de salida 1, antes de ejecutar unittest. **0 pruebas Python ejecutadas;
0 recorridos nuevos completados.** No se insistió con otro intérprete ni se
intentó el CLI o módulos adicionales después del rechazo.

Como comprobación complementaria sí se ejecutó:

```powershell
node --no-warnings scripts/check_wallet_bep20_schema.cjs
```

Resultado: **39 comprobaciones SQLite en memoria; 39 aprobadas**. Verifican
restricciones, migraciones e idempotencia SQL. No abren la base comercial, no
ejecutan asyncio y **no sustituyen el recorrido E2E**. No se midieron latencias
E2E nuevas ni se publican percentiles sin ejecución.

## A. Recorrido Wallet DEMO

```mermaid
flowchart TD
    A[Producto y cantidad en handlers existentes] --> B[Wallet: saldo del ledger temporal]
    B --> C{Saldo suficiente}
    C -->|No| D[Sin débito, compra ni entrega]
    C -->|Sí| E[Puente de pruebas: WalletPayments y conciliador]
    E --> F[Transacción: débito único, recibo, paid y purchase job]
    F --> G[Preflight del arnés: stock y precio simulados actuales]
    G --> H{Datos válidos}
    H -->|No| I[Revisión sin compra]
    H -->|Sí| J[Compra Canboso o Bite Store simulada]
    J --> K[Normalización y unidades completas]
    K --> L[DeliveryCoordinator y Telegram simulado]
    L --> M[Acuse persistido e historial temporal]
```

`CompleteDemo(enabled=True)` crea un TemporaryDirectory propio. El saldo se aporta
mediante `seed_wallet()` dentro de esa base ficticia, sin leer una Wallet real.
`_WalletBridge` reutiliza `WalletPayments` y la conciliación existentes. El test
principal usa saldo inicial sintético, verifica el débito, repite el clic y exige
una sola compra, una sola entrega y ningún crédito por ese pago.

La semilla administrativa no es evidencia de una recarga auténtica. El arnés no
crea una segunda billetera comercial ni abonos DEMO en la base comercial.

## B. Recorrido USDT BEP20 DEMO

```mermaid
flowchart TD
    A[Producto y cantidad] --> B[Checkout sobrescrito solo por el arnés]
    B --> C[Solicitud NOWPayments individual en MockTransport]
    C --> D[IPN sintético firmado HMAC SHA-512]
    D --> E[Validación de firma y contexto]
    E --> F[Inbox y cola SQLite temporal]
    F --> G[Consulta simulada por payment_id]
    G --> H{finished y datos coherentes}
    H -->|No| I[Pendiente o revisión: sin compra]
    H -->|Sí| J[Verificador BEP20 con recibo blockchain simulado]
    J --> K{Importe, atribución, vigencia y rentabilidad válidos}
    K -->|No| I
    K -->|Sí| L[Conciliación atómica: recibo, paid y job único]
    L --> M[Preflight y compra simulada al proveedor]
    M --> N[Entrega privada simulada e historial temporal]
```

El IPN del arnés entra por `DemoNowPaymentsFlow.ingest()` y utiliza el verificador
de firma y la persistencia reales del proyecto. **No equivale a haber recibido un
webhook por HTTPS público**. La compra depende de una consulta posterior simulada,
no de la firma, un TXID del usuario o el estado `confirmed` aislados.

Las direcciones individuales y los campos de la factura son generados por el
simulador. No prueban que una cuenta real de NOWPayments los entregue con esa
semántica. `_chain()` es otro adaptador simulado, pero construye su recibo con los
datos del fixture de factura: no aporta evidencia independiente de una blockchain
real. Los tests específicos de BEP20 cubren contradicciones con datos sintéticos.

El fixture de QR es una imagen blanca en memoria para probar foto/caption; no es
un QR financiero ni una nueva validación del QR comercial. Los tests existentes
de QR mantienen esa responsabilidad. No se cambió el diseño aprobado.

## Qué está conectado y qué está separado

| Componente | Conexión existente | Límite actual |
| --- | --- | --- |
| Telegram, producto, cantidad y métodos | `BotHandlers`, catálogo y conversación existentes | El proceso comercial conserva Wallet / USDT (BEP20), en DEMO |
| Wallet y ledger | Operaciones transaccionales sobre el mismo repositorio | El bot construye `wallet_payments=None`; no despacha el pago Wallet real |
| Wallet → conciliación | `_DemoHandlers` inyecta `_WalletBridge`/`WalletPayments` | La inyección existe en tests, no en el arranque comercial |
| Checkout → NOWPayments | `_DemoHandlers._open_bep20_checkout()` crea la solicitud simulada | El método comercial usa `Bep20Deposits.open_checkout()`, sin crear pagos NOWPayments |
| Consultar pedido → verificación | El arnés llama `runtime.check()` | El callback comercial lee/renderiza el intento local; no consulta NOWPayments |
| IPN → inbox/cola | Firma y persistencia compartidas por flujo DEMO y receptor ASGI | Recibir una notificación no autoriza ni compra |
| Receptor ASGI | `ReceiverApplication` y `ReceiverInbox`, ruta `/payments/nowpayments/ipn` | Base exclusiva de staging con guardia; no acepta SQLite comercial |
| IPN → worker de conciliación | `process_pending()` se invoca explícitamente en pruebas | El lifespan del receptor no inicia worker financiero |
| Conciliación → purchase job | Trigger SQL al pasar checkout a paid con recibo | Las protecciones actuales exigen fuente simulation y entorno temporal |
| Preflight de stock/precio | `CompleteDemo._preflight()` vuelve a consultar el proveedor simulado | Esa coordinación previa al despacho está en el arnés, no en un worker comercial activo |
| Job → compra | `FulfillmentCoordinator` + adaptadores del arnés | Clientes de catálogo Canboso/Bite Store no implementan una compra comercial habilitada |
| Compra → normalización | `parse_bite_delivery()` y `canboso_delivery()` | Normalizan estructuras esperadas; no validan aquí una respuesta HTTP comercial real |
| Entrega privada | `DeliveryCoordinator` con `send_private` del simulador | No se inyecta un transporte de entrega comercial en el bot |
| Recuperación | `CompleteDemo.restart()`, `poll()` y `drain()` reconstruyen/procesan datos persistentes | Son acciones del arnés; no un supervisor financiero de producción |

Hay integración real entre módulos **dentro del arnés**. No son 34 pruebas que
inventen otra arquitectura contable; reutilizan Wallet, recibos, triggers, órdenes
y coordinadores del proyecto. Los extremos y los puentes de orquestación son de
prueba y deben identificarse como tales.

### Alcance exacto del ensayo ASGI existente

`tests/test_ipn_server.py` prueba solicitudes ASGI en memoria, sin abrir sockets:
firma, formato, ACK posterior al commit, repetición, conflictos, cola persistente
y recuperación. En `test_coordinator_outage_does_not_block_ack_and_later_mock_query_recovers`
se crea posteriormente un conciliador simulado sobre la base de staging y se
obtiene un recibo y un job. **Ese test termina antes de la compra y la entrega.**

Por tanto, hay cobertura separada de:

1. Checkout → IPN por ingest → conciliación → compra → entrega, en CompleteDemo.
2. Solicitud ASGI → inbox de staging → conciliación simulada → job, en IPN server.

No se encontró un único caso que atraviese el receptor ASGI de staging y continúe
por el mismo worker hasta una entrega Telegram simulada. Tampoco se ha publicado
ni comprobado un receptor HTTPS real durante esta tarea.

## Barreras contra compra antes del pago

El código actual utiliza varias barreras, no solo el orden de un callback:

- `nowpayments_flow.check()` no autoriza `waiting`, `confirming`, `confirmed`,
  `sending`, `partially_paid`, fallos, vencimientos o datos contradictorios.
- `finished` todavía exige contexto correcto, importe efectivamente recibido,
  neto suficiente, cotización/costos vigentes y verificación BEP20 simulada válida.
- El recibo y la transición a paid se registran transaccionalmente. Para compras,
  el trigger existente genera un job único; para recargas se usa el vínculo de
  crédito, sin job de compra.
- `CompleteDemo.drain()` selecciona solamente jobs asociados a paid.
- `OrderRepository._prepare_paid_checkout()` vuelve a exigir propietario, propósito
  checkout, paid, recibo simulation, artículo/total compatibles y job disponible.
  Sin ello rechaza la preparación antes de invocar `fulfill()` del adaptador.
- PRIMARY KEY/UNIQUE en intentos, recibos, transacciones, créditos, jobs y vínculos
  de pedido impiden repetir efectos al repetir una confirmación.

La revisión estática confirma esas comprobaciones; la prueba nueva de su ejecución
no pudo correr. No se sustituye esta limitación por una confirmación ficticia.

## Resultado de cada prueba E2E existente

Los siguientes nombres son métodos de `tests.test_complete_demo.CompleteDemoTests`.
Se muestra qué comprueba cada aserción. **PENDIENTE significa no ejecutada de nuevo
en esta sesión por el bloqueo del intérprete**, no un fallo observado del caso.
La evidencia histórica disponible es el OK agregado de la suite de 1,515 pruebas.

| Método, sin prefijo `test_` | Resultado exigido por la prueba | Ejecución nueva |
| --- | --- | --- |
| explicit_enablement_and_external_updates_are_rejected | Activación explícita y rechazo de actualizaciones ajenas | PENDIENTE |
| product_quantity_methods_and_original_description_are_preserved | Ficha, cantidad y Wallet/BEP20 conservados | PENDIENTE |
| wallet_sufficient_balance_completes_one_purchase_and_private_delivery | Un débito, compra y entrega; doble clic inocuo | PENDIENTE |
| wallet_insufficient_balance_and_forged_pay_do_not_create_funds | Sin crédito, compra o entrega con saldo insuficiente | PENDIENTE |
| bep20_qr_caption_status_callback_finishes_without_redesign_or_second_photo | BEP20 conciliado entrega una vez sin duplicar la foto | PENDIENTE |
| customer_text_txid_and_legacy_binance_callbacks_never_authorize | Un texto/TXID o callback retirado no autoriza | PENDIENTE |
| waiting_confirming_confirmed_partial_failed_expired_do_not_dispatch | Estados no autorizados no generan efectos comerciales | PENDIENTE |
| invalid_signature_does_not_enqueue_or_authorize | Firma falsa no entra al inbox ni autoriza | PENDIENTE |
| duplicate_callbacks_and_concurrent_workers_have_one_receipt_purchase_delivery | IPN repetido/concurrencia: un recibo, pedido, compra y entrega | PENDIENTE |
| lost_ipn_recovers_by_persisted_status_query_after_restart | Consulta posterior recupera IPN perdido sin recrear pago | PENDIENTE |
| out_of_order_waiting_ipn_cannot_undo_finished_api_payment | Un callback antiguo no deshace ni duplica el pago | PENDIENTE |
| authenticated_but_contradictory_api_result_cannot_authorize | Conflicto de order_id deja revisión | PENDIENTE |
| wrong_asset_response_remains_pending_without_effects | Otra red/moneda no paga el pedido | PENDIENTE |
| two_buyers_same_amount_have_exclusive_invoices_and_private_deliveries | Misma cantidad no mezcla facturas ni destinatarios | PENDIENTE |
| foreign_callback_cannot_query_another_buyers_invoice | Aislamiento de compradores | PENDIENTE |
| two_same_owner_orders_do_not_mix_delivery_context | Pedidos simultáneos del mismo usuario separados | PENDIENTE |
| small_prices_010_077_and_dynamic_minimum_use_existing_pricing | Mínimos dinámicos para precios sintéticos 0.10/0.77 | PENDIENTE |
| unknown_fees_and_unprofitable_processing_block_request_creation | Costos desconocidos o utilidad insuficiente bloquean creación | PENDIENTE |
| cancelled_or_expired_quote_never_dispatches_late_finished_payment | Cancelación/vencimiento impiden compra tardía | PENDIENTE |
| restart_after_financial_commit_recovers_single_queued_purchase | Reinicio tras pago conserva una compra y entrega | PENDIENTE |
| provider_timeout_and_uncertain_purchase_are_not_repeated | Timeout antes/después de posible aceptación requiere revisión | PENDIENTE |
| stock_or_price_change_after_payment_blocks_supplier_dispatch | Agotamiento, cambio de precio o dato no verificado impiden compra | PENDIENTE |
| definitely_not_sent_can_retry_without_duplicate_delivery | Rechazo seguro simulado permite un reintento sin duplicado | PENDIENTE |
| definitely_not_sent_retries_are_bounded | Máximo dos intentos del simulador, después revisión | PENDIENTE |
| telegram_timeout_after_acceptance_remains_uncertain_after_restart | Posible entrega no se reenvía tras reinicio | PENDIENTE |
| restart_during_supplier_call_preserves_uncertainty | Compra reclamada/interrumpida no se repite | PENDIENTE |
| restart_during_telegram_call_does_not_resend | Envío interrumpido no se duplica | PENDIENTE |
| slow_provider_does_not_block_second_buyers_delivery | Un proveedor lento no bloquea todo el flujo | PENDIENTE |
| wallet_topup_is_credited_once_and_never_creates_purchase_job | Recarga: un crédito y ningún job de compra | PENDIENTE |
| restart_after_purchase_before_delivery_recovers_without_buying_again | Entrega pendiente recuperada sin recomprar | PENDIENTE |
| metrics_record_real_mock_durations_without_invented_recovered_origin | Métricas de mocks sin secretos ni origen inventado | PENDIENTE |
| restart_after_payment_commit_before_ack_recovers_without_duplicate_effects | Commit financiero anterior al ACK de cola no se repite | PENDIENTE |
| cli_default_never_constructs_demo_or_touches_database | CLI sin activación no construye fixtures | PENDIENTE |
| percentiles_use_full_samples_and_have_no_values_without_measurements | Agregación correcta y sin percentiles ficticios | PENDIENTE |

### Alcance y brechas de la matriz obligatoria

Pago duplicado, IPN repetido, pago parcial, agotamiento, timeout de compra,
incertidumbre, reinicios, fallo Telegram y doble acreditación tienen casos
existentes, como se indica arriba. Las pruebas de `test_payment_reconciliation`,
`test_financial_audit` y `test_nowpayments_integration` amplían precisión, rollback,
importes incorrectos, duplicados y transacciones fuera de orden.

El caso de error de compra del arnés principal se inyecta como **TimeoutError**.
El coordinador captura otras excepciones y conserva revisión, y hay pruebas de
normalizadores/entregas inválidas en `test_checkout_flow`. No se encontró en
CompleteDemo un caso específico de rechazo genérico del proveedor, distinto de
timeout, atravesando todo el recorrido. No se declara esa variante E2E aprobada.
Un HTTP 5xx de compra real tampoco puede validarse con adaptadores de catálogo
de solo lectura: falta el transporte comercial correspondiente.

El reintento de Telegram de `_send_private()` solo existe en el simulador cuando
este demuestra `DefinitelyNotAccepted`. No acredita que cualquier error de red
real sea seguro para reintentar. No hay garantía general de entrega exactamente
una vez entre Telegram y SQLite; una salida ambigua queda review.

## Qué impide activar dinero real

No es una lista de credenciales que baste completar:

1. **Guardias de código y persistencia.** El cliente NOWPayments exige simulation
   y MockTransport. Su configuración rechaza banderas reales true. Conciliador,
   débitos/créditos y fulfillment exigen entorno temporal; los recibos conservan
   CHECK(source='simulation'). Cambiar `.env` no crea una integración autorizada.
2. **Atribución auténtica.** La factura/dirección individual es una propiedad del
   simulador. Deben demostrarse en la cuenta real la asociación usuario/pedido,
   payment_id/order_id, red y transferencia. La dirección compartida actual y un
   TXID introducido no bastan.
3. **Semántica y evidencia de NOWPayments.** Confirmar campos de importe recibido,
   neto, TXID de entrada frente a liquidación, estados terminales, expiración,
   pagos parciales/superiores y creación con respuesta perdida. No reemitir un
   POST cuando no se sabe si el proveedor ya lo aceptó.
4. **RPC y firma reales.** Fuente blockchain confiable, coherencia de cadena,
   contrato, logs, receptor, unidades, bloques/finalidad y confirmaciones; vectores
   auténticos IPN y canonicalización. Nada de eso se demuestra por un mock.
5. **Infraestructura y recuperación.** HTTPS/IPN, secretos protegidos, cola y
   worker con la misma autoridad de datos y una política de reinicios/leases.
   El receptor staging no es una base comercial sincronizada automáticamente.
6. **Adaptadores de compra y entrega.** Transportes auténticos de cada proveedor,
   límites, stock/precio antes de despachar, formatos originales, autorización de
   cantidad/costo, consulta/reconciliación de compras inciertas y transporte
   Telegram privado. Los trece formatos de Bite Store tienen normalizador; eso
   no implementa por sí solo la compra HTTP. Canboso necesita su contrato real.
7. **Economía y plazos.** Las pruebas usan costos conocidos cero y FX sintético
   1 USD/USDT. No verifican comisiones, ingreso neto o rentabilidad real. Se
   conserva recargo sobre costo del 30 %, no margen neto del 30 % sobre venta.
   Resolver la discrepancia documentada de 600 s internos frente a textos
   históricos de 15 minutos, separando cotización, intento y confirmaciones.
8. **Migración y autorización.** Diseñar cambios aditivos auditados, backup,
   separación de simulation/real, pruebas operativas y activación independiente
   de creación, abonos, compra y entrega. Nunca quitar una guardia para convertir
   directamente la base DEMO en comercial ni restaurar bases sobre datos vivos.

El ledger interno `admin_adjustment` existe y puede escribir si lo invoca código
autorizado. No es un handler público ni se invocó contra datos reales. No se
afirma que todos los métodos de mantenimiento sean incapaces de escribir.

## Siguiente paso seguro y cambio mínimo recomendado

**Primero, obtener una ejecución focalizada reproducible desde PowerShell del
propietario**, que sí pudo ejecutar la suite completa. Registrar resultado por
caso; si falla, localizar el fallo antes de cambiar producción.

Después, como cambio mínimo de pruebas, extender el arnés existente con un caso
que envíe un IPN firmado a `ReceiverApplication`, procese su misma base temporal
de staging con el worker DEMO y continúe con compra y Telegram simulados. Añadir
el rechazo genérico del proveedor distinto de timeout. No crear otro ledger,
worker financiero paralelo ni comando público de confirmación.

No se implementaron esas extensiones en esta fase. Hasta tener esa evidencia,
la unión HTTP receptor→worker→entrega completa permanece sin un caso único de
validación, aunque existan pruebas separadas de ambos lados. El siguiente cambio
comercial requiere además resolver los bloqueos anteriores; no es inyectar los
simuladores en el bot real ni permitir flags true.

## Comandos de validación aislada

Desde la raíz del proyecto, con el bot manual intacto. Estos comandos ejecutan
fixtures temporales; no inician `python -m jv_supply` ni polling. No se necesita
leer `.env` ni usar claves comerciales.

```powershell
Set-Location -LiteralPath 'C:\ruta\a\JV-Supply'
& .\.venv\Scripts\python.exe -B -m unittest tests.test_complete_demo -v
if ($LASTEXITCODE -ne 0) { throw 'Falló la validación E2E aislada; revisar el error.' }
```

Cobertura complementaria de receptor, conciliación y persistencia:

```powershell
& .\.venv\Scripts\python.exe -B -m unittest tests.test_ipn_server tests.test_nowpayments_integration tests.test_financial_audit tests.test_wallet_bep20 tests.test_payment_reconciliation -v
if ($LASTEXITCODE -ne 0) { throw 'Falló la validación financiera complementaria.' }
```

Ensayo adicional opcional, solo después de pruebas OK. Dos muestras por método
alternan Canboso/Bite Store: cuatro compras/entregas ficticias en total.

```powershell
& .\.venv\Scripts\python.exe -B -m scripts.run_complete_demo --run-demo --samples 2
if ($LASTEXITCODE -ne 0) { throw 'Falló el recorrido DEMO; no habilitar operaciones reales.' }
```

El CLI exige activación explícita y no acepta token ni ruta comercial. La imagen,
referencias, claves y credenciales de producto del arnés son sintéticas. Un resultado
OK o latencias bajas de ese comando no certifican APIs, blockchain o Telegram reales.
No ejecutar la suite completa de nuevo por esta modificación documental salvo
que haya otros cambios que lo justifiquen.

## Conclusiones obligatorias

1. **¿Wallet → compra → entrega funciona en DEMO?** Está conectado en el arnés y
   tiene una prueba específica. La suite histórica está en OK; la nueva ejecución
   desde Codex no pudo confirmarlo por acceso denegado. No hay un eslabón DEMO
   ausente identificado en ese recorrido.
2. **¿USDT → IPN → compra → entrega funciona en DEMO?** Existe el recorrido con
   ingest firmado, API y blockchain simuladas. Su ejecución nueva quedó bloqueada.
   El receptor ASGI y su recuperación tienen pruebas separadas, sin una prueba
   única encontrada hasta la entrega final atravesando ese receptor.
3. **¿Qué no está conectado al bot comercial?** Inyección WalletPayments, creación
   NOWPayments desde checkout, verificación desde status, worker IPN financiero,
   preflight/despacho y recuperación de jobs, adaptadores de compra y transporte
   privado comercial. Los puentes operativos están en tests.
4. **¿Qué impide activar pagos y entregas reales?** Guardias deliberadas de código
   y esquema, atribución/campos reales no demostrados, infraestructura y RPC,
   transportes comerciales, costos, plazos, migración y autorización operativa.
5. **¿Cuál es el siguiente paso más seguro?** Ejecutar las pruebas aisladas desde
   PowerShell y cerrar la unión ASGI→worker→entrega en un fixture temporal, sin
   tocar el bot vivo. Después planificar una fase comercial separada y autorizada.

**No se declara JV Supply listo para cobrar o entregar productos reales.**
