# Activación comercial: Telegram Stars

5 de noviembre de 2026. **Implementación preparada, no activada ni validada con dinero.**
El bot encendido, .env, SQLite comercial, QR y restock permanecen intactos.

## Implementado

- El arranque comercial ofrece Stars para productos. Rechaza los callbacks
  antiguos Wallet/USDT/Binance. Conserva Wallet, vistas históricas y NOWPayments
  desacoplados; ninguna de esas opciones sustituye Stars en compras digitales.
- `sendInvoice` XTR con cantidad entera y referencia propia persistente;
  `pre_checkout_query` valida contexto pero no autoriza una compra.
  `successful_payment` valida comprador, payload, importe, moneda y cargo único.
- Recibo, estado pagado y `purchase_jobs` se confirman en la misma transacción.
  Se reutilizan intentos, bindings, pedidos y auditoría. Fuentes live/test
  separadas. Un fixture no se promueve a producción mediante una bandera.
- Worker asíncrono: stock/costo frescos → compra Bite → entrega privada persistida.
  Usa el lector fresco existente sin modificar restock. Ante incertidumbre no
  repite compra ni envío. Recupera una compra por GET solo con ID conocido.
- `getStarTransactions` permite revisar avisos perdidos con atribución oficial;
  paginación acotada y cursor persistente. Sin payload propio no se atribuye dinero.
- `/paysupport`, reembolso administrativo `/refundstars <intento>` y recepción
  de devoluciones autenticadas. Un reembolso incierto no se repite.
  Compras despachadas requieren aprobación administrativa explícita con
  `/refundstars <intento> REVISADO`; se conserva el actor y la compra original.
  Varios cargos en un mismo intento quedan en revisión, sin devolución automática.

Migración opcional `install_stars(database, origin, bot_id, actor_id)`: transaccional,
preserva registros, índices, UNIQUE y auditoría. No crea otro ledger y **no se
ejecuta al arrancar**. El esquema extendido no debe abrirse con código antiguo.
No restaurar un backup perdiendo movimientos posteriores.
El actor de auditoría debe ser un usuario registrado y autorizado por ADMIN_IDS;
queda separado del comprador y fijado junto al bot y al origen live/test.

USD en los campos del pedido es referencia de catálogo/costo, identificada como
`stars_catalog_reference_usd`; no ingreso fiat liquidado. El pago e historial
se expresan en XTR. No se alteran precios ni el recargo costo × 1.30.

## Única lista de acciones externas pendientes

1. **Economía y liquidez:** verificar elegibilidad de Fragment desde Honduras,
   retiro/cambio, costos y valor neto conservador. La referencia publicada hoy de
   0.013 USD/Star es modificable, no el costo del comprador ni un neto garantizado.
   Telegram puede retener Stars hasta 21 días: se necesita saldo propio del
   proveedor y reserva ante devoluciones de bienes irreversibles.
2. **Bite:** confirmar permiso y contrato vigente. El OpenAPI capturado en el
   proyecto documenta POST `/v1/orders`, `Idempotency-Key`, GET de orden y claves
   entregadas. No se revalidó con compras ni estuvo accesible públicamente en
   esta sesión. No documenta límite de precio atómico: un cambio entre consulta y
   compra podría producir revisión después del débito. Acordar esa política.
   Por ahora no se cobra una cantidad diferente de `quoted_quantity` cuando solo
   se acredita una unidad; faltan cotizaciones por cantidad. Archivos/manuales
   del proveedor siguen retenidos, sin declarar entregas completas.
