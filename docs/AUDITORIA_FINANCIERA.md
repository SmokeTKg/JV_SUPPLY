# Auditoría financiera de JV Supply

> Interfaz vigente: [Wallet y USDT (BEP20), en DEMO](PAGOS_USDT_BEP20.md).
> La instrucción posterior de método único fue rectificada. Se conserva el selector
> de dos métodos; Binance permanece retirado y sus registros históricos se mantienen.

Fecha: 3 de noviembre de 2026. Base comunicada por el propietario: 1,271 pruebas aprobadas.

**Resultado: arquitectura existente reutilizada; operaciones comerciales reales bloqueadas.**
Se encontró y corrigió un defecto de coherencia al cerrar recargas. No se habilitaron
cobros, abonos, débitos comerciales, compras ni entregas. Esta revisión no certifica
una integración financiera real ni la contabilidad de la base comercial.

## Alcance y evidencia

Se inspeccionaron Wallet, pagos, adaptadores, solicitudes BEP20, RPC, interfaces,
pedidos, fulfillment y las restricciones/migraciones SQLite. No se abrió la base
comercial, no se leyó el historial financiero real y no se llamó a ninguna API de
cuenta, blockchain, proveedor o Telegram. La consulta documental de sitios oficiales
no incluyó credenciales ni datos de clientes.

Se conservaron `.env`, credenciales, QR original y encuadre, dirección configurada,
Mi Cuenta, catálogo, precios, margen, proveedores, inventario y notificaciones.
No se ejecutó `Database.initialize()` contra la base comercial ni se cambió el esquema.

## Componentes existentes

| Componente | Implementación y garantías actuales |
| --- | --- |
| Wallet | `wallet.py`: USD; `wallets` contiene metadatos, no un saldo mutable independiente. El saldo procede de `wallet_movements`. |
| Ledger | Importes decimales textuales históricos; nuevos movimientos respaldados por operaciones con centavos enteros. `wallet_operations`, `wallet_audit` y vínculos inmutables. |
| Intentos | `payments.py`: un único `payment_attempts` para compra/recarga y los tres métodos históricos admitidos por el esquema. |
| Evidencia | `payment_bindings`, `payment_receipts`, `payment_credits` y `payment_events`. Una referencia del usuario no equivale a un recibo verificado. |
| Compra congelada | `checkout_items` conserva proveedor, ID original, nombre, cantidad, precios y moneda del intento. |
| Pedidos | `orders`, `order_details`, `checkout_fulfillments` y repositorio con historial privado por propietario. |
| Trabajo persistente | `purchase_jobs`: autorización única, reserva de compra y estados de entrega. Se crea para checkout verificado con producto congelado. |
| Ejecución | `fulfillment.py`: coordinadores de compra y entrega apagados por defecto; interfaces de adaptadores y emisor privado. Conserva Canboso y los 13 formatos Bite Store. |
| BEP20 | `bep20.py`, `bep20_rpc.py`, `payment_verification.py`: solicitudes, claims de TXID, observaciones compartidas y validación del recibo blockchain. |
| Binance histórico | `binance_personal.py`, `personal_reconciliation.py`, `personal_amounts.py`; se conservan registros, reservas, diagnóstico de lectura y vistas DEMO. |
| Presentación | `payment_ui.py`, `wallet_ui.py`, `bep20_qr.py`, handlers y conversaciones existentes. |

### Dinero y trazabilidad

- `Money` exige `Decimal` finito, moneda admitida y límites de magnitud/precisión.
  El redondeo comercial usa la precisión de cada moneda. No convierte USD a USDT.
- Wallet admite cantidades positivas de hasta dos decimales y las transforma en
  centavos enteros. Los movimientos conservan su representación textual exacta.
  La suma, comparación y escritura utilizan contextos Decimal locales.
- USDT BEP20 utiliza enteros de unidades del token y escala 18 en el adaptador
  existente. La precisión de este token no se toma de la de otras redes.
- Los `float` presentes en tiempos, intervalos o timeouts no calculan saldos.
- El registro de un usuario crea metadatos de Wallet, sin movimiento ni crédito.
  Mi Cuenta muestra el saldo real consultado a Wallet; ausencia de USD se presenta
  como `0.00 USD`, sin insertarlo en el ledger.
- Las monedas históricas ajenas a USD se conservan y no se convierten.

