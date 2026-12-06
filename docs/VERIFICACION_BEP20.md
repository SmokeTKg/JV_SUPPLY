# Verificación BEP20 y conciliación segura

Fecha: 3 de noviembre de 2026. Base comunicada por el propietario: 1,286 pruebas
aprobadas. Esta fase prepara y prueba con simulaciones; **no habilita dinero real**.

## 1. Arquitectura encontrada y reutilizada

Se revisaron Wallet/ledger, intentos, conciliación, configuración, pedidos, esquemas
SQLite, checkout, transporte RPC y pruebas financieras, además de las auditorías
financieras y del checkout existentes. No se abrió la base comercial ni se consultó
blockchain. La consulta de documentación oficial no incluyó cuentas ni RPC reales.

| Componente existente | Responsabilidad |
| --- | --- |
| `wallet.py` | Saldo USD derivado del ledger, operaciones/auditoría e idempotencia. |
| `payments.py` | Intentos, transiciones, caducidad, bindings y conciliación simulada autorizada. |
| `Bep20Transport.transaction` | Protocolo ya existente para obtener `ChainReceipt`, incluidos bloques y transferencias. |
| `bep20_rpc.py` | Transporte JSON-RPC de lectura y decodificación de logs. |
| `UsdtBep20Verifier` | Comprueba evidencia blockchain; devuelve un recibo de evidencia, no modifica saldos. |
| `Bep20Deposits` | Solicitud compra/recarga, referencias TXID, asignación de destino y observaciones compartidas. |
| SQLite v17 | Intentos, evidencias, créditos, ledger y trabajos de compra con restricciones y auditoría. |
| `purchase_jobs` / fulfillment | Preparación de compra y entrega exclusivamente simuladas y autorizadas. |

El selector público conserva **Wallet y USDT (BEP20)**, una fila por método. Las
recargas solo utilizan BEP20. Binance permanece retirado; no se implementó ni
reactivó su integración. Se conservaron sus registros y compatibilidad histórica.

Ya existe el transporte desacoplado: no se crea otro proveedor de pagos, protocolo,
base o máquina de estados. `SimulatedRpc` está únicamente en el archivo de pruebas:
reutiliza el parser real y sustituye el transporte por respuestas locales.

## 2. Defectos comprobados y cambios

1. **Logs sin vínculo comprobado con el recibo.** Se comprobaba contrato/topic,
   pero no identidad de transacción/bloque de cada log. Ahora se exige coincidencia
   de TXID, hash/número de bloque e índice de transacción, sin índices de log repetidos.
   Campos faltantes, logs retirados y padding ABI inválido no producen evidencia válida.
2. **Errores de estructura no normalizados.** Un `logIndex` ausente u otros campos
   incorrectos podían causar `KeyError`/errores de formato. Se convierten en códigos
   RPC internos sin exponer cuerpos. Se valida también el sobre JSON-RPC.
3. **Contradicciones tratadas como rechazo definitivo.** El verificador tipado
   podía fallar con atributos incompletos o clasificar un bloque contradictorio como
   fallo terminal. Ahora `BlockchainEvidenceUnavailable`, compatible con el manejo
   existente de `OSError`, conserva pendiente en conciliación. Red/token/destino/
   importe inválidos siguen sin aceptarse.
4. **Vencimiento durante la consulta exclusiva.** Podía llegarse a `bind` con un
   intento ya vencido y obtener una excepción al expirar dentro del binding.
   Se comprueba y persiste la expiración antes de asociar el recibo. Queda vencido,
   sin crédito, con TXID y motivo de revisión.
5. **Observación compartida tardía descartada en memoria.** Una respuesta válida
   iniciada dentro del plazo podía perder su registro de observación al vencer.
   Ahora se conserva en la tabla informativa existente con revisión explícita;
   nunca se transforma en un recibo financiero o pago.
6. **Diagnóstico poco preciso de intentos pendientes.** Se añaden notas fijas,
   persistentes y deduplicadas para cotización ausente, confirmaciones pendientes,
   RPC no disponible, red/token/destino/importes rechazados y referencias cerradas.
   La reserva de claims usa `BEGIN IMMEDIATE`, incluida la comprobación de su límite.

No se cambiaron esquemas, estados, migraciones ni registros comerciales.

## 3. Reglas de evidencia blockchain

El lector exige BNB Smart Chain, chain ID **56**, y la precisión esperada del
contrato permitido existente. La consulta de `decimals` queda anclada al bloque
del recibo, no al estado `latest` independiente.

