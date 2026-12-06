# Flujo completo DEMO de JV Supply

Fecha: 4 de noviembre de 2026. Operaciones comerciales reales desactivadas.

## Alcance y estado de validación

Se añadió un arnés exclusivo de pruebas que conecta las capas existentes mediante
una subclase de `BotHandlers`. No se modificó ningún archivo de `jv_supply/`, el
arranque del bot ni su configuración. No hay comando público para confirmar pagos
simulados. El proceso comercial que ya está ejecutándose no utiliza este arnés.

La construcción exige `CompleteDemo(enabled=True)`. El ejecutable exige
`--run-demo`; sin esa opción solo imprime que está desactivado y no construye
fixtures ni abre SQLite. Cada instancia crea su propio `TemporaryDirectory` y
su propia base nueva mediante las migraciones existentes. No acepta una ruta de
base externa, token de Telegram, claves comerciales ni transportes operativos.

**Ejecución en Codex:** se intentó una vez:

```powershell
& .\.venv\Scripts\python.exe -m unittest tests.test_complete_demo -v
```

El intérprete devolvió **«Acceso denegado»** al localizar Python 3.13. Se ejecutaron
**0 pruebas**. No se intentó otro intérprete ni la suite completa después del
rechazo. Las 34 pruebas nuevas y la suite completa quedan pendientes en PowerShell.
El recuento estático es **1,462 métodos de prueba**, compuesto por los 1,428
anteriores y 34 nuevos; el descubrimiento efectivo debe confirmarse al ejecutar.
No se afirma que esta integración esté aprobada.

Comprobaciones auxiliares realizadas: el DDL nuevo se ejecutó con Node/SQLite
exclusivamente en `:memory:`; `integrity_check` devolvió `ok` y el CHECK rechazó
`source='real'`. Se compararon hashes de 227 archivos preexistentes: ninguno cambió,
incluidos `.env`, el QR y todos los archivos de `jv_supply/`. Estas comprobaciones
no validan la sintaxis ni el comportamiento de Python y no cuentan como tests unittest.

## Arquitectura encontrada y conexión añadida

| Capa existente | Uso en el arnés |
| --- | --- |
| `BotHandlers`, `PurchaseConversations`, catálogo y cálculo de precios | Selección, ficha íntegra, cantidad, propietario/chat/token, resumen y métodos originales. |
| `WalletRepository`, ledger y `WalletPayments` | Saldo sintético en SQLite temporal, comprobación, débito transaccional e idempotencia. |
| `PaymentAttempts`, `PaymentReconciliation` y recibos | Pedido y usuario persistidos, estados, evidencia única y autorización financiera existente. |
| `PaymentCreationClient`, `DemoNowPaymentsFlow` | Solicitud individual, firma IPN, inbox, cola, consultas de estado, recuperación y conciliación. |
| `nowpayments_pricing.py` | Mínimo dinámico, cotización y verificación de utilidad, sin cambiar precios. |
| Verificador BEP20 | Recibo blockchain sintético independiente: cadena 56, contrato, destino, unidades, bloque canónico/finalizado y confirmaciones. |
| `purchase_jobs`, `OrderRepository`, `FulfillmentCoordinator` | Trabajo único tras pago autorizado, compra simulada, respuesta validada y estado persistente. |
| `DeliveryCoordinator`, tarjeta de entrega | Destinatario privado validado, envío simulado y registro de confirmación o incertidumbre. |

No se añadió otro ledger, máquina de pagos ni motor de pedidos. Solo se crean
dos tablas auxiliares de **diagnóstico del arnés**: `demo_pipeline_audit` y
`demo_pipeline_latency`, dentro de su base temporal. No son migraciones del bot.

## Recorrido de compra

1. Una actualización Telegram en memoria abre un producto del catálogo simulado
   Canboso o Bite Store mediante el handler original.
2. El cliente sintético escribe la cantidad. El resumen original muestra una fila
   `Wallet` y otra `USDT (BEP20)`, sin Binance Pay.
