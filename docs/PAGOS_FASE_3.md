# Fase 3: verificacion y conciliacion preparadas, sin operaciones reales

## Auditoria y alcance

Se reutilizan `PaymentAttempts`, el selector compartido de dos metodos, las
conversaciones privadas con caducidad y la billetera existente. Antes de esta fase,
los intentos solo admitian `unpaid`, `expired` y `cancelled`; los verificadores
fallaban explicitamente y no habia conciliacion ni acreditacion verificable.

El recorrido de producto permanece: producto -> ficha completa -> cantidad escrita
-> Binance Pay / USDT (BEP20). No se modificaron `payment_ui.py` ni
`purchase_conversation.py`, ni se repusieron botones Comprar ahora o instrucciones
de navegacion. Catalogo, descripciones, stock, margen del 30 %, proveedores y
notificaciones de restock no se modificaron.

## Un solo sistema de intentos y estados

`payment_attempts` sigue siendo la fuente del estado. No hay otra tabla de intentos
ni otro libro monetario. Las tablas auxiliares solo contienen auditoria,
asociaciones de liquidacion, recibos y enlaces al libro existente.

```mermaid
stateDiagram-v2
    [*] --> pending
    pending --> verifying
    pending --> expired
    pending --> cancelled
    verifying --> pending: pendiente / reintento
    verifying --> paid: evidencia validada
    verifying --> failed
    verifying --> expired
    verifying --> cancelled
```

Los cuatro estados finales son inmutables. Los triggers de SQLite impiden cambios
de propietario, metodo, importe, referencia interna, fechas o idempotencia. Cada
creacion/transicion genera `payment_events`; sus filas no pueden editarse ni
borrarse. Los motivos adicionales son codigos fijos, sin capturas, cuerpos de
notificaciones, claves, firmas o datos privados del proveedor.

Un cambio a `paid` requiere un recibo ligado al intento y al metodo, dentro del
intervalo de vigencia. El recibo registra hash de evidencia, transaccion unica,
hora y actor autorizado. **El esquema de esta fase solo admite recibos cuya fuente
sea `simulation`**. Esto tampoco habilita verificaciones o creditos desde Telegram.

## Frontera de confianza y conciliacion

`PaymentReconciliation` es un coordinador interno sin ruta publica, worker,
webhook HTTP ni monitor nuevo. Por defecto rechaza toda conciliacion y
acreditacion. Para el arnes de pruebas exige simultaneamente:

- construccion explicita con `simulation=True`;
- archivo SQLite resuelto dentro del directorio temporal del sistema;
- la misma base para billetera e intentos;
- actor incluido en los administradores autorizados de la billetera.

La configuracion del bot solo admite `PAYMENT_VERIFICATION_MODE=disabled`. Valores
como `live` o `simulation` en el entorno son rechazados. No se modifico `.env`.

Una asociacion `SettlementTerms` define explicitamente metodo, referencia externa,
activo, red, receptor, contrato, unidades enteras y decimales. Solo el coordinador
autorizado puede asociarla; no hay endpoint que acepte un txid o captura del
cliente como asociacion o confirmacion. No se presume equivalencia USD/USDT.
Para produccion queda pendiente una politica revisada de cotizacion y conversion.

La consulta externa se realiza fuera de la transaccion. Antes de aplicar el
resultado se vuelve a comprobar el estado y la caducidad con `BEGIN IMMEDIATE`.
Recibo, estado `paid`, credito y enlace de conciliacion se confirman juntos.
Si falla el libro, todos esos efectos se revierten y se puede reintentar la
verificacion. Una transaccion externa y una solicitud de recarga solo pueden
acreditarse una vez, aunque existan varios intentos o metodos para esa solicitud.

Los intentos de compra verificados en simulacion solo llegan a `paid`: no crean
pedidos, reservas, debitos ni entregas. Las recargas verificadas del arnes usan
`wallet_movements`, `wallet_operations` y su auditoria existentes; `payment_credits`
solo enlaza la solicitud con el movimiento de credito. Los metodos publicos
`confirm_topup` y `debit_purchase` permanecen bloqueados.

## Binance Pay

