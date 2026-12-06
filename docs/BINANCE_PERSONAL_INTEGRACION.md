# Integración personal de importes únicos — preparación técnica

Estado: **operaciones comerciales bloqueadas**. No se ha reiniciado el bot,
modificado `.env`, abierto la base de producción ni hecho consultas autenticadas
reales durante esta tarea. Se conserva el checkout DEMO aprobado y la alternativa
anterior, así como USDT BEP20, proveedores, margen y restock.

## Actualización de precisión — 2026-11-02

El propietario confirmó que la pantalla de envío de la aplicación oficial de
Binance permitió introducir y visualizar **1.000123 USDT**. Es evidencia de
**entrada de seis decimales en esa pantalla**. No se ejecutó la transferencia:
su conservación efectiva al completar el envío y recibir el dinero sigue sin
comprobar. La evidencia se registra como aportada por el propietario; el
diagnóstico no la presenta como una comprobación realizada por la API.

| Comprobación | Resultado actual |
| --- | --- |
| Escribir y visualizar seis decimales USDT | COMPROBADA en la pantalla observada |
| Conservarlos en una transferencia completada | NO COMPROBADA |
| Representarlos en el modelo del historial | Admitidos por el contrato API; análisis local Decimal exacto |
| Encontrarlos en el historial real de esta cuenta | Pendiente de ejecutar el diagnóstico actualizado |
| Atribuir el ingreso a comprador y pedido | PENDIENTE |

Se revisó `_amount`: construye `Decimal` directamente desde el texto admitido,
sin `float`, `quantize` ni redondeos. Conserva hasta los ocho decimales documentados,
incluidos ceros finales. El lector JSON utiliza `parse_float=Decimal`, pero la
validación del campo monetario exige texto, tal como documenta Binance. Valores
numéricos, mal formados o fuera del contrato se rechazan y se cuentan como
incompletos; nunca se truncan para forzar una coincidencia.

El diagnóstico existente `--precision` ahora separa:

- Máxima cantidad de decimales recibidos y máxima cantidad significativa.
- Conteo de ingresos USDT C2C/PAY con más de dos decimales significativos,
  exactamente seis y seis o más.
- Conteo de representaciones con seis a ocho decimales y distribución agregada
  por precisión. Los ceros de relleno no se interpretan como precisión efectiva.
- Parseo local exacto, historial vacío/incompleto/truncado y errores de lectura.
- Entrada comprobada, transferencia completada no comprobada y atribución al
  pedido pendiente, sin habilitar ninguna operación.

El análisis de dígitos no modifica el Decimal recibido ni depende de la precisión
del contexto decimal. Por ejemplo, un valor entero con ocho ceros fraccionarios
se cuenta como cero decimales significativos. El informe no imprime importes,
transactionId, nombres, UID, claves, fechas privadas ni el historial completo.

**Conservar exactamente el texto que devuelve Binance no prueba que Binance no
lo haya redondeado antes.** Para esa conclusión hace falta contrastar evidencia
auténtica del importe enviado y de la operación completada con la recepción
correspondiente. Ver seis decimales en un registro demostraría su presencia en
ese historial, no por sí sola qué importe se introdujo o quién pagó el pedido.

Comando de solo lectura, con las variables privadas ya disponibles en el entorno
del proceso, sin editar `.env` ni solicitar claves por el chat o la terminal:

```powershell
.\.venv\Scripts\python.exe -B scripts\check_binance_pay_history.py --run --precision --days 1 --verify-account
```

Hace una lectura de identidad y una del historial, sin SQLite, monitor, bucles,
pagos, transferencias ni proveedores. Sin `--run` no consulta nada. La ventana
puede ampliarse con `--days` hasta 90, respetando la única consulta por ejecución.
Una ausencia en esa ventana no significa ausencia en toda la cuenta.