3. Wallet consulta el saldo del ledger temporal. La semilla de saldo es un ajuste
   administrativo explícito de fixture, no un saldo comercial ni crédito DEMO en
   una cuenta real. Saldo insuficiente no genera recibo, compra ni entrega.
4. BEP20 crea un intento persistente con usuario, producto, cantidad y precio
   congelados. El cliente NOWPayments de simulación crea un pago individual mediante
   `httpx.MockTransport`: el POST existe únicamente dentro del transporte en memoria.
5. El extremo remoto de pruebas cambia su respuesta o emite un IPN firmado de
   prueba. Esto encola una consulta; el IPN por sí solo no autoriza una compra.
6. «Consultar pedido» utiliza el mismo conciliador que la recuperación por cola.
   Un texto/TXID arbitrario no se transforma en evidencia ni en pago.
7. Solo la política existente de conciliación puede registrar `paid`: respuesta
   `finished` coherente, identidad de solicitud, activo, cantidades exactas, neto
   suficiente, cotización vigente y recibo BEP20 independiente válido. Aquí toda
   esa evidencia procede de simuladores explícitos.
8. El trigger existente crea un único `purchase_job` para compras. El arnés lo
   despacha inmediatamente, sin esperar otro ciclo de polling.
9. Antes de comprar vuelve a consultar directamente el proveedor simulado y a
   aplicar el cálculo de precio existente. Stock, actualidad del dato, costo o
   precio diferentes dejan el trabajo en revisión sin invocar la compra.
10. El adaptador Canboso o Bite Store devuelve unidades ficticias marcadas
    `SIMULADO | ... | SIN VALOR`. Se reutilizan los normalizadores existentes;
    la lógica de los 13 formatos Bite Store no se modifica.
11. El coordinador de entrega valida propietario y pedido, utiliza la tarjeta
    original y llama a un Telegram completamente simulado. Guarda el identificador
    de mensaje sintético únicamente cuando su envío tiene resultado confirmado.

### Checkout y QR

La inspección encontró que la presentación actual utiliza **«Consultar pedido» y
«Cancelar pago»**; la dirección se copia mediante `<code>`. No aparecen los cuatro
botones enumerados en el contexto anterior del encargo. Se conserva el código de
renderizado actual y no se reintroducen controles retirados.

El arnés invoca `prepare_qr_screen` y `show_bep20_qr` sin modificarlos: una única
foto con caption, dirección completa una vez, HTML y advertencia DEMO. El destino
proviene de la solicitud simulada individual, nunca de `.env`.

Para reutilizar el contrato visual legado se proyecta `address_mode='shared'`
solo en los argumentos del renderizador. Ese valor **no se persiste** como prueba
financiera ni cambia la asociación exclusiva de `nowpayments_requests`.

La foto de transporte del arnés es un PNG blanco de 1200 × 1200 generado en
memoria, deliberadamente **no un QR decodificable**. Sirve para verificar
foto/caption/ediciones sin cargar ni publicar el QR comercial. No constituye una
prueba nueva de legibilidad o correspondencia de un QR. Las pruebas específicas
existentes del QR conservan esa responsabilidad. No se modificó la imagen original.

## Estados, atribución y separación de operaciones

- `waiting`, `confirming` y `confirmed`: siguen pendientes y no despachan compras.
- `partially_paid`, `failed`, `expired`, contextos contradictorios o neto
  insuficiente: no autorizan; el motor conserva revisión o pendiente según la causa.
- Error de formato/activo del proveedor: pendiente con motivo persistente;
  no se convierte en disponibilidad ni pago por defecto.
- Firma inválida: no entra en el inbox. IPN duplicado: no genera otra evidencia.
- IPN perdido: la cola permite recuperar mediante consulta al mismo `payment_id`.
- Dos compradores con el mismo importe: solicitudes/destinos sintéticos distintos;
  no se atribuye por importe, fecha o TXID declarado por el cliente.
