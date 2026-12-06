# Billetera USD y preparación de solicitudes — Fase 1

## Auditoría de la base anterior

El proyecto separa catálogo y proveedores (`catalog_service`, `providers`), vistas
de Telegram (`store_ui`, `account_ui`, `catalog_delivery`), consulta Buy Now,
repositorios SQLite y monitor/cola de restock. Se mantienen esas responsabilidades.

La versión 7 guardaba usuarios en `users`, pedidos en `orders`, metadatos de entrega
en `order_details` y un libro de importes con signo en `wallet_movements`. El saldo
se calculaba con Decimal por moneda. Ya existían claves únicas para movimientos
y pedidos, pero no billeteras explícitas, estados de solicitudes o auditoría de
operaciones. No había cobros ni compras implementados.

## Persistencia y compatibilidad

La migración aditiva **7 → 8** añade `wallets`, `wallet_operations`, `wallet_audit`
y restricciones/triggers. No recrea ni cambia columnas o importes del libro original.
La versión centralizada se publica como `SCHEMA_VERSION`.

Cada usuario existente recibe metadatos de billetera USD; un trigger crea la
billetera al registrar nuevos usuarios. No se insertan movimientos de saldo cero.
Crear o volver a consultar una billetera no inventa créditos.

El saldo USD usa los importes del libro existente con aritmética exacta. Las
solicitudes pendientes, rechazadas o canceladas no participan en esa suma. Las
monedas históricas distintas de USD se conservan en sus registros y en las
consultas anteriores; no se hace una conversión implícita.

Los registros antiguos se muestran como **Registrado (histórico)**. No se les
atribuye una confirmación externa de pago ni un administrador que no se registró.
Sus referencias públicas son `LEG-<id>`, sin exponer claves de idempotencia.

Si el libro USD tiene importes inválidos, signos incoherentes, fracciones de centavo
o un saldo negativo, se bloquean las operaciones y se informa de revisión interna.
No se transforma ese saldo en cero ni se corrige el historial automáticamente.
Los datos históricos permanecen intactos y requieren conciliación autorizada.

Los movimientos nuevos deben pasar por el repositorio: modificar directamente el
libro histórico mediante SQL es mantenimiento privilegiado y queda fuera de la
interfaz del bot. Los nuevos movimientos vinculados y su auditoría son inmutables.

## Seguridad de las operaciones

Los importes nuevos se almacenan como **centavos enteros**, con límite de magnitud
y hasta dos decimales; se rechazan flotantes, valores no finitos y cantidades no
positivas. El libro conserva su representación textual decimal por compatibilidad.

`admin_adjustment` exige un actor de `ADMIN_IDS`, motivo y clave de idempotencia.
Solo existe como API interna; ningún comando, callback ni menú público la llama.
Los débitos internos no pueden dejar un saldo negativo. La misma referencia con
otro importe, tipo o motivo se rechaza; repetirla sin cambios devuelve la operación
original. La clave se separa por usuario.