3. **Canboso:** su [Swagger público](https://canboso.com/api/swagger/) sí anuncia
   POST `/api/v2/telegram-buyer/purchase`. Falta obtener el contrato actual completo
   (`PurchaseRequest`, `PurchaseResponse`, autenticación, errores, consulta de
   pedidos, entrega e idempotencia). El índice público muestra 2.1.0 y la captura
   anterior de productos corresponde a 2.2.0: no se supone compatibilidad. El
   transporte comercial sigue bloqueado; sus productos no generan facturas Stars.
4. **Operación:** confirmar `SUPPORT_CONTACT`, `ADMIN_IDS`, política de devolución,
   permisos de reventa y reloj Windows sincronizado. Aprobar las pruebas pendientes
   y después autorizar backup coherente, migración, configuración y reinicio único.
   Finalmente se requiere una operación real limitada y observada, no realizada aquí.

Fuentes: [Stars](https://core.telegram.org/bots/payments-stars),
[Bot API](https://core.telegram.org/bots/api#sendinvoice),
[recompensas y condiciones](https://telegram.org/tos/bot-developers#6-2-4-rewards-for-stars).

## Opciones futuras, ninguna modificada en .env

Apagadas por defecto e independientes: `STARS_INVOICES_ENABLED`,
`STARS_SETTLEMENT_ENABLED`, `STARS_PURCHASE_ENABLED`, `STARS_DELIVERY_ENABLED`,
`STARS_REFUNDS_ENABLED`. El arranque rechaza cobrar sin las otras etapas preparadas.

Sin valores económicos predeterminados: `STARS_NET_USD_PER_STAR`,
`STARS_FIXED_COST_USD`, `STARS_ECONOMICS_EXPIRES_AT` (epoch UTC),
`STARS_ECONOMICS_REFERENCE`. Se requieren aprobación vigente y costos incluidos;
se redondea XTR hacia arriba. No existe una constante 0.013 en el cálculo.
`STARS_BITE_CONTRACT_APPROVED` también está apagada. La credencial existente
no se modificó. No requiere Cloudflare, servidor IPN ni NOWPayments.

## Verificación y archivos

38 pruebas Stars nuevas. Las 27 NOWPayments se intentaron por separado:
«Acceso denegado» antes de iniciar unittest. **0 pruebas Python ejecutadas**.
Recuento estático: **1,652 métodos**, no descubrimiento ni suite aprobada.

Pasaron 13 comprobaciones SQL con Node y SQLite en memoria, incluyendo
conservación de registros/índices, esquema, fuente, cargo único y FK.
Esto detectó y permitió corregir la restauración de índices durante la migración.
Pasó el control léxico de 14 archivos; no sustituye compilación o integración Python.

Se conservaron las pruebas anteriores: se actualizaron dos comprobaciones de
registro de handlers y se corrigió el key del fixture NOWPayments a los 24
caracteres exigidos por `checkout_items`.

```powershell
& .\.venv\Scripts\python.exe -B -m unittest tests.test_nowpayments_live_polling -v
& .\.venv\Scripts\python.exe -B -m unittest tests.test_stars tests.test_bot tests.test_purchase_conversation tests.test_native_commands tests.test_payment_reconciliation tests.test_complete_demo tests.test_ipn_delivery_e2e -v
```

Tras resolver cualquier fallo, una sola validación general:

```powershell
& .\scripts\Validar-JVSupply.ps1
```

Nuevos: `stars.py`, `stars_schema.py`, `stars_orders.py`, `stars_telegram.py`,
`db/stars.sql`, `providers/bite_purchase.py`, `tests/test_stars.py`.
Modificados: `bot.py`, `__main__.py`, `payments.py`, `orders.py`,
`db/database.py`, `tests/test_bot.py`, `tests/test_purchase_conversation.py`,
`tests/test_nowpayments_live_polling.py` y este documento.

## Recuperación preparada, sin activación

El arranque existente construye Bite mediante `BitePurchase.from_settings()` con
la credencial ya configurada y las banderas independientes anteriores. No lee
otro .env, no migra la base ni contacta al proveedor durante la construcción.
`/recoverpurchase <intento>` queda registrado, sin botón nuevo: exige administrador
autorizado en privado, compra/entrega habilitadas y un pago auténtico atribuible.
Obtiene el comprador y la referencia externa desde SQLite; usa solo GET y entrega
únicamente al comprador original. No acepta IDs externos introducidos manualmente.
Sin ID, con retención/reembolso o tras una entrega confirmada, no repite operaciones.
Los datos digitales nunca se incluyen en la respuesta administrativa.

Se reutiliza `_recoverable_checkout` en el worker comercial y se revalida la
retención al persistir y leer la entrega, también si aparece durante el GET o hay
un reembolso incierto. Se bloquea antes de facturar un coste cero que el adaptador
de compra no acepta. Wallet/USDT, menú, bot activo y operaciones reales no cambian.
Canboso conserva catálogo/preflight: siguen sin verificarse los tipos de compra,
los modelos de order/payment/delivery, saldo y la recuperación oficial.

Ocho pruebas nuevas y dos expectativas ampliadas, sin Python ejecutado aquí.
Validar únicamente el backend y registro afectados (51 métodos definidos):

```powershell
& .\.venv\Scripts\python.exe -B -m unittest tests.test_stars tests.test_bot.BotTests.test_application_builds_without_network -q
```

No equivale a aprobar contratos vigentes, permisos de cuenta, neto liquidable o
saldo comercial. La primera operación real exige aprobación del canal permitido,
economía vigente, respaldo/migración revisados y autorización expresa posterior.

## Espera por recarga manual del proveedor

El pedido pagado conserva su `purchase_jobs` en queued y se anota
`awaiting_supplier_topup` en una extensión opcional; no se crea otro pedido,
saldo ni recibo. `install_supplier_topups(database)` prepara solo las tablas de
espera/avisos y sus restricciones, transaccionalmente, sin reconstruir tablas
comerciales. Requiere respaldo y aprobación antes de aplicarse; no se ejecuta al
arrancar. El arranque solo valida el esquema cuando se habilita la función.

`SUPPLIER_TOPUP_WAIT_ENABLED=false` mantiene la función apagada. Antes de aceptar
facturas se exige esa preparación. El saldo se consulta con la clave del mismo
adaptador. Bite sigue devolviendo saldo desconocido hasta verificar su contrato
numérico: no se adivinan campos de GET /v1/balance. No hay excepción por HTTP 200
ni por recarga declarada manualmente. El camino anterior tampoco compra con
fondos no verificables. Las pruebas usan explícitamente saldos sintéticos.

El bot privado existente envía al administrador configurado una referencia de
intento/pedido autorizado, proveedor, producto, cantidad, coste y estado; saldo y
faltante solo aparecen si se verificaron. Envía al cliente un aviso de espera sin
solicitar otro pago ni prometer inmediatez. El administrador debe haber iniciado
el bot. La outbox es del pedido, no de restock, y conserva avisos inciertos sin
reenvío automático, incluso tras reinicio.
Los avisos de distintos pedidos al mismo destinatario reservan al menos tres
segundos entre intentos; no se usan sleeps ni se toca la cola de restock.

`/resumeorder <intento>` solo funciona en privado para ADMIN_IDS. Encola una
comprobación; no compra desde el callback. Revalida pago, ausencia de compra,
stock, precio, rentabilidad y saldo; el claim existente y el cierre de la espera
se confirman juntos. Dos solicitudes no reclaman dos compras. Un POST de resultado
incierto o un 402 posterior al chequeo conserva review: esta acción no lo reencola
ni repite el POST. Canboso sin contrato conserva espera por validación, sin
fallback a Bite. Una cotización económica vencida requiere revisión.

No se aplicó la extensión a SQLite comercial ni se activaron funciones reales.
Dieciocho pruebas nuevas cubren la espera, avisos, saldo desconocido, reanudación,
concurrencia, reinicios, compra incierta, Canboso y migración. Python no se ejecutó.
Validación enfocada de módulos afectados (106 pruebas definidas; ejecución Python pendiente):

```powershell
& .\.venv\Scripts\python.exe -B -m unittest tests.test_stars tests.test_bite_purchase_connection tests.test_bot.BotTests.test_application_builds_without_network -q
```

Consulta administrativa conectada al arranque: `/supplierorders [pagina]`, en
privado y solo para `ADMIN_IDS`. Lee pedidos pagados pendientes y avisos de
recarga mediante SQLite `mode=ro`; muestra origen real/simulado, proveedor,
coste aceptado, saldo observado (no actual) y estado del aviso. No instala la
extension opcional ni necesita activar el motor financiero. `/resumeorder` ya
estaba registrado: conserva sus bloqueos; consultar no habilita reanudaciones.
Los avisos automaticos siguen en el worker existente, condicionados a sus
permisos; no se inicia un despachador comercial con funciones desactivadas.
Wallet/NOWPayments siguen sin habilitacion publica; Canboso conserva su propia
identidad y su bloqueo comercial. La consulta no conecta una nueva fuente de pago.
Diez pruebas adicionales de comandos y una comprobacion de registro del bot
quedan pendientes de ejecutar; no se repiten las 106 anteriores.
