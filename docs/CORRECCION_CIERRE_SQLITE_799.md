# Cierre de conexiones SQLite: dos fallos de las 799 pruebas

## Tracebacks comprobados

Se leyó completo el registro de la ejecución de 799 pruebas, con duración de 96.652 segundos. Los dos fallos son subcasos de un mismo método:

`tests.test_restock_store.RestockStoreTests.test_legacy_sqlite_files_are_released_before_temporary_directory_cleanup`

| Subcaso | Fallo confirmado | Causa |
| --- | --- | --- |
| `scenario='success'` | Línea 241, `AssertionError: 6 != 4` | El contador antiguo suma también las dos referencias en memoria creadas por la validación del esquema. |
| `scenario='query_exception'` | Línea 241, `AssertionError: 6 != 4` | La consulta provoca y captura su excepción prevista, pero luego falla el mismo contador global obsoleto. |

No aparece un segundo método diferente ni otro traceback de SQLite en esa ejecución. El subcaso `fixture_exception` conserva una sola conexión y no produjo fallo.

## Procedencia de las conexiones

La prueba intercepta globalmente `sqlite3.connect`, conservando referencias a todas las conexiones para no depender del recolector de basura. En cada recorrido normal se abren:

- Una conexión al archivo para construir el fixture antiguo.
- Dos conexiones al archivo, una por cada llamada a `Database.initialize()`.
- Una conexión al archivo para la consulta final.
- Dos conexiones adicionales a `:memory:`, una por inicialización, desde `validate_payment_schema()`.

Las referencias en memoria permiten contrastar tabla, índice y triggers de `payment_attempts` con el DDL oficial del proyecto. No son otra apertura del archivo temporal y no proceden del motor de restock ni de una operación de billetera.

El código de producción cierra las referencias con `contextlib.closing`; las conexiones al archivo utilizan `finally: connection.close()`. Ambos mecanismos incluyen las salidas por excepción. No se identificó un cambio de producción necesario. La confirmación dinámica del cierre sigue dependiendo de ejecutar las pruebas en un Python accesible.

## Corrección de la prueba

Solo se modificó `tests/test_restock_store.py`:

1. El rastreador conserva el destino junto a cada conexión real.
2. Antes de comprobar cantidades, exige que **cada conexión**, de archivo o memoria, rechace `SELECT 1` con `sqlite3.ProgrammingError`. Una conexión abierta falla explícitamente indicando su destino.
3. Mantiene la aserción original de **cuatro conexiones al archivo**, o una si falla la preparación del fixture. Comprueba que todas apuntan exactamente al archivo temporal previsto.
4. Exige una referencia en memoria por cada inicialización intentada, sin cambiar simplemente el total de cuatro a seis ni ignorar conexiones adicionales.
5. Conserva la comprobación de cursor cerrado, el borrado real del archivo y la limpieza del directorio mientras se retienen las referencias a las conexiones. Los cierres de emergencia de `ExitStack` ocurren después de estas aserciones, así que no pueden ocultar una fuga.
6. Añade el subcaso `validation_exception`: provoca un error dentro de la inspección de la referencia en memoria, comprueba que se propaga, reintenta la inicialización y exige el cierre de todas las conexiones antes de limpiar el archivo.

Se mantienen **799 métodos de prueba**: no se eliminó ni renombró ninguno; se amplió la cobertura mediante un subcaso adicional. Las migraciones, las APIs, los datos financieros, los precios, la billetera y el restock permanecen intactos.

## Validación realizada

Se intentó primero el método afectado y después la suite completa. Ambos intentos quedaron bloqueados antes de ejecutar pruebas porque el intérprete base devuelve **«Acceso denegado»**. No se afirma que las 799 hayan pasado.

El validador existente archivó una copia íntegra del log original de las 799 pruebas en `.runtime/ultima_prueba.<fecha-UTC>.<identificador>.log`. El archivo `.runtime/ultima_prueba.log` contiene el intento posterior de suite completa y su error de acceso, con código de salida distinto de cero. No se ocultó ni eliminó la evidencia anterior.

Desde PowerShell, ejecutar:

```powershell
.\.venv\Scripts\python.exe -m unittest tests.test_restock_store.RestockStoreTests.test_legacy_sqlite_files_are_released_before_temporary_directory_cleanup -v
if ($LASTEXITCODE -ne 0) { throw 'Revisar el cierre de conexiones SQLite antes de continuar.' }

& .\scripts\Validar-JVSupply.ps1
if ($LASTEXITCODE -ne 0) { throw 'No iniciar JV Supply: la suite completa no terminó en OK.' }
```

El segundo comando ejecuta `unittest discover -s tests -q` y guarda su salida completa. No inicia el bot. Durante esta corrección no se abrió SQLite de producción, no se enviaron notificaciones y no se activaron pagos.
