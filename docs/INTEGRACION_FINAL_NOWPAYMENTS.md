# NOWPayments + Wallet + pedidos: integración aislada DEMO

Fecha: 3 de noviembre de 2026. Base comunicada: **1,383 pruebas aprobadas**.

**Alcance completado:** cliente desacoplado, creación individual simulada,
autenticación IPN, recepción HTTP ASGI sin servidor, inbox/cola persistentes y
conciliación con el motor existente en SQLite temporal. Se prepara comparación
de rentabilidad y se definen pruebas del recorrido hasta compra/entrega simuladas.

**No es una integración comercial activable con una bandera.** Se priorizaron las
capas pago/IPN/conciliación, conforme a la alternativa de alcance solicitada. No se
conectaron handlers, tareas de inicio, servidor HTTPS, RPC o proveedores reales.
La automatización operativa, validación de stock al despachar y despliegue siguen
pendientes. No se afirma que la suite nueva haya pasado: Python no pudo ejecutarse.

## 1. Arquitectura encontrada y reutilizada

| Componente existente | Uso y conservación |
| --- | --- |
| Producto/cantidad | `purchase_conversation.py`, handlers y catálogo: ficha única, total y selección Wallet / USDT (BEP20). No se modifican. |
| Intento | `PaymentAttempts`, `payment_attempts`, `checkout_items`: usuario, finalidad, contexto y compra congelados, una máquina de estados. |
| Recarga | `WalletRepository.request_topup`, `wallet_operations`: solicitud pendiente; no equivale a saldo. |
| Saldo | Wallet USD, movimientos, centavos/Decimal, auditoría y vínculos idempotentes. No se crea otro ledger. |
| Verificación | `UsdtBep20Verifier`, `Bep20Config`, `ChainReceipt` y `SettlementTerms`: se reutilizan para el recibo independiente de cadena. |
| Atribución | Prototipo anterior identifica los requisitos de asignación independiente. NOWPayments aporta un origen alternativo por factura; no se altera su asignador ni el destino compartido. |
| Conciliación | `PaymentReconciliation`: mismas tablas, transacción de recibo/pago/crédito y restricciones UNIQUE. Se instancia con el adaptador del intento; no sustituye adaptadores ajenos. |
| Pedido | El trigger existente crea exactamente un `purchase_job` al pasar un checkout verificado a `paid`. |
| Compra/entrega | `FulfillmentCoordinator` y `DeliveryCoordinator` conservan Canboso, los 13 formatos Bite Store e historial privado. Se usan con mocks en las pruebas nuevas. |
| Persistencia | SQLite v17 permanece intacto. Metadatos nuevos solo se instalan explícitamente mediante `prepare_demo()` en una base temporal autorizada. |

Binance permanece retirado del checkout. Sus registros históricos no se eliminan.
El bot público sigue con Wallet + USDT (BEP20), sin instalar este cliente ni cambiar
QR, dirección configurada, textos, distribución o callbacks. La configuración
existente de `.env` no se leyó ni modificó.

## 2. Componentes añadidos y recorrido

`nowpayments.py` separa `ReadOnlyNowPayments`, `PaymentCreationClient`,
`PaymentSnapshot`, `IpnVerifier` y configuración. Ambos clientes **exigen
`simulation=True` y `httpx.MockTransport`** en esta versión. Sin ambos, se rechaza
la operación antes de HTTP; no existe transporte comercial habilitado.

