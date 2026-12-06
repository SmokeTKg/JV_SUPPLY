# Binance Pay: checkout organizado y automatizacion preparada

## Ajuste visual actual: compacto, sin cambios de arquitectura

La tarjeta Binance sustituye el formato amplio anterior por este patron en ES/EN:

```text
💳 Binance Pay — Checkout
━━━━━━━━━━━━━━━━━━━━
[nombre completo del producto]
Amount: [total y moneda confirmados]

⚠️ DEMO — No envíes dinero
```

Titulo, producto y monto van en negrita HTML.
Los datos dinamicos se escapan; el texto plano equivalente queda disponible como
fallback. Solo hay un separador, inmediatamente debajo del titulo, y una linea
vacia. No se repite cantidad, descripcion ni datos receptores. Los botones
son `Pay ID` y `Cancel Payment`, en filas separadas, y conservan callbacks y estilos
verde/rojo con el fallback existente. `Amount` y ambos botones mantienen esas
etiquetas en ES/EN. No se muestran ID receptor, Holder o instrucciones de envio
de dinero mientras el metodo siga deshabilitado.

Al solicitar el ID se agrega una instruccion corta para escribir un Order ID ficticio.
Al registrarlo, se muestra `ID de prueba registrado. Verificacion real no
habilitada.` y el estado existente. Los errores conservan la misma tarjeta, las
negritas y Cancelar. El renderizador de la respuesta al ID usa tambien HTML;
no se agregaron mensajes ni se modifico su procesamiento.

En esta revision solo cambiaron dos archivos de produccion:
`jv_supply/payment_ui.py` y `jv_supply/i18n.py`. El renderizador HTML existente de
`bot.py` se conserva sin cambios.
No cambiaron seleccion, ficha original, confirmacion, precios, USDT, motores,
billetera, esquemas SQLite, proveedores, stock ni restock. No se reinicio el bot.

Se conservan las cinco pruebas de renderizacion previas y se agregan dos en
`tests/test_binance_rendering.py`: orden exacto de seis lineas, etiquetas fijas y
asociacion del ID/cancelacion sin confirmacion ni entrega. Tambien cubren nombres
largos/especiales, HTML seguro, paridad de texto plano, espaciado de todos los
estados, demo sin instrucciones de transferencia, callbacks y recorrido de ID con
negritas. Se ajustaron expectativas visuales de los tests anteriores en
`test_binance_checkout.py`, `test_checkout_flow.py`, `test_purchase_conversation.py`,
`test_quoted_products_preview.py` y `test_restock_integration.py`.

Se mantienen los 883 metodos previos; total actual: **885 definidos**. **Pruebas
Python ejecutadas realmente en esta revision: 0**. Se intentaron las focalizadas
y suite completa. No pudo comenzar Python por **Acceso
denegado, codigo 103**. El validador completo salio con codigo 1. Registros:
`.runtime/binance_bite_presentacion_focalizadas.log` y `.runtime/ultima_prueba.log`.
El control auxiliar de cadenas/delimitadores de ocho archivos Python termino
correctamente; no sustituye unittest. No se afirma que las 885 hayan pasado.

Archivos modificados por esta revision: `jv_supply/payment_ui.py`,
`jv_supply/i18n.py`, `tests/test_binance_rendering.py`,
`tests/test_binance_checkout.py`, `tests/test_checkout_flow.py`,
`tests/test_purchase_conversation.py`, `tests/test_quoted_products_preview.py`,
`tests/test_restock_integration.py` y este documento. Los registros estan en `.runtime`.

El resto del documento conserva el informe de arquitectura anterior como historial.

## Alcance

La seleccion de productos, la ficha con descripcion completa y cantidad y la
confirmacion de compra permanecen intactas. `checkout_methods` conserva exactamente
el texto, total y los dos metodos anteriores. USDT conserva su checkout y su
verificador blockchain independiente.

