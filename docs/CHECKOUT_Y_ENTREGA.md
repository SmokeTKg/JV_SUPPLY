# Checkout y entrega preparados sobre Fase 3

> El checkout Binance y la cola persistente se actualizan en [Binance: organizacion, verificacion y entrega](BINANCE_CHECKOUT_VERIFICACION.md). Seleccion, confirmacion y checkout USDT se conservan.

## Resultado y limites

Se conserva la seleccion directa de producto y su ficha completa con solicitud de
cantidad. No se agregan Comprar ahora, instrucciones de /tienda ni otra ficha de
producto. Los dos metodos utilizan los intentos de Fase 3 y los pedidos existentes;
no se crea otra billetera, libro de saldo o sistema de pagos.

La implementacion publica solo registra intentos pendientes e IDs no verificados.
No se habilitan cobros, compras a proveedores ni entregas reales. El coordinador
de entrega solo se puede utilizar explicitamente en simulacion autorizada sobre
SQLite temporal. No esta conectado a callbacks, IDs del cliente o notificaciones.

## Pantallas ES/EN

Despues de una cantidad valida se envia una sola confirmacion:

```text
JV SUPPLY | CONFIRMAR COMPRA

Producto: [nombre original completo]
Cantidad: [cantidad]
Total: $[total] USD

Selecciona el metodo de pago:
```

Botones separados: `Binance Pay`, `USDT (BEP20)`, sin emojis. La validacion de
cantidad y stock y el calculo Decimal del total siguen en el paso de cantidad.
Se congela esa cotizacion para seleccionar metodo; no se modifica despues el
total ya mostrado. Las ofertas en otra moneda conservan su moneda original.

Binance Pay edita esa tarjeta, sin enviar otra ficha:

```text
BINANCE PAY | CHECKOUT

Producto: [nombre]
Cantidad: [cantidad]
Monto: [importe] USD
Estado: Esperando pago

Modo demostracion. No envies dinero.
```

Botones: `Introducir ID de pago`, `Cancelar pago`. El primero cambia la misma
tarjeta para solicitar el ID escrito. Una entrada valida se registra en
`payment_claims`, enlazada al intento y su propietario. Se edita la tarjeta a
pendiente con un aviso breve de revision; no se refleja el ID en la respuesta ni
se genera un recibo verificado. El estado permanece `pending` y el saldo no cambia.

No se muestran identificadores receptores ni titulares: la configuracion actual
solo admite pagos reales deshabilitados. Esos datos no se inventan ni se toman
del texto del cliente. Su futura presentacion requiere configuracion autentica y
habilitacion revisada de la integracion.

USDT presenta:

```text
USDT (BEP20) | CHECKOUT

Producto: [nombre]
Cantidad: [cantidad]
Monto exacto: pendiente de cotizacion USDT
Red: BNB Smart Chain (BEP20)
Total: $[total original] USD
Estado: Esperando pago

Modo demostracion. No envies dinero.
```

Unico boton: `Cancelar pago`. Si el intento tiene condiciones explicitas de
liquidacion USDT autorizadas por Fase 3, se muestra ese importe exacto, con sus
decimales originales. **No se presume USD = USDT.** Sin esa cotizacion se informa
que esta pendiente; no se fabrica un importe equivalente. Direcciones y QR
permanecen ocultos en este modo, incluso en los fixtures con receptor simulado.

Se preparan traducciones para esperando pago, verificando, confirmado, preparando
pedido, entrega completada, vencido, cancelado y error/revision. No se instala un
notificador automatico. Los estados se presentan en la tarjeta existente y los
callbacks repetidos no vuelven a registrar intentos, IDs o cancelaciones.

## Seguridad del checkout

- Tokens vinculados a usuario, chat privado y mensaje; caducidad existente.
- Seleccion de metodo reclamada antes de esperar SQLite; no acepta un segundo
  metodo mediante otro boton antiguo.
- Intento y producto/cantidad/cotizacion se guardan atomica e idempotentemente.
- Un solo ID no verificado por intento, inmutable y consultable solo en su
  contexto. Repetirlo no crea otra fila ni evento.
- Mensajes reenviados, editados, de otro usuario o que responden a otra ficha no
  se utilizan como ID. Entradas invalidas permiten reintentar sin repetir datos
  privados en errores o logs.
