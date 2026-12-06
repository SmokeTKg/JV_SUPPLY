# Corrección de migraciones SQLite y validación antes del reload

## Evidencia disponible

Se informó una ejecución de 783 pruebas con cuatro errores y el mensaje `sqlite3.OperationalError: table payment_attempts already exists`.

Al comenzar esta revisión, `.runtime/ultima_prueba.log` todavía contenía la ejecución antigua de 457 pruebas. El otro registro disponible, `fallos_641.log`, era de 641 pruebas. Ninguno contenía los cuatro tracebacks de las 783. Se solicitó la salida actual para poder contrastar los nombres exactos, sin atribuir errores a pruebas no verificadas.

La inspección de cada prueba y la reproducción independiente del SQL identificaron estos cuatro recorridos afectados:

| Caso existente | Preparación y punto de fallo reproducido |
| --- | --- |
| `tests.test_account_history.AccountHistoryTests.test_migration_from_six_is_additive_idempotent_and_preserves_business_rows` | El fixture inicializa el esquema actual, retira las dos tablas de storefront y marca versión 6. `payment_attempts` sigue presente; al completar la migración se intenta crear otra vez. |
| `tests.test_account_history.AccountHistoryTests.test_failed_storefront_migration_rolls_back_without_locking_sqlite` | Primero provoca deliberadamente SQL inválido y comprueba el rollback. El error inesperado ocurre en el reintento posterior: versión 6 con la tabla de intentos ya existente. |
| `tests.test_multiprovider.MultiRestockTests.test_migration_from_five_preserves_users_inventory_and_silence` | Retira solamente la caché y marca versión 5. La migración recupera esa tabla, pero antes del commit tropieza con la tabla de intentos existente. |
| `tests.test_notifications_ui.NotificationConfigurationTests.test_version_three_migration_never_announces_historical_new_products` | Marca versión 3 en una base ya inicializada y añade un evento histórico sintético. La migración histórica se prepara correctamente, pero no llega al commit por el mismo `CREATE TABLE` no idempotente. |

Estos son recorridos reproducidos del código y del SQL, **no una afirmación de haber ejecutado los cuatro tests ni de haber leído sus tracebacks actuales**. La correspondencia con el listado exacto de la ejecución del usuario queda pendiente de disponer de ese registro.

## Causa y corrección

`initialize()` seleccionaba las migraciones únicamente por `PRAGMA user_version`. Las migraciones anteriores utilizaban `IF NOT EXISTS`, pero `payment_attempts.sql` creaba su tabla, índice y tres triggers sin esa protección. Los fixtures de migración conservaban objetos de versiones posteriores, así que un marcador antiguo hacía repetir DDL incompatible con objetos ya creados. No existe una segunda definición de `payment_attempts` en `wallet.sql`.

Se corrigieron conjuntamente los cinco objetos con `IF NOT EXISTS`. Esto no basta por sí solo: una tabla homónima podría tener columnas o restricciones incorrectas. Por eso se compara el esquema real con una referencia vacía creada en memoria desde el mismo DDL, incluidos índice y triggers. También se comprueban las claves foráneas y la integridad de los intentos. Un esquema incompatible detiene la inicialización con un error explícito; no se reemplazan tablas, registros ni restricciones existentes.

La lectura de la versión ahora ocurre **después de `BEGIN IMMEDIATE`**. Las inicializaciones concurrentes esperan el mismo bloqueo y vuelven a consultar la versión vigente. Las sentencias se ejecutan dentro de esa transacción mediante `sqlite3.complete_statement`, sin el commit implícito de `executescript()` sobre una transacción previa. Se conservan correctamente triggers, literales con punto y coma, comentarios y sentencias en la misma línea.

La versión continúa siendo **9**. Solo se actualiza después de terminar las migraciones y comprobar el esquema. Cualquier fallo revierte todos los cambios de esa inicialización y conserva el marcador anterior. La versión actual también se comprueba: un marcador 9 no oculta una protección ausente.

Las conexiones y cursores se cierran incluso si falla una sentencia o la validación, incluida la conexión de referencia en memoria. No se migra, consulta ni modifica directamente la base de producción durante este trabajo.

No se cambiaron pruebas anteriores ni lógica de saldo, métodos de demostración, precios, catálogo, proveedores, notificaciones, restock o pantallas de Telegram. Las migraciones históricas mantienen sus efectos documentados; por ejemplo, el registro de destinatarios antiguos y la supresión de anuncios históricos siguen comprobados por sus pruebas originales.

## Regresiones y resultados

Se conservaron los 783 métodos anteriores y se añadieron **16** en `tests/test_database_migrations.py`: **799 métodos definidos**.

