# Reparación controlada de restock y avisos privados

## Estado de esta entrega

Cambios preparados en archivos; **no se recargó, detuvo, inició ni reinició ningún
bot**. No se ejecutó polling, no se consultaron proveedores ni se enviaron avisos.
No se abrió SQLite comercial durante esta reparación. No se modificaron `.env`,
Wallet, pagos, órdenes, precios, QR, proveedores comerciales ni tareas de Windows.

Las cifras 35 pendientes y 5 inciertos son las de la auditoría anterior, no una
nueva lectura. El bot manual puede seguir avanzando por su cuenta. No se alteró
manualmente ninguno de esos registros.

**Validación completa pendiente de PowerShell.** No se afirma que un restock real
ni el ensayo integral nuevo hayan pasado: no pudo ejecutarse Python en Codex.

## Causas identificadas

La evidencia base está en `AUDITORIA_ESTADO_REAL_JV_SUPPLY.md`.

1. **Demora privada:** `PRIVATE_INTERVAL_SECONDS=60`, compartido entre proveedores
   por destinatario, limitaba el total a un aviso/minuto por persona. Se observaron
   35 avisos pendientes y antigüedad de unos 40 minutos, mientras seguían entrando
   acuses. No era una cola completamente detenida. La política permitía eventos
   de hasta una hora; bajar solamente el intervalo habría acelerado avisos antiguos.
2. **Salto local de Bite Store:** `FreshProducts` restringía inicios a 60 s con
   `wait_for_slot=False`. La reserva SQLite se toma antes de entrar al lector; un
   segundo inicio a 59.99 s encuentra 0.01 s de espera. Antes lanzaba un límite
   local, y el monitor persistía `max(intervalo,retry_after)`, otros 60 s. La
   auditoría observó `provider_cooldown` y un tramo de 120.013 s entre inicios
   exitosos. Ese camino explica un retraso evitable; falta probar si la ocupación
   concreta observada vino de ese desfase o de una lectura de navegación.
3. **No hay evidencia para culpar a bloqueos, destinatarios o caídas masivas:**
   SQLite pasó comprobaciones, hubo acuses nuevos y las sincronizaciones siguieron.
   Un slot local ocupado no es un HTTP 429. Los inciertos `delivery_unknown` no
   pueden reclasificarse como fallos seguros ni reenviarse por suposición.

