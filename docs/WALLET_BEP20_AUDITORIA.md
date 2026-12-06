# Auditoría y retiro seguro de Binance Pay

> Interfaz comercial vigente: [Wallet y USDT (BEP20), en DEMO](PAGOS_USDT_BEP20.md).
> Wallet vuelve a ser un método visible de compra y conserva saldo, historial y recargas.
> La instrucción de método único fue rectificada; Binance sigue fuera del checkout público.

> Estado vigente: la extensión v17 permite una dirección compartida configurable,
> conservando el mecanismo exclusivo anterior. Consulte «Dirección compartida»
> al final. Los apartados anteriores describen las etapas históricas v16 y de
> configuración; sus restricciones de dirección exclusiva no describen el modo
> compartido nuevo. La acreditación compartida sigue bloqueada.

## Dependencias antes del cambio

Exclusivos de Binance personal: `binance_personal.py`, `personal_reconciliation.py`,
`personal_amounts.py`, `scripts/check_binance_pay_history.py`, sus pruebas y los
documentos BINANCE_PERSONAL. Se conservan como archivo histórico; el bot comercial
no debe instanciarlos, iniciar su monitor ni admitir sus callbacks antiguos.

Compartidos que se conservan: `payments.py`, `payment_verification.py`, Wallet,
ledger, `checkout_items`, `payment_bindings`, `payment_receipts`, `purchase_jobs`,
orders, fulfillment, i18n y database.py. El verificador Merchant histórico está
en un módulo compartido con BEP20: no se borra ese módulo.

Migraciones 1–15, intentos Binance, recibos, reservas y auditorías se preservan.
Las restricciones de métodos de los intentos y bindings necesitan extenderse
para Wallet; no se debe registrar una compra Wallet falsamente como pago USDT.
La migración debe conservar identidades, fechas, estados y todas las relaciones.

Wallet ya dispone de importes exactos, idempotencia y ledger, pero el débito de
compras público estaba bloqueado. BEP20 ya valida recibo, token, red, destinatario,
importe, bloque canónico/finalizado y confirmaciones; faltaban transporte y una
asociación de depósito que impida reclamar un TXID de otro pedido.

## Criterio de implementación

Dos métodos públicos: Wallet y USDT (BEP20). Las recargas solo ofrecen BEP20.
El código antiguo se mantiene disponible exclusivamente en un arnés histórico
explícito sobre SQLite temporal, sin selección mediante `.env` de producción.
Sus pruebas verifican compatibilidad; las pruebas públicas verifican el nuevo menú.

El débito Wallet se integra con el mismo intento, recibo y purchase_job. Una
devolución automática solo es segura antes de reclamar el trabajo de compra;
respuestas inciertas de proveedor quedan en revisión, sin compra o crédito repetido.

Cada depósito requiere una dirección asignada exclusivamente a su solicitud por
un componente de custodia autorizado. No se recicla. Mientras no haya asignador,
cotización USDT, RPC y validación operativa, no se publica dirección ni se acredita.
TXID, captura o igualdad de importe no demuestran por sí solos la asociación.

No se migra producción ni se modifica `.env` durante esta tarea. Las operaciones
monetarias completas solo se ejercitan en el arnés autorizado con bases temporales.

## Implementación entregada

Selector de compra: `Wallet` y `USDT (BEP20)`, una fila por método, en español e
inglés. Se conserva producto → descripción íntegra → cantidad → confirmación.
Las recargas ofrecen exclusivamente USDT (BEP20). Los callbacks Binance antiguos
se rechazan; cargar la configuración del bot no reactiva Binance aunque queden
sus interruptores antiguos en el entorno. No se modificó ese entorno.

`historical_payments=True` únicamente admite bases ubicadas en el directorio
temporal del sistema. Es un perfil explícito de compatibilidad para los fixtures
históricos, no una opción de arranque ni una variable de producción. Las pruebas
antiguas de checkout Binance siguen comprobando su implementación conservada;
`test_wallet_bep20.py` prueba por separado el selector comercial actual.