Una transacción `BEGIN IMMEDIATE` cubre la comprobación de saldo, movimiento,
operación y auditoría. Los escritores concurrentes se serializan según el
[modelo de transacciones de SQLite](https://www.sqlite.org/lang_transaction.html).
La conexión se cierra tanto al confirmar como al fallar; no se ignoran errores de
limpieza. Un fallo de auditoría o de vínculo revierte también el movimiento.

Las transiciones terminales y los importes de operaciones son inmutables. La base
prohíbe confirmar recargas en esta fase. Rechazar requiere administración interna;
cancelar una solicitud registrada exige su propietario. Los borradores sin
confirmar no son operaciones monetarias y se descartan sin crear un movimiento.

## Mi saldo y movimientos

```text
JV Supply | Mi saldo

Saldo disponible: $0.00 USD
```

Los únicos botones de esa ficha son **Historial de movimientos** y **Menú
principal**. El importe se calcula con los movimientos reales del usuario.

El historial muestra cinco operaciones por página, fecha UTC, importe, tipo,
estado y referencia. Incluye solicitudes y movimientos sin contar dos veces una
operación confirmada. Si está vacío informa «Aún no tienes movimientos».
Aquí se conserva el acceso **Recargar saldo**. Los callbacks no reciben un ID de
otro cliente: usan siempre la identidad autenticada del chat privado.

## Solicitudes sin dinero real

El archivo .env activo no se modificó. Se agregan al ejemplo:

```dotenv
TOPUP_REQUESTS_ENABLED=false
TOPUP_MIN_USD=1.00
TOPUP_MAX_USD=500.00
```

Con el valor predeterminado false, Recargar saldo explica que todavía no está
disponible y que no debe enviarse dinero. No recibe importes ni crea solicitudes.

`TOPUP_REQUESTS_ENABLED=true` permite **únicamente recopilar intenciones**, no
habilita pagos o recargas reales. El recorrido preparado es:

Recargar saldo → importe → Confirmar solicitud → Pendiente.

Se aceptan punto o coma decimal, con hasta dos decimales y dentro de los límites.
No hay direcciones, cuentas bancarias, facturas ni instrucciones de transferencia.
Una solicitud confirmada por el usuario sigue **pendiente** y no acredita saldo.
El identificador mostrado es una referencia interna de la solicitud.

Los borradores duran diez minutos y se aíslan por usuario/chat. Confirmaciones
repetidas, incluso después de reiniciar, recuperan la misma solicitud persistida.
Los callbacks se validan por token y mensaje. Comandos, reenvíos, mensajes editados
y respuestas a otros mensajes no se interpretan como importes del flujo.

Entrar a Buy Now descarta el borrador de recarga; entrar a recargas descarta la
consulta Buy Now. Los comandos normales conservan las preferencias de tienda y
limpian únicamente el estado transitorio. Todos los textos nuevos tienen español
e inglés y respetan la preferencia persistida.

## Preparación de la Fase 2

`purchase_funds(user_id, total)` devuelve saldo, total, suficiencia y autorización
de pago desactivada; solo admite USD y no modifica datos. Tener saldo suficiente
no autoriza la compra: `can_pay` es false. `debit_purchase` y `confirm_topup` fallan
expresamente con operaciones financieras desactivadas.

Buy Now conserva sus dos métodos de demostración y termina sin transacciones.
No se crearon pedidos ni entregas, y no cambian precios, margen del 30 %, inventario,
proveedores, destinatarios, notificaciones ni la cola de restock.

La Fase 2 deberá aportar autorización explícita, método real, verificación del
cobro, conciliación e idempotencia externa. También deberá implementar el débito y
pedido en una misma transacción, con recuperación segura ante errores y pedidos
al proveedor. Esta fase no incorpora esas operaciones.

## Archivos

Nuevos: `jv_supply/db/wallet.sql`, `jv_supply/wallet_ui.py`, `tests/test_wallet.py`,
`tests/test_wallet_ui.py`, este documento y `.runtime/check-wallet-schema.cjs`.

Modificados: `jv_supply/wallet.py`, `account_ui.py`, `bot.py`, `config.py`, `i18n.py`,
`jv_supply/db/database.py` y `.env.example`. Se adaptan las expectativas de versión
y de la ubicación de Recargar saldo en `test_database.py`, `test_account_history.py`,
`test_notifications_ui.py`, `test_restock_store.py`, `test_multiprovider.py` y
`test_native_commands.py`, manteniendo sus métodos y comprobaciones de seguridad.

## Validación

Se conservan los **691 métodos anteriores** y se añaden **51**: **742 definidos**.
Cubren creación, aislamiento, centavos exactos, idempotencia, concurrencia,
sobregiros, auditoría, historial, estados, reinicios, migración y rollback, permisos,
comandos, idiomas y separación de Buy Now/recargas. Usan SQLite temporal y mocks.

Se intentan las pruebas Python nuevas y la suite completa. En este entorno Python
devuelve **Acceso denegado** antes de ejecutar pruebas; no se afirma que pasaron.
El control léxico es estático y no sustituye una ejecución de Python.

El verificador Node ejecutó **15 comprobaciones SQL reales en memoria**, sin abrir
SQLite de producción. Esto verifica migración SQL, restricciones, vínculos,
auditoría, claves únicas, inmutabilidad y rollback; no ejecuta el repositorio Python.

Desde PowerShell, sin tener otra instancia del bot arrancando:

```powershell
& .\.venv\Scripts\python.exe -m unittest tests.test_wallet tests.test_wallet_ui tests.test_database tests.test_account_history tests.test_native_commands tests.test_notifications_ui tests.test_restock_store tests.test_multiprovider -v
& .\.venv\Scripts\python.exe -m unittest discover -s tests -q
if ($LASTEXITCODE -ne 0) { throw 'No iniciar el bot: validar las pruebas primero.' }
node .runtime/check-wallet-schema.cjs
```

La migración está preparada y se aplicará mediante el arranque habitual, después
de validar las pruebas y conservar una copia de seguridad de los datos existentes.
No se aplicó sobre producción durante esta tarea. No se inició el bot ni se
enviaron notificaciones. Para revisar la interfaz con la configuración predeterminada,
usa /saldo → Historial de movimientos → Recargar saldo; debe informar que las
recargas siguen desactivadas.
