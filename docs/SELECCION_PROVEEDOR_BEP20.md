# Selección de arquitectura y proveedor USDT BEP20

Fecha de revisión: **3 de noviembre de 2026**.

**Decisión propuesta:** factura o solicitud independiente por intento, con destino
exclusivo asignado por un servicio especializado y evidencia consultable por API.
Es una combinación de A y C de esta fase. **NOWPayments es el primer candidato a
validar; Cryptomus es la alternativa. No se aprueba ni contrata ninguno todavía.**
La admisión de JV Supply desde Honduras, sus productos concretos, mínimos,
comisiones efectivas y garantías de atribución siguen pendientes. La dirección
compartida actual no basta para autorizar acreditaciones o entregas automáticas.

## 1. Alcance y evidencia

Se revisaron las cuatro auditorías financieras anteriores, `bep20.py`,
`bep20_rpc.py`, `bep20_attribution.py`, `payment_verification.py`, `payments.py`,
`wallet.py`, configuración, handlers y esquemas/migraciones SQLite relacionados.
Se consultó documentación pública oficial; no se llamó a APIs operativas de
pagos, cuentas, RPC, Telegram ni proveedores de productos.

Las conclusiones distinguen **documentado**, **observado en código** y **pendiente
de validar con el proveedor**. Una función documentada no demuestra que una cuenta
hondureña de este negocio pueda habilitarla. No se usaron reseñas ni tarifas de
terceros como evidencia de compatibilidad.

Solo se añade este documento. No se lee el contenido de `.env`, abre SQLite
comercial, configura un servicio, cambia Python o modifica el checkout. Se
conservan Wallet + USDT (BEP20), QR, dirección, precios e inventario. No se toca el
proceso del bot ni se ejecutan operaciones financieras o mensajes reales.

## 2. Arquitectura actual reutilizable

| Componente observado | Preparado para reutilizar | Límite actual |
| --- | --- | --- |
| `wallet.py`, operaciones, movimientos y auditoría | Ledger USD, Decimal/centavos, idempotencia y transacciones | No instalar créditos DEMO en cuentas comerciales; el bot público no tiene motor de débito habilitado. |
| `payments.py`, `payment_attempts`, `checkout_items` | Un intento con usuario, finalidad `topup` o `checkout`, contexto, total y compra congelados | Estados existentes: `pending`, `verifying`, `paid`, `expired`, `failed`, `cancelled`; terminales no se reabren. |
| `payment_bindings`, recibos y créditos | Unicidad de evidencia, vínculo al intento y crédito único por recarga | Recibos admiten solo `source='simulation'`; no basta cambiar una bandera para producción. |
| `Bep20Deposits` | Solicitudes persistentes, claims TXID, cancelaciones y observaciones | El bot usa el destino compartido de configuración; transporte, asignador y motor real no están instalados. |
| `Bep20Transport`, `BscReadOnlyRpc`, `UsdtBep20Verifier` | Lectura desacoplada, parser de recibos/logs, red, token, destino, cantidad, bloque y confirmaciones | Preparados y probados con simulaciones; no hay RPC comercial conectado en este flujo. |
| `AttributionSource`, `DemoDepositAttribution` | Asignación independiente del mensaje del cliente; observaciones auditables y conflictos | Aceptan fixtures `simulation`, bajo autorización temporal; no verifican una autoridad externa real. |
| SQLite v17 | Migraciones, integridad, transacciones y conservación histórica | El esquema auxiliar de atribución se instala explícitamente en DEMO temporal; no es una migración comercial desplegada. |
| `purchase_jobs` y fulfillment | Autorización y trabajo persistente, recuperación e idempotencia | Compra y entrega reales siguen bloqueadas; no forman parte de seleccionar una pasarela. |

El código conserva el activo permitido
`0x55d398326f99059ff775485246999027b3197955`, chain ID 56 y escala 18.
Es la identidad esperada por el adaptador actual, **no una certificación nueva del
token de un proveedor**. Hay que contrastar contrato, red y unidades del activo
que ofrezca el candidato; el rótulo «USDT» o un ticker no bastan.