- Una captura o un ID no modifica `payment_receipts`, no marca `paid`, no crea
  pedidos ni acredita saldo. La verificacion oficial sigue siendo una frontera
  independiente de Fase 3.

## Pedido unico y entrega simulada

`FulfillmentCoordinator` reutiliza `OrderRepository`, `orders` y `order_details`.
Exige simulacion explicita, administrador autorizado, archivo temporal, intento
del propietario con `paid`, recibo de Fase 3 y cotizacion de checkout coincidente.
El producto debe estar previamente asociado a un registro local del proveedor;
el coordinador no crea ni modifica productos del catalogo.

Cada intento se enlaza una sola vez al pedido mediante `checkout_fulfillments`.
La clave de compra es `checkout:<attempt_id>`. Se registra `processing` antes de
llamar al adaptador. Otro callback/reintento encuentra el mismo pedido y no hace
otra compra. Un timeout de resultado desconocido queda pendiente de revision,
sin compra repetida ciega ni excepciones sensibles en logs. La futura integracion
real necesitara consultar el resultado de ese mismo pedido, no emitir otro.

La respuesta normalizada debe coincidir en proveedor, producto y cantidad. Una
entrega completa contiene exactamente una cadena no vacia por unidad. Contenido
y estado `completed` se guardan juntos; las entregas finales no pueden reescribirse.
Los pedidos y datos privados se leen con las restricciones de propietario ya
existentes. No se debita la billetera en la simulacion de pago externo.

La tarjeta final preparada es:

```text
JV SUPPLY | ENTREGA

Producto: [nombre]
Pedido: #[ID]
Unidades entregadas: [cantidad]

Datos:
[contenido original de la entrega]
```

Botones: `Mis pedidos`, `Seguir comprando`. Si el contenido supera el limite de
Telegram, se conserva integro en un unico adjunto. El renderizador usa texto
literal, sin interpretar etiquetas o enlaces de las credenciales.

## Formatos de proveedor