Las operaciones nuevas tienen UUID, clave de idempotencia por usuario, actor y
auditoría. Reutilizar una clave con datos diferentes genera conflicto. Movimiento,
operación y auditoría comparten `BEGIN IMMEDIATE`; el saldo se comprueba dentro
de la misma transacción. Los débitos internos no permiten saldo negativo.

El ledger histórico sin vínculo moderno sigue siendo dato de mantenimiento
privilegiado: no se declara que todo SQL arbitrario esté impedido por la aplicación.
Las restricciones de inmutabilidad protegen los movimientos vinculados nuevos.
No se corrigieron ni reescribieron importes históricos.

### Estados y referencias

| Entidad | Estados y reglas |
| --- | --- |
| Intento | `pending → verifying/expired/cancelled`; `verifying → pending/paid/failed/expired/cancelled`. Los terminales no se reabren. |
| Recarga base | `pending → cancelled/rejected`. La acreditación simulada se vincula mediante `payment_credits`, no cambiando esa solicitud a un estado confirmado ficticio. La interfaz consulta también el intento. |
| Pedido | Esquema general: `draft`, `pending`, `processing`, `completed`, `failed`, `cancelled`. El checkout simulado crea el pedido en `processing` solo tras recibo y trabajo autorizado. |
| Trabajo | `queued → claimed → completed/review`. Un trabajo reclamado no vuelve a comprarse ciegamente tras reiniciar. |
| Entrega | `blocked → ready → sending → sent/review`. Una entrega incierta o interrumpida no se reenvía automáticamente. |

Los intentos y operaciones usan UUID hexadecimales; pedidos tienen ID entero y
clave única `checkout:<attempt_id>`. Producto y propietario quedan ligados por
claves foráneas y validaciones. La recepción de un ID/TXID no crea un pedido pagado.

La vigencia ordinaria del intento es de 600 segundos como máximo; el checkout
histórico Binance admite 900. La expiración se comprueba al acceder/cancelar y
antes de confirmar tras consultar evidencia. No se presupone un barrido comercial
activo de todas las solicitudes. Cancelar no genera un abono; una devolución
Wallet simulada requiere el trabajo aún en `queued`, es explícita e idempotente.
Un resultado incierto del proveedor exige revisión.

## Separación entre producción y simulación

El menú comercial actual ofrece **Wallet y USDT (BEP20)**. Las recargas solo ofrecen
BEP20. Binance no se añadió de nuevo al menú: su DEMO existe en el arnés histórico
explícito `historical_payments=True`, restringido a SQLite temporal.

`PAYMENT_VERIFICATION_MODE` solo acepta `disabled`. El bot no inyecta
`WalletPayments` ni un motor comercial real de conciliación. Los coordinadores
exigen simulación explícita, administrador autorizado y una base bajo el directorio
temporal del sistema. También comprueban compartir la misma base cuando procede.
Los recibos y vínculos de fulfillment actuales solo admiten `source='simulation'`.

**No hay un saldo DEMO separado dentro de una Wallet comercial.** Las simulaciones
contables escriben exclusivamente en bases temporales sintéticas. Las vistas DEMO
y solicitudes pendientes pueden guardar referencias informativas sin crear dinero.
La ubicación temporal es una protección de desarrollo, no una frontera de seguridad
contra código privilegiado ni autorización para desplegar una tienda en esa ruta.

`debit_purchase` y `confirm_topup` públicos siguen bloqueados. Existe una API interna
`admin_adjustment` que exige `ADMIN_IDS`, motivo e idempotencia; no está expuesta por
handlers públicos y no se ejecutó contra producción. No se afirma que ese método
de mantenimiento sea incapaz de modificar una base cuando lo llama código autorizado.

## Binance Pay DEMO y preparación futura

Se conserva el diseño, ingreso auxiliar de Pay ID, propiedad del intento, caducidad,
cancelación y referencias únicas. El ingreso de un comprobante solo crea un claim
y auditoría; no demuestra recepción ni habilita ledger o fulfillment.

El código separa historial personal de interfaces Merchant históricas. Estas últimas
no representan una integración de la cuenta personal y no se ejecutaron. La creación
de órdenes externas permanece desactivada; no se presupone disponer de permisos,
certificados o transporte oficial habilitado.