No se modifico `.env`, SQLite de produccion, catalogo, stock, margen del 30 % ni
alertas. No se detuvo ni reinicio el bot y no se enviaron mensajes reales.

## Tarjeta anterior: reemplazada por el formato compacto

```text
BINANCE PAY — CHECKOUT
────────────────────

Producto: [nombre completo]
Cantidad: [cantidad confirmada]
Monto: [importe exacto y moneda confirmados]

────────────────────

Como pagar:

Modo demostracion. No envies dinero.
El destinatario y los pagos reales no estan habilitados.

────────────────────

Estado: Esperando pago
```

No se muestran Binance Pay ID ni titular porque no hay destinatario autentico
habilitado en esta integracion. Tampoco se muestran los cinco pasos para enviar
dinero mientras los cobros estan apagados. El codigo no inventa esos datos ni
contiene un interruptor que permita eludir esta restriccion.

Botones, uno por fila: `Introducir ID de pago` con estilo oficial `success` y
`Cancelar pago` con `danger`. El helper existente detecta soporte del SDK y omite
el estilo cuando no esta disponible. La biblioteca instalada declara `style` en
`InlineKeyboardButton`; el cliente Telegram puede ignorar colores. No se simulan
colores mediante emojis o etiquetas. Referencia: [Bot API](https://core.telegram.org/bots/api#inlinekeyboardbutton).

## Captura del ID

El boton edita la misma tarjeta para solicitar el ID de operacion. Se conservan
producto, cantidad y monto; no se reenvia la ficha ni su descripcion. Los errores
de formato tambien se muestran dentro de esa misma estructura, con Cancelar rojo.

Se exige un ID de 1 a 128 caracteres ASCII alfanumericos, guion o guion bajo, sin
reflejarlo en la respuesta o en logs. Se enlaza al intento privado del usuario en
`payment_claims`. Repetir el mismo ID es idempotente; sustituirlo por otro en el
mismo intento se rechaza. Un usuario distinto no puede alterar el intento.

El servidor registra la solicitud de verificacion, cambia `pending -> verifying`
y muestra `Estado: Verificando pago`, junto con:

```text
ID registrado. La verificacion automatica de transferencias manuales esta bloqueada.
```

`verifying` significa solicitud sin resolver, no evidencia valida ni una consulta
oficial realizada. El evento `automatic_verification_blocked` deja constancia de
la limitacion. No se crea recibo, pedido, trabajo de compra ni credito por enviar
el ID. Un ID recibido tampoco se utiliza como `merchantTradeNo` o `prepayId`.

## Investigacion oficial: dos flujos diferentes

Fuentes consultadas el 1 de noviembre de 2026:

1. [Merchant Query Order](https://developers.binance.com/en/docs/products/binance-pay-merchant/api-order-query).
   Consulta una orden del comercio mediante `merchantTradeNo` o `prepayId`.
   Devuelve comercio, referencia, activo, importe, estado y transaccion. Documenta
   `ORDER_NOT_FOUND` y estados como pendiente, pagado, cancelado o reembolsado.
   **No documenta consulta de una transferencia manual por el ID de su comprobante.**
2. [Merchant API Common](https://developers.binance.com/en/docs/products/binance-pay-merchant/api-common).
   Exige HTTPS, identidad API, tiempo/nonce y firma HMAC-SHA512 de solicitudes.
   No equivale a disponer de credenciales o permisos para un comercio.
3. [Merchant Webhook Common](https://developers.binance.com/en/docs/products/binance-pay-merchant/webhook-common).
   Las notificaciones requieren validar su firma con certificados confiables.
   No se acepta el texto de un webhook como confirmacion sin autenticacion y
   comprobacion de la orden correspondiente.
4. [Pay Trade History](https://developers.binance.com/en/docs/catalog/investment-and-services-pay/api/rest-api/~).
   Existe otra API firmada de historial Pay, `GET /sapi/v1/pay/transactions`.
   Incluye transacciones C2C/PAY, receptor, activo y montos con signo que distingue
   ingresos y salidas. Es diferente de Merchant Query Order.

### Lo tecnicamente posible

Una orden creada por un comercio autorizado puede reconciliarse automaticamente
consultando su referencia propia y verificando comercio, importe Decimal, moneda,
estado definitivo y unicidad de transaccion. Un webhook autentico puede iniciar
esa reconciliacion. El cliente no decide la referencia interna ni el resultado.

Se preparo un decoder de la respuesta oficial Merchant y se reutiliza el motor de
Fase 3. Rechaza respuestas incompletas y floats; reconoce orden no encontrada,
estados pendientes y transacciones oficiales con separadores como `_`.

### Limite de las transferencias manuales

No se pueden confirmar automaticamente mediante la **integracion disponible en
JV Supply**: no hay transporte Merchant productivo, acceso autorizado al historial
Pay de la cuenta receptora ni asociacion verificada entre una transferencia manual
y cada compra. No se inspeccionaron credenciales ni se intento autenticar una
cuenta real.

El historial Pay ofrece una posible via distinta que requeriria autorizacion de
la cuenta receptora, paginacion completa, validacion de ingreso/receptor/activo/
importe/tiempo, tratamiento de retenciones o devoluciones y prueba inequivoca de
asociacion al comprador. Un comprobante reutilizado o ajeno no debe apropiarse de
una compra. Esa integracion no esta implementada ni se deduce de Merchant Query
Order. No se afirma que Binance carezca de cualquier API de historial; se mantiene
bloqueada la confirmacion con los permisos y transportes actuales.

## Compra y entrega persistentes

La migracion preparada **11 -> 12** agrega `purchase_jobs`. Un trigger crea un
trabajo unico cuando un checkout con producto/cantidad congelados llega a `paid`
con recibo valido de Fase 3. El cambio a pagado, el recibo y la insercion del
trabajo comparten la misma transaccion: si la cola falla, no se confirma el pago.
Las recargas siguen su recorrido anterior; no generan compras.

```mermaid
flowchart LR
    E[Evidencia oficial validada] --> P[paid + recibo + trabajo unico]
    P --> Q[queued]
    Q --> C[claimed + pedido existente]
    C --> D[Proveedor devuelve entrega autentica]
    D --> R[completed + entrega ready]
    R --> S[Envio privado sending]
    S --> T[sent + ID de mensaje]
    C --> X[Resultado incierto: review]
    S --> Y[Envio incierto: review]
```

El consumidor reutiliza `orders`, `order_details` y `checkout_fulfillments`.
Mantiene proveedor/producto/cantidad e idempotencia `checkout:<attempt_id>`.
Las respuestas de Bite Store y Canboso conservan adaptadores independientes.
Los 13 formatos Bite ya documentados se preservan; el formato solo se registra
si procede de metadata explicita del adaptador. No se infiere de contrasenas o
tokens. Si no existe, la tarjeta dice `Formato: No informado`.

[Bite Store /docs](https://reseller.bite-store.com/docs) no fue accesible con la
herramienta web en esta sesion. Se conserva la referencia oficial local documentada
en el informe anterior, sin afirmar una nueva validacion en vivo de sus contratos.

La tarjeta final es:

```text
JV SUPPLY | ENTREGA
────────────────────

Producto: [nombre]
Pedido: #[ID]
Unidades entregadas: [cantidad]
Formato: [formato recibido del proveedor]

────────────────────

[datos privados originales]

────────────────────
```

Botones: `Mis pedidos`, `Seguir comprando`. La entrega extensa conserva el adjunto
integro. El historial sigue restringido al propietario.

`DeliveryCoordinator` prepara una salida privada persistente: reclama `ready`
antes de enviar y guarda el ID del mensaje confirmado. Un reinicio no repite un
envio `sent`. Un timeout o un reinicio durante una compra/envio incierto requiere
revision: nunca se vuelve a comprar o enviar a ciegas. Esta politica evita
duplicados, aunque puede requerir revision cuando no es posible conocer el
resultado. Las entregas anteriores al nuevo esquema tambien se migran a revision,
sin volver a notificarlas.

Todo este consumidor sigue exigiendo simulacion explicita, administrador y SQLite
temporal. El emisor real de Telegram y los transportes de compra reales no estan
conectados. No se arranco ningun worker. Para produccion haran falta aprobacion,
transportes verificables y un consumidor habilitado de estos trabajos; no basta
un ID escrito o un cambio de configuracion.

## Archivos

Nuevos:

- `jv_supply/db/purchase_jobs.sql`
- `tests/test_binance_checkout.py`
- `docs/BINANCE_CHECKOUT_VERIFICACION.md`

Modificados:

- `jv_supply/payment_ui.py`
- `jv_supply/bot.py`
- `jv_supply/payments.py`
- `jv_supply/payment_verification.py`
- `jv_supply/orders.py`
- `jv_supply/fulfillment.py`
- `jv_supply/db/database.py`
- `jv_supply/i18n.py`
- `tests/test_checkout_flow.py`
- `tests/test_purchase_conversation.py`
- `tests/test_quoted_products_preview.py`
- `scripts/Validate-Checkout.cjs`
- `docs/CHECKOUT_Y_ENTREGA.md`

Se conservaron copias previas de seis modulos en `.runtime/binance-layout-before`.
No se aplico la migracion a produccion.

## Pruebas y resultados reales

El usuario informa que la base de **857 pruebas** estaba validada. Se conservaron
esos metodos y se agregaron **21**: layout exacto, estilos/fallback, ID e
identidad/duplicacion, cancelacion durante verificacion, USDT intacto, formato
de entrega, orden no encontrada/pendiente/incorrecta, respuesta oficial simulada,
webhook falso, separacion P2P/Merchant, cola atomica, reinicios, compras y entregas
simuladas, resultados inciertos y bloqueos por defecto. Total: **878 definidos**.

Pruebas focalizadas y suite completa se intentaron. Ambas quedaron bloqueadas
antes de ejecutar Python: **Acceso denegado a Python313/python.exe, codigo 103**.
El validador completo salio con codigo 1. No se afirma que las 878 hayan pasado.

Registros: `.runtime/binance_checkout_focalizadas.log` y
`.runtime/ultima_prueba.log`.

Controles auxiliares ejecutados correctamente:

- **24 comprobaciones SQL de checkout/cola en memoria**, incluyendo rollback del
  recibo/pago si falla el trabajo, transiciones de envio y migracion sin reenvios.
- **23 comprobaciones SQL de Fase 3 en memoria**.
- Cadenas y delimitadores de **12 archivos Python**.

No importan ni ejecutan Python y no sustituyen unittest. Ninguna prueba hizo una
compra a proveedores ni envio un mensaje real.

```powershell
.\.venv\Scripts\python.exe -m unittest tests.test_binance_checkout tests.test_checkout_flow tests.test_purchase_conversation tests.test_payment_ui tests.test_payment_reconciliation tests.test_database_migrations tests.test_quoted_products_preview -v
& .\scripts\Validar-JVSupply.ps1
```

## Pendiente para pagos autenticos

- Elegir Merchant checkout autorizado o una integracion Pay History separada y
  demostrablemente apta para transferencias; no mezclar identificadores.
- Configurar y verificar comercio/cuenta receptora, credenciales, firmas,
  certificados, moneda/importe y asociacion inequívoca con cada compra.
- Completar transportes reales de proveedores, validacion actual de producto,
  cantidad, coste y formatos, y resolucion de resultados inciertos.
- Completar consumidor persistente y emisor privado de Telegram, con controles
  independientes para cobro, acreditacion, compra y entrega.
- Resolver el acceso al interprete y ejecutar las 878 pruebas e integracion
  controlada antes de cualquier habilitacion real.

Cobros, acreditaciones, compras y entregas reales permanecen desactivados.