Se revisaron sin modificar los controles existentes contra antigüedad,
redondeos, reutilización, concurrencia, ingresos ajenos, pagos tardíos y
ambigüedad. `PersonalAmountAuthorizationAdapter` sigue exigiendo atribución
independiente y finalidad, además de `send_precision_proven`; esta última **no**
se activa por la nueva evidencia de pantalla ni por las estadísticas. El informe
devuelve `can_confirm=False` y `can_enqueue=False`. Compras, créditos y entregas
reales continúan desactivados; el arnés de confirmación y entrega ya existente
se conserva sin cambios.

Validación de esta revisión: 13 pruebas nuevas en `tests/test_binance_precision.py`,
sin editar las 1088 anteriores aprobadas por el propietario: 1101 definidas. Se
intentaron las pruebas focalizadas, la suite completa y el diagnóstico real de
lectura. Python no pudo arrancar por acceso denegado al ejecutable del entorno
virtual, código 103: **0 pruebas Python y 0 consultas autenticadas ejecutadas**.
El control estático auxiliar de cadenas y delimitadores pasó; no equivale a
compilar ni ejecutar Python. No se afirma un resultado de precisión histórica
real todavía.

Archivos de esta revisión: `jv_supply/binance_personal.py`,
`scripts/check_binance_pay_history.py`, `tests/test_binance_precision.py` y este
documento. No se modificaron `.env`, credenciales, checkout, motores financieros,
esquema SQLite, saldos, datos comerciales ni el proceso del bot.

## Qué se conecta

`PersonalPayCheckoutCoordinator`, en `personal_reconciliation.py`, une los
componentes existentes sin crear otro sistema de pagos:

1. Checkout Telegram y cantidad/precio ya confirmados.
2. `PersonalAmountReservations` crea `payment_attempts`, `checkout_items`, reserva
   USDT y `payment_bindings` en un mismo `BEGIN IMMEDIATE`. La liquidación usa la
   cantidad exacta reservada, no el número ilustrativo de la vista previa.
3. `PersonalAmountMonitor` consulta una instantánea centralizada por cuenta,
   valida candidatos y persiste su huella, momento y tipo de evidencia receptora.
4. `PersonalAmountAuthorizationAdapter` requiere evidencia independiente de las
   garantías ausentes. Una coincidencia de importe no produce recibos.
5. El `PaymentReconciliation` existente guarda el recibo, marca pagado y crea el
   único `purchase_job` en la misma transacción.
6. Los coordinadores existentes de fulfillment y entrega privada registran la
   compra, entrega e historial. Bite Store conserva sus 13 formatos; Canboso
   conserva su parser independiente.

La conexión persistente completa exige inyección explícita de motor de simulación
autorizado, administrador, cotización USDT y transportes de prueba sobre SQLite
temporal. `BotHandlers.personal_checkout` se crea **desactivado**. No hay una
variable de entorno que habilite este circuito comercial real.

La vista de producción sigue siendo ilustrativa y en memoria. En el arnés de
integración se usa el mismo renderer y estructura visual, pero el identificador
y el importe proceden del intento y su reserva. La referencia Pay ID permanece
auxiliar; no se deduce una equivalencia Order ID/transactionId. La cancelación y
la lectura de estado de ese recorrido están conectadas al propietario persistente.

## Una sola máquina financiera y seis estados de lectura

La migración aditiva 15 añade la vista SQLite `personal_pay_state` y una tabla de
huellas de candidatos, no otra máquina de pagos. Las restricciones existentes de
`payment_attempts` y `payment_receipts` permanecen en vigor. La vista es de solo
lectura y proyecta:

| Estado solicitado | Fuente persistente |
| --- | --- |
| PENDING | Intento pendiente, incluida evidencia insuficiente o error transitorio |
| CHECKING | `payment_attempts.status = verifying` durante lectura o verificación |
| VERIFIED | Intento `paid` con recibo del mismo método |
| AMBIGUOUS | Intento pendiente y metadatos de múltiples ingresos, ID repetido o huella contradictoria |
| EXPIRED | Intento vencido |
| FAILED | Intento fallido o cancelado; `attempt_status` conserva la distinción |

