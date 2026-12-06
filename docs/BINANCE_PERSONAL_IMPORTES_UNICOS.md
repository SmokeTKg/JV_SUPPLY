# Binance Pay personal: importes únicos, sin activación comercial

## Vista previa visual seleccionada por defecto

La tarjeta anterior aparecía porque `BINANCE_UNIQUE_AMOUNT_ENABLED` estaba
apagado y la variante de reservas exigía una cotización explícita. No se ha
activado esa ruta ni se ha inventado una cotización para superar su requisito.

`Settings.load()` selecciona ahora una **vista previa exclusivamente visual**
sin añadir variables a `.env`: `binance_checkout_preview=True`. `Settings()`
conserva la alternativa interna anterior; el selector
`BINANCE_CHECKOUT_PREVIEW=false` también permite elegirla explícitamente desde
un entorno de prueba, sin cambiar el código del checkout antiguo.

La vista reutiliza el renderizador del checkout nuevo y presenta:

```text
💳 BINANCE PAY CHECKOUT
Pedido: #DEMO-<referencia de la conversación>
<Nombre completo del producto>
Precio base: 19.82 USD

Importe ilustrativo (DEMO):
19.820001 USDT

⚠️ DEMO — No envíes dinero
Ejemplo sintético. No es una cotización ni una obligación de pago.
Puedes copiar el importe o probar Pay ID con una referencia ficticia.
Demostración pendiente.
Vencimiento ilustrativo: 15 minutos.
```

El ejemplo usa dos unidades de 9.91 USD. El número USDT es deliberadamente
sintético: se construye una muestra numérica a partir del total USD y un contador
de micro-unidades, **sin tipo de cambio**. No es una deuda, un cobro, una reserva
persistente ni una garantía de unicidad comercial. Las muestras viven solo en
la conversación y se descartan al caducar o reiniciar; las reservas SQLite de la
fase anterior siguen independientes e intactas.

Los botones son `Pay ID`, `Copy Amount` y `Cancel Payment`, en filas separadas.
Copiar usa la función nativa ya disponible, con alternativa compatible. Pay ID
solicita una referencia ficticia: solo conserva un booleano en memoria, sin
guardar ni reflejar el identificador escrito. Cancelar cierra la demostración.
La interacción caduca a los 15 minutos y mantiene las protecciones privadas de
usuario, chat, mensaje y callbacks de la conversación existente.

Esta vista **no crea payment_attempts, claims, bindings ni reservas**, no consulta
Binance y no programa monitores o recordatorios. Mientras está seleccionada,
inhibe los verificadores y el monitor personal aunque sus opciones anteriores
sean true. No muestra destinatario, titular ni instrucciones para transferir.
No modifica el checkout USDT ni los motores de conciliación, compras y entrega.

No se ha modificado `.env`, ningún dato de producción ni el proceso encendido.
Los cambios de código se aplicarán cuando el propietario haga su próxima carga
normal del bot; no hay recarga automática ni se ha detenido o reiniciado aquí.

Se añadieron 17 pruebas de vista previa, carga predeterminada, alternativa antigua,
ejemplo 19.82 USD, HTML, botones, aislamiento, caducidad, cancelación y ausencia de
escrituras financieras/consultas/monitores. Las 1043 pruebas anteriores permanecen
sin cambios: 1060 pruebas definidas. La prueba focalizada y la suite completa
se intentaron en esta sesión; Python no pudo arrancar por acceso denegado al
ejecutable del entorno virtual. Pruebas Python ejecutadas aquí: **0**. El control
auxiliar de cadenas y delimitadores pasó; no sustituye compilar o ejecutar Python.

Archivos de esta revisión: `jv_supply/config.py`, `jv_supply/personal_amounts.py`,
`jv_supply/purchase_conversation.py`, `jv_supply/payment_ui.py`, `jv_supply/bot.py`,
`jv_supply/i18n.py`, `tests/test_binance_checkout_preview.py` y este documento.

## Base de reservas de la fase anterior

Esta fase amplía `payment_attempts` y su motor existente. No utiliza Merchant,
blockchain, otro libro de saldo ni otra base. No se ha reiniciado el bot ni se ha
ejecutado la migración sobre datos reales. El checkout anterior y USDT BEP20
conservan su comportamiento cuando la opción nueva está desactivada.

## Estado y evidencia oficial