La FAQ oficial de Telegram recomienda evitar más de un mensaje por segundo por
chat. El minuto era una política interna, no un mínimo exigido por Telegram.
[Fuente oficial](https://core.telegram.org/bots/faq#my-bot-is-hitting-limits-how-do-i-avoid-this).

## Corrección limitada

### Entrega privada y vigencia

- Se iguala el intervalo privado al global existente de **3 s**, persistido mediante
  los lotes. Las reservas siguen dentro de `BEGIN IMMEDIATE`; dos proveedores no
  pueden reservar dos envíos simultáneos saltándose esa puerta.
- Se conservan máximo 10 envíos por ciclo, concurrencia acotada, vigencia de la
  fotografía de 60 s, revalidación de stock al reservar, pausa global por 429,
  reintentos seguros y tratamiento de incertidumbre. No se aumenta la cuota HTTP.
- Política nueva y explícita de rapidez: solo se intenta enviar automáticamente
  un evento de **menos de 300 s**, o menos que la caducidad configurada si esta
  es más corta. Se comprueba en el despachador y de nuevo en la reserva.
- Un evento más antiguo **queda retenido como pendiente**, sin intento adicional,
  sin borrado y sin falso acuse. No bloquea avisos recientes porque el despachador
  lo omite. Los eventos futuros también quedan fuera del envío automático.
- La caducidad general existente (`RESTOCK_EVENT_MAX_AGE_SECONDS`, 3,600 s en la
  auditoría) sigue aplicándose: cuando venza, la lógica normal lo suprime y conserva
  su historial. No se reescribe la fecha para convertirlo en reciente.
- La retención por edad se deriva de fecha/estado, sin migraciones ni estados
  nuevos. Sobrevive a reinicios. No hay botón de reenvío ni liberación masiva.

Esta decisión evita que aplicar la reparación convierta los avisos de 40 minutos
en una ráfaga. Puede dejar sin envío automático un evento que sigue con stock
positivo después de cinco minutos: es una retención deliberada y visible, no una
garantía de entrega de todos los eventos. Cambiar esa política requiere revisión
explícita, no resetear fechas, intentos o estados históricos.

### Coordinación Bite Store

Si el tiempo restante del cupo local es **menor de 0.25 s**, el lector espera ese
restante antes de llamar HTTP. El intervalo real mínimo sigue siendo 60 s. Un cupo
ocupado por más tiempo conserva la respuesta de límite local. Un `Retry-After`
remoto se comprueba antes y nunca recibe esa excepción de espera corta. Se
conservan lock, coalescencia, paginación y backoff; no se crean bucles de consulta.

No se cambian `restock.py`, los intervalos configurados ni la persistencia de
reservas. La corrección cubre el desfase pequeño reproducible; no promete eliminar
cualquier retraso por competencia legítima, errores externos o navegación.

### Diagnóstico sin datos privados

`NotificationStore.statistics()` toma una fotografía transaccional de lectura:

- Última sincronización exitosa, error de sincronización y espera del próximo poll.
- Profundidad pending/retry, edad del más antiguo, recientes y retenidos por edad.
- Último **intento con acuse** persistido y tiempo de espera para un envío reciente.
- Contadores de errores/estados y métricas previas de latencia/reservas duplicadas.

El esquema no guarda `sent_at`: no se inventa la hora exacta de recepción de
Telegram. Se usa el inicio del último intento que sí terminó con message ID.
La espera es una estimación de puertas temporales, no prueba de elegibilidad,
salud de la tarea o disponibilidad actual. Los retenidos no tienen reintento
automático y muestran espera no aplicable.

`status_text()` añade cola, retención, antigüedad, último intento confirmado y
espera al diagnóstico administrativo existente, en español e inglés. El diagnóstico
de restock ya muestra la sincronización por proveedor. No se añadió comando
público, ticker de logs, nombres, tokens, referencias de clientes ni mensajes nuevos.

## Archivos

Producción, exclusivamente restock/avisos:

- `jv_supply/notifications_store.py`.
- `jv_supply/notifications_delivery.py`.
- `jv_supply/providers/rate_limit.py`.

Pruebas y documentación:

- `tests/test_notifications.py`: se conserva el caso de dos eventos simultáneos;
  ahora exige ambos acuses, separación persistida >=3 s y <60 s, y ausencia de
  duplicación al siguiente ciclo, en vez de exigir un minuto artificial.
- `tests/test_restock_repair.py`: 20 pruebas nuevas, exclusivamente temporales.
- Este documento.

No hay migraciones ni cambios en SQLite. Antes de editar se conservaron copias de
los tres archivos de producción y de la prueba ajustada en:

```text
.runtime/restock-repair-20261105-005510/
```

Son copias de código, **no un respaldo de la base comercial**. No se borraron
copias existentes. No hacer una restauración global del proyecto que revierta
otras fases.

## Pruebas definidas y resultados reales

Las 20 pruebas nuevas cubren: desfase corto, cupo local completo, Retry-After
remoto, lectores concurrentes, catálogo actualizado para ambos proveedores,
restocks sucesivos, bajadas sin avisos, espaciamiento, cola antigua retenida,
caducidad normal, reinicio, cinco inciertos sintéticos conservados, 429 de Telegram,
fallo seguro de conexión, usuario bloqueado, fallo SQLite al guardar el acuse,
diagnóstico de solo lectura, fallo de un proveedor y envío lento no bloqueante.

Los fixtures usan TemporaryDirectory, SQLite propia, proveedores AsyncMock y
Telegram simulado. Los cinco inciertos sintéticos se crean solo ahí; no se leen
ni cambian los cinco comerciales. El ensayo integral simulado comprueba foto
inicial silenciosa → 0→positivo → caché persistida → aviso con acuse → aumento →
bajada → repetición sin duplicados y ausencia de filas financieras.

Resultados desde Codex:

- `python.exe --version`: acceso denegado al Python base. No se insistió ni se
  intentó ejecutar el bot. **0 pruebas Python ejecutadas**.
- `node .runtime/check-restock-diagnostics.cjs`: terminó correctamente; **81
  sentencias SQL** del código actual preparadas y comprobaciones sintéticas de
  ámbito, ciclo, elegibilidad y acuse. No equivale a ejecutar asyncio/Python.
- `node scripts/check_wallet_bep20_schema.cjs`: **39 comprobaciones en memoria,
  39 aprobadas**, sin base comercial.
- Control léxico auxiliar de los cinco archivos Python cambiados/nuevos:
  cadenas y delimitadores balanceados. No sustituye parser, imports ni unittest.

**Total estático: 1,515 métodos de prueba** (1,495 anteriores + 20). La suite
completa y el ensayo integral nuevo quedan pendientes. No se declara el restock
reparado de extremo a extremo hasta pasar ese ensayo o comprobar un evento real.

## Aplicación por el propietario, únicamente cuando la autorice

### 1. Verificar las pruebas aisladas

No ejecutar el bot ni el supervisor como prueba. Desde la raíz:

```powershell
Set-Location -LiteralPath 'C:\ruta\a\JV-Supply'
& .\.venv\Scripts\python.exe -m unittest tests.test_restock_repair tests.test_notifications tests.test_inventory_reliability tests.test_restock_diagnostics tests.test_multiprovider tests.test_restock_store -v
if ($LASTEXITCODE -ne 0) { throw 'Detener aplicación del cambio: fallaron las pruebas focalizadas.' }
& .\scripts\Validar-JVSupply.ps1
if ($LASTEXITCODE -ne 0) { throw 'Detener aplicación del cambio: falló la suite completa.' }
```

La suite esperada, si no hubo otros cambios, define 1,515 pruebas. No modificar
expectativas adicionales para forzar OK. Si aparecen regresiones, conservar su
log y corregirlas antes del reinicio. No instalar paquetes al arrancar Windows.

### 2. Respaldar SQLite coherentemente

Verificar localmente si `DATABASE_PATH` corresponde a la ruta indicada abajo,
sin publicar `.env`. Si es otra, ajustar solo `source_path` del comando local.
La API de backup de SQLite produce una copia consistente aun con WAL; no copiar
solamente el archivo principal mientras el bot escribe. No adjuntar ni publicar
la copia: contiene datos privados.

**Comando futuro; no ejecutado durante esta tarea:**

```powershell
@'
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
import sqlite3

source_path = Path("data/jv_supply.sqlite3").resolve()
folder = Path(".runtime/backups")
folder.mkdir(parents=True, exist_ok=True)
target_path = folder / ("jv-supply-pre-restock-" + datetime.now(UTC).strftime("%Y%m%d-%H%M%S-%f") + ".sqlite3")
if target_path.exists():
    raise RuntimeError("No sobrescribir un respaldo existente")
with closing(sqlite3.connect(source_path.as_uri()+"?mode=ro", uri=True, timeout=5)) as source:
    with closing(sqlite3.connect(target_path)) as target:
        source.backup(target, pages=64, sleep=0.1)
        if target.execute("PRAGMA quick_check").fetchone()[0] != "ok":
            raise RuntimeError("Respaldo no verificado; no continuar")
print("BACKUP_SQLITE_OK")
'@ | & .\.venv\Scripts\python.exe -
if ($LASTEXITCODE -ne 0) { throw 'No continuar sin respaldo verificado.' }
```

El backup de origen es de solo lectura; el destino es un archivo nuevo. No usa
Database.initialize, credenciales ni conexiones a proveedores.

### 3. Detención manual y aplicación

1. En la terminal **real del bot manual**, el propietario solicita Ctrl+C y espera
   a que termine el cierre. Si no acaba, investigar: no usar taskkill global ni
   arrancar otra copia. Esta tarea no lo hizo.
2. Confirmar que la tarea automática permanece deshabilitada, sin habilitarla:

```powershell
Get-ScheduledTask -TaskName 'JVSupply-Autostart*' |
    Select-Object TaskPath,TaskName,State,@{Name='Enabled';Expression={$_.Settings.Enabled}}
& .\scripts\Supervisar-JVSupply.ps1 -CheckOnly
```

Si la detección es Present o Unknown, no iniciar otro proceso hasta aclararlo.
Dos Python padre/hijo no demuestran dos bots: verificar módulo/árbol desde la
cuenta autorizada. No cambiar el registro de la tarea para resolver la detección.

3. Repetir el backup coherente después del cierre, para conservar también lo que
   cambió entre la primera copia y la detención. No sobrescribir la copia anterior.
4. Los archivos de reparación ya están en el árbol de trabajo. No hace falta
   reinstalar ni migrar SQLite. Si se usa otra copia del proyecto, trasladar solo
   los archivos enumerados, nunca data, `.env`, QR o credenciales. Confirmar las
   pruebas contra esa misma versión antes de arrancar.

### 4. Reinicio único autorizado

Solo después de cierre, backup, ausencia confirmada de otra instancia y pruebas OK:

```powershell
& .\.venv\Scripts\python.exe -m jv_supply
```

Una sola terminal, sin supervisor/tarea en paralelo. El proceso anterior no fue
modificado en caliente; el nuevo proceso cargará los cambios. Esta guía no activa
ninguna operación financiera ni modifica configuración comercial.

### 5. Observación de al menos diez minutos

Mantener encendidos Windows, red y sesión. El propietario consulta el diagnóstico
administrativo existente al inicio y aproximadamente cada minuto. No ejecutar
polling adicional ni fabricar reposiciones en producción.

- Registrar en privado al menos 11 muestras desde t=0 hasta t>=600 s.
- Para cada proveedor: última consulta/éxito, edad del inventario, próximo poll y
  errores. Comprobar que siguen avanzando, también cuando otro proveedor falla.
- En Bite Store, diferenciar HTTP 429 de provider_cooldown y observar si desaparece
  el salto de minuto por desfases pequeños. Una cuota legítima ocupada sigue
  pudiendo provocar una pausa; no declarar error por todo intervalo >60 s.
- En avisos: profundidad, retenidos, antigüedad, último intento con acuse y espera.
  No esperar que los 35 antiguos se envíen rápidamente: los >300 s deben quedar
  retenidos o caducar bajo la política existente, nunca figurar enviados sin acuse.
- Conservar los cinco inciertos previos; si aparecen nuevos, revisar antes de
  intervenir. No ponerlos en pending ni repetir el envío.
- Si ocurre una reposición natural, correlacionar privadamente proveedor/ID,
  transición de stock, evento, acuse, contenido y apertura del producto correcto.
  Comprobar un aviso por evento/destinatario y ningún aviso de reposición por una
  bajada. Un cambio posterior de stock puede modificar la ficha legítimamente.
- Medir detección→intento/acuse cuando exista evidencia; no prometer segundos
  garantizados. Si no ocurre una reposición real, anotar esa limitación. Un ensayo
  simulado aprobado no equivale a comprobar una API real en esa ventana.

Ante repetición de inciertos, duplicados visuales, stock falso o cola reciente que
no avanza, conservar evidencia saneada y detener manualmente de forma controlada
si corresponde. No descargar la cola masivamente ni borrar eventos para ocultarlo.

### 6. Reversión de código, sin restaurar datos financieros

No hay cambios de esquema. La reversión normal consiste en detener manualmente el
bot reparado y recuperar **solo los tres archivos de producción** de su copia
previa, manteniendo la base y todos los eventos producidos desde el reinicio.

```powershell
# Solo después de detener manualmente y confirmar que no hay otra instancia.
$sourceBackup = '.runtime/restock-repair-20261105-005510'
$files = @(
    'jv_supply/notifications_store.py',
    'jv_supply/notifications_delivery.py',
    'jv_supply/providers/rate_limit.py'
)
foreach ($file in $files) {
    $saved = Join-Path $sourceBackup $file
    if (-not (Test-Path -LiteralPath $saved)) { throw 'Falta copia previa; no continuar.' }
}
foreach ($file in $files) { Copy-Item -LiteralPath (Join-Path $sourceBackup $file) -Destination $file }
```

Las pruebas nuevas se conservan como regresión; podrán fallar contra el código
antiguo precisamente porque exigen el comportamiento reparado. No eliminarlas ni
debilitarlas para validar una reversión. Mantener la documentación del rollback y
no declarar reparada la versión antigua. Volver al límite privado de 60 s recupera
también la demora anterior: revisar la cola y no prometer rapidez con esa versión.

No restaurar automáticamente el backup de SQLite: podría perder eventos, acuses u
operaciones posteriores. Una restauración por desastre requiere un procedimiento
separado, bot detenido y autorización específica. No hacer git reset/clean global,
no borrar historial y no reenviar inciertos durante la reversión.

## Pendiente para cerrar la reparación

Ejecutar Python focalizado y suite completa, resolver cualquier regresión real,
aprobar aplicación y política de retención, aplicar un único reinicio manual y
observar diez minutos. Confirmar un evento real o el ensayo controlado integral
antes de declarar validación de extremo a extremo. Nada de ello se simula como
ya realizado en esta entrega.