No se puede escribir VERIFIED en esta vista. El estado pagado requiere el recibo
existente; en esta fase su origen permitido continúa siendo `simulation`. Por eso
VERIFIED en las pruebas **no significa un pago auténtico de Binance**. El renderer
lo indica como «Pago verificado en simulación». Las transiciones siguen dejando
auditoría en `payment_events`.

## Lectura, seguridad y exclusividad

Se reutiliza el cliente firmado y los dos endpoints oficiales permitidos: identidad
autenticada de cuenta y `GET /sapi/v1/pay/transactions`. No se utiliza Merchant ni
una red blockchain. Se consulta primero la identidad; una cuenta que no coincide
no permite leer candidatos para esta integración.

El monitor comparte el gate persistente anterior, con mínimo 300 segundos entre
consultas Pay, lease, backoff exponencial y `Retry-After`. Una consulta sirve a
todos los pendientes; el checkout individual no inicia otra. Un reinicio mantiene
el cooldown y los trabajos. Se conserva caché de resultados, sin almacenar el
historial completo. Respuestas incompletas o truncadas bloquean autorizaciones.

Para observar un ingreso se verifican ID canónico, signo positivo, tipo C2C/PAY,
USDT, igualdad Decimal, cuenta autenticada, campos receptores disponibles y ventana
temporal. Un receptor ausente puede usar contexto autenticado; un receptor
contradictorio no se sustituye. Nunca se fabrica un UID ni se equipara con Pay ID.
La unicidad persistente del importe y del transactionId impide asignarlos a otro
intento, incluidas recargas. Cancelar o vencer no recicla importes.

`personal_pay_candidate_evidence` conserva solo la huella de campos documentados,
transactionId, momento y clasificación de evidencia receptora. Es inmutable. La
huella es un control de integridad local, **no una firma de Binance**, prueba de
comprador ni estado definitivo. Si cambian campos de una operación observada,
queda AMBIGUOUS. Dos ingresos iguales o IDs repetidos también impiden confirmar.

Antes de autorizar se exige caché completa reciente, sin fallo y sin otra consulta
central en curso. Un error posterior de API no permite confirmar usando un
candidato anterior. La transacción financiera vuelve a comprobar huella, dueño,
reserva, condiciones y caché tras recibir la autorización, evitando carreras con
ambigüedades, cancelaciones y expiraciones.

El contrato interno `PersonalSettlementAuthorization` requiere vincular comprador,
pedido, transactionId, cuenta, USDT, importe y momento exactos con la huella del
candidato, más evidencia independiente de atribución, finalidad y precisión de
envío. **Estos no son campos nuevos atribuidos a la API de Binance.** No se
deserializan desde Telegram. Hoy solo un doble de prueba del arnés puede aportar
ese contrato; las marcas de una fila del historial no satisfacen sus garantías.

Sin esa fuente el resultado sigue PENDING y no hay trabajo de compra. El reintento
de un pago ya verificado no genera otro recibo ni pedido. Si el proceso cae entre
confirmación y compra, se recupera el `purchase_job` existente; compras o envíos
inciertos conservan los bloqueos previos y no se repiten a ciegas.

## Qué permite afirmar la documentación y qué no