- Recarga Wallet: propósito `topup`, una acreditación contable simulada y ningún
  purchase job. Compra directa: propósito `checkout`, un job y ninguna acreditación
  Wallet. No se mezclan ambos destinos.

Las direcciones exclusivas son una garantía del **simulador**, no una afirmación
sobre el comportamiento de una cuenta real de NOWPayments. Esa garantía y la
asociación verificable de factura, dirección y pago deben validarse antes de
adaptar este recorrido a producción. La dirección compartida comercial existente
no se convierte en prueba de atribución por estos cambios.

## Duplicados, fallos y reinicios

Se conservan las restricciones UNIQUE y transacciones de recibos, bindings,
Wallet y `purchase_jobs`. Las tareas usan concurrencia limitada a dos trabajos;
el contexto de entrega identifica el intento concreto, incluso con dos pedidos
simultáneos del mismo usuario.

El método `restart()` reconstruye handlers y coordinadores contra la misma base
temporal. Solo se usa tras terminar/cancelar las tareas del arnés; **nunca reinicia
el bot**. Los proveedores remotos simulados conservan sus respuestas.

| Punto de interrupción | Recuperación conservadora |
| --- | --- |
| Pago persistido, compra todavía en cola | Recuperar el job sin crear otro pago. |
| Commit financiero antes del acuse de cola | Vencer el lease y consultar de nuevo; el recibo existente impide otro efecto. |
| Compra reclamada/interrumpida o timeout | `review`, sin repetir la compra externa por suposición. |
| Compra completada, entrega `ready` | Entregar sin volver a comprar. |
| Telegram `sending` interrumpido o timeout tras posible aceptación | `review`, sin reenvío automático. |
| Mensaje con confirmación persistida | Continúa `sent`, sin nueva entrega. |

El único reintento de envío añadido es interno al **simulador** cuando este
demuestra explícitamente que no aceptó el mensaje: máximo dos intentos, sin sleeps.
Un timeout genérico no aporta esa prueba. Telegram real no ofrece una transacción
atómica con SQLite ni una garantía general de envío exactamente una vez.

## Precios, mínimos y vigencias

El precio se obtiene del cálculo existente: costo más markup global del 30 %,
con su redondeo actual; no es un margen del 30 % sobre el precio de venta.

Las pruebas usan una **cotización sintética explícita** de 1 USD/USDT y costos
conocidos cero para el camino satisfactorio. No son tarifas reales ni una
suposición de paridad para producción. Otros escenarios simulan comisión
porcentual, liquidación/retiro, costos desconocidos y mínimos variables. Si el
ingreso neto no cubre costo × 1.30, o faltan costos, no se crea el pago simulado.

Los casos 0.10 y 0.77 usan únicamente productos de fixture y mínimos dinámicos
sintéticos. No demuestran la viabilidad comercial real de esas ventas.

Se conserva el plazo interno actual de la conversación/intento (hasta 600 s).
La vigencia de costos del fixture es 250 s; la solicitud del motor se limita por
intento, costos y límite de cotización existente. Reabrir no renueva la vigencia;
cancelación o cotización vencida impiden la autorización. No se resolvió cambiando
el texto la discrepancia histórica entre plazo visual de 15 minutos e interno de
10: requiere una decisión operativa posterior y pruebas antes de activar dinero.

## Pruebas añadidas

34 métodos en `tests/test_complete_demo.py`, con subcasos para ambos proveedores,
estados remotos, importes y fallos. Cubren:

- Activación explícita, CLI desactivada por defecto y rechazo de actualizaciones externas.
- Ficha/descripción, cantidad, métodos, Wallet suficiente/insuficiente y doble clic.
- Foto/caption, controles actuales, dirección única y DEMO; texto/TXID y callbacks retirados.
- IPN inválido/duplicado/fuera de orden/perdido; API contradictoria y activo incorrecto.
- Dos compradores con igual importe y dos pedidos concurrentes del mismo propietario.
- Precios 0.10/0.77, mínimos, costos desconocidos y falta de rentabilidad.
- Cancelación, cotización vencida, stock/precio obsoleto y proveedor lento sin bloqueo global.
- Reinicios antes/después de commits, compra y entrega; recuperación sin repetir efectos.
- Timeout de proveedor, compra incierta, fallo Telegram y reintento demostrablemente seguro.
- Recarga separada de compra y ausencia de acreditación de Wallet en pago directo.
- Persistencia/auditoría, aislamiento de destinatarios y cálculo de percentiles.