### Dirección compartida y evidencia

`bep20_shared_deposits` congela el destino compartido por solicitud.
`bep20_tx_claims` registra lo que declara el usuario, no propiedad del depósito.
El trigger `bep20_shared_no_automatic_paid` bloquea su confirmación automática.
El prototipo puede registrar atribución positiva simulada, pero sus permisos
`can_confirm`, `can_credit` y `can_enqueue` permanecen en falso.

El evento estándar [ERC-20 Transfer](https://eips.ethereum.org/EIPS/eip-20)
no incorpora una factura de JV Supply. Un hash público, importe, hora o remitente
no identifican al usuario Telegram. UNIQUE impide un segundo uso, pero no demuestra
quién tiene derecho al primero. La asignación debe proceder del servidor/proveedor
antes del pago, con una referencia auténtica e inmutable.

La exclusividad atribuye el ingreso a una **solicitud**, no demuestra la identidad
legal de quien paga. Debe decidirse si se admiten pagos por cuenta de terceros;
una dirección de retiro de exchange no identifica por sí sola al comprador.

## 3. Comparativa de arquitecturas

Las valoraciones siguientes son análisis de diseño; sus costos dependen del
servicio y volumen elegidos. A y C pueden describir el mismo producto comercial.

| Criterio | A. Destino por pedido/recarga, servicio especializado | B. Destino por usuario | C. Pasarela con factura verificable | D. Infraestructura propia |
| --- | --- | --- | --- | --- |
| Atribución | Fuerte si la asignación es auténtica, exclusiva y no se recicla | Identifica cuenta; no separa dos solicitudes del mismo usuario | Fuerte si factura y depósito están ligados de forma verificable; un número de factura aislado no basta | Depende del diseño; dirección compartida conserva el problema actual |
| Wallet y pago directo | Mismo mecanismo, dos finalidades inmutables | Natural para recargas; pagos directos concurrentes requieren otra referencia | Una factura por intento sirve para ambos, sin usar el balance del proveedor como Wallet local | Posibles ambos, con conciliación propia |
| USDT BSC | Exigir chain 56, contrato y red habilitada | Igual exigencia | Fijar moneda/red; impedir cambio automático a otra red/moneda | Elegir y verificar el activo directamente |
| Verificación | API de asignación + recibo/log del depósito | Monitor de cuenta y reglas de aplicación | API de estado + webhook autenticado + evidencia del depósito | RPC fiable, bloques, logs, finalización y reorgs propios |
| Duplicados/reinicio | Reserva persistente de asignación y evento | Un ingreso no puede pagar compra y recarga a la vez | Deduplicar factura, notificación y evento blockchain; reconciliar por API | Implementar y operar todos esos controles |
| Tardíos/parciales/excesos | Mantener destino ligado al intento original; revisión separada | Cuenta atribuible, pero finalidad/cotización pueden faltar | Depende de reglas del proveedor; conservar factura y evidencias aunque expire | Política propia, sin borrar evidencia ni reciclar destinos |
| Costos | Comisión, mínimos y consolidación/reenvío | Menos asignaciones; consolidación y conciliación más compleja | Comisión, procesamiento, retiro/reenvío y posibles conversiones | RPC/indexador, infraestructura, gas/BNB, seguridad y soporte |
| Custodia y claves | Del servicio o custodio contratado; ninguna clave privada en el bot | Del custodio o infraestructura propia | Puede custodiar o reenviar; comprobar control transitorio y bloqueos | Comercio responsable de claves, firmas, respaldos y recuperación |
| Mantenimiento/dependencia | Medio; dependencia del asignador y sus garantías históricas | Medio/alto para resolver concurrencia y destinos comerciales | Menor carga de cadena; dependencia contractual y de API alta | Máxima carga operativa y responsabilidad |
| Escalabilidad y Honduras | Dependen de contrato, cuotas y admisión del negocio | Igual; no evita requisitos locales | Validar país, KYC/KYB y actividad antes de integrar | No depende del alta de una pasarela, pero no exime requisitos legales ni del RPC/custodio |

En infraestructura propia, consolidar tokens desde destinos separados requiere
planificar gas y disponibilidad de BNB; no basta derivar direcciones públicas.
La documentación de [BNB Smart Chain](https://docs.bnbchain.org/bnb-smart-chain/developers/quick-guide/)
describe BNB como moneda de comisiones. No se ha estimado ni ejecutado gas real.

**Descartado como solución automática:** conservar un destino compartido y usar
TXID, importe único o ventana temporal como única atribución. No resuelve una
reclamación ajena ni reasignaciones de pagos tardíos.

## 4. Candidatos investigados con fuentes oficiales

### 4.1 NOWPayments: primer candidato para validar, no proveedor aprobado

- **Red documentada:** su [catálogo oficial](https://nowpayments.io/supported-coins)
  enumera Tether en Binance Smart Chain, `USDTBSC`. Su
  [documento SQS enlazado desde la web](https://nowpayments.io/doc/fd-sqs.pdf?v=1.0)
  define un PayIn Address exclusivo por pago. Falta comprobar no reciclaje,
  contrato exacto y conservación de la asociación después del vencimiento.
- **API:** documenta creación de pago/factura, `order_id`, ID del proveedor,
  dirección/importe de pago y consulta individual de estado. Para conservar
  Telegram integrado se evaluaría el pago por API, sin imponer checkout alojado.
  La repetición de `order_id` no se presume una garantía de idempotencia del POST.
  [Referencia API oficial](https://nowpayments.zendesk.com/hc/en-us/articles/21345824322717-API-and-endpoint-description).
- **Autenticidad/recuperación:** IPN con `x-nowpayments-sig`, HMAC-SHA512 y
  canonicalización documentada; reintentos de notificación y consulta API para
  reconciliar. Requiere endpoint público accesible: el bot local por polling no
  recibe webhooks por sí solo. [Guía IPN](https://nowpayments.zendesk.com/hc/en-us/articles/21395546303389-IPN-and-how-to-setup).
- **Estados:** distingue `confirming`, `confirmed`, `sending`, `finished`,
  parciales y vencidos. No equiparar confirmación de cadena y liquidación.
  [Documentación API enlazada por el proveedor](https://documenter.getpostman.com/view/7907941/S1a32n38).
- **Atención:** su [autoprocesamiento](https://nowpayments.io/blog/5-easy-steps-to-enhance-your-payment-flow-with-auto-processing)
  puede completar ingresos en un activo diferente o depósitos repetidos. JV Supply
  debe comprobar el activo/red realmente recibidos, no aceptar solo `finished`.
- **Costo publicado:** 1% sin conversión; 1.5% para conversión/tasa fija, más red.
  La tarifa preferencial anunciada no se aplica automáticamente. Hay modalidad
  de reenvío y Custody; el reenvío también implica procesamiento intermediario.
  [Tarifas](https://nowpayments.io/pricing),
  [explicación de comisiones](https://nowpayments.io/help/about-nowpayments/about/what-are-your-fees).
- **Mínimos:** son dinámicos por par y modalidad. No se midió un mínimo USDTBSC
  ni se extrapolan cifras TRC20. Es un bloqueo para productos baratos hasta
  comprobarlo. [Mínimos oficiales](https://nowpayments.zendesk.com/hc/en-us/articles/27407237685917-Minimum-payment-amount).
- **Honduras:** no figura nombrado entre las exclusiones de la sección 15 del
  contrato vigente enlazado, pero este reserva selección de mercados y exige
  cumplimiento local. **No prueba admisión de JV Supply.** Los términos también
  contemplan custodia por terceros y una vigencia de tasa fija de 10 minutos.
  [Contrato, actualizado el 19-10-2026](https://nowpayments.io/doc/fd-tos.pdf?v=1.6).
- **Pruebas futuras:** anuncia sandbox sin fondos, útil tras elegir y autorizar
  una integración aislada. No se abrió cuenta ni se accedió al sandbox.
  [API y sandbox](https://nowpayments.io/api).

Pendiente: garantía de dirección por intento BSC sin reciclaje, TXID entrante y
detalle de logs exportables, número/política de confirmaciones, pagos tardíos,
parciales/sobrepagos, alta hondureña, actividad permitida y costo efectivo. No se
confunde el hash de reenvío al comercio con el depósito original del comprador.

### 4.2 Cryptomus: alternativa de facturas y direcciones estáticas

- **Red documentada:** el ejemplo oficial de servicios contiene `USDT` + `BSC`.
  Incluye mínimo ilustrativo de 0.5 USDT; es un ejemplo, no un precio operativo
  contratado. El propio método permite obtener disponibilidad, límites y comisión
  efectivos, que no se consultaron. [Servicios de pagos](https://doc.cryptomus.com/merchant-api/payments/list-of-services).
- **Factura:** `order_id` único devuelve la factura existente; admite red,
  destino, vigencia de 300–43,200 segundos y tolerancia configurable. Para JV
  Supply se exigiría tolerancia cero y no refrescar ni reasignar una factura
  vencida silenciosamente. [Crear factura](https://doc.cryptomus.com/merchant-api/payments/creating-invoice).
- **Consulta:** permite recuperar la factura por UUID u `order_id`.
  [Información del pago](https://doc.cryptomus.com/merchant-api/payments/payment-information).
- **Finalidades:** documenta facturas para importes concretos y wallets estáticas
  para recargas; parciales y sobrepagos tienen estados distintos. JV Supply
  mantendría factura por intento para ambas finalidades, sin mezclar balances.
  [Tipos de integración](https://doc.cryptomus.com/merchant-api/payments/getting-started).
- **Webhook:** cuerpo firmado mediante el esquema documentado MD5 de
  base64(cuerpo sin `sign`) y clave API; no es HMAC-SHA512. Requiere revisión de
  seguridad específica y consulta autenticada adicional. El proveedor advierte que
  `txid` puede faltar en pagos internos o marcados manualmente como pagados:
  **esos casos no satisfacen la evidencia blockchain exigida por JV Supply**.
  [Webhook y autenticación](https://doc.cryptomus.com/merchant-api/payments/webhook).
- **Vencimiento:** contempla un pago iniciado antes del vencimiento que consigue
  confirmaciones después. Esa regla del proveedor no cambia el estado local
  terminal; requiere el tratamiento futuro descrito en la sección 7.
  [FAQ oficial de facturas](https://cryptomus.com/faq/how-do-i-invoice-for-payment).
- **Costo/custodia:** tarifa inicial publicada 2%; 0.4% es negociable, no una
  oferta garantizada. Se acredita balance del comercio y se retira posteriormente;
  revisar mínimos/comisiones de retiro. No habilitar tolerancias ni marcado manual
  de pagado como prueba real. [Tarifas de pagos](https://cryptomus.com/fees/payment).
- **Honduras:** términos y AML revisados no aportan aprobación expresa del país
  para este comercio. Exigen verificación y permiten restricciones por riesgo;
  la ausencia de Honduras en el texto no demuestra disponibilidad.
  [Términos, 17-08-2026](https://cryptomus.com/tos),
  [política AML](https://cryptomus.com/aml).

Pendiente: aceptación expresa de país/actividad/recargas internas, exclusividad
histórica del destino, confirmaciones BSC, detalle de eventos, prueba sin dinero,
custodia y retiros. La documentación de prueba de webhook no demuestra una
simulación completa de blockchain ni sustituye una prueba del parser existente.

### 4.3 BlockBee: candidato de asignación y reenvío, con reservas adicionales

- **Red:** publica `bep20/usdt` y mínimo de 1 USDT en su catálogo; valores de red
  son estimaciones cambiantes, no costo final garantizado.
  [Activos y mínimos](https://blockbee.io/cryptocurrencies).
- **Asignación:** un callback exclusivo obtiene `address_in`; repetir el callback
  devuelve el mismo destino. Permite depósitos permanentes o referencia por
  solicitud. Usar un identificador opaco, no el ID Telegram en URLs/logs.
  [Crear dirección](https://docs.blockbee.io/api/create-payment-address).
- **Recuperación:** hay logs consultables por dirección/callback.
  [Consulta de logs](https://docs.blockbee.io/api/get-payment-logs).
- **Evidencia:** notificaciones pending/confirmed con UUID, `address_in/out`,
  `txid_in/out`, cantidad y confirmaciones. El TXID entrante se distingue del
  reenvío. [Campos webhook](https://docs.blockbee.io/webhooks/custom-payment-flow-webhooks).
  La firma publicada es RSA-SHA256, clave de 1024 bits y `x-ca-signature`:
  su política de claves/rotación requiere revisión de seguridad antes de aceptar
  el servicio. [Verificar firma](https://docs.blockbee.io/webhooks/verify-webhook-signature).
- **Costo:** tramo inicial publicado de depósitos: 1% para volumen de 0–9,999 USD
  en 30 días, más blockchain; riesgo sectorial también influye. El 0.25% anunciado
  corresponde al tramo superior, no a una tienda pequeña.
  [Tarifas](https://blockbee.io/fees).
- **Custodia/eligibilidad:** el servicio procesa y reenvía; no asumir ausencia de
  control intermediario. Sus términos exigen país admitido y verificación, y
  prohíben expresamente gaming, entre otras actividades. Honduras no aparece en
  la lista prohibida, lo cual no equivale a alta aprobada.
  [Términos, efectivos desde 02-10-2026](https://blockbee.io/blockbee-tos.pdf).

No es primera opción sin aclarar la compatibilidad contractual del catálogo
concreto. Si JV Supply vende una categoría prohibida, se descarta para ese uso;
no se presupone qué productos vende por el nombre de sus proveedores. También
faltan garantías de no reciclaje, tardíos, conciliación parcial/excesos y
aceptación de recargas internas. El flujo de direcciones requiere una política
local de importe/vencimiento: generar destino no genera esa política por sí solo.

### Comparación de los candidatos

Resumen de las fuentes anteriores; «pendiente» no significa que el servicio
carezca de la función, sino que no quedó demostrada para JV Supply.

| Criterio | NOWPayments | Cryptomus | BlockBee |
| --- | --- | --- | --- |
| USDT BSC documentado | Sí: USDTBSC | Sí: USDT/BSC | Sí: bep20/usdt |
| Referencia y destino | Pago/factura y PayIn Address | Factura UUID/order_id y dirección; wallet estática opcional | Callback exclusivo/address_in y UUID de ingreso |
| Consulta + autenticación de avisos | API + HMAC-SHA512 | API + esquema MD5 documentado | Logs/API + RSA-SHA256/1024 bits |
| Confirmaciones | Estados diferenciados; umbral BSC pendiente | Estados de confirmación; umbral BSC pendiente | Parametrizables; adecuación a política BSC pendiente |
| Parciales/excesos/tardíos | Hay parciales y redepósitos; política local/garantías pendientes | Estados específicos y confirmación posterior al vencimiento; integración pendiente | Evidencia de ingresos; acumulación y política local pendientes |
| Costo inicial orientativo publicado | 1% sin conversión; tasa fija/conversión 1.5%, más red | 2% inicial, más costos de salida aplicables | 1% en tramo inicial, más red/riesgo aplicable |
| Mínimo para JV Supply | Dinámico: pendiente USDTBSC | Ejemplo 0.5 USDT: pendiente valor operativo | Web muestra 1 USDT: revalidar antes de usar |
| Honduras + negocio específico | NO confirmado | NO confirmado | NO confirmado; restricciones sectoriales relevantes |
| Resultado | Primero para validar | Alternativa condicionada | Alternativa con reservas contractuales y de seguridad |

No se selecciona por el menor porcentaje publicitario. Para pagos pequeños,
un mínimo o costo fijo de procesamiento/retiro puede importar más que la comisión.
Como fórmula de evaluación, sin asumir paridad USD/USDT:

`costo del comercio = comisión del servicio + procesamiento + consolidación/retiro + conversión, si existe`.

Separar del costo de red que paga el emisor. Comparar bruto recibido del comprador,
neto del comercio y tipo de cambio de la cotización. El saldo USD de Wallet no
equivale al saldo USDT de una pasarela. No se midieron costos en vivo ni se
garantizan tarifas, disponibilidad o tiempos de confirmación futuros.

## 5. Recomendación para JV Supply

Elegir **una solicitud/factura por intento para compra y recarga**, con dirección
exclusiva o una atribución equivalente demostrada por API, como exige el
prototipo actual. Preferir inicialmente reenvío al destino del comercio si los
mínimos/costos y condiciones lo permiten; no activar cuentas de custodia sin una
decisión expresa sobre exposición y retiros.

NOWPayments encabeza la validación por la combinación documental de USDTBSC,
PayIn por pago, API, IPN HMAC y sandbox. Es una recomendación técnica condicional,
no una certificación comercial. Si su mínimo/costo o alta no sirven para el ticket
de JV Supply, evaluar Cryptomus con las reservas indicadas. Si ninguno satisface
país, actividad, evidencia y costo, **mantener DEMO y no contratar por descarte**.

B por usuario puede servir para una futura Wallet centrada en recargas, pero
complica atribuir dos compras/recargas simultáneas de esa cuenta. D no se recomienda
como primera etapa para una tienda pequeña: añade custodia, gas, monitorización
y recuperación de claves que el bot actual deliberadamente no realiza.

El checkout actual tiene un QR/destino fijo validado. Un futuro destino por factura
requiere autorizar la alimentación y validación de QR/dirección por solicitud,
manteniendo su diseño. No puede mostrar el QR fijo mientras asigna otro destino
por detrás. Si conservar esa dirección fija fuese requisito permanente, la
arquitectura propuesta no podría activarse sin otra prueba de atribución segura.

## 6. Contrato de integración futura: propuesta, no código nuevo

Extender la frontera de autoridad de `AttributionSource`; reutilizar intentos,
`Bep20Transport`, verificador, bindings, auditoría y conciliador existentes.
El tipo `SimulatedAssignment` no se debe reutilizar cambiando su etiqueta a real.
Será necesaria una implementación autenticada y una migración aditiva revisada,
sin convertir el esquema auxiliar DEMO en producción por una opción de entorno.

| Operación conceptual | Entrada/salida y controles |
| --- | --- |
| `create_request` | Intento, usuario interno, finalidad/contexto, cotización exacta y clave idempotente; devuelve factura externa, destino, red/contrato, importe y plazos. |
| `assignments_for` / consulta de asignación | Recupera vínculo autenticado con ese intento; rechaza cambio de destino, finalidad o comercio receptor. |
| `verify_webhook` | Valida firma sobre bytes/canonicalización oficial, tamaño y estructura; produce aviso autenticado, nunca un crédito. |
| `query_request` / `list_evidence` | Consulta estado y depósitos tras reinicio o pérdida de webhook; incluye paginación, solapamiento y cursor persistido. |
| Evaluación existente | Combina asignación independiente y evidencia blockchain verificada; distingue pendiente, confirmación técnica y ambigüedad sin marcar pagado. |

Secuencia futura propuesta:

1. Congelar intento/cotización y referencia externa opaca antes de la llamada.
   No incluir datos privados Telegram en callbacks públicos.
2. Crear/recuperar la misma factura fuera de la transacción SQLite. Si la respuesta
   de creación se pierde, conservar incertidumbre y consultar; no emitir otra a
   ciegas. Si la API no resuelve la idempotencia, bloquear y revisar.
3. Persistir la asociación única proveedor/cuenta/factura/intento antes de mostrar
   destino. No mostrar datos obtenidos de parámetros del cliente.
4. Guardar un aviso autenticado y confirmar su recepción después del commit;
   procesar evidencia aparte. Webhook es una señal; recuperar estado por API y
   evidencia del depósito cuando corresponda, con límites, Retry-After y backoff.
5. Verificar chain 56, contrato/unidades autorizados, recibo exitoso, evento token,
   destino asignado, tiempo, cantidad exacta, finalización y confirmaciones de la
   política. Los JSON numéricos deben analizarse sin float ni redondeo monetario.
   Una respuesta incompleta o contradictoria conserva pendiente/revisión.
6. Reservar evidencia y escribir auditoría en una transacción corta. Identidad
   blockchain: cadena/contrato/TXID/índice de log; distinguir UUID del webhook y
   factura. Repetir notificaciones no debe repetir efectos.
7. Solo en una fase posterior autorizada: el conciliador existente podría crear
   **un** crédito Wallet para `topup`, o autorizar **un** trabajo de compra para
   `checkout`. Nunca ambas finalidades; la entrega requiere su autorización aparte.

**Compatibilidad que requiere diseño antes de implementar:** hoy los bindings y
recibos reservan el TXID completo, aunque el prototipo identifique índices de log.
Un lote con varios pagos en el mismo TXID no puede dividirse entre facturas
automáticamente bajo esas reglas. Conservar esa protección y enviar a revisión;
un soporte futuro necesitaría migración y pruebas explícitas, no relajar UNIQUE.

El proveedor debe entregar el TXID del ingreso y permitir identificar su evento;
el estado de una factura sin evidencia de red, o un abono interno sin blockchain,
no satisface la política de esta fase. Si solo proporciona evidencia custodiada,
haría falta otra decisión de confianza y contabilidad; no se acepta implícitamente.

## 7. Plazos: separar conceptos antes de cambiar código

**Observado:** `SESSION_TTL=600` comienza con la conversación de compra. El handler
BEP20 pasa el menor valor entre 600 segundos y lo que resta de esa conversación.
`PaymentAttempts.create` y las recargas usan hasta 600; 900 solo se admite para
un caso Binance histórico. Reabrir el intento no reinicia su vencimiento.
La frase de 15 minutos también existe en un renderizador Binance histórico;
no demuestra que BEP20 tenga ese plazo. Las pantallas actuales permanecen intactas.

El verificador limita el tiempo de inclusión y los triggers de recibos exigen
verificación dentro del plazo. **Actualmente no existe una autorización general
para confirmar un intento ya vencido**, aunque se haya iniciado el depósito antes.

Propuesta para una futura implementación, pendiente de proveedor y aprobación:

| Reloj | Política recomendada |
| --- | --- |
| Cotización | Guardar emisión, fuente y vencimiento real. Nunca asumir que dura tanto como la conversación ni USD=USDT. |
| Inicio/inclusión del pago | Objetivo comercial: 15 minutos desde crear y persistir la solicitud de pago, no desde abrir la ficha del producto. Requiere que el proveedor garantice una cotización admisible durante esa ventana. |
| Confirmaciones | Separar inclusión dentro de plazo de confirmación posterior; una gracia explícita nunca valida depósitos iniciados fuera de plazo. |
| Proceso/reintentos | Caída de API o retraso de webhook no borra un depósito ni prueba cuándo fue enviado. Usar evidencia verificable de inclusión, no la hora declarada por el usuario. |
| Tardíos/cancelados | Conservar factura y destino original para revisión; no reabrir terminales ni adjudicar a un pedido nuevo. |

Si la tasa válida dura solo 10 minutos —posibilidad expresamente documentada por
NOWPayments— no prometer 15 al mismo importe. Antes de activar se debe elegir
proveedor/modalidad con vigencia suficiente o autorizar una presentación coherente
con el plazo menor. No basta cambiar `600` por `900`. La gracia para confirmaciones
exige revisar las transiciones/triggers actuales mediante una migración segura.

Parciales, sobrepagos y múltiples ingresos conservarán cada evidencia para revisión;
el verificador actual exige coincidencia exacta de una transferencia. No hay
acumulación, tolerancia, devolución ni crédito del exceso automáticos aprobados.

## 8. Plan por etapas y criterios de salida

1. **Decisión documental del propietario:** arquitectura, custodia, presupuesto,
   ticket mínimo, pagos de terceros y política de tardíos/parciales/excesos.
2. **Admisión comercial previa:** obtener respuesta verificable del candidato sobre
   Honduras, persona/empresa, Telegram, catálogo concreto y saldo interno cerrado.
   Confirmar KYC/KYB, condiciones locales y autorización de reventa de productos.
   No interpretar «global» o ausencia de prohibición como alta autorizada.
3. **Contrato técnico:** confirmar red/contrato, dirección exclusiva y no reciclaje,
   API/firma, claves/rotación, datos de transacciones, idempotencia, confirmaciones,
   mínimos, todas las comisiones, retiros y acceso a evidencias históricas.
4. **Integración aislada autorizada:** credenciales sandbox separadas, mocks y SQLite
   temporal; ampliar el adaptador existente. Probar creación incierta, webhooks
   repetidos/fuera de orden, firma falsa, caídas, reinicio, conflictos Wallet/compra,
   otro token/red, tardíos y lotes. No usar token ni base de producción.
5. **Revisión de persistencia y presentación:** respaldo coherente de SQLite,
   migración aditiva probada sobre copia anonimizada, conservación de historial y
   fuente real separada de DEMO. Acordar plazos y datos por factura/QR antes de
   cambiar el checkout. Preparar endpoint HTTPS y reconciliación centralizada;
   no instalar ni desplegarlo en esta fase.
6. **Aceptación operativa independiente:** documentar pruebas que sandbox no cubre,
   recuperación/soporte y futura prueba controlada expresamente autorizada. Solo
   después decidir por separado recepción, crédito, compras y entrega. Este
   documento no autoriza ninguna activación ni transferencia.

## 9. Decisiones pendientes del propietario

- ¿Acepta cambiar de destino fijo a destino por solicitud en una fase posterior,
  conservando el diseño visual? Si no, no activar atribución automática actual.
- ¿Operará como persona o empresa y qué productos específicos se someterán a
  aprobación? ¿Qué países de compradores debe admitir el servicio?
- ¿Prefiere reenvío o custodia y qué exposición máxima acepta? ¿Cuál es el ticket
  mínimo y el costo total máximo viable, incluyendo red y retiro?
- ¿Quién absorbe comisiones y cómo se determina el valor USD acreditable? No
  cambiar precios ni margen para absorberlas sin decisión explícita.
- ¿Admite que un tercero pague una solicitud ajena? ¿Cómo se revisan fondos
  bloqueados, sobrepagos, parciales, retrasos y eventuales devoluciones?
- ¿Qué plazo y política de confirmaciones se aprobarán conforme a garantías del
  proveedor? ¿Quién atenderá revisiones y caídas del servicio?

Estas son preguntas para una selección posterior. No se ha contactado a ningún
proveedor, enviado datos del negocio ni contratado/configurado una cuenta.

## 10. Resultado y validación de esta fase

**Confirmado documentalmente:** existen candidatos con USDT BSC, referencias de
pago, consultas y notificaciones autenticadas. El código ya ofrece las fronteras
de verificación, atribución DEMO y persistencia que conviene reutilizar.

**No confirmado:** alta de JV Supply desde Honduras; aceptación del catálogo y de
recargas; mínimos/comisiones efectivos; no reciclaje e historial completo por
destino; evidencia detallada/confirmaciones; liquidación real y pruebas operativas.
No se declara el sistema listo para recibir dinero.

Archivo añadido: `docs/SELECCION_PROVEEDOR_BEP20.md`. Ningún archivo Python,
configuración o esquema fue modificado. Conteo estático: **1,335 métodos de prueba
definidos**; **0 pruebas añadidas y 0 ejecutadas** en esta fase documental. Las
1,335 aprobadas son el resultado anterior comunicado por el propietario, no una
nueva ejecución en Codex. No fue necesario intentar ejecutar Python.

Validación opcional del proyecto sin iniciar el bot, desde su raíz en PowerShell:

```powershell
& .\scripts\Validar-JVSupply.ps1
```

El siguiente paso concreto es **resolver admisión de Honduras/actividad y mínimos
USDTBSC con el primer candidato**, junto con la aceptación de direcciones por
solicitud. Hasta entonces todo continúa en DEMO y no se conecta ningún proveedor.
