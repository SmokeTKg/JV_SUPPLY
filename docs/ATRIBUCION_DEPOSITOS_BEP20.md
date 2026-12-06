# Atribución de depósitos USDT BEP20 — diseño y prototipo DEMO

Fecha: 3 de noviembre de 2026. Base: 1,309 pruebas aprobadas por el propietario.

**Resultado:** se prepara una interfaz de atribución por asignación exclusiva de
destino a cada solicitud, utilizando únicamente fixtures. No se elige ni despliega
un custodio/proveedor real. La dirección compartida actual sigue sin atribución
automática suficiente. No se habilita dinero ni se modifica el checkout.

## 1. Arquitectura y riesgo encontrados

El bot conserva Wallet y USDT (BEP20) en compras; las recargas utilizan BEP20.
Binance Pay sigue retirado. Se revisaron Wallet, ledger, intents, bindings, recibos,
RPC, callbacks, SQLite y documentación de las fases anteriores. No se abrió la
base comercial, leyó `.env`, consultó blockchain o ejecutó el bot durante la auditoría.

El código admite `BEP20_RECEIVE_ADDRESS` compartida: se copia el mismo destino a
las solicitudes en `bep20_shared_deposits`. También conserva el asignador exclusivo
histórico de `bep20_deposits`, disponible en simulación. No se dedujo propiedad de
una dirección a partir de su formato ni del QR.

Un TXID del cliente se guarda en `bep20_tx_claims`, cuya clave es intento/TXID.
**Ese claim no acredita propiedad ni reserva el dinero.** Varias personas pueden
conocer y presentar el mismo hash público. No se debe adjudicar una transferencia
al primero que lo presente: eso permitiría robo o bloqueo por reclamaciones ajenas.

`payment_bindings` congela una referencia validada para un intento; su UNIQUE por
método/red/referencia protege el TXID completo. `payment_receipts` vuelve a imponer
unicidad por método/transacción, y `payment_credits` impide acreditar dos veces una
recarga. `bep20_shared_observations` es evidencia informativa y su trigger de seguridad
continúa bloqueando el paso automático a pagado en dirección compartida.

Los `BEGIN IMMEDIATE` serializan reservas; la consulta externa ocurre fuera de la
transacción. Wallet y compras directas comparten infraestructura, pero mantienen
finalidades y efectos contables distintos. En el bot público no hay motor financiero
real instalado. Un callback, captura, TXID, importe o remitente no lo habilitan.