`BinancePayVerifier` valida la respuesta normalizada de un transporte confiable:
comercio, `merchantTradeNo`, activo, importe Decimal exacto, estado `PAID` e
identificador de transaccion. El UUID del intento es la referencia unica propuesta
para la orden. `order_request` prepara solo los campos internos basicos; **no es
una solicitud completa lista para enviar**. `create_order` permanece bloqueado.

Para notificaciones se prepara la frontera de firma: cuerpo original, timestamp,
nonce y certificado, ventana maxima de cinco minutos y carga canonica
`timestamp + LF + nonce + LF + body + LF`. Una notificacion autenticada sigue
requiriendo consultar y comparar la orden. El estado de una notificacion no se
acepta directamente como estado pagado.

**Pendiente:** transporte HTTP oficial, firma de solicitudes, verificacion RSA
real, obtencion/rotacion confiable de certificados, comercio y credenciales,
monedas admitidas y parametros completos de creacion. No hay endpoints inventados,
claves disponibles, peticiones financieras reales ni afirmacion de integracion
oficial terminada. Los tests sustituyen esas comunicaciones por mocks.

Referencias consultadas: [consulta oficial de ordenes](https://developers.binance.com/en/docs/products/binance-pay-merchant/api-order-query)
y [reglas oficiales de webhook y firma](https://developers.binance.com/en/docs/products/binance-pay-merchant/webhook-common).

## USDT en BNB Smart Chain

La moneda del intento y el activo de liquidacion son campos distintos. El
validador requiere USDT, red `bsc:56`, contrato y receptor configurados y fijados
en la asociacion; no tiene direcciones predeterminadas. Trabaja con unidades
enteras del token y decimales configurados, sin float ni redondeo monetario.

El transporte confiable debera obtener recibo, chainId, bloque canonico,
confirmaciones, bloque finalizado y logs Transfer decodificados. El validador
rechaza otra red, reversiones, bloque no canonico, transacciones anteriores al
intento, contrato/receptor/importe incorrectos y multiples transferencias ambiguas.
Un recibo ausente, pocas confirmaciones o un bloque aun no finalizado dejan el
intento pendiente. La politica local inicial exige 15 confirmaciones **y** bloque
finalizado; es una eleccion conservadora del proyecto, no una garantia oficial ni
una politica validada para operar con dinero real.

La asociacion previa autorizada y unica del hash al intento es obligatoria. Para
produccion sigue pendiente definir la asignacion inequívoca previa de depositos
por intento y validar el origen de los datos RPC; no basta un hash facilitado por
el cliente. La reutilizacion del hash no puede crear otro recibo o credito.

**Pendiente:** proveedor RPC autorizado, decoder de logs, contrato/receptor
aprobados, revision de decimales y finalidad, politica de reorgs y operacion,
observador y conciliacion de pagos tardios. No se consulta la red ni se publican
direcciones o QR. Referencia: [API de finalidad BSC](https://docs.bnbchain.org/bnb-smart-chain/developers/json_rpc/bsc-api-list/).

## Recargas preparadas y Telegram

Con el interruptor de solicitudes existente habilitado **solo en los fixtures**:

`Mi saldo -> Recargar saldo -> importe -> metodo -> solicitud pendiente`.

La seleccion de metodo crea solicitud e intento en una transaccion atomica,
mantiene el saldo en cero y muestra brevemente que el pago no esta disponible.
El historial del propietario muestra el estado del intento. Otros usuarios no
pueden seleccionar el metodo ni leer sus referencias. Una pulsacion repetida no
crea otra solicitud ni cambia el metodo ya seleccionado. Se conservan callbacks
antiguos de confirmacion por compatibilidad, sin exigir sus botones en el nuevo
recorrido. Los nombres de metodos no llevan emojis; estados y mensajes tienen
traducciones ES/EN.

`TOPUP_REQUESTS_ENABLED` sigue deshabilitado por defecto; no se cambio su valor en
produccion. La ruta preparada no constituye una habilitacion de recargas reales.

## Migracion 9 -> 10

`payment_attempts_v9.sql` conserva el DDL anterior como referencia exacta. El
inicializador reconoce y valida el esquema legado antes de convertirlo dentro de
una unica transaccion. Conserva IDs, propietarios, importes, moneda, referencias,
claves de idempotencia y fechas. Convierte `unpaid` en `pending` y conserva
`expired`/`cancelled`, con eventos de auditoria. No reescribe saldos ni pedidos.

Las migraciones anteriores y los marcadores de version antiguos con esquema ya
actual siguen siendo idempotentes. Esquemas o triggers incompatibles bloquean la
migracion sin forzar version ni borrar datos. La integridad se verifica para las
tablas de pago; no se cambia la politica de datos de otros modulos.

**No se ejecuto esta migracion sobre SQLite de produccion.** Tampoco se detuvo o
reinicio el bot; la modificacion esta preparada en los archivos.

## Archivos

Nuevos:

- `jv_supply/payment_verification.py`
- `jv_supply/db/payment_attempts_v9.sql`
- `tests/test_payment_reconciliation.py`
- `scripts/Validate-PaymentsPhase3.cjs`
- `docs/PAGOS_FASE_3.md`

Modificados:

- `jv_supply/payments.py`
- `jv_supply/db/payment_attempts.sql`
- `jv_supply/db/database.py`
- `jv_supply/wallet.py`
- `jv_supply/wallet_ui.py`
- `jv_supply/config.py`
- `jv_supply/i18n.py`
- `tests/test_payment_attempts.py`
- `tests/test_payment_ui.py`
- `tests/test_purchase_conversation.py`
- `tests/test_database_migrations.py`
- `tests/test_wallet_ui.py`

En `.runtime/phase3-before` se conservaron copias previas de los cinco modulos
principales auditados. Los registros de pruebas tambien estan en `.runtime`.

## Pruebas y resultado real

Se añaden **25 metodos** en `test_payment_reconciliation.py`: evidencia valida
Binance/BEP20, duplicados/concurrencia, importe/activo/comercio/orden incorrectos,
notificaciones falsas/caducadas y autenticadas con consulta posterior, red,
reversion, reorg, finalidad, logs ambiguos, vencimiento durante la consulta,
errores de conexion, recargas pendientes, credito idempotente y atomico, dos
metodos para una sola recarga, aislamiento y autorizacion, bloqueo de produccion,
auditoria, configuracion y migracion real v9. Se ajustaron las expectativas
afectadas de los tests existentes sin retirar sus controles comerciales.

Total actual: **836 metodos definidos**, no pruebas aprobadas.

Se intentaron pruebas focalizadas y suite completa. Ambas quedaron bloqueadas
antes de ejecutar Python: `Python313/python.exe: Acceso denegado`, codigo **103**.
El validador completo informo fallo y salio con codigo **1**. Registros:
`.runtime/phase3_focalizadas.log` y `.runtime/ultima_prueba.log`.

Comprobaciones auxiliares ejecutadas correctamente:

- **23 controles SQL en memoria** con `node scripts/Validate-PaymentsPhase3.cjs`:
  migracion real v9, auditoria, transiciones, guardas, ausencia de pedidos/creditos
  por confirmar una compra, rollback de recibo/credito, credito unico y claves
  foraneas. Usa el DDL y los bloques de migracion presentes en el codigo.
- Control lexico de cadenas y delimitadores de **13 archivos Python**.

Estos controles no importan ni ejecutan Python y no sustituyen unittest.

## Proximo paso: prueba controlada sin dinero

Resolver el acceso al interprete y ejecutar desde una terminal autorizada:

```powershell
.\.venv\Scripts\python.exe -m unittest tests.test_payment_reconciliation tests.test_payment_attempts tests.test_payment_ui tests.test_database_migrations tests.test_wallet_ui -v
& .\scripts\Validar-JVSupply.ps1
```

El primer comando ya es el arnes de simulacion: crea bases temporales, respuestas
de proveedores falsas y un administrador de prueba. Permite observar
`pending -> verifying -> paid` y un credito de prueba repetido sin duplicarlo,
sin Telegram, credenciales, red ni dinero real. No requiere cambiar `.env` ni
reiniciar el bot. Despues de que la suite pase, el siguiente desarrollo sera un
transporte de sandbox o un replay local firmado verificable, manteniendo los
interruptores de produccion apagados y revisando las integraciones pendientes.