El [historial Pay oficial](https://developers.binance.com/en/docs/catalog/investment-and-services-pay/api/rest-api/~)
documenta `transactionId`, fecha, moneda e importe textual de hasta ocho decimales,
con signo para distinguir entrada y salida. Los campos de participantes dependen
de `orderType`; la consulta firmada tiene peso UID 3000. Esto no acredita por sí solo
el vínculo entre comprobante del comprador, identidad del cliente y pedido.
La evidencia de introducir seis decimales en la app tampoco prueba la precisión
conservada por una transferencia completada concreta.

El sistema histórico conserva reservas exclusivas de importes, gate de lecturas,
caché y backoff. Una coincidencia de cantidad y hora sigue sin autorizar una venta.
Continúan pendientes una asociación verificable al pedido, la evidencia operativa
necesaria y la revisión de permisos/condiciones aplicables. No se intentó resolver
esa carencia con Merchant ni con equivalencias inventadas de identificadores.

## USDT BEP20 DEMO

Se conserva una foto con QR y caption: red, estado, advertencia DEMO y destino
validado. La dirección aparece una sola vez, escapada en `<code>`, con HTML; la
interacción para copiar depende del cliente Telegram. El lector comprueba el QR
contra el destino y vuelve a validar la imagen encuadrada, sin sobrescribir el original.
No se enviaron fotos ni mensajes durante esta auditoría.

La red configurada es BNB Smart Chain, chain ID 56. La [documentación de BNB Chain](https://docs.bnbchain.org/bnb-smart-chain/developers/json_rpc/json-rpc-endpoint/)
confirma ese identificador. Se conserva la lista permitida de contrato y escala del
código; antes de habilitar dinero real debe revalidarse documental y operativamente
el activo exacto aceptado, sin guiarse solo por su símbolo.

El caption obtiene USDT de unidades enteras persistidas para ese propietario e
intento, con fuente admitida. No calcula una equivalencia implícita USD/USDT. Sin
cotización no muestra un importe exigible ni solicita fondos. La configuración de
una tasa por sí sola no constituye un servicio de cotización real con procedencia,
vigencia, comisiones y autorización documentadas.

El verificador existente comprueba hash, chain ID, éxito, bloque canónico, ventana
temporal, destinatario, contrato, importe exacto, confirmaciones y finalización.
El RPC es de lectura, con métodos permitidos explícitos; no firma ni transmite TX.

- **Dirección exclusiva histórica:** una asignación del servidor vincula la solicitud;
  no se recicla la dirección por presentar un TXID. El camino completo se prueba
  únicamente con asignadores y recibos sintéticos.
- **Dirección compartida actual:** guarda observaciones y detecta reclamaciones
  coincidentes, pero no emite un recibo de pago suficiente para acreditar. Un TXID
  auténtico, una captura o un importe coincidente no demuestran quién pagó.
- Compra directa y recarga comparten infraestructura y deduplicación, pero conservan
  finalidades distintas. La unicidad de `(method, transaction_key)` en recibos evita
  usar el mismo TXID confirmado para ambas. Un claim u observación no es un recibo.

La atribución segura en una dirección compartida sigue pendiente. Su recepción
técnica y el control real de la dirección no se verificaron con una transacción nueva.

## Defecto demostrado y corrección mínima

`WalletRepository._close_topup` cerraba la operación Wallet sin cerrar sus intentos
de pago. Era posible observar `wallet_operations.status='cancelled'` y un intento
vinculado todavía `verifying`.

Si la consulta terminaba con un recibo válido, la validación de `_credit_verified_topup`
rechazaba la solicitud cancelada y revertía los cambios. **No se demostró una
acreditación indebida**, pero quedaban una excepción y un intento incoherente.

La corrección añade un único UPDATE dentro del mismo `BEGIN IMMEDIATE` existente:
al cancelar/rechazar, cancela los intentos `pending/verifying` del mismo usuario,
finalidad `topup` y referencia de solicitud. No toca compras, otros usuarios,
intentos terminales ni historial. Los triggers existentes registran las transiciones.
Una consulta tardía encuentra el intento cancelado y no intenta acreditar.

Un fallo en ese UPDATE revierte también el cierre y su auditoría. La comprobación
previa de `payment_credits` conserva el bloqueo de cancelar una recarga ya acreditada.
No se añaden tablas, migraciones, estados, proveedores ni mecanismos financieros.
No se reparan retroactivamente registros de producción.

## Pruebas y resultados reales

Nuevo archivo `tests/test_financial_audit.py`: **9 pruebas** con el soporte de
comercio existente, SQLite temporal y transportes/adaptadores simulados:

1. Cancelación/rechazo cierra únicamente intentos vinculados activos, conserva
   terminales, propietario, otras finalidades e idempotencia de auditoría.
2. Recarga cerrada durante la consulta ignora un recibo válido tardío.
3. Error SQLite al cerrar revierte solicitud, intento y auditoría juntos.
4. Consulta antigua pendiente no revierte una confirmación simulada concurrente.
5. Interrupción antes del recibo y recuperación tras reconstruir el coordinador.
6. Error SQLite antes del commit no deja recibo, crédito o movimiento parcial.
7. Pérdida de respuesta después del commit recupera el resultado persistido sin
   nueva consulta ni doble crédito.
8. Cancelación de pedido durante compra simulada no entrega ni abona automáticamente,
   y no vuelve a comprar.
9. Contexto Decimal de baja precisión mantiene centavos USD y unidades USDT exactas
   en una cotización explícita distinta de 1:1.

Las pruebas existentes conservan cobertura de eventos no auténticos, duplicados,
vencimiento durante verificación, importe/token/red/destino incorrectos, confirmaciones
insuficientes, TXID ajeno, concurrencia, saldo insuficiente, aislamiento, migraciones,
QR/HTML y bloqueos comerciales. No se eliminaron, saltaron ni modificaron esas pruebas.

Resultados en Codex:

- **1,280 métodos de prueba definidos**, contados estáticamente: 1,271 anteriores + 9.
- Intento focalizado de Python: **Acceso denegado**, antes de cargar las pruebas.
  **0 pruebas Python ejecutadas; suite focalizada y completa pendientes de PowerShell.**
- `scripts/check_wallet_bep20_schema.cjs`: **39/39 comprobaciones SQLite en memoria**.
- Sondeo adicional con SQL extraído de la corrección: **8/8 comprobaciones SQLite
  en memoria**, incluyendo rollback y separación de propietario/finalidad/terminales.
- Control léxico de los dos archivos Python: cadenas y delimitadores equilibrados.
  No equivale a compilar ni a ejecutar Python.

Se reprodujo también el estado anterior en SQLite en memoria: solicitud cancelada
e intento verificando. Ninguna de estas comprobaciones abrió la base comercial.
Las comprobaciones SQL no sustituyen unittest ni justifican afirmar 1,280 aprobadas.

## Pendientes y criterio para una integración real

1. Ejecutar las nueve regresiones y las 1,271 pruebas anteriores en PowerShell.
2. Elegir y documentar el mecanismo verificable de atribución; bloquear cualquier
   confirmación basada solo en importe, hora o referencia proporcionada por el cliente.
3. Definir cotizaciones con origen autenticado, vigencia, política de comisiones y
   trazabilidad; separar datos simulados de cualquier servicio real futuro.
4. Para Binance: demostrar el vínculo oficial de la operación al pedido y revisar
   permisos y condiciones vigentes. No hay activación comercial personal validada.
5. Para BEP20: demostrar control del destino sin guardar claves privadas en el bot,
   validar RPC y activo, finalización/reorganizaciones y atribución por solicitud.
6. Diseñar explícitamente revisión de ingresos tardíos, excedentes/insuficientes,
   cancelaciones tras ingreso, devoluciones y resultados inciertos de compra/envío.
7. Antes de nuevas migraciones: respaldo consistente con la API de backup SQLite,
   ensayo de restauración sobre copia y prueba de preservación de relaciones. No
   copiar un archivo activo ignorando su WAL. Esta fase no cambia el esquema v17.
8. Ensayar con proveedores simulados, sin dinero, toda autorización y recuperación.
   La compra real exige habilitación separada y validación del adaptador. Telegram
   y proveedores externos no proporcionan una transacción atómica con SQLite;
   resultados inciertos requieren revisión, no reintentos ciegos.
9. Cualquier activación futura requiere una tarea y autorización explícitas. No basta
   con cambiar una variable: los bloqueos actuales y `source='simulation'` son deliberados.

## Archivos modificados

- `jv_supply/wallet.py`: cierre atómico de intentos asociados al cancelar/rechazar recarga.
- `tests/test_financial_audit.py`: nueve regresiones nuevas.
- `docs/AUDITORIA_FINANCIERA.md`: este informe.

## Validación en PowerShell

Desde la raíz del proyecto, sin detener ni reiniciar el bot:

```powershell
& .\.venv\Scripts\python.exe -m unittest tests.test_financial_audit tests.test_wallet tests.test_payment_reconciliation tests.test_wallet_bep20 tests.test_bep20_shared -v
& .\scripts\Validar-JVSupply.ps1
```

La suite usa mocks y bases temporales. No ejecutar los diagnósticos financieros
de lectura real como parte de esta validación ni habilitar integraciones en `.env`.