Los tests anteriores no se editaron, eliminaron ni omitieron.

## Latencias

`scripts/run_complete_demo.py --run-demo --samples 20` ejecuta 20 recorridos por
método, alternando Canboso/Bite Store, y emite p50/p95 por método para:

- Autorización observada → entrega confirmada.
- Coordinación de compra al proveedor simulado.
- Coordinación de entrega Telegram simulada.

El origen se registra con `time.time_ns()` para conservarlo durante la recuperación
del arnés; las etapas usan `perf_counter_ns()`. Se agregan las muestras originales
mediante rango más próximo, sin promediar percentiles. Si un crash impide persistir
el origen, la muestra total se omite en lugar de inventarlo. No se guardan cuerpos
de entregas ni secretos en las tablas de métricas. No hay sleeps de la demo; la
espera del cliente HTTP se sustituye por un mock en este entorno aislado.

**p50/p95 observados: PENDIENTES**, porque Python no pudo iniciarse. Los percentiles
del test matemático son vectores sintéticos, no mediciones de rendimiento. Ninguna
latencia obtenida posteriormente con mocks predice blockchain, proveedores o
Telegram reales ni garantiza entrega en segundos.

## Archivos nuevos

- `tests/complete_demo_support.py`: conexiones aisladas, simuladores, despacho y métricas.
- `tests/test_complete_demo.py`: 34 pruebas de integración.
- `scripts/run_complete_demo.py`: ejecución explícita y reporte de latencias.
- `docs/FLUJO_COMPLETO_DEMO.md`: este informe.

## Validación en PowerShell

Desde la raíz del proyecto, con el mismo entorno virtual del propietario:

```powershell
# Pruebas focalizadas nuevas y capas reutilizadas
& .\.venv\Scripts\python.exe -m unittest tests.test_complete_demo tests.test_nowpayments_integration tests.test_wallet_bep20 tests.test_purchase_conversation -v

# Recorrido aislado y medidas; no envía mensajes reales ni crea pagos reales
& .\.venv\Scripts\python.exe -m scripts.run_complete_demo --run-demo --samples 20

# Suite completa y registro habitual
& .\scripts\Validar-JVSupply.ps1
```

## Pendiente antes de producción

1. Ejecutar y corregir cualquier fallo real de estas pruebas y toda la suite.
2. Validar soporte comercial, cuenta, USDTBSC, atribución de facturas y reglas de
   liquidación reales de NOWPayments; tarifas completas, mínimos y rentabilidad.
3. Resolver vigencias coherentes y la política de pagos parciales/tardíos/excesivos.
4. Acordar configuración HTTPS/IPN auténtica, gestión de secretos y reconciliación
   operativa; este arnés no abre puertos ni publica servidores.
5. Validar contratos de compra y recuperación oficiales de ambos proveedores,
   stock/precio al despacho y revisión de respuestas inciertas.
6. Validar envío privado real, recuperación, alertas operativas y respaldo/restauración
   antes de introducir movimientos comerciales. El prototipo no automatiza reembolsos
   ante compras inciertas: requiere resolución con evidencia.
7. Aprobar por separado creación real de pagos, acreditación, compras y entregas;
   conservar retiros y pagos salientes bloqueados. No hay bandera única de activación.

No se modificó `.env`, ninguna dirección, QR, base comercial, precio, catálogo,
inventario o notificación. No se consultó blockchain ni APIs financieras reales,
no se enviaron mensajes reales y no se detuvo ni reinició JV Supply.