Se admiten las consultas documentadas de monedas, mínimo, estimación y
`GET /payment/{payment_id}`. La creación está únicamente en `POST /payment` de
la subclase correspondiente, sin reintentos automáticos. No hay auth con
contraseña, payouts, retiros o conversiones. Se rechazan otras rutas/orígenes y
redirecciones. JSON se lee con Decimal, sin cuerpos ni credenciales en errores.
[Referencia oficial de endpoints](https://nowpayments.zendesk.com/hc/en-us/articles/21345824322717-API-and-endpoint-description).

`DemoNowPaymentsFlow` recibe un intento ya creado por la infraestructura existente:

1. Autoriza administrador, simulación y misma base temporal del ledger.
2. Comprueba selección USDTBSC, disponibilidad, mínimo variable y estimación USD
   hacia USDTBSC. `/full-currencies` puede servir de alternativa; una cuenta
   seleccionada no sustituye disponibilidad global ni autorización del negocio.
3. Comprueba costos/cotización sintéticos y rentabilidad; sin datos suficientes
   no crea una solicitud de pago ni aplica precios.
4. Reserva persistentemente `creating` antes del POST simulado. El `order_id`
   enviado es el ID interno del intento, no un identificador elegido por el cliente.
5. Valida respuesta: ID, orden, precio USD, importe USDT, destino y estado inicial.
   Guarda el vínculo exclusivo e inmutable y encola consulta de estado.
6. IPN auténtico se persiste y despierta la cola. No compra ni acredita.
7. Un trabajador consulta la API de nuevo y comprueba toda la asociación. Solo
   `finished`, recepción exacta y datos coherentes pueden continuar a comprobación
   blockchain, costos y autorización del conciliador existente.
8. En simulación financiera explícita, el motor común genera un crédito de recarga
   o un trabajo de compra, nunca ambos. Su valor predeterminado es desactivado.

La dirección por factura queda reservada UNIQUE. No se utiliza
`BEP20_RECEIVE_ADDRESS` compartida para atribuir estos pagos, ni se cambia su valor.
Repetir una solicitud devuelve su referencia previa, incluso si está incierta;
no genera otro POST. No se presupone idempotencia externa de `order_id`.

El QR fijo actual valida la dirección compartida configurada. **No puede
reutilizarse como QR de una factura con otro destino.** La conexión futura al
checkout requiere autorizar datos/QR por factura, comprobar su decodificación
contra la asignación del proveedor y conservar el mismo diseño visual. No se
genera una imagen nueva ni se desactiva la validación del QR actual en esta fase.

## 3. IPN y endpoint HTTPS futuro

Ruta ASGI preparada: **`/payments/nowpayments/ipn`**, exclusivamente POST JSON.
`IpnApplication` no hace listen, no abre puertos y no se registra en el bot.
Las pruebas invocan la aplicación en memoria. No se inventa una URL pública.

La firma se comprueba mediante `x-nowpayments-sig`, orden recursivo de claves,
JSON compacto UTF-8 y HMAC-SHA512 con comparación constante. Se rechazan claves
JSON duplicadas, no finitos, formatos de firma incorrectos y cuerpo mayor de
64 KiB. La representación numérica admite un dominio conservador compatible con
JavaScript; valores fuera de él se rechazan, no se redondean para aprobar.
[Guía IPN oficial](https://nowpayments.zendesk.com/hc/en-us/articles/21395546303389-IPN-and-how-to-setup),
[algoritmo del SDK oficial](https://github.com/NowPaymentsIO/nowpayments-sdk-nodejs/blob/master/src/ipn.js).

La prueba numérica incluye un vector obtenido independientemente con Node siguiendo
ese algoritmo. Esto **no valida una notificación comercial real**. Antes de aceptar
dinero hacen falta vectores auténticos del servicio: campos anidados, Unicode,
IDs, nulos y números efectivamente devueltos. No se permite fallback a firma sobre
JSON crudo ni aceptar sin firma cuando una representación no sea compatible.

El ACK 200 ocurre después del commit del inbox. SQLite no disponible devuelve 503;
no hay confirmación ficticia. Firma/formato inválidos se rechazan sin efectos.
El IPN guarda digest, estado y referencia de transacción observada, sin cuerpo
completo ni datos del pagador. Un hash de evidencia no sustituye autenticidad.

El webhook no realiza llamadas a proveedores ni conciliación dentro de la respuesta.
Una notificación firmada contradictoria deja la solicitud en revisión. Una antigua
no degrada un pago ya conciliado. Los duplicados se deduplican por digest y los
efectos financieros conservan sus restricciones de unicidad independientes.

**Límite de recuperación:** un IPN cuyo pago todavía no tiene asignación persistida
se rechaza; no se asocia por importe. Una creación consumada cuyo ID se pierda queda
`creating/uncertain` para revisión con la referencia de orden en el panel del
proveedor. No se inventa un endpoint de búsqueda por orden ni se reemite el POST.
Este caso exige validar una política operativa con NOWPayments antes de producción.

## 4. Estados independientes y política conservadora

| Evidencia/estado externo | Resultado local |
| --- | --- |
| Solicitud reservada | `creating`; un fallo de creación puede dejar `uncertain`. |
| Solicitud asignada | `created`, dirección/ID/importe congelados; intento pendiente. |
| `waiting`, `confirming`, `confirmed`, `sending` | Se conserva pendiente; estado del proveedor y auditoría separados. `confirmed` no autoriza compra. |
| `finished` | Aún exige importe recibido exacto, USDTBSC de liquidación, TXID entrante, neto suficiente, cotización vigente, asignación, recibo de cadena y autorización. |
| `partially_paid`, fallo, vencimiento, devolución, estado desconocido | Revisión; no se acredita, acumula ni entrega automáticamente. |
| Sobrepago o importe insuficiente | Revisión, sin tolerancias ni crédito del exceso automáticos. |
| Red/token/destino/contexto contradictorio | Pendiente/revisión; nunca recibo válido automático. |
| API/RPC caídos o confirmaciones insuficientes | Pendiente con motivo y reintento acotado. |
| Cancelado/vencido localmente | No se reabre; se conserva evidencia IPN para revisión. |
| Confirmación DEMO válida | `paid` solo en SQLite temporal autorizado; crédito o job existente atómicos. Solicitud `reconciled`. |

Se exige chain ID 56, contrato permitido existente, decimales 18, log Transfer
auténtico, destino exclusivo, cantidad exacta, bloque coherente, finalización y
confirmaciones (15 por defecto, parámetro del arnés). El `to` de una transacción
nativa BNB no es evidencia USDT. La verificación reutiliza el parser/verificador
existentes; la cadena de las pruebas es completamente sintética.

El TXID solo puede proceder de la consulta del servidor de esa factura y debe
corresponder al depósito del comprador, no al reenvío del procesador. No se autoriza
por captura, botón, declaración del usuario, importe/hora o dirección compartida.
Antes de operación real debe comprobarse que los campos TXID/neto de la API
ofrecen exactamente esta semántica y que el activo corresponde al contrato esperado.

`payment_bindings` y `payment_receipts` conservan UNIQUE por referencia/transacción;
`payment_credits` impide usar el mismo pago para dos recargas. También se mantienen
`purchase_jobs` y vínculos de pedido únicos. El límite conservador sigue siendo el
TXID completo: lotes con varios eventos para varias facturas requieren revisión,
no se relajan restricciones para aceptar el segundo uso.

## 5. Rentabilidad y precios por método, sin aplicación comercial

El código actual aplica **recargo sobre costo**, por defecto 30%: costo × 1.30;
no significa utilidad del 30% del precio vendido. Conserva prioridades de precio
manual/producto/categoría/proveedor/global. No se modificó `pricing.py` ni una regla
de catálogo. Un precio manual inferior al objetivo puede bloquear el nuevo método
en simulación; no se incrementa silenciosamente.

`nowpayments_pricing.py` aporta `FeeEvidence`, `evaluate_price` y
`compare_product`. Esta última devuelve comparación Wallet/USDT por producto con
los precios existentes y la propuesta mínima; no escribe nada. Solo evalúa USD
verificado; no convierte costos de otras monedas por suposición.

Con todos los costos y FX conocidos en el fixture:

`precio requerido USD = ceil_cent(max((costo × 1.30 + costos fijos verificables) / (1 − comisión), mínimo USDT × USD_por_USDT))`.

Los costos fijos separan operación, procesamiento, liquidación y retiro atribuible.
La estimación neta usa Decimal y cotización vigente. Datos desconocidos no se
reemplazan por cero. La tarifa pública del 1% no se considera evidencia de cuenta.
Las pruebas con costos cero son fixtures explícitos, no una afirmación comercial.

En el fixture de confirmación, `outcome_amount` representa neto del procesador:
no se vuelven a descontar sus cargos internos; solo se resta el retiro adicional
declarado aparte. **La semántica y completitud de ese neto todavía deben verificarse
operativamente.** Los GET del diagnóstico anterior no probaron todo el desglose.
No se promete rentabilidad ni se aplica un precio comercial por esta fórmula.

Wallet se evalúa separadamente para el débito existente. Las recargas deben cubrir
el pasivo USD acreditable después de sus costos; no se les inventa la utilidad de
un producto ni paridad USD=USDT. Todavía no hay una fuente real verificada de FX,
costos de cuenta, costos por retiro ni política aprobada para absorberlos.

## 6. Persistencia, reinicios y concurrencia

Se añaden cinco tablas auxiliares DEMO: solicitudes, inbox, cola, auditoría y pausa
global. Todas se relacionan con los intentos existentes; no hay otra base, saldo o
registro paralelo de pedidos. Las solicitudes/evidencias/auditoría se conservan.

La cola usa `BEGIN IMMEDIATE`, token exclusivo y lease de 30 segundos. La consulta
externa queda fuera de la transacción. Antes del commit financiero se revisan lease,
prueba, asociación, costo y vigencia. Un trabajador antiguo no autoriza después de
perder su reserva. La versión generacional evita que un IPN recibido durante una
consulta antigua quede demorado por el backoff de esa consulta.

Solo se recuperan automáticamente leases vencidos de **lecturas/reconciliación**,
no compras o entregas externas inciertas. Repetir después de un commit financiero
no duplica el efecto. Tras 20 intentos de consulta se conserva revisión; no hay un
bucle infinito. `process_pending` admite lote de hasta 20 y concurrencia de hasta 4,
predeterminado 2; no se programa ni arranca automáticamente en producción.

El cliente serializa solicitudes a un inicio por segundo. Los 429 y Retry-After
pausan el cliente y se persisten para todos los intentos de esa base, sobreviviendo
a reinicios. No se cambia el intervalo de inventario. La cola se despierta tras
el commit IPN; consultas periódicas autorizadas serán recuperación adicional, no
una solicitud repetitiva por cada usuario.

El costo conocido/cotización vence como máximo a los 300 segundos del arnés y no
extiende los hasta 600 segundos del intento BEP20 actual. No cambia la presentación
de 15 minutos ni los terminales existentes. Antes de operación real deben unificarse
esos plazos y aprobar una política para inclusión previa con confirmación tardía.
Hoy esos casos quedan en revisión, sin crédito/compra y sin borrar evidencia.

## 7. Compra, entrega y latencias: alcance real pendiente

El trigger común encola una compra dentro de la transacción de pago autorizado.
Las pruebas nuevas invocan después los coordinadores existentes con adaptadores
Canboso/Bite Store simulados y emisor privado simulado. No hay un nuevo motor de
proveedores ni se cambian sus formatos. Wallet conserva su coordinador existente.

Un timeout de compra deja revisión; no se vuelve a comprar a ciegas. Un envío
Telegram incierto no se repite tras reiniciar. Telegram no ofrece una transacción
atómica con SQLite: no se promete entrega exactamente una vez. El coordinador
actual es conservador y tampoco reintenta automáticamente un fallo alegado como
«seguro» sin un protocolo que demuestre que no hubo envío.

**Trabajo operativo pendiente, no conectado a medias:** crear un consumidor
controlado de purchase jobs y entrega, revalidar stock/precio con el proveedor
justo antes de comprar, aplicar presupuestos/moneda/cantidad, demostrar recuperación
mediante referencia del proveedor y clasificar envíos ciertamente no efectuados.
No se instaló un dispatcher o scheduler comercial.

La auditoría nueva registra duración de consulta/verificación y comprobación de
cadena; distingue la fuente simulada. No se midieron latencias reales. Las métricas
operativas de compra y Telegram aún deben instrumentarse al conectar esos
trabajadores; no se presentan tiempos de tests como rendimiento en producción.
La entrega en segundos es objetivo condicionado a APIs y confirmación, no garantía.

## 8. Configuración y HTTPS: preparar después de aprobación

Nombres añadidos a `.env.example`, sin secretos:

- `NOWPAYMENTS_API_KEY`, `NOWPAYMENTS_IPN_SECRET`.
- `NOWPAYMENTS_API_BASE_URL`: solo el origen oficial admitido por el código.
- `NOWPAYMENTS_IPN_URL`: vacío; deberá suministrarse una URL HTTPS pública propia
  que termine en `/payments/nowpayments/ipn`, sin credenciales/query/fragmento.
- `NOWPAYMENTS_REAL_CREATE_ENABLED`.
- `NOWPAYMENTS_REAL_CREDIT_ENABLED`.
- `NOWPAYMENTS_REAL_PURCHASE_ENABLED`.
- `NOWPAYMENTS_REAL_DELIVERY_ENABLED`.
- `NOWPAYMENTS_REAL_OUTGOING_ENABLED`.

Las cinco banderas son independientes y false; **true se rechaza en esta versión**.
Se necesita una fase aprobada que implemente capacidades reales, no copiar un
`simulation=True` ni cambiar el origen de los recibos. `from_environment` no carga
`.env` automáticamente ni se llama desde el arranque actual del bot.

Antes de publicar: decidir alojamiento/servidor ASGI, TLS válido, proxy confiable,
límites de cuerpo y tiempo de lectura, logging sin cuerpos/headers, cuota por IP,
retención y monitoreo. No se instaló un servidor adicional ni se abrió un puerto.

Configuración futura del panel, **no ejecutada**: aprobación de Honduras/actividad,
USDTBSC de entrada y liquidación, política variable, destino de retiro, API con
menores permisos posibles, secret IPN gestionado privadamente y URL HTTPS propia.
Confirmar reintentos del emisor y probar firma/consulta en entorno autorizado.
No solicitar ni generar la clave IPN en chat/Codex. La verificación de identidad
no implica aprobación de reventa, catálogo, recargas o todas las operaciones.

## 9. Migración y reversibilidad

No se modificó `Database.initialize`, v17, migraciones comerciales, ledger o
historial. `prepare_demo()` comprueba autorización y una huella de esquema canónico;
si encuentra incompatibilidad, falla y revierte la transacción, no repara ni borra.
Esta instalación **no es una migración de producción lista para ejecutar**.

La migración real futura requiere: respaldo SQLite consistente mediante su API de
backup, restauración ensayada sobre copia anonimizada, esquema aditivo versionado,
verificación FK/integridad y rollback de código que conserve datos nuevos para
auditoría. No usar DROP de evidencia, reset de saldos ni regeneración de SQLite.
En esta fase la reversibilidad es dejar el arnés sin instalar/importar desde el bot;
no se propone borrar solicitudes que pudieran contener evidencia financiera.

## 10. Pruebas y comprobaciones realmente ejecutadas

Se conservan las 1,383 anteriores y se añaden **45 métodos**: total estático
**1,428 definidos**. Cubren pagos sintéticos 0.10/0.77, mínimos dinámicos, costos,
firma independiente, falsificación, contexto, duplicados, orden temporal, dueño,
dos verificadores, cierre/vencimiento/cotización, RPC, contrato/red, pausa global,
lease, fallo antes/después del commit, compras/entregas simuladas y controles HTTP.

Todas las respuestas HTTP son `MockTransport`; blockchain, proveedores y Telegram
son mocks. No se simulan créditos dentro de una cuenta comercial. Las pruebas
positivas de contabilidad solo usan SQLite temporal y administrador sintético.

**Resultado real en Codex:** Python devolvió «Acceso denegado» antes de cargar
unittest: **0 pruebas Python ejecutadas y 0 aprobadas en esta tarea**. No se
insistió ni se ejecutó la suite completa después de ese error.

Comprobaciones auxiliares: sintaxis del SQL nuevo validada con SQLite en memoria
mediante Node; vector HMAC de fixture obtenido con Node siguiendo el SDK oficial.
No equivalen a ejecutar tests Python, probar migraciones completas ni verificar
firma/costos/depósitos reales. No hubo ninguna solicitud HTTP financiera real.

Validación pendiente desde la raíz del proyecto en PowerShell:

```powershell
& .\.venv\Scripts\python.exe -m unittest tests.test_nowpayments_integration -q
& .\.venv\Scripts\python.exe -m unittest tests.test_nowpayments_small_payments tests.test_wallet_bep20 tests.test_bep20_verification -q
& .\scripts\Validar-JVSupply.ps1
```

## 11. Archivos y condiciones para la siguiente fase

- Nuevos: `jv_supply/nowpayments.py`, `jv_supply/nowpayments_flow.py`,
  `jv_supply/nowpayments_pricing.py`, `jv_supply/db/nowpayments_demo.sql`,
  `tests/test_nowpayments_integration.py`, este documento.
- Modificado: `.env.example` exclusivamente para nombres/valores desactivados.
- Sin cambios: `.env`, QR/dirección, checkout, Wallet/ledger, pedidos/fulfillment,
  catálogo, margen, proveedores, inventario, restock y base comercial.

Antes de una primera operación real segura se exige completar y aprobar:

1. Suite nueva y completa en PowerShell, sin omitir regresiones; revisión adicional
   del cliente, firmas y límites de persistencia/concurrencia.
2. Admisión comercial y territorial, soporte de recargas, contrato/token de USDTBSC,
   exclusividad/no reciclaje de destinos y tarifas/FX/neto verificables.
3. Resolución de creaciones inciertas sin doble POST y evidencia íntegra tras fallos.
4. HTTPS, secretos, política IPN y consulta de estado, RPC confiable y recuperación.
5. Plazos coherentes, parciales/excesos/tardíos y revisión administrativa aprobados.
6. Migración de producción ensayada; trabajadores de stock/compra/entrega y métricas
   operativas, con políticas explícitas de no repetición.
7. Autorización independiente de recepción, acreditación, compras y entregas; sin
   retiros/pagos salientes implícitos. Una prueba con fondos requerirá autorización
   nueva, límites y procedimiento de recuperación, fuera de esta tarea.

**El checkout comercial continúa funcionando como antes. No hay cobros,
acreditaciones, compras o entregas reales habilitadas por este trabajo.**

## Conciliacion autenticada por polling (desactivada)

`NowPaymentsPolling` reutiliza `PaymentReconciliation`: un GET autenticado final
valido registra prueba, recibo, estado paid y el `purchase_jobs` existente en una
transaccion. No acredita Wallet, no ejecuta proveedores ni registra otro worker
en Telegram. `confirmed` no autoriza; parcial, exceso, destino/orden incorrectos,
pagos tardios, multiples depositos y neto insuficiente quedan sin autorizacion.
Un TXID solo puede aparecer una vez entre los recibos USDT y las pruebas de este
gateway. Los origenes nowpayments_live y nowpayments_test quedan diferenciados.

Se exige pago individual creado por el servidor, mismo payment_id/order_id,
comprador persistido, USD/USDTBSC, destino, importe exacto y outcome_amount en
USDTBSC. El neto observado, el FX y costes documentados de la cuenta deben cubrir
el coste y el recargo existente del 30 %. No se interpreta /estimate como neto.
El GET debe aportar payin_hash valido. El [tipado oficial consultado](https://github.com/NowPaymentsIO/nowpayments-api-js/blob/master/src/actions/get-payment-status/index.d.ts)
no garantiza ese campo: si falta, transaction_identifier_unavailable conserva el
bloqueo; no se sustituye por TXID del cliente, payment_id o un hash inventado.
La semantica de [GET payment y finished](https://nowpayments.zendesk.com/hc/en-us/articles/21345824322717-API-and-endpoint-description)
se verifica contra el contrato del procesador, sin simular una consulta blockchain.

Se requieren `JV_NOWPAYMENTS_SETTLEMENT_ENABLED` y
`JV_NOWPAYMENTS_CHANNEL_APPROVED`, ambas false por defecto, ademas del polling.
No habilitan creacion, compra, entrega ni Wallet. El actor debe pertenecer a
ADMIN_IDS y al scope de cuenta/origen. `install_settlement()` es una migracion
opcional EXPLICITA, con respaldo y revision previos: conserva filas, FK, indices
y UNIQUE; amplia dos CHECK de fuente y el estado settled del polling. Nunca se
aplica al arrancar. No se aplico a SQLite comercial ni se modifico .env.
Los pagos ya retenidos en review no se reabren automaticamente.

La entrega al motor comercial es el job persistente del comprador/proveedor
congelados. Su despacho sigue bloqueado: saldo numerico Bite no verificado,
contratos de compra/recuperacion Canboso pendientes y canal comercial sin activar.
El checkout y el motor aislado CheckoutIntegration no se conectan al gateway real
por esta fase. No basta con habilitar una bandera para abrir ventas publicas.

18 pruebas nuevas definen los casos criticos con HTTP simulado y SQLite temporal.
No se ejecuto Python. SQL/migracion comprobados exclusivamente en memoria con Node.
Validacion enfocada (54 pruebas definidas, incluye regresion del coordinador):

```powershell
& .\.venv\Scripts\python.exe -B -m unittest tests.test_nowpayments_settlement tests.test_nowpayments_live_polling tests.test_financial_audit -q
```