La [API oficial de historial](https://developers.binance.com/en/docs/catalog/investment-and-services-pay/api/rest-api/~)
documenta importes de texto de hasta ocho decimales, signo de ingreso/salida,
identificador, fecha, moneda, tipo y participantes variables. Su peso por UID es
3000 y el límite es 100 registros. **Esto prueba representación del historial,
no la precisión del formulario de envío.**

La [guía oficial de envío entre usuarios](https://www.binance.com/en/support/faq/detail/b3fa3ae045b9429084203c3a4ff1362f)
explica introducir el importe y revisar la operación, pero no publica en esa guía
una garantía de conservación de seis decimales para USDT en una transferencia
completada. La evidencia de pantalla aportada por el propietario ya demuestra
entrada de seis decimales; la conservación tras completar el envío sigue
pendiente. El diagnóstico de lectura puede observar precisión histórica, pero
necesita contraste con evidencia auténtica del envío para probar su conservación.

La API personal tampoco documenta un vínculo único con comprador Telegram/pedido
ni un campo de estado definitivo por operación. Por ello, encontrar un ingreso
único exacto sigue sin demostrar su atribución comercial. Un comprador puede
redondear al importe reservado a otra persona; esa coincidencia no se transforma
en pago confirmado. No se ha demostrado la equivalencia de Order ID y transactionId.

Además, el [anuncio oficial de retirada de Pay ID](https://www.binance.com/en/support/announcement/detail/30b04a8d8c7b4d51a974c6ba094f2f92)
indica el fin de su soporte como destinatario desde enero de 2025 y conserva otros
identificadores. El botón «Pay ID» del checkout se mantiene como etiqueta de
referencia auxiliar; no certifica que ese antiguo identificador sirva para recibir.
Antes de activar transferencias habrá que validar el destinatario vigente y las
condiciones de uso aplicables a la cuenta y región, sin cambiar ahora la vista.

## Pruebas de integración — registro de la fase anterior

Se añadieron **28 pruebas** en `tests/test_personal_checkout_integration.py`.
Cubren checkout persistente y bind atómicos, lectura central, todos los controles
de autorización independiente, estados, ingresos ambiguos/incompletos, errores y
caché obsoleta, carreras durante verificación, duplicados entre compradores,
reinicio, cancelación, migración v14 y entregas simuladas de ambos proveedores.
Las 1060 pruebas anteriores se conservaron sin editar: **1088 definidas** en total.

Se intentaron las pruebas focalizadas y la suite completa. El Python del entorno
virtual no pudo arrancar por «Acceso denegado», código 103. **Ejecutadas aquí: 0**;
no se afirma que hayan pasado 1088 pruebas. Las 1060 anteriores aprobadas son el
resultado comunicado por el propietario antes de esta tarea.

Validaciones auxiliares ejecutadas: 23 controles nuevos de SQLite en memoria y
los validadores previos de importes (22), conciliación (19) y checkout (24), todos
correctos: **88 controles SQLite**. No sustituyen Python, asyncio o Telegram.
También se revisaron cadenas y delimitadores; eso no equivale a compilar Python.

```powershell
.\.venv\Scripts\python.exe -B -m unittest tests.test_personal_checkout_integration -v
.\.venv\Scripts\python.exe -B -m unittest discover -s tests -v
```

Archivos cambiados: `jv_supply/personal_reconciliation.py`, `personal_amounts.py`,
`binance_personal.py`, `payments.py`, `bot.py`, `payment_ui.py`, `i18n.py`,
`jv_supply/db/database.py`, `jv_supply/db/personal_pay_state.sql`,
`tests/test_personal_checkout_integration.py`, `scripts/Validate-PersonalCheckout.cjs`
y este documento. `purchase_conversation.py`, fulfillment y los adaptadores se
reutilizan sin cambios. No se ha aplicado la migración a producción.

## Bloqueos para activación

Faltan evidencia efectiva de precisión de la transferencia completada, cotización comercial autorizada,
atribución comprador/pedido, verificación de finalidad, condiciones operativas y
de uso, un transporte de autorización oficial suficiente y ejecución satisfactoria
de la suite. Las confirmaciones, acreditaciones, compras y entregas reales siguen
desactivadas. El siguiente paso sin dinero real es ejecutar las 1101 pruebas y el
diagnóstico de historial en la terminal funcional del propietario; no activar
ventas a partir del mero importe coincidente ni de la sola evidencia de entrada.