Wallet conserva el saldo en USD y el ledger original. En simulación autorizada,
`WalletPayments` crea un intento Wallet con su cotización congelada y usa
`PaymentReconciliation`. Débito, recibo, estado pagado, enlace al ledger y trabajo
de compra se confirman en una única transacción SQLite. El saldo se comprueba
dentro de esa transacción, no solamente al dibujar la pantalla. Un saldo
insuficiente deja el intento pendiente sin débito. La interfaz pública solo
muestra una demostración; el servicio de débito no está conectado por defecto.

El reembolso idempotente exige un trabajo todavía `queued` sin pedido enviado.
Devuelve el importe exacto una vez y deja el trabajo en revisión, impidiendo
su compra posterior. Tras reclamar la compra o ante una respuesta incierta del
proveedor se exige revisión: no se repite la compra ni se devuelve saldo a ciegas.
Las relaciones nuevas permiten mostrar compra/reembolso en el historial sin
reescribir movimientos históricos.

`Bep20Deposits` registra tanto solicitudes de recarga como pagos directos sobre
`payment_attempts`. Un asignador confiable proporciona una dirección exclusiva y
una cotización USDT explícita; no se presupone USD = USDT. La dirección, su
propietario, el importe en unidades enteras y el intento quedan unidos de forma
atómica e inmutable. La restricción UNIQUE impide reciclar direcciones incluso
tras cancelación o vencimiento. Sin asignador, la solicitud queda persistida como
`unconfigured`, sin dirección ni importe USDT inventado.

El TXID presentado se registra como referencia no confiable. Se verifica antes
de congelar la asociación, por lo que presentar un TXID ajeno no reserva esa
operación para el atacante. Solo el recibo verificado tiene exclusividad global:
`UNIQUE(method, transaction_key)` protege conjuntamente recargas y pagos directos.
No hay aprobación por captura, importe coincidente o TXID aislado. Las referencias
pendientes pueden recuperarse con `recover_pending()` después de un reinicio;
este recorrido requiere el arnés autorizado y no inicia tareas reales en el bot.

`BscReadOnlyRpc` permite únicamente consultas JSON-RPC HTTPS. Comprueba chain ID,
recibo, éxito, bloque canónico, bloque finalizado, confirmaciones y eventos
Transfer del contrato fijado. Lee `decimals()` y exige 18. Los importes son
enteros/Decimal y nunca float. El transporte viene desactivado, no tiene endpoint
predeterminado y no contiene firma ni envío de transacciones. No se realizó
ninguna consulta RPC real durante este trabajo.