Se intento consultar [Bite Store /docs](https://reseller.bite-store.com/docs) tanto
con la herramienta web como con una lectura HTTP sin credenciales. La pagina no
respondio en esta sesion. La referencia utilizada es la copia oficial ya guardada
en `.runtime/bite-api-docs-live.html` y `.runtime/bite-openapi-live.json`, que
documenta `orderId`, `deliveredKeys`, `amount`, `status` y estos 13 formatos:

| Formato | Campos documentados |
| --- | --- |
| Email + Password | Email, Password |
| Email + Password + 2FA | Email, Password, 2FA |
| Email + Password + Token + Client ID | Email, Password, Refresh Token, Client ID |
| Email + Password + Recovery | Email, Password, Recovery |
| Email + Password + Cookies | Email, Password, Cookie |
| Username + Password | Username, Password |
| Redeem Link / Activation URL | Link |
| Coupon / Redemption Code | Code |
| License / Serial Key | Key |
| Phone Number (PVA) | Phone |
| Cookies / Session | Cookie |
| API Token / Bearer Key | Token |
| Raw Text | Content |

`parse_bite_delivery` valida estado, coste autorizado y numero de unidades. Los
formatos se conservan como cadenas integras de `deliveredKeys`; no se destruyen
passwords, cookies o tokens partiendolos por `:` o `|`. Los IDs de formato del
codigo son nombres internos, no supuestos enums oficiales. Productos manuales,
archivos y resultados incompletos no se presentan como entregas completas.

Para Canboso se conserva una frontera de normalizacion con las unidades originales
sin traducirlas o reformatearlas. No se inventaron campos JSON ni endpoints de
compra. El contrato real de compra/entrega, incluido el manejo de account, slot o
upgrade, debe verificarse antes de implementar el transporte real. Los clientes
actuales de catalogo de ambos proveedores siguen siendo solo de lectura.

## Migracion y archivos

La migracion **10 -> 11** agrega `payment_claims`, `checkout_items`,
`checkout_fulfillments` y sus guardas. No reescribe intentos, saldos, productos,
pedidos, inventario o eventos anteriores. El esquema se valida al inicializar y
los marcadores antiguos siguen siendo idempotentes. **No se aplico esta migracion
a la base de produccion.**

Archivos nuevos:

- `jv_supply/db/checkout.sql`
- `jv_supply/fulfillment.py`
- `tests/test_checkout_flow.py`
- `scripts/Validate-Checkout.cjs`
- `docs/CHECKOUT_Y_ENTREGA.md`

Archivos modificados:

- `jv_supply/bot.py`
- `jv_supply/payment_ui.py`
- `jv_supply/payments.py`
- `jv_supply/purchase_conversation.py`
- `jv_supply/orders.py`
- `jv_supply/i18n.py`
- `jv_supply/db/database.py`
- `tests/test_purchase_conversation.py`
- `tests/test_payment_ui.py`
- `tests/test_product_card_buttons.py`
- `tests/test_quoted_products_preview.py`
- `tests/test_restock_integration.py`
- `tests/test_direct_product_selection.py`
- `tests/test_database_migrations.py`

Copias previas de seis modulos en `.runtime/checkout-before`. No se modifico
`.env`, margen del 30 %, descripciones, proveedores, stock, alertas de restock ni
navegacion del catalogo. No se detuvo ni reinicio el bot y no se enviaron mensajes
reales.

## Pruebas: resultado real de esta sesion

Se mantienen los 836 metodos anteriores y se agregan **21** en
`tests/test_checkout_flow.py`: recorrido Binance/ID/pendiente, USDT sin cotizacion
inventada, condiciones de liquidacion explicitas, errores de ID, duplicacion,
permisos/procedencia, cancelacion/caducidad, idiomas/estados, cantidades/stock,
entrega autorizada por ambos metodos/proveedores, compras concurrentes, timeout,
entrega ajena/incompleta, 13 formatos, contenido extenso y migracion desde Fase 3.
Las expectativas anteriores se ajustaron a las pantallas nuevas, conservando sus
controles financieros y de seguridad. Total: **857 metodos definidos**.

El usuario informa que las 836 pruebas de Fase 3 ya fueron validadas. Para los
cambios de esta sesion se intentaron pruebas focalizadas y suite completa, pero
ninguna pudo comenzar: el Python base de `.venv` devolvio **Acceso denegado,
codigo 103**. El validador completo informo fallo y salio con codigo 1.

Registros: `.runtime/checkout_focalizadas.log` y `.runtime/ultima_prueba.log`.

Controles auxiliares ejecutados correctamente:

- 23 comprobaciones SQL de Fase 3 en memoria.
- 13 comprobaciones SQL nuevas de checkout en memoria.
- Cadenas y delimitadores de 16 archivos Python.

No ejecutan Python ni sustituyen unittest. No se afirma que las 857 pruebas hayan
pasado.

Para validar desde una terminal que tenga acceso al interprete:

```powershell
.\.venv\Scripts\python.exe -m unittest tests.test_checkout_flow tests.test_purchase_conversation tests.test_payment_ui tests.test_payment_attempts tests.test_payment_reconciliation tests.test_database_migrations tests.test_account_history tests.test_quoted_products_preview tests.test_restock_integration tests.test_direct_product_selection tests.test_product_card_buttons -v
& .\scripts\Validar-JVSupply.ps1
```

## Pendiente antes de habilitar operaciones reales

1. Completar la verificacion oficial Binance Pay y RPC BEP20 de Fase 3, con
   certificados, receptores, contratos y condiciones de liquidacion aprobados.
2. Verificar en vivo la documentacion de Bite Store y el contrato de compra y
   entrega Canboso; implementar transportes autenticados y consulta idempotente de
   pedidos, precios/stock y requisitos de compra actuales.
3. Resolver resultados desconocidos, entregas manuales/archivos y conciliacion de
   pagos tardios sin volver a comprar. Definir recuperacion y revision operativa.
4. Conectar eventos autenticos a actualizaciones de checkout/entrega con dedupe y
   autorizacion privada; actualmente solo se usan mocks y renderizadores.
5. Aprobar explicitamente cobro, compra y entrega por separado, migrar de forma
   controlada y ejecutar toda la suite e integracion antes de cualquier habilitacion.

Ninguno de esos pasos se habilito mediante este cambio.
