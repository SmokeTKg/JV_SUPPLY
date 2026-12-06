# Fase 2: Binance Pay y USDT (BEP20), solo demostración

## Resultado y límites

El recorrido conserva la ficha nueva de Buy Now, la descripción original en cita HTML, la cantidad escrita y los diez minutos de caducidad. Después muestra:

```text
JV Supply | Método de pago

Producto: [nombre original]
Cantidad: [cantidad]
Total: $[importe] USD

Selecciona el método de pago.
```

Hay exactamente dos botones, en filas individuales: `Binance Pay` y `USDT (BEP20)`. Los nombres no cambian al seleccionar inglés. El resto de la interfaz utiliza las traducciones locales. El total guardado es el mismo que se mostró al validar la cantidad; pulsar un método no recalcula ni cambia el precio.

En ambos casos la pantalla termina con «Modo demostración · Sin pago» y «Las compras y los pagos todavía no están disponibles». No se crean pedidos, reservas, pagos confirmados, entregas ni movimientos de saldo. No se consulta ninguna API financiera ni se generan direcciones, QR o referencias externas ficticias. Las APIs de catálogo y el monitor de restock no cambian.

Las ofertas conservan su moneda original. Si una oferta está expresada en otra moneda, la consulta mantiene esa moneda: **no existe conversión implícita a USD ni equivalencia automática USD/USDT**. La futura integración deberá definir y verificar cualquier conversión antes de permitir un cobro.

## Estilos y compatibilidad

El SDK instalado es python-telegram-bot 22.8 y su `InlineKeyboardButton` incluye `style`. Se reutiliza `buttons.py`, que detecta esa capacidad y conserva los callbacks cuando no está disponible. Binance Pay utiliza el estilo neutro y USDT el estilo oficial `success` (verde). No se cambia la versión instalada.

Telegram admite `primary`, `success` y `danger`; no permite seleccionar amarillo, colores hexadecimales o color de texto para estos botones. Por tanto no se prometen #F3BA2F ni #26A17B exactos. Los clientes controlan el aspecto según su tema. No se añade una Mini App. Referencia oficial: [InlineKeyboardButton](https://core.telegram.org/bots/api#inlinekeyboardbutton).

## Persistencia y seguridad

La migración **8 → 9** añade exclusivamente `payment_attempts`, su índice y sus restricciones. No reescribe tablas anteriores ni reinicia inventario. La migración se prepara en código; no se ejecutó contra la base de producción durante este trabajo.

Cada intento tiene UUID interno, propietario, método, finalidad (`checkout` o `topup`), referencia interna de producto compuesto o solicitud, importe exacto, moneda, estado, clave de idempotencia y fechas UTC de creación/vencimiento. El importe se almacena como entero y escala decimal, nunca como float. La referencia externa queda nula; esta fase impide asignarla hasta implementar una verificación oficial y una migración posterior.

El estado inicial es `unpaid`. Solo puede pasar a `expired` o `cancelled`; SQLite rechaza estados pagados, cambios de propietario/importe/método, extensión de vencimiento y borrado de intentos. Las consultas y cancelaciones se restringen al usuario autenticado. Se rechazan propietarios inexistentes e importes inválidos. Una transacción `BEGIN IMMEDIATE` y la clave única `(user_id, idempotency_key)` impiden duplicados incluso con concurrencia o reinicios.

El checkout reclama su estado antes de esperar a SQLite; dos pulsaciones concurrentes no seleccionan dos métodos. Los tokens siguen ligados al usuario, chat privado y mensaje del selector. Al reiniciar, las conversaciones en memoria caducan de forma segura; los intentos persistentes se conservan. Los intentos vencen como máximo a los diez minutos y su estado se actualiza al consultarlos/reintentarlos; no se añade otro monitor.

## Recargar saldo

Mi saldo e Historial de movimientos mantienen su estructura. `TOPUP_REQUESTS_ENABLED=false` sigue siendo el valor predeterminado: no se inicia la captura de importe desde la interfaz pública deshabilitada.

Para solicitudes pendientes preparadas por el flujo existente, se reutilizan los dos métodos. Pulsarlos solo registra un intento no pagado vinculado a la solicitud del propietario, sin confirmar la solicitud ni aumentar su saldo. Solicitudes canceladas, rechazadas, ajenas o con más de diez minutos no generan intentos nuevos. No se proporciona ninguna instrucción para transferir dinero. No hace falta cambiar `.env` ni añadir credenciales financieras para esta demostración.