El contrato fijado es `0x55d398326f99059fF775485246999027B3197955`, representación
BEP20 usada para USDT en BSC, con 18 decimales (no los seis de otras redes).
Fuente primaria del mantenedor de Trust Wallet:
[metadatos oficiales](https://raw.githubusercontent.com/trustwallet/assets/master/blockchains/smartchain/assets/0x55d398326f99059fF775485246999027B3197955/info.json).
BNB Chain documenta la consulta del bloque `finalized`:
[API oficial](https://docs.bnbchain.org/bnb-smart-chain/developers/json_rpc/bsc-api-list/).
La comprobación documental no sustituye la validación operativa del RPC y la
custodia antes de cualquier activación.

## SQLite y compatibilidad

Migración 16: amplía el CHECK de métodos de `payment_attempts` y
`payment_bindings` para Wallet y añade `wallet_payment_links`,
`wallet_purchase_refunds`, `bep20_deposits` y `bep20_tx_claims`. Son enlaces sobre
el libro y el motor existentes, no una billetera o una base de pagos paralela.

SQLite requiere reconstruir las dos tablas para ampliar sus CHECK. La migración
valida primero el esquema anterior, preserva todas sus filas, restaura sus
triggers e índices y verifica las claves foráneas antes de confirmar. Esa conexión
de migración desactiva temporalmente FK fuera de la transacción; las conexiones
normales siguen utilizando FK activadas. Cualquier error revierte la migración.
No se ejecutó sobre la base comercial. No se borró ningún archivo ni registro.

## Validación real en este entorno

Se añadieron 34 métodos de prueba Python con SQLite temporal y transportes
simulados: saldo suficiente/insuficiente, doble clic y gasto simultáneo,
aislamiento, reembolso, errores de proveedor, recuperación, pago y entrega
simulados para ambos proveedores, depósitos válidos/inválidos, reutilización,
token/red/importe/destino incorrectos, finalización insuficiente, vencimientos,
direcciones no reciclables, migración v15 y rechazo de esquemas incompatibles.
Se actualizaron las expectativas de los selectores públicos de recarga y compra;
se conservó el código y cobertura históricos de Binance en el perfil temporal.

Intentadas pruebas focalizadas y suite completa con `.venv\Scripts\python.exe`:
el ejecutable base Python313 devuelve «Acceso denegado» antes de cargar unittest.
**Pruebas Python ejecutadas: 0. Pruebas Python aprobadas: 0.** No se declara
aprobada la nueva suite ni se revalida aquí el resultado previo de 1101 pruebas.

Sí se ejecutó `node scripts/check_wallet_bep20_schema.cjs`: **22 controles SQLite
en memoria, 22 correctos**, incluida conservación de pagos históricos y trabajos,
claves foráneas, Wallet, devoluciones y exclusividad de direcciones. Ese programa
no abre ninguna base en disco y no sustituye la suite Python. También se comprobó
el equilibrio léxico de cadenas/delimitadores en los 20 archivos Python afectados;
esa comprobación no equivale a compilar ni ejecutar Python.

Comandos para validar en una terminal con acceso al Python instalado, sin
arrancar el bot:

```powershell
.\.venv\Scripts\python.exe -m unittest tests.test_wallet_bep20 tests.test_payment_ui tests.test_wallet_ui tests.test_payment_reconciliation -v
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
node scripts/check_wallet_bep20_schema.cjs
```

## Pendiente antes de depósitos auténticos

1. Ejecutar y aprobar la suite Python, incluida la migración temporal desde v15.
2. Validar un servicio de custodia/asignación exclusivo, control de las direcciones,
   ausencia de reutilización previa, copias de seguridad y recuperación. No se
   implementó generación de claves ni una dirección real compartida como atajo.
3. Proveer cotizaciones USD/USDT explícitas y persistentes, RPC confiable que
   soporte finalización y verificación operativa del contrato, cadena y recibos.
4. Validar con simulaciones la conexión operativa de detección/recuperación. No se
   instaló un monitor de cobros real ni se publica un formulario TXID comercial.
5. Autorizar por separado cobros, acreditaciones/débitos, compras y entregas
   después de validar todo lo anterior. Las protecciones actuales siguen
   rechazando operaciones comerciales reales incluso con un TXID existente.

No se modificaron `.env`, credenciales ni bases comerciales. El bot existente
no se detuvo, reinició ni recibió mensajes desde esta tarea. El proceso que está
en memoria conserva el código que cargó; no se intentó aplicar estos archivos
al proceso vivo.

## Archivos modificados o añadidos

Producción/interfaz compartida:

- `jv_supply/bot.py`
- `jv_supply/config.py`
- `jv_supply/i18n.py`
- `jv_supply/purchase_conversation.py`
- `jv_supply/payment_ui.py`
- `jv_supply/wallet_ui.py`
- `jv_supply/payments.py`
- `jv_supply/payment_verification.py`
- `jv_supply/wallet.py`
- `jv_supply/db/database.py`
- `jv_supply/db/payment_attempts.sql`

Añadidos sobre el motor existente:

- `jv_supply/wallet_payments.py`
- `jv_supply/bep20.py`
- `jv_supply/bep20_rpc.py`
- `jv_supply/db/wallet_bep20.sql`

Pruebas, comprobación auxiliar e informe:

- `tests/test_wallet_bep20.py` (nuevo)
- `tests/test_wallet_ui.py`
- `tests/test_purchase_conversation.py`
- `tests/test_payment_ui.py`
- `tests/test_payment_reconciliation.py`
- `tests/test_payment_attempts.py`
- `tests/test_binance_checkout_preview.py`
- `scripts/check_wallet_bep20_schema.cjs` (nuevo)
- `docs/WALLET_BEP20_AUDITORIA.md` (nuevo)

Se verificó por huellas SHA-256 que `.env`, catálogo/modelo Product, precios,
adaptadores de proveedores, restock, orders, fulfillment, módulos personales
Binance y los DDL históricos v9, wallet, checkout, purchase_jobs y personal_pay_*
permanecen sin cambios. El DDL canónico payment_attempts.sql sí amplía sus CHECK
para aceptar Wallet, como se detalla en la migración 16.

## Preparación de configuración Wallet + BEP20

Estado de partida de esta revisión: el propietario informa **1135 pruebas
aprobadas** tras actualizar las expectativas antiguas del selector. Esta revisión
añade configuración sobre el mismo motor, sin modificar tablas ni activar cobros.
Los resultados de validación anteriores de este documento son históricos.

### Variables reconocidas y valores que debe proporcionar el propietario

Se añadieron opciones al `Settings` existente y a `.env.example`; no se editó
`.env`. Los campos vacíos no contienen ejemplos de direcciones, claves ni tasas
inventadas.

| Nombre | Valor/preparación | Uso efectivo |
| --- | --- | --- |
| `BEP20_RPC_URL` | Vacío; completar con URL HTTPS de un RPC BSC autorizado | `Settings.load` valida la URL; `BscReadOnlyRpc.from_settings(settings)` construye explícitamente el transporte sin consultar la red. La URL se excluye del repr de Settings. |
| `BEP20_RPC_READ_ENABLED` | `false` | Solo permite consultas de lectura en ese transporte si se construye y se invoca explícitamente. No inicia tareas ni habilita confirmaciones comerciales. Requiere URL si se establece en true. |
| `BEP20_MIN_CONFIRMATIONS` | `15` | Se transmite al servicio BEP20 del bot. Puede aumentarse; no se permite rebajar el mínimo actual. También se exige bloque canónico y finalizado. |
| `BEP20_USDT_PER_USD` | Vacío; una tasa Decimal explícita, USDT por 1 USD | Se carga y valida, sin float, hasta 18 decimales. Es preparación para el asignador; **no existe un cotizador automático que consuma este campo**. No se calcula ni publica un importe real por completar la variable. |
| `PAYMENT_VERIFICATION_MODE` | `disabled` | La única modalidad admitida para el bot comercial. Otro valor provoca error de configuración, no una activación. |
| `TOPUP_REQUESTS_ENABLED` | Se conserva su valor | Ya existente: permite solicitudes de recarga de demostración, no créditos reales. |
| `TOPUP_MIN_USD`, `TOPUP_MAX_USD` | Se conservan `1.00`, `500.00` del ejemplo | Límites existentes de la solicitud en USD; no son conversión a USDT. |

No hay una variable de recepción global ni un importador de listas de direcciones
implementado. Añadir una dirección a una variable arbitraria no la asigna a
ningún pedido. No se añadieron nombres de configuración que fingieran ese soporte.

La red, el token y su precisión son constantes de seguridad del recorrido actual,
no opciones para cambiar de activo desde `.env`:

- `BSC_CHAIN_ID = 56` (mainnet).
- `USDT_BSC_CONTRACT = 0x55d398326f99059fF775485246999027B3197955`.
- `USDT_BSC_DECIMALS = 18`.

Se verificaron en la documentación oficial de BNB Chain y los metadatos del
mantenedor de Trust Wallet enlazados antes. Los comentarios de `.env.example`
que muestran estas constantes son informativos; no son variables leídas.
El contrato del token **no es una dirección de depósito del comercio**.

### Qué dirección pública suministrar y cómo administrar varias

Se requiere una **dirección pública BSC controlada por la custodia del comercio,
distinta para cada solicitud**, para cada compra directa o recarga. Una dirección
compartida no sirve para este mecanismo. Una sola dirección permitiría como
máximo una asignación; SQLite impide volver a usarla para otra solicitud incluso
tras vencimiento o cancelación.

El punto de integración existente es:
`allocator(attempt) -> DepositAllocation(recipient, usdt_amount)`.
El resultado contiene solo la dirección pública y una cotización Decimal USDT
validada para ese intento. No recibe como prueba una captura o un TXID del cliente.

Las direcciones deben generarse y custodiarse **fuera del bot**. El proveedor de
custodia o un inventario administrado externamente debe suministrar direcciones
públicas nuevas, demostrar su control, reservarlas con exclusividad y mantener
su asociación duradera con la solicitud. El bot no necesita seeds, claves
privadas, archivos de keystore ni permisos para retirar o firmar transacciones.
No se deben añadir esas claves a `.env`.

La reserva externa debe ser idempotente con la referencia interna de la solicitud
(por ejemplo, usuario/finalidad/idempotency_key, generados por el servidor),
incluidos los reintentos tras errores. Debe gestionar reservas que sobrevivan a
un rollback SQLite, no reciclar direcciones y reconciliar su inventario con los
intentos persistidos. El bot ya guarda dirección/importe/usuario/intento bajo
`BEGIN IMMEDIATE`, con dirección UNIQUE e inmutable. El asignador de custodia
real y la importación de direcciones **siguen pendientes**; no se implementó un
pool financiero paralelo para resolverlos en esta tarea.

### RPC y cotización que siguen pendientes de validar

No hay un RPC elegido, una clave de proveedor o un endpoint predeterminado
activado. El transporte utilizará el valor que se complete en `BEP20_RPC_URL`
cuando se construya explícitamente. Debe demostrar chain ID 56, disponibilidad
de recibos/bloques y soporte de `eth_getBlockByNumber("finalized", false)`.
La revisión de la documentación no prueba disponibilidad del endpoint concreto.

BNB Chain publica endpoints en su
[documentación oficial de RPC](https://docs.bnbchain.org/bnb-smart-chain/developers/json_rpc/json-rpc-endpoint/).
La página documenta límites y la desactivación de `eth_getLogs` en los endpoints
mainnet listados. El transporte existente lee los logs incluidos en cada recibo;
no implementa una búsqueda automática de todos los depósitos sin referencias.
Elegir un RPC no instala por sí solo un monitor de recepción.

La tasa USD/USDT requiere fuente autorizada, momento de obtención, política de
vencimiento y precisión/redondeo antes de usarse para cobrar. El asignador debe
entregar la cotización exacta que se guarda para la solicitud. No se presupone
paridad USD/USDT ni se aplica la tasa de demostración retirada de Binance Pay.
El vencimiento de los intentos actuales sigue siendo el existente (hasta 600 s
para BEP20); no se creó otra máquina de estados ni un plazo de cotización ficticio.

### Controles revisados y pruebas existentes

| Condición | Protección existente |
| --- | --- |
| RPC en otra red | `BscReadOnlyRpc.transaction` exige chain ID 56. Un TXID que solo existe en otra red puede aparecer como no encontrado en BSC; no se aprueba ni se adivina su red. |
| Token incorrecto | Solo se aceptan eventos Transfer del contrato fijado; se comprueban también los 18 decimales. |
| Destinatario incorrecto | El verificador exige la dirección exclusiva persistida para el intento. |
| Transacción revertida | Se exige recibo exitoso; status 0 no confirma. |
| Confirmaciones insuficientes | Se conserva pendiente hasta alcanzar el mínimo y un bloque finalizado válido. |
| TXID repetido | Los recibos tienen exclusividad global por método/TXID para compras y recargas; la acreditación es idempotente. |
| Depósito no asociado | Sin metadata de asignación válida no se aprueba; dirección/importe/usuario deben coincidir con el intento. |
| Dirección compartida | UNIQUE(recipient) e inmutabilidad bloquean la segunda asignación, incluidos pedidos de otro usuario. |

El `UsdtBep20Verifier` genérico puede validar un recibo contra un destinatario
configurado, pero no demuestra por sí solo a qué pedido pertenece. La asociación
comercial se prepara mediante `Bep20Deposits` + `AllocatedBep20Verifier` y sus
restricciones SQLite; no se conecta el verificador genérico como atajo para
acreditar depósitos de una dirección compartida.

La cobertura existente está en `Bep20DepositTests`, `BscRpcTests` y el comprobador
SQLite en memoria. Se añadieron ocho pruebas de configuración en
`tests/test_bep20_config.py`: valores por defecto, carga explícita exacta,
URL privada y validación, mínimo de confirmaciones, cotización inválida, transporte
de lectura bloqueado, ausencia de activación financiera y carga de `.env.example`.
Las 1135 pruebas anteriores permanecen definidas sin cambios.

### Límites de esta preparación

Completar variables no habilita cobros. El bot continúa construyendo
`Bep20Deposits` sin motor de acreditación, asignador ni transporte, y Wallet sin
servicio de débito comercial. El constructor explícito de RPC no realiza llamadas.
La conciliación completa sigue exigiendo simulación autorizada en SQLite temporal;
los recibos y asignaciones existentes solo admiten `simulation`/`unconfigured`.
No se relajaron esos controles ni se iniciaron compras, entregas o conexiones RPC.

Para validar recepción real falta la custodia/asignación, la cotización, el RPC
concreto y su detección operativa. La primera validación debe limitarse a lecturas
y simulaciones con datos temporales, sin pedir un depósito nuevo ni modificar
esta base comercial. Activar acreditaciones/ventas requerirá una tarea posterior
explícitamente autorizada y su validación independiente.

### Resultado de esta revisión de configuración

- Archivos cambiados: `.env.example`, `jv_supply/config.py`, `jv_supply/bot.py`,
  `jv_supply/bep20_rpc.py`, `tests/test_bep20_config.py` (nuevo) y este documento.
- Se conservaron sin cambios los 1135 métodos de prueba anteriores; ocho nuevos
  dan **1143 métodos definidos**, según recuento estático, no ejecución unittest.
- Se intentaron las pruebas de configuración, depósitos y RPC, y la suite
  completa. Python313 volvió a fallar con «Acceso denegado» antes de arrancar:
  **0 pruebas Python ejecutadas, 0 aprobadas en esta sesión**.
- `node scripts/check_wallet_bep20_schema.cjs`: **22 controles en memoria,
  22 correctos**. Incluyen rechazo de una segunda asignación de la misma dirección,
  propietario incorrecto, duplicados y relaciones financieras. No abre SQLite
  comercial ni sustituye las pruebas Python.
- Control léxico auxiliar de los cuatro archivos Python cambiados: correcto;
  no equivale a compilar ni ejecutar esos archivos.
- Se comprobó mediante hashes que `.env`, `.gitignore`, pruebas anteriores,
  esquemas SQLite, Wallet, conciliación, proveedores, catálogo, precios, restock,
  orders y fulfillment no cambiaron. No se abrió la base comercial ni se reinició
  el bot. No se hizo ninguna consulta RPC real ni se envió dinero.

```powershell
.\.venv\Scripts\python.exe -m unittest tests.test_bep20_config tests.test_wallet_bep20.Bep20DepositTests tests.test_wallet_bep20.BscRpcTests -v
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

## Dirección compartida (v17)

El propietario informa 1143 pruebas aprobadas antes de esta tarea. Se añadió
`BEP20_RECEIVE_ADDRESS=` a `.env.example` y al Settings existente, sin tocar `.env`.
Debe completarse localmente con la dirección pública BSC que se quiera usar para
todas las recargas y compras. No debe contener la dirección del contrato USDT,
una clave privada ni una semilla. No se inventó ni se configuró ninguna dirección.

Se valida la representación EVM de 20 bytes hexadecimales, prefijo `0x`, valor no
nulo y distinto del contrato del token; se normaliza a minúsculas. Esta validación
no demuestra custodia ni titularidad y no se presenta como una validación de
checksum EIP-55. La dirección debe comprobarse contra la custodia del comercio
fuera del bot. El sistema **no declara demostrado el control** por leer `.env`.
Una futura prueba de control requiere evidencia independiente, como una firma
de desafío realizada fuera del bot y verificada, o una atestación autenticada
del custodio. Esta tarea no pide claves privadas ni requiere transferir dinero.
Referencia: [cuentas y control de claves](https://ethereum.org/en/developers/docs/accounts/).

### Recepción y presentación

Si se configura `BEP20_RECEIVE_ADDRESS`, las nuevas solicitudes de Wallet y los
pagos directos guardan esa misma dirección, con una copia inmutable por intento.
Cambiar después la configuración no cambia el destino de solicitudes anteriores.
Si no se configura, se conserva el recorrido previo de asignaciones exclusivas.

La pantalla de compra BEP20 y la solicitud de recarga seleccionada muestran:

```text
Dirección compartida configurada (DEMO; recepción desactivada):
[dirección configurada para esta solicitud]
Control de dirección y atribución pendientes. No envíes dinero.
```

También existe la versión inglesa. Se conservan el mensaje actual, los botones
existentes y los métodos comerciales Wallet / USDT (BEP20), sin pedir otro paso
al comprador. Esta presentación es una vista DEMO; no habilita cobros ni afirma
que la dirección sea propiedad verificada del comercio. No se verificó contra
Telegram real ni se reinició el proceso que ya está funcionando.

`BEP20_USDT_PER_USD` continúa siendo configuración de preparación: no se convierte
automáticamente el precio USD ni se supone paridad. Si no hay una cotización
validada suministrada por el asignador existente, el intento guarda la dirección
pero no un importe USDT inventado y permanece sin posibilidad de confirmación.
En las simulaciones, el asignador entrega `DepositAllocation` con importe Decimal
exacto y debe coincidir con el destinatario compartido configurado.

### Verificación de ingreso y atribución a un pedido

Se reutiliza `UsdtBep20Verifier`, el transporte RPC y los intentos existentes.
Se exige chain ID 56, contrato USDT fijado, recibo exitoso con TXID auténtico,
Transfer al destinatario guardado, importe entero exacto, bloque canónico,
confirmaciones mínimas, finalización y tiempo dentro del intento. El RPC y los
recibos nunca provienen de una captura o de campos enviados por el cliente.

Un recibo válido para una dirección compartida **no demuestra el comprador**.
Los eventos estándar contienen from/to/value, no el usuario Telegram o el pedido:
[estándar ERC-20](https://eips.ethereum.org/EIPS/eip-20).
El adaptador actual no dispone de un vínculo verificado entre el emisor y el
comprador. No se inventó una referencia de pedido on-chain.

Un importe único y una ventana temporal pueden reducir coincidencias, pero no
evitan que un tercero vea el depósito público y reclame primero su TXID. Un pago
tardío o un ingreso ajeno también puede coincidir con un pedido. Por eso no se
añadió otro generador de importes únicos ni se activa confirmación por coincidencia.
Incluso una única coincidencia con importe distinto a los demás permanece pendiente.

Las referencias presentadas se guardan como reclamaciones **no confiables**,
no como propiedad de un pago. Si varios clientes presentan el mismo TXID, se
conserva la evidencia para detectar ambigüedad: el primer reclamante no se queda
con el depósito ni bloquea al comprador auténtico. Ninguno recibe saldo o entrega.
Observaciones repetidas del mismo intento/TXID son idempotentes; conflictos o
solicitudes de igual importe con ventanas solapadas dejan eventos de ambigüedad,
sin notificaciones repetidas. Un TXID ya asentado en los recibos históricos no
vuelve a ser candidato acreditable (`reused_deposit`).

La recuperación reutiliza `recover_pending()` y las referencias persistidas,
conservando la separación topup/checkout y la dirección histórica, aunque cambie
la configuración o se reinicie. Un intento vencido/cancelado no acredita un ingreso
tardío; el destino compartido se puede seguir usando en nuevas solicitudes, pero
estas tampoco se aprueban por importe o TXID. Falta validar la identidad/control
del receptor y la atribución independiente del pagador para levantar ese bloqueo.

### SQLite, compatibilidad y bloqueos

La migración 17 es aditiva y se prepara para el próximo arranque autorizado:

- Conserva intacta la tabla `bep20_deposits`, su UNIQUE de dirección y sus registros
  exclusivos. No se relaja la exclusividad de los datos históricos.
- Añade `bep20_shared_deposits` como metadatos de los mismos intentos, admitiendo
  un destinatario repetido. La dirección y la cotización son inmutables.
- Añade `bep20_shared_observations`, evidencia de recibos observados que **no es**
  `payment_receipts`, ni un saldo ni una confirmación financiera.
- Impide cruzar una dirección exclusiva histórica con el modo compartido, o
  reutilizar como exclusiva una dirección ya usada en modo compartido.
- Conserva la exclusividad global de recibos por método/TXID, para pagos y recargas.
- Añade un trigger que impide pasar un intento compartido a `paid`, aun si se
  intentase eludir el adaptador y presentar un recibo de simulación directamente.

El adaptador de conciliación devuelve pendiente para direcciones compartidas,
aunque haya un recibo válido. No se crean purchase_jobs, no se acredita Wallet y
no se ejecutan proveedores o entregas. Wallet y las asignaciones exclusivas
mantienen sus controles existentes. No hay una variable para saltarse la prueba
de atribución: habilitar lectura RPC o rellenar dirección/tasa no autoriza pagos.
`PAYMENT_VERIFICATION_MODE=disabled` sigue siendo la única modalidad del bot;
los recorridos financieros completos continúan restringidos al arnés temporal.

### Pruebas y archivos de esta tarea

Se añadieron 18 pruebas en `tests/test_bep20_shared.py`, sin cambiar las 1143
anteriores: dirección común para muchos clientes, simultaneidad, duplicados,
TXID ajeno, coincidencia única insuficiente, importes/red/token/recibo incorrectos,
confirmaciones, ingreso tardío, reinicio, recarga frente a compra directa,
recibo ya utilizado, bloqueo de aprobación por otro coordinador, configuración,
checkout/recarga DEMO, compatibilidad exclusiva y migración v16 a v17.
Hay **1161 métodos definidos**, según recuento estático; no es una ejecución.

Se intentaron las pruebas focalizadas y la suite completa. El ejecutable
Python313 sigue devolviendo «Acceso denegado» antes de cargar unittest:
**0 pruebas Python ejecutadas y 0 aprobadas en esta sesión**. No se declara
aprobada la suite actual. El control léxico auxiliar de ocho archivos Python
fue correcto y no equivale a compilar o ejecutar Python.

`node scripts/check_wallet_bep20_schema.cjs`: **39 controles SQLite en memoria,
39 correctos**, incluidos los 22 anteriores, preservación de filas al extender
v16, direcciones compartidas, inmutabilidad, protección de exclusivas, FK,
observaciones duplicadas, rechazo/rollback de una aprobación compartida y
comparación exacta de las tablas, índices y triggers contra el DDL canónico v17.
El programa no abre la base comercial.

Archivos: `.env.example`, `jv_supply/config.py`, `jv_supply/bep20.py`,
`jv_supply/bot.py`, `jv_supply/payment_ui.py`, `jv_supply/wallet_ui.py`,
`jv_supply/i18n.py`, `jv_supply/db/database.py`, `jv_supply/db/bep20_shared.sql`
(nuevo), `tests/test_bep20_shared.py` (nuevo),
`scripts/check_wallet_bep20_schema.cjs` y este documento.

No se editó `.env`, ninguna credencial, la base comercial, catálogo, proveedores,
precios/margen, stock, restock, ledger ni módulos de entrega. No hubo consultas
RPC reales, transferencias, compras ni reinicio del bot.

```powershell
.\.venv\Scripts\python.exe -m unittest tests.test_bep20_shared tests.test_bep20_config tests.test_wallet_bep20 -v
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
node scripts/check_wallet_bep20_schema.cjs
```