Se mantiene la constante del activo ya utilizado en el proyecto:
`0x55d398326f99059ff775485246999027b3197955`, con escala 18 en este adaptador.
Esta fase no revalida ese contrato en vivo ni configura otros activos. Antes de
activar dinero se requiere verificar documental y operativamente la identidad
exacta del activo aceptado; el símbolo USDT o el nombre BEP20 no bastan.

La evidencia exige recibo exitoso, hash correcto, bloque canónico coherente,
confirmaciones suficientes, finalización y tiempo de inclusión dentro del plazo.
Se valida que el bloque no sea posterior a la cabecera ni la finalización superior
a ella. Los importes son enteros del token; no se convierten a float.

Solo se consideran logs `Transfer` del contrato permitido con destino autorizado.
Una transferencia nativa BNB sin ese evento no constituye USDT. No se confunde
el `to` exterior de una transacción/router con el destinatario del token del log.

Se conserva la política estricta de **importe exacto**, sin tolerancia añadida:
insuficientes se rechazan y excedentes tampoco se atribuyen automáticamente.
Múltiples transferencias al destino quedan sin confirmar, sin sumar logs ambiguos.
La validez blockchain de una transferencia no demuestra su propiedad comercial.

Fuentes oficiales consultadas: el [estándar ERC-20](https://eips.ethereum.org/EIPS/eip-20)
define el evento `Transfer`; la [especificación JSON-RPC](https://ethereum.org/developers/docs/apis/json-rpc/#eth_gettransactionreceipt)
describe recibos y la identidad de sus logs. [BNB Chain](https://docs.bnbchain.org/bnb-smart-chain/developers/json_rpc/json-rpc-endpoint/)
documenta chain ID 56 y sus APIs compatibles. Estas fuentes explican el protocolo,
no acreditan que un RPC concreto sea honesto ni identifican al comprador.

## 4. Dirección compartida y atribución

El código admite `BEP20_RECEIVE_ADDRESS` compartida y conserva el mecanismo
histórico exclusivo. En modo compartido cada solicitud guarda una copia del
destino, pero esa dirección es la misma para diferentes clientes y finalidades.
No se leyó ni cambió el valor privado configurado durante esta tarea.

Un usuario puede presentar el TXID de otra persona. Tampoco basta con coincidir
en cantidad o tiempo. Las pruebas muestran dos propietarios reclamando un mismo
ingreso: ambos permanecen pendientes y la evidencia se conserva como observación.
Las mismas reglas se aplican a `topup` y `checkout`.

La protección existente `bep20_shared_no_automatic_paid` continúa impidiendo pagar
automáticamente un intento compartido incluso si se intenta eludir el adaptador.
Un claim no es una reserva de propiedad. Las observaciones múltiples no habilitan
créditos y no compiten por adjudicar el dinero al primero que envíe el TXID.

Opciones a evaluar en otra fase, sin implementarlas ni generar claves ahora:

- Destinos exclusivos gestionados fuera del bot, con control demostrado y registro
  persistente que impida reciclarlos indebidamente.
- Un mecanismo autenticado de vinculación del pagador al pedido y a la transferencia.
  Una dirección emisora requeriría prueba de control y reglas para wallets custodias,
  routers o exchanges; copiar `from` no resuelve esa propiedad.
- Un protocolo verificable de referencia de pedido onchain, con revisión operativa
  y de seguridad. No se presupone soporte del token o del checkout actual.

Los importes únicos por sí solos no sustituyen estas garantías. La atribución
compartida permanece como **bloqueo de activación**, no como problema resuelto.

## 5. Estados y motivos persistentes

No se añaden estados financieros. Se reutilizan `pending`, `verifying`, `paid`,
`expired`, `failed`, `cancelled` y los eventos existentes.

| Situación | Resultado en el recorrido BEP20 |
| --- | --- |
| Sin recibo / pocas confirmaciones | Pendiente; `bep20_confirmation_pending`. |
| RPC incompleto, contradictorio o caído | Pendiente; `bep20_verification_unavailable`. |
| Cotización inexistente | Pendiente y sin RPC; `bep20_quote_unavailable`. |
| Red incorrecta / ejecución fallida | No se asocia; `bep20_wrong_network` / `bep20_execution_failed`. |
| Token / destino incorrectos | No se asocia; `bep20_wrong_token` / `bep20_wrong_recipient`. |
| Importe insuficiente / diferente | No se asocia; `bep20_insufficient_amount` / `bep20_amount_mismatch`. |
| Inclusión fuera del plazo | No se asocia; `bep20_outside_payment_window`. |
| Ingreso compartido sin atribución | Pendiente; observación y motivos compartidos existentes. |
| TXID ya confirmado para otro intento | Sin nuevo pago; duplicado/revisión, nunca segundo crédito. |
| Intento vencido/cancelado con claim anterior | Terminal conservado; `bep20_closed_reference_review`. |
| Respuesta válida exclusiva llegada tras cierre | Terminal conservado; `bep20_late_requires_review`. |
| Respuesta compartida válida llegada tras cierre | Observación informativa; `shared_late_requires_review`. |

El coordinador genérico de simulación puede clasificar evidencia concluyentemente
inválida como `failed`. Las contradicciones de origen se mantienen pendientes.
El prechequeo BEP20, antes de congelar una referencia, conserva pendiente un TXID
inválido para no inutilizar la solicitud por una referencia equivocada.

Las notas usan códigos cerrados, no texto del cliente ni respuestas del RPC.
Se insertan transaccionalmente una sola vez por intento/motivo. No generan mensajes
Telegram ni reintentos automáticos infinitos.

## 6. Duplicados, concurrencia y SQLite

Se reutilizan las unicidades de intents/idempotency, bindings, claims, recibos
`(method, transaction_key)`, créditos por solicitud y los vínculos de pedidos/jobs.
La unicidad de recibos BEP20 se aplica entre usuarios, recargas y compras directas.

Los checks y escrituras de dinero siguen en la transacción del motor existente.
El verificador puro no escribe dinero. Si falla antes del commit, se revierte el
recibo/crédito; si la respuesta se pierde después, se recupera el resultado por
identidad persistente. Las pruebas financieras anteriores conservan esa cobertura.
No se inserta un segundo pedido ni se repite una compra incierta.

`bep20_shared_observations` almacena únicamente evidencia informativa/digest y
referencia. No se utiliza como ledger ni como tabla alternativa de pagos usados.
No hay migraciones nuevas ni necesidad de inicializar una base de producción.

## 7. Plazo real del código inspeccionado

**La implementación BEP20 actual no garantiza quince minutos.**

- `PurchaseConversations.SESSION_TTL` es 600 segundos desde abrir la ficha.
- Al seleccionar BEP20, el handler limita el intento al tiempo restante de esa
  conversación, con máximo 600 segundos. El intento fija su creación/vencimiento.
- Las recargas crean por defecto un intento de 600 segundos. La selección de una
  recarga anterior conserva su deadline y usa idempotencia.
- Reconsultar un intento o repetir su clave no reinicia el contador. Una consulta
  nueva explícita del producto es otra interacción, no la reapertura del mismo pago.
- Los 900 segundos encontrados pertenecen al código Binance histórico, no al
  checkout BEP20 público.

No se cambió el plazo ni la presentación aprobada para ocultar esta discrepancia.
Si el despliegue observado anuncia quince minutos, debe compararse su versión con
este código y acordar una política consistente antes de activar dinero real.

## 8. Pagos tardíos, cancelaciones y cotizaciones

Política conservadora actual: no hay confirmación automática después del vencimiento,
aunque la inclusión del bloque fuera anterior. Si antes del cierre se guardó el
TXID, queda persistido para revisión. Los intentos cerrados no vuelven a consultarse
automáticamente por `recover_pending`, evitando barridos de todo el historial.

Si una consulta iniciada dentro del plazo devuelve evidencia después del cierre,
se conserva el claim. En modo compartido también se conserva la observación válida
en la tabla existente. Ningún caso reabre el intento ni acredita. Un depósito nuevo
presentado solo después del cierre requiere investigación explícita futura; no se
presupone que desaparezca del blockchain ni se promete detección global de ingresos.

Una cancelación tampoco elimina claims ni habilita confirmaciones tardías. Si
ocurre durante la consulta, el resultado queda en revisión y no modifica saldo.

**Vigencia de cotización:** actualmente se congela el importe asignado, pero no hay
un servicio real ni un timestamp persistido independiente de caducidad de cotización.
Las pruebas de vencimiento del importe simulado usan la cota del propio intento;
no demuestran una política de cotización independiente. Para dinero real faltan
origen autenticado, emisión/vencimiento propios, comisiones y reglas de cambios.
No se presenta esta limitación como resuelta ni se convierte USD a USDT implícitamente.

## 9. Checkout conservado y diferencias observadas

No se cambian `bot.py`, `payment_ui.py`, `bep20_qr.py`, `catalog_delivery.py`, imagen,
dirección, estilos, distribución ni navegación. Wallet continúa visible y en DEMO.

El código público inspeccionado conserva la dirección HTML `<code>` y los controles
Consultar pedido / Cancelar pago en la vista compartida; no contiene en esa vista
los cuatro botones Submit TXID / Copy Address / Copy Amount / Cancel descritos en
el contexto. No se agregaron botones para hacer coincidir esa descripción.
No se encontraron instrucciones Solana en el checkout BEP20.

## 10. Requisitos para un futuro RPC real

El transporte continúa sin configurar en esta fase. La construcción explícita desde
Settings y su interruptor de lectura no autorizan conciliación, saldo o compras.
No se usaron claves, servicios externos ni endpoints reales durante las pruebas.

Antes de habilitar un proveedor se requiere validar chain/activo, TLS, respuestas,
disponibilidad, finalización BSC, consistencia de cabeceras y política ante reorgs;
evaluar fuentes independientes o infraestructura propia según el modelo de confianza.
La consistencia estructural de un único RPC no constituye prueba criptográfica de
su honestidad ni resuelve la atribución al comprador.

El lector tiene timeout, tamaño acotado y métodos de lectura permitidos. Los errores
HTTP, incluidos 429, no producen confirmación. Para operación continua aún deben
definirse límites del proveedor, Retry-After/backoff y una estrategia centralizada
de consulta/recuperación. Esta fase no instala un monitor financiero ni polling real.

## 11. Operaciones y requisitos pendientes

Siguen desactivados créditos/débitos comerciales, compras a proveedores, entregas,
cobros y conciliación comercial. Wallet público conserva el motor de débito sin
inyectar. Los coordinadores exigen simulación explícita, autorización y SQLite
temporal; `source='simulation'` no equivale a un ingreso comercial confirmado.

Pendientes críticos: atribución inequívoca compartida, prueba de control del destino,
identidad/documentación del activo, cotización real con vigencia, política de plazo
consistente, RPC operativo validado, revisión de pagos tardíos y autorización explícita
separada de compras/entregas. No basta con cambiar un flag de entorno.

## 12. Archivos y pruebas

Archivos modificados:

- `jv_supply/bep20_rpc.py`: validación de recibo/logs, bloque, precisión y errores RPC.
- `jv_supply/payment_verification.py`: evidencia tipada coherente y clasificación segura.
- `jv_supply/bep20.py`: auditoría, reserva transaccional y resultados tardíos.
- `tests/test_bep20_verification.py`: **23 pruebas nuevas**.
- `tests/test_wallet_bep20.py`: fixture RPC válido con identidad completa del log.
- `tests/test_payment_reconciliation.py`: contradicciones/ambigüedad permanecen pendientes,
  manteniendo las comprobaciones de ausencia de recibos.
- `docs/VERIFICACION_BEP20.md`: este documento.

Las 23 nuevas pruebas incluyen nueve del parser/RPC, diez de depósitos y cuatro
de dirección compartida. Cubren transferencia válida, BNB nativo, red/token/destino,
ejecución, confirmaciones, precisión, importe insuficiente, TXID ajeno/reutilizado,
ambigüedad, vigencia del importe simulado, cierre durante consulta, confirmaciones
posteriores, RPC incompleto/caído, reinicio, concurrencia, replay, fallo SQLite,
separación de finalidades y ausencia de finanzas reales.

Se conservan los **1,286 tests anteriores**, sin omitir ni eliminar. Se actualizan
dos expectativas BEP20 por una razón explícita: un bloque contradictorio o logs
ambiguos no prueban un fallo definitivo del pago; deben conservar pendiente y nunca
crear recibos. El fixture RPC anterior se completa con los campos oficiales ahora
exigidos; no se relajan validaciones para aceptar una respuesta incompleta.

Resultado real en Codex: **1,309 métodos de prueba definidos**, contados estáticamente.
El intérprete de `.venv` devolvió **Acceso denegado** antes de cargar las pruebas:
**0 pruebas Python ejecutadas**. No se insistió ni se intentó la suite completa.
Pasaron **39/39 comprobaciones SQLite en memoria** existentes y el control léxico
de seis archivos Python. Ninguno sustituye la ejecución de unittest.

## 13. Validación en PowerShell

Desde la raíz del proyecto, usando mocks y SQLite temporal exclusivamente:

```powershell
& .\.venv\Scripts\python.exe -m unittest tests.test_bep20_verification tests.test_wallet_bep20 tests.test_bep20_shared tests.test_payment_reconciliation tests.test_financial_audit tests.test_bep20_config -v
& .\scripts\Validar-JVSupply.ps1
```

No ejecutar diagnósticos financieros reales como parte de esta validación, cambiar
`.env` ni reiniciar el bot. La instancia encendida conserva el código que ya cargó;
no se ha observado este cambio enviando mensajes o transacciones reales.