El log estándar [ERC-20](https://eips.ethereum.org/EIPS/eip-20) contiene origen,
destino y cantidad; no incluye una referencia comercial estándar de JV Supply.
Una dirección de cadena tampoco equivale a un usuario Telegram. La documentación
de [cuentas EVM](https://ethereum.org/developers/docs/accounts/) distingue cuentas
controladas por claves y contratos; no establece identidad del comprador.

## 2. Comparativa de alternativas

Las valoraciones siguientes son un análisis de diseño, no garantías de un servicio
contratado. No se consultaron tarifas ni se recomienda un proveedor comercial concreto.

| Alternativa | Atribución y reclamaciones ajenas | Wallet / compra directa | Duplicados y concurrencia | Coste y complejidad | Custodia/direcciones | Reinicios y pagos tardíos |
| --- | --- | --- | --- | --- | --- | --- |
| A. Dirección compartida | Dirección, TXID, hora e importe no identifican por sí solos una solicitud. Requiere evidencia adicional independiente. | Ambos flujos son posibles como recepción, pero quedan ambiguos para acreditar/pagar automáticamente. | UNIQUE evita dobles usos confirmados, pero no demuestra quién debe recibir el primero. | Gestión de destino sencilla; mayor revisión manual y gestión de conflictos. | Un destino; su control debe demostrarse igualmente. | Persistir claims/evidencia; no reciclar atribuciones por vencimiento ni adjudicar ingresos antiguos a intentos nuevos. |
| B. Dirección por usuario | Vincula el destino al usuario si la asignación del servidor es auténtica. No distingue dos solicitudes simultáneas del mismo usuario. | Adecuada para un recorrido centrado en recargas; pago directo concurrente exige otra referencia/política. | Hay que impedir que el mismo ingreso pague una compra y recargue Wallet. | Más direcciones y conciliación; consolidación de fondos. Complejidad intermedia. | Custodia externa o administración segura; sin claves privadas en el bot. | Asignación permanente por usuario; sigue siendo necesario decidir finalidad/cotización del ingreso tardío. |
| C. Dirección por pedido o recarga | Una asignación exclusiva, previa y autenticada vincula el destino a una solicitud. Un TXID ajeno destinado a otra dirección no pasa. | Diferencia ambas finalidades mediante el intento y contexto inmutables. | Reserva transaccional de evidencia; no reutilizar destinos ni eventos. | Más direcciones, vigilancia y consolidación; complejidad alta y coste de custodia/gas. | Requiere un servicio de asignación y custodia elegido y validado fuera del bot. | Registro duradero de cada destino, incluso después de expirar; el ingreso tardío conserva su solicitud original para revisión. |
| D. Factura de un proveedor | Puede aportar referencia verificable mediante API y webhook autenticado; depende de sus garantías reales. Una notificación aislada no basta. | Factura ligada a usuario, intento y finalidad; comprobar moneda/red/importe y estado definitivo. | Idempotencia por factura/evento y reconciliación de API tras reintentos. | Comisiones/condiciones y dependencia externa aún desconocidas; integración operativa adicional. | Puede custodiar el proveedor, según contrato. No se presume aquí. | Reconsultar factura tras reinicio y aplicar su política documentada para pagos tardíos, parciales y devoluciones. |

La consolidación de tokens desde múltiples destinos requiere considerar comisiones
de red y operación. [BNB Chain](https://docs.bnbchain.org/bnb-smart-chain/developers/quick-guide/)
documenta el uso de BNB para comisiones. No se calculó un precio ni se generaron
direcciones para medir ese coste.

## 3. Recomendación y decisión pendiente

Se recomienda **C como arquitectura a evaluar primero**, porque ya existe una
asignación exclusiva por solicitud en el modelo y mantiene separadas compras y
recargas. El bot debe almacenar solo destinos públicos y pruebas/referencias del
servicio de asignación, sin custodiar claves privadas.

La recomendación no autoriza cambiar la dirección compartida del checkout. Faltan
la elección explícita del mecanismo de custodia/asignación, demostración de control,
respaldo, coste de consolidación, API/autenticación y operación de vigilancia.
Si no resulta viable, D debe evaluarse mediante otra decisión explícita; no se
contrató ni añadió una pasarela. A permanece bloqueada sin evidencia adicional.

Además, el QR fijo actual no sirve para varios destinos exclusivos. C requeriría,
en otra fase autorizada, suministrar y validar el destino/QR de cada solicitud
manteniendo el diseño aprobado. No se cambia la imagen actual ni se desactiva su
validación para simular esa compatibilidad.

**C atribuye fondos a una factura/solicitud; no demuestra la identidad jurídica o
personal de quien los envió.** Un tercero podría pagar una factura ajena. La política
de aceptar pagos por cuenta de terceros o exigir comprobación adicional del pagador
debe decidirse antes de dinero real. Copiar `from` o firmar con una dirección de
retiro de un exchange no es una solución general.

## 4. Componentes implementados exclusivamente en DEMO

`bep20_attribution.py` añade:

- `AttributionSource`: contrato para obtener asignaciones por ID de intento,
  independiente del TXID/declaraciones que mande el cliente.
- `SimulatedAssignment`: fixture inmutable con identidad de solicitud, destino,
  importe exacto, activo/red, referencia independiente y cotización/vigencia.
- `SimulatedAttributionSource`: registro del servidor suministrado por los tests.
  No crea claves, direcciones ni pruebas de autenticidad reales.
- `DemoDepositAttribution`: consulta la evidencia simulada, reutiliza
  `UsdtBep20Verifier`, valida correspondencia y registra atribución o revisión.
- `AttributionResult`: informa resultado; `can_confirm`, `can_credit` y
  `can_enqueue` devuelven siempre **False**, incluso si el resultado es `attributed`.

El prototipo utiliza los mismos `Bep20Deposits`, `PaymentAttempts`, autorización
de administrador y comprobación de base temporal del motor existente. No llama a
`reconcile` financiero, métodos de crédito/débito, proveedores o fulfillment.
No está importado ni conectado a handlers, startup o monitores del bot.

`prepare_demo()` instala explícitamente una **tabla auxiliar de observaciones** en
la misma base temporal. Verifica su DDL contra una referencia en memoria y rechaza
estructuras incompatibles sin repararlas silenciosamente. No crea otro ledger,
intento o máquina financiera ni otra base de datos. No se ejecuta desde
`Database.initialize()` ni se cambia `SCHEMA_VERSION=17`.

La instalación se bloquea antes de abrir SQLite si falta el arnés autorizado.
Fuentes etiquetadas como reales se rechazan. Para producción faltaría una migración
explícita revisada; no se incluye una vía de activación por entorno.

## 5. Modelo de atribución y procedencia

`bep20_attribution_observations` es inmutable y referencia los claims e intentos
existentes. Conserva snapshots y resultados informativos, no un saldo o estado de
pago alternativo. El modelo relaciona:

| Dato | Procedencia / relación |
| --- | --- |
| Usuario Telegram, finalidad y contexto | Intento existente e inmutable; comprobación SQL de propietario/finalidad. |
| Pedido/recarga | `checkout_items` y contexto del checkout, o `wallet_operations` para topup. Un pedido comercial no se crea aquí. |
| Identificador interno | ID del intento y del registro auxiliar; referencias de asignación y cotización. |
| Método, red y contrato | BEP20, chain ID 56 y contrato permitido del verificador existente. |
| Destino | Asignación persistida de `bep20_deposits`; se exige modo exclusivo para atribuir. |
| Remitente observado | Campo opcional de `TokenTransfer`, extraído del topic del log RPC; nunca identidad suficiente. |
| Importe requerido / recibido | Unidades enteras del token, escala 18; no se utiliza float. |
| Precio comercial y moneda | Relación al intento/checkout congelado, sin conversión implícita USD/USDT. |
| Cotización | Referencia, emisión y expiración independientes del intento, aportadas como fixture de servidor. |
| Ventana del intento | `created_at` / `expires_at` del intento existente. |
| Evidencia | TXID, índice de log, bloque/hash/tiempo, confirmaciones, bloque finalizado y digest. |
| Fuente independiente | Asignación simulada que liga usuario/intento/finalidad/destino/importe y referencia de autoridad. |
| Estado financiero | Se consulta el intento existente; no se cambia a pagado. |
| Auditoría | Observaciones inmutables y notas deduplicadas en `payment_events`. |

El digest de una asignación **no es una firma ni autentica un proveedor**. El digest
del recibo tampoco prueba por sí solo la honestidad de un RPC. En DEMO se confía
explícitamente en fixtures del servidor. Una implementación real requeriría origen
autenticado, referencias consultables, integridad/revocación y pruebas de control.
También debe vincular la cotización al importe/moneda comercial del intento, validar
su procedencia y comisiones; aquí no se consulta ni valida una tasa externa.

El remitente se conserva como información, con compatibilidad de los constructores
anteriores de `TokenTransfer`. No se usa para adjudicar ni para inventar que un
usuario controla la dirección de una wallet custodia o de un contrato.

## 6. Unicidad, eventos múltiples e idempotencia

Se mantienen intactos todos los UNIQUE y triggers previos. La atribución positiva
simulada crea el binding existente y su registro auxiliar en un mismo
`BEGIN IMMEDIATE`; nunca crea un recibo financiero.

La extensión impone una atribución por intento, por evento
`(chain_id, token_contract, TXID, log_index)` y por referencia independiente.
Los reintentos de la misma observación se deduplican por evidencia, prueba y
resultado. Solo se ignora ese conflicto idempotente concreto; no se silencian otros
errores de integridad. Las observaciones pendientes de distintos usuarios no se
tratan como propiedad exclusiva ni bloquean una prueba independiente legítima.

**Se conserva además la reserva más restrictiva: un TXID completo por intento.**
Dos eventos distintos dentro de un mismo TXID se identifican por sus índices, pero
el segundo no puede atribuirse automáticamente a otra solicitud porque el binding
global ya lo reserva. Se guarda su conflicto para revisión. No se afirma admitir
automáticamente pagos batch a varias facturas; habilitarlos exigiría un diseño
posterior compatible con recibos e historial, sin relajar estos controles ahora.

Al repetir una atribución ya registrada se compara también la identidad estable
del evento: bloque/número/tiempo, cantidad y remitente observado. Confirmaciones que
avanzan no crean otra atribución; hechos estables contradictorios generan conflicto.
Los snapshots anteriores no se sobrescriben.

## 7. Wallet frente a compra directa

`purpose='topup'` liga la evidencia al propietario y solicitud de recarga. Una fase
futura podría emitir un solo crédito mediante el ledger existente, después de
verificar nuevamente evidencia, autorización y atribución.

`purpose='checkout'` liga la evidencia al producto/cantidad y total congelados.
Nunca debe acreditar también Wallet. Compra al proveedor y entrega requieren otra
autorización y el motor persistente existente. Esta fase no llama ninguno de esos
recorridos y conserva todos los intentos en su estado financiero original.

Ni `attributed` ni un binding de este arnés significan `paid`. El coordinador
financiero antiguo sigue existiendo para pruebas autorizadas separadas; no se
invoca desde el nuevo módulo. Sus restricciones temporales y de simulación no se
usan como sustituto de una fuente real segura.

## 8. Conflictos, importes y estado incierto

Los resultados `pending`, `review`, `conflict`, `attributed` describen observaciones;
no son otra máquina de estados financieros. Se reutiliza el estado del intento.

- Sin fuente/asignación independiente: pendiente, aun con cantidad exacta.
- Dirección compartida: pendiente; una etiqueta de asignación no elude ese bloqueo.
- Fuente con varias asignaciones o identidad/finalidad distintas: revisión.
- Parcial: revisión; se conserva la cantidad recibida y no se suman pagos automáticamente.
- Superior al requerido: revisión; no crédito ni devolución automática.
- Múltiples eventos al mismo destino: revisión, sin escoger uno por conveniencia.
- Origen desconocido: no se deduce usuario del remitente. Se necesita otra prueba.
- Evidencia ya reservada o recibo histórico: conflicto; se conserva el historial.
- Sin confirmaciones o fuente/RPC temporalmente no disponible: pendiente.
- Intento cerrado: revisión; no se reabre ni se consulta la cadena automáticamente.

Las referencias se conservan incluso cuando no hay snapshot validable. No se
descarta un TXID por no poder confirmar; tampoco se registra como evidencia válida
un payload malformado o rechazado por el verificador blockchain.

## 9. Cotizaciones, diez/quince minutos y pagos tardíos

El código público conserva la política auditada: conversación de 600 segundos
desde la ficha e intento BEP20 limitado al tiempo restante. Los 900 segundos
encontrados pertenecen al código histórico Binance. No se cambian texto, botones,
timers o dirección para ocultar la diferencia con quince minutos.

**Política recomendada para una futura decisión, no activada:** emitir cotización
y solicitud persistentes juntas al iniciar checkout; acordar un plazo visible único
(por ejemplo quince minutos solo tras aprobación) y conservar por separado la
caducidad real de cotización e intento. Reabrir un mensaje nunca debe renovarlos.

El prototipo ya puede representar una cotización que vence antes que el intento:
exige emisión anterior al ingreso, vigencia al atribuir y límite dentro del intento.
Una cotización vencida deja revisión aunque el intento siga pendiente. No se generan
cotizaciones de producción ni importes exigibles nuevos.

Si el ingreso fue observado antes de caducar y las confirmaciones llegan después,
la política conservadora actual sigue siendo revisión, sin pago automático. Para
flexibilizarlo harían falta una regla explícita de inclusión, evidencia persistida
previa al plazo y un límite de espera posterior; no basta con que el cliente diga
que envió antes. Los envíos después del plazo, parciales o múltiples requieren
conciliación administrativa sin borrar evidencia ni devolver fondos automáticamente.

Los destinos exclusivos no deben reasignarse después de vencer. Conservar su vínculo
evita que un ingreso tardío pague una solicitud nueva. La dirección compartida actual
no tiene esa separación y continúa bloqueada para atribución automática.

## 10. Reinicios, concurrencia y errores de persistencia

El claim se persiste antes de consultar. Una interrupción deja una referencia para
revisión/reintento, no una confirmación. La consulta y la fuente se esperan fuera
de las transacciones SQLite. Tras obtener datos se releen propietario y estado,
se aplica expiración y se reserva en una sola transacción.

Un error antes del commit revierte binding, observación y auditoría de atribución;
el claim anterior puede permanecer como referencia informativa. Un error después
del commit se recupera consultando y repitiendo la identidad estable, sin duplicar.
Una cancelación posterior conserva la atribución histórica pero se refleja como
intento cancelado y no permite reactivación ni nuevas acciones.

No se añadieron envíos Telegram, callbacks, polling financiero ni tareas de compras.
No se promete atomicidad con servicios externos futuros. La fuente real deberá
documentar idempotencia, autenticación, reconciliación y recuperación de resultados
inciertos antes de cualquier activación.

## 11. Decisiones y requisitos de activación pendientes

1. Elegir explícitamente C u otra arquitectura suficientemente verificable y su
   servicio de custodia/asignación. No se generan destinos reales en esta fase.
2. Demostrar el control de recepción y la autenticidad/inalterabilidad de cada
   asignación, incluida su revocación o sustitución segura.
3. Validar RPC/activo/red, finalización, reorgs, origen de cotizaciones y políticas
   operativas; una estructura de respuesta correcta no autentica un RPC malicioso.
4. Resolver pagos por terceros, batches, parciales, excedentes, pagos tardíos,
   revisiones y devoluciones sin falsas atribuciones.
5. Acordar los plazos y, en otra autorización, actualizar cualquier texto aprobado
   que no corresponda a la política elegida.
6. Preparar respaldo consistente, restauración ensayada y migración aditiva validada
   en copia antes de instalar metadatos en una base comercial. Esta tarea no ejecuta
   ese despliegue ni incorpora el esquema DEMO al arranque.
7. Revisión y autorización separadas para conciliación financiera, crédito Wallet,
   compras y entregas. No basta con convertir un fixture a `source='real'` o activar
   una variable: el prototipo rechaza fuentes reales y sus permisos de efecto son falsos.
8. Definir límites de consulta y retención de snapshots antes de conectar un monitor:
   la evidencia histórica no se elimina aquí y versiones nuevas pueden agregar
   observaciones. No hay una política de almacenamiento de producción validada.

## 12. Archivos y pruebas

Archivos modificados:

- `jv_supply/bep20_attribution.py`: interfaces, simulador y coordinador DEMO.
- `jv_supply/db/bep20_attribution_demo.sql`: metadatos auxiliares y restricciones,
  sin incorporación al migrador/arranque comercial.
- `jv_supply/payment_verification.py`: remitente observado opcional y validación de formato.
- `jv_supply/bep20_rpc.py`: conserva el remitente decodificado del log, sin usarlo como identidad.
- `tests/test_bep20_attribution.py`: 26 pruebas nuevas.
- `tests/test_wallet_bep20.py`: comprobación del remitente decodificado en el test RPC existente.
- `docs/ATRIBUCION_DEPOSITOS_BEP20.md`: este informe.

Se conservan las 1,309 pruebas anteriores. Las 26 nuevas cubren asignación a recarga
y compra; reclamaciones ajenas; índices de varios eventos; evidencia reservada y
recibos históricos; conflicto de finalidad; destino compartido; importe/sender sin
prueba; parciales y excedentes; quote vencida; ingreso tardío; reinicio y cancelación;
dos verificadores; UNIQUE; errores antes/después del commit; interrupciones; conservación
del historial; aislamiento DEMO y compatibilidad/idempotencia del esquema auxiliar.

Resultado real en Codex: **1,335 métodos de prueba definidos**, contados
estáticamente. Python de `.venv` devolvió **Acceso denegado** antes de cargar tests:
**0 pruebas Python ejecutadas**. No se insistió ni se ejecutó la suite completa.

Pasaron **35 comprobaciones SQLite en memoria**, utilizando el DDL real, sin abrir
una base comercial y sin filas de saldo, recibos, créditos, pedidos o trabajos.
El control léxico de cinco archivos Python también pasó. Estas comprobaciones no
sustituyen unittest ni validan en ejecución el coordinador Python.

Los fixtures pueden contener historial sintético previo para comprobar preservación;
ningún test usa dinero real ni una dirección real configurada. El coordinador nuevo
no acredita siquiera los saldos de sus fixtures: registra exclusivamente evidencia.

## 13. Validación pendiente en PowerShell

Desde la raíz del proyecto, sin detener ni reiniciar el bot:

```powershell
& .\.venv\Scripts\python.exe -m unittest tests.test_bep20_attribution tests.test_bep20_verification tests.test_bep20_shared tests.test_payment_reconciliation tests.test_financial_audit tests.test_wallet_bep20 -v
& .\scripts\Validar-JVSupply.ps1
```

No ejecutar diagnósticos reales de RPC ni conectar proveedores externos durante
esta validación. `.env`, direcciones, QR, checkout, Wallet/ledger, catálogo, precios,
inventario, restock y datos comerciales permanecen intactos. La tienda no está
autorizada ni validada para cobrar dinero real por estos cambios.