## Integración oficial pendiente

`PaymentVerifier` define el punto de extensión del servidor. `BinancePayVerifier` y `UsdtBep20Verifier` fallan explícitamente con `FinancialOperationsDisabled`: **no simulan una verificación** y no se invocan al pulsar los botones.

Para habilitar Binance Pay posteriormente harán falta credenciales y comercio autorizados, consultas firmadas a su [API oficial de consulta de órdenes](https://developers.binance.com/en/docs/products/binance-pay-merchant/api-order-query), autenticación de las notificaciones oficiales y validación de referencia, receptor, importe, moneda y estado. No basta una captura de pantalla.

Para USDT BEP20 harán falta receptor y contrato autorizados, validación RPC de BNB Smart Chain mainnet (chainId 56), recibo y logs de transferencia del token, importe/decimales correctos, finalidad y protección contra reutilización de transacciones. Referencias: [RPC de BNB Smart Chain](https://docs.bnbchain.org/bnb-smart-chain/developers/json_rpc/json-rpc-endpoint/) y [API/finalidad de BSC](https://docs.bnbchain.org/bnb-smart-chain/developers/json_rpc/bsc-api-list/). Un txid escrito por el cliente no confirma nada por sí solo.

En esa futura fase también se requerirán auditoría y conciliación financieras, acreditación/débito atómicos e idempotentes, autorización explícita y pruebas de integración. Nada de ello se activa aquí.

## Validación y PowerShell

Se conservaron los 743 métodos de prueba anteriores y se añadieron 40: **783 métodos definidos**. Las expectativas modificadas en cuatro archivos anteriores corresponden únicamente al selector solicitado, sus nombres y el estado de demostración. La comparación de tablas financieras sigue siendo íntegra; los dos nuevos intentos permitidos se verifican por separado como no pagados. Un producto con precio cero conserva ese precio y termina en demostración sin generar un intento de cobro.

Primero las pruebas nuevas:

```powershell
.\.venv\Scripts\python.exe -m unittest tests.test_payment_attempts tests.test_payment_ui -v
```

Después las regresiones del recorrido y la suite completa:

```powershell
.\.venv\Scripts\python.exe -m unittest tests.test_purchase_conversation tests.test_quoted_products_preview tests.test_restock_integration tests.test_wallet_ui -v
.\.venv\Scripts\python.exe -m unittest discover -s tests -q
```

En el entorno de desarrollo se intentaron las pruebas nuevas y luego la suite completa. Ambas fallaron **antes de ejecutar pruebas** porque el intérprete base Python313 devuelve «Acceso denegado». No se declara ningún resultado OK de Python.

Comprobaciones auxiliares ejecutadas con Node (solo SQL en memoria, no sustituyen unittest):

```powershell
node .runtime/check-payment-schema.cjs
node .runtime/check-wallet-schema.cjs
```

La primera comprobó 17 grupos de restricciones/migración de intentos; la segunda conservó las 15 comprobaciones de billetera. Ninguna abre SQLite de producción, usa credenciales ni envía mensajes.

Para verificar la interfaz después de ejecutar satisfactoriamente la suite y arrancar tú mismo el bot: abrir un aviso real existente → Buy Now → comprobar ficha y descripción → escribir una cantidad válida → comprobar producto/cantidad/total y exactamente dos métodos → pulsar cada método en recorridos separados. Debe terminar siempre sin pago. Repetir en inglés y comprobar que los nombres comerciales de los métodos y productos no se traducen. No es necesario generar avisos ni reposiciones de prueba.

## Archivos de esta fase

- Nuevos: `jv_supply/payments.py`, `jv_supply/payment_ui.py`, `jv_supply/db/payment_attempts.sql`.
- Conexión con los flujos existentes: `jv_supply/bot.py`, `jv_supply/purchase_conversation.py`, `jv_supply/wallet_ui.py`, `jv_supply/i18n.py`, `jv_supply/db/database.py`.
- Pruebas nuevas: `tests/test_payment_attempts.py` (18) y `tests/test_payment_ui.py` (22).
- Expectativas de UI adaptadas conservando los casos anteriores: `tests/test_purchase_conversation.py`, `tests/test_quoted_products_preview.py`, `tests/test_restock_integration.py`, `tests/test_wallet_ui.py`.
- Documentación y validación auxiliar: este documento y `.runtime/check-payment-schema.cjs`.