Cubren creación desde cero, reinicialización, versiones reales 1–8, DDL anterior de pagos, marcadores antiguos con tablas posteriores, conservación de todas las filas comerciales, idempotencia del SQL, incorporación aditiva de índices/triggers faltantes al migrar, rechazo de esquemas y datos incompatibles, rollback, concurrencia, aislamiento por propietario y liberación del archivo para Windows.

Se intentaron primero las pruebas específicas y después la suite completa con el nuevo validador. El Python base sigue devolviendo **«Acceso denegado» antes de ejecutar pruebas**. Por tanto no se afirma que las 799 hayan pasado, ni que se hayan ejecutado los tests Python afectados.

Se ejecutaron estas comprobaciones auxiliares:

- 25 comprobaciones de migración SQL en memoria, reproduciendo cuatro recorridos del error original y comprobando la solución con datos sintéticos.
- 17 comprobaciones del esquema de intentos de pago.
- 15 comprobaciones del esquema de billetera.
- Comprobación léxica de los dos archivos Python nuevos/modificados y análisis sintáctico del script PowerShell.

Son verificaciones auxiliares; no sustituyen `unittest`. Ninguna abre archivos SQLite de producción, ejecuta pagos ni publica mensajes.

## Procedimiento limpio desde PowerShell

1. Detener manualmente el proceso existente con `Ctrl+C` y esperar a que termine. No cerrar indiscriminadamente todos los procesos Python.
2. Aplicar los archivos de esta corrección. No borrar SQLite, archivos WAL/SHM, el entorno ni `.env`. No hace falta cambiar dependencias.
3. Desde la carpeta del proyecto, ejecutar primero las pruebas específicas y después la suite:

```powershell
& .\scripts\Validar-JVSupply.ps1 -Focused
if ($LASTEXITCODE -ne 0) { throw 'No iniciar JV Supply: fallaron las pruebas específicas.' }

& .\scripts\Validar-JVSupply.ps1
if ($LASTEXITCODE -ne 0) { throw 'No iniciar JV Supply: la suite completa no terminó en OK.' }
```

El script usa el Python de `.venv`, sin cargar credenciales ni iniciar Telegram. Guarda toda la salida en `.runtime/ultima_prueba.log`, en UTF-8 y sin los envoltorios de error del pipeline de PowerShell. Antes de cada ejecución conserva una copia íntegra del log anterior como `ultima_prueba.<fecha-UTC>.<identificador>.log`. No elimina registros.

La terminal muestra una indicación inicial y el resumen. Ante un fallo muestra todos los tracebacks de unittest y devuelve el código de error del proceso. Si Python no arranca o termina sin confirmar `OK`, devuelve error; nunca informa que las pruebas pasaron. La salida rutinaria previa al traceback permanece disponible en el registro completo. El script está guardado con BOM UTF-8 para compatibilidad de los acentos con Windows PowerShell 5.1.

Si se prefiere ejecutar los comandos sin el validador:

```powershell
.\.venv\Scripts\python.exe -m unittest tests.test_database_migrations tests.test_database tests.test_payment_attempts tests.test_wallet.WalletMigrationTests tests.test_account_history tests.test_multiprovider tests.test_notifications_ui -q
if ($LASTEXITCODE -ne 0) { throw 'No iniciar JV Supply: revisar los errores específicos.' }

.\.venv\Scripts\python.exe -m unittest discover -s tests -q
if ($LASTEXITCODE -ne 0) { throw 'No iniciar JV Supply: revisar la suite completa.' }
```

4. Solo después de obtener `OK` en la suite completa, arrancar manualmente una única instancia con el procedimiento habitual. Este script no contiene arranque automático ni modifica la configuración activa. Las migraciones seguras se aplicarán durante esa inicialización normal del usuario; no se ejecutaron aquí sobre producción.

Para las comprobaciones SQL auxiliares opcionales:

```powershell
node .runtime/check-migration-idempotency.cjs
node .runtime/check-payment-schema.cjs
node .runtime/check-wallet-schema.cjs
```

## Archivos

- `jv_supply/db/database.py`: transacción, lectura protegida de versión, validación del esquema y cierre de recursos.
- `jv_supply/db/payment_attempts.sql`: tabla, índice y triggers idempotentes.
- `tests/test_database_migrations.py`: 16 regresiones nuevas; las 783 anteriores permanecen intactas.
- `scripts/Validar-JVSupply.ps1`: pruebas específicas o completas, logs archivados y salida de error fiable; sin arranque del bot.
- `.runtime/check-migration-idempotency.cjs`: reproducciones y verificaciones SQL en memoria.
- Este documento y los logs de los intentos reales de validación, conservando los anteriores.