La [referencia oficial Get Pay Trade History](https://developers.binance.com/en/docs/catalog/investment-and-services-pay/api/rest-api/~)
documenta `amount` como texto con hasta ocho decimales, positivo para ingresos y
negativo para gastos; `currency`, `transactionId`, `transactionTime`, `orderType`
y participantes variables. Para recepción C2C/PAY contempla `receiverInfo.binanceId`
(UID); `accountId` es Pay ID, no UID. Peso por UID: 3000; límite de respuesta: 100.
Esto demuestra capacidad de representación del historial, **no** que todos los
formularios de envío USDT conserven seis decimales ni un estado definitivo por
transferencia. Tampoco vincula el pagador con una identidad Telegram o pedido.

No se ha consultado Binance realmente durante esta implementación. Hay un
diagnóstico adicional de solo lectura que resume cantidad de ingresos USDT y
máxima precisión significativa observada, sin imprimir importes, IDs, nombres o
historial. Los ceros de relleno no cuentan como precisión observada. Un historial
vacío no demuestra nada sobre la precisión; observar seis decimales tampoco
demuestra que un envío concreto no fue redondeado.

Con las credenciales ya cargadas en el entorno privado del proceso (no se piden
por terminal ni se modifica `.env`):

```powershell
.\.venv\Scripts\python.exe -B scripts\check_binance_pay_history.py --run --precision --days 1 --verify-account
```

Hace una lectura de identidad y una de historial; sin bucles, SQLite, movimientos,
compras ni monitores. No inicia el bot. Sin `--run` no consulta nada.

## Reserva exacta y persistente

`PersonalAmountReservations` recibe una **cotización USDT del servidor**, separada
del precio USD del catálogo. No supone USD=USDT. El precio, margen y cantidad de
`checkout_items` permanecen congelados e intactos.

- `Decimal` y contexto local suficiente: se redondea siempre hacia arriba al paso
  elegido, de uno a seis decimales. El importe nunca queda por debajo de la
  cotización base USDT; no se comparan monedas diferentes sin conversión explícita.
- SQLite guarda micro-USDT enteros; todas las precisiones comparten el mismo
  espacio numérico. `8.00` y `8.000000` son el mismo importe.
- `BEGIN IMMEDIATE` crea intento Binance de 900 segundos, producto congelado y
  reserva en una única transacción. Una reserva fallida revierte los tres.
- `UNIQUE(account_scope,amount_micros)` evita asignaciones concurrentes. El scope
  es un hash del UID, compatible con el gate anterior. Por defecto se permite
  añadir hasta 0.01 USDT a la cotización base, sin tocar el margen global.
- Los importes **no se reciclan nunca** en esta fase. Cancelaciones, vencimientos
  y reinicios mantienen la reserva. Si se agota el rango, se rechaza el intento;
  no se reutiliza ni se aumenta el recargo sin autorización del servidor.
- La migración aditiva 14 añade metadatos, restricciones y caché; no reescribe
  pagos, saldos, pedidos, productos o proveedores. Se aplica en una futura
  inicialización autorizada, no al bot que ya está funcionando.

## Checkout y controles de demostración

La nueva variante muestra una sola tarjeta, HTML escapado:

```text
💳 BINANCE PAY CHECKOUT
Pedido: #<identificador completo del intento>
<Nombre original>

Importe exacto:
8.080001 USDT

⚠️ DEMO — No envíes dinero
Importe de prueba; cotización no habilitada para cobros.
Puedes copiar el importe o probar Pay ID con una referencia ficticia.
Pago pendiente de confirmación.
El pedido vence en 15 minutos.
```

El importe del ejemplo es sintético. Botones en filas independientes: `Pay ID`,
`Copiar importe`, `Cancelar pago`. La biblioteca instalada incluye
`CopyTextButton`; la copia contiene solo el número exacto. Si no está disponible,
el callback muestra el importe sin fingir copiarlo. Los estilos verde y rojo
usan la detección de soporte existente. El destinatario, titular e instrucciones
de transferencia permanecen omitidos porque **no hay cobros habilitados**. No se
ha añadido un interruptor que permita convertir esta tarjeta en un cobro real.

Pay ID conserva el registro existente, pero es auxiliar. Introducirlo no dispara
otra lectura por pedido, no relaciona Order ID con transactionId y no acredita ni
confirma. Se mantiene el aislamiento privado usuario/chat/mensaje y se amplía a
15 minutos únicamente la interacción de este checkout Binance.

La variante se prepara con configuración explícita, apagada por defecto:

- `BINANCE_UNIQUE_AMOUNT_ENABLED`: interfaz y mantenimiento local de prueba.
- `BINANCE_UNIQUE_PRECISION`: 1..6, por defecto 6.
- `BINANCE_DEMO_USDT_PER_USD`: cotización de **simulación** explícita y obligatoria
  para mostrar la variante; no representa una cotización comercial verificada.
- `BINANCE_PERSONAL_READ_ENABLED`: lectura oficial, separada de operaciones reales.
- `BINANCE_UNIQUE_REMINDERS_ENABLED`: aviso privado de prueba, también apagado.

No se han añadido ni cambiado estos valores en `.env`. Para revisar la interfaz
se deben usar un token de prueba y una base temporal; nunca ejecutar otra
instancia con el token de producción. Las credenciales personales mantienen los
nombres y tratamiento privados de la fase anterior.

## Monitor centralizado y atribución

`PersonalAmountMonitor` toma una sola instantánea para todos los importes del UID.
Verifica primero la identidad autenticada con el cliente existente y después
lee una ventana de un día de Pay. Comparte el gate SQLite del conciliador
anterior: mínimo 300 segundos entre lecturas, sin una consulta por comprador.
La vuelta de 30 segundos hace mantenimiento local; **no** implica polling Pay
cada 30 segundos. Persisten cooldown, lease, resumen de resultados y número de
fallos; los errores aplican backoff exponencial hasta una hora y respetan
`Retry-After`, incluso si exige más tiempo. No se registra el historial completo.

Requisitos para observar un candidato:

1. Historial autenticado y UID comprobado en el mismo cliente, completo y no
   truncado; IDs repetidos bloquean el lote.
2. Importe positivo, moneda exactamente USDT y tipo C2C/PAY.
3. Igualdad Decimal con el importe reservado y ventana temporal del intento.
4. Receptor explícito coincidente, cuando viene documentado; si falta el campo,
   contexto de historial e identidad autenticados. Un UID contradictorio,
   ilegible o un pagador que sea la cuenta receptora bloquean el candidato.
5. Un solo registro para el importe y transacción sin recibo o reserva previa
   en otro intento. No hay selección por proximidad de hora o precio.

Se reserva el `transactionId` canónico en los metadatos de ese intento, de forma
atómica e inmutable, **sin emitir `VerifiedReceipt`**. La razón sigue siendo
`buyer_attribution_not_proven`. `can_confirm` y `can_enqueue` son siempre falsos.
Una coincidencia de importe no identifica al comprador: por ejemplo, alguien
puede redondear 8.000001 a 8 y coincidir con el importe de otro pedido. El sistema
solo observa el candidato y no confirma ninguno por ese motivo.

Se inspeccionan también reservas cerradas durante un día para marcar ingresos
tardíos como `late_income_requires_review`, sin reabrir el pedido. Ingresos aún
más antiguos necesitan revisión histórica; el importe sigue sin reciclarse. Una
respuesta de 100 registros se considera potencialmente incompleta: se bloquea
la atribución y no se salta esta protección para obtener coincidencias.

## Vencimiento, recordatorio y entrega

El mantenimiento vence el intento a los 900 segundos. Puede reclamar un único
recordatorio a partir del minuto 10 si el intento sigue pendiente y no hay un
ingreso observado. El envío queda reclamado persistentemente **antes** de
Telegram. Tras un error incierto o caída no se reenvía a ciegas; puede requerir
revisión para evitar duplicados. El emisor comprueba usuario y estado otra vez.
No se han enviado avisos reales en esta tarea.

Los recibos existentes mantienen `UNIQUE(method,transaction_key)` para compras
y recargas. Nuevos triggers impiden usar en otro intento una transacción ya
observada/reservada y protegen también el sentido inverso. El motor financiero
existente valida que las condiciones coincidan con el importe USDT reservado y
su cuenta. Solo una fuente explícitamente autorizada de **simulación** puede
crear el recibo, marcar pagado y generar el único `purchase_job` en la misma
transacción. Se conserva el recorrido de compra, entrega privada e historial,
los 13 formatos Bite Store y Canboso independiente; no hay adaptadores reales
activados ni reintentos ciegos de compras inciertas.

## Pruebas y bloqueo de activación

Se conservaron los archivos de las 998 pruebas anteriores y se añadieron 45
pruebas de reservas, precisión, concurrencia, tiempos, duplicados, migración,
monitor/caché/backoff/reinicio, recordatorios, Telegram y entrega simulada.
Total definido estáticamente: 1043; no es un resultado de ejecución.

En esta sesión Python no pudo arrancar: el lanzador `.venv` devolvió acceso
denegado a Python 3.13 (código 103), antes de ejecutar pruebas focalizadas o la
suite completa. **Pruebas Python ejecutadas: 0.** No se afirma que las 1043 pasen.

Validación auxiliar real: `node scripts/Validate-PersonalAmounts.cjs` ejecutó 22
controles SQLite en memoria; los validadores previos de conciliación y checkout
ejecutaron 19 y 24, respectivamente. Los 65 pasaron. Son controles de DDL y
restricciones, no sustituyen la ejecución de Python/Telegram/asyncio. También se
comprobaron cadenas y delimitadores; eso tampoco equivale a compilar Python.

Para ejecutar desde una terminal donde Python funcione:

```powershell
.\.venv\Scripts\python.exe -B -m unittest tests.test_personal_amounts -v
.\.venv\Scripts\python.exe -B -m unittest discover -s tests -v
```

**No se puede activar la venta automática con la evidencia actual.** Faltan:
prueba de conservación de precisión del envío; cotización USDT comercial
autorizada; atribución fiable comprador/pedido; garantía suficiente del estado
de la operación; validación de condiciones de uso de Binance y pruebas completas
en un entorno ejecutable. Una mera coincidencia de microimporte nunca levantará
esos bloqueos. No se ha activado cobro, crédito, compra externa ni entrega real.

Archivos: `jv_supply/personal_amounts.py`, `jv_supply/binance_personal.py`,
`jv_supply/payments.py`, `jv_supply/payment_ui.py`, `jv_supply/bot.py`,
`jv_supply/config.py`, `jv_supply/i18n.py`, `jv_supply/db/database.py`,
`jv_supply/db/personal_pay_amounts.sql`, `scripts/check_binance_pay_history.py`,
`scripts/Validate-PersonalAmounts.cjs`, `tests/test_personal_amounts.py` y este
documento. Se reutiliza `personal_reconciliation.py` sin reescribirlo.
