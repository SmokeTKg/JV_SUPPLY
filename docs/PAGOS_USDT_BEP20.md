# Checkout Wallet + USDT (BEP20)

## Requisitos vigentes

El checkout público ofrece dos métodos, uno por fila: **Wallet** y **USDT (BEP20)**.
Binance Pay permanece retirado. La instrucción anterior de método único quedó
rectificada; no se reutiliza esa instrucción como criterio de funcionamiento.

Flujo: producto → ficha original y cantidad → confirmación con total → selección
Wallet / USDT (BEP20). La cantidad no abre automáticamente BEP20. Elegir un método
actualiza la pantalla de confirmación; no duplica la descripción original ni el QR.

## Corrección aplicada

- `payment_ui.method_markup` vuelve a ofrecer Wallet y USDT en compras.
  En recargas se conserva únicamente USDT (BEP20).
- `BotHandlers.purchase_message` termina la cantidad válida en la etapa `payment`
  y muestra el selector existente.
- Se permiten nuevamente `demo:wallet` y `demo:walletpay` con sus validaciones de
  usuario, chat, mensaje, token y estado. Se conserva el bloqueo público de
  `binance`, `paymentid` y `copyamount`, y de textos de una captura Binance antigua.
- Se reutiliza el handler Wallet existente. `catalog_delivery.py` fue revisado y
  no requiere cambios: mantiene el envío seguro existente.
- No se cambió código de Wallet/ledger, verificación, conciliación, SQLite,
  cotizaciones, proveedores, inventario, notificaciones, precios o QR.

## Wallet

Al elegir Wallet se consulta el saldo del ledger del propietario, se muestra
el total y se indica si el saldo es suficiente. Con saldo insuficiente no se
ofrece Pagar con Wallet; se conserva Recargar saldo → flujo de recargas BEP20.
Con saldo suficiente se conserva el botón existente, claramente en DEMO.

**Restaurar la interfaz no habilita el débito.** El bot público conserva
`wallet_payments = None`; pulsar Pagar con Wallet vuelve a consultar fondos y
muestra la vista DEMO. No crea recibos, movimientos, pedidos ni trabajos de compra.

El arnés explícito de simulación contable sigue disponible exclusivamente para
pruebas con administrador autorizado y base temporal. Sus pruebas pueden sembrar
saldo sintético y simular débitos; no son una habilitación del bot comercial.
Se conservan las comprobaciones de stock/precio, débito único y recuperación.
No se crea saldo DEMO en ninguna cuenta comercial.

## Compra directa USDT (BEP20)

El botón USDT usa `Bep20Deposits.open_checkout`, `payment_attempts` y el
renderizador existentes. Muestra producto, total, red, referencia y, cuando está
configurada y validada, dirección y QR. La dirección conserva su entidad HTML
`<code>` y los controles actuales de consulta/cancelación. No se modifica
`bep20_qr.py`, la imagen ni su encuadre en esta corrección.

El importe USDT depende de una cotización persistida admisible, vinculada al
propietario e intento. No se supone USD = USDT. Sin cotización se informa que
está pendiente; se mantiene DEMO y no se solicita enviar dinero.

Un TXID, captura, botón o coincidencia de importe no demuestra un pago.
La dirección compartida permite observar un depósito, pero no atribuirlo por sí
sola a un comprador. La acreditación permanece bloqueada sin evidencia suficiente.

## Recargar Wallet no equivale a pagar un producto

Ambos recorridos reutilizan las mismas protecciones, pero conservan `purpose`
distintos:

- Compra directa: `checkout`, con `checkout_items` y producto/cantidad congelados.
- Recarga: `topup`, con referencia a `wallet_operations`; pendiente no aumenta saldo.

La futura acreditación exige autenticidad, atribución inequívoca, conciliación
atómica e idempotencia. Se conservan las verificaciones de red, contrato, destino,
importe, éxito y confirmaciones, y la unicidad de recibos que impide reutilizar
una transacción entre compra y recarga. No se habilitan esos movimientos reales.

## Compatibilidad y seguridad

No se eliminan intentos Binance históricos, Wallet, ledger, auditoría, recibos,
tablas ni migraciones. Los adaptadores y pruebas Binance conservados pertenecen al
arnés histórico temporal; no son métodos públicos ni variables de activación.

No se modifica `.env`, la dirección, las credenciales o la base comercial.
No se ejecutan consultas financieras, compras, acreditaciones, entregas ni mensajes
reales. El proceso del bot no se detiene ni reinicia.

## Pruebas conservadas y adaptadas

Se actualizan las expectativas de los mismos tests; no se eliminan ni saltan.
`tests/test_usdt_only_checkout.py` conserva su nombre de archivo por continuidad,
pero sus seis pruebas ahora verifican el requisito corregido:

1. Ambos métodos para Canboso y Bite Store, en español e inglés.
2. Callbacks/textos Binance retirados e historial intacto.
3. Fallo de creación BEP20 sin registros parciales y reintento desde el selector.
4. Cantidades/clics concurrentes sin duplicar intentos.
5. Envío incierto de QR sin reenvío automático.
6. Dos compradores, TXID no probatorio y separación de compra frente a recarga.

Las pruebas existentes de Wallet comprueban saldo real registrado, insuficiencia,
ausencia de débito público en DEMO, simulación temporal idempotente y stock antes
de cualquier compra simulada. Las pruebas QR mantienen sus verificaciones de
lectura, encuadre, contenido, HTML, botones y recuperación de errores.

Resultado real en Codex: **1,286 métodos de prueba definidos**, contados
estáticamente, sin eliminar ni añadir métodos en esta corrección. El Python de
`.venv` devolvió **Acceso denegado** antes de cargar las pruebas: **0 pruebas Python
ejecutadas**. No se insistió ni se ejecutó la suite completa después de ese error.
El control léxico de los 12 archivos Python modificados pasó; no sustituye ejecutar
Python. Las pruebas deben usar mocks y SQLite temporal exclusivamente.

## Archivos modificados

- Código: `jv_supply/bot.py`, `jv_supply/payment_ui.py`.
- Pruebas: `tests/test_wallet_bep20.py`, `tests/test_usdt_only_checkout.py`,
  `tests/test_payment_ui.py`, `tests/test_wallet_ui.py`,
  `tests/test_quoted_products_preview.py`, `tests/test_restock_integration.py`,
  `tests/test_bep20_shared.py`, `tests/test_bep20_qr.py`,
  `tests/test_bep20_qr_caption.py`, `tests/test_bep20_qr_framing.py`.
- Documentación: `README.md`, `docs/PAGOS_USDT_BEP20.md`,
  `docs/AUDITORIA_FINANCIERA.md`, `docs/WALLET_BEP20_AUDITORIA.md`.

## Validación pendiente en PowerShell

```powershell
& .\.venv\Scripts\python.exe -m unittest tests.test_usdt_only_checkout tests.test_wallet_bep20 tests.test_payment_ui tests.test_bep20_shared tests.test_bep20_qr tests.test_bep20_qr_caption tests.test_bep20_qr_framing tests.test_quoted_products_preview tests.test_restock_integration tests.test_wallet_ui -v
& .\scripts\Validar-JVSupply.ps1
```

El bot ya encendido conserva el código que tiene cargado hasta una futura puesta
en marcha controlada por el propietario; esta tarea no lo reinicia.
