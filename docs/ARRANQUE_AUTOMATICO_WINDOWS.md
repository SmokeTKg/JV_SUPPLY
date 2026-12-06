# Arranque automático de JV Supply en Windows

Preparado el 4 de noviembre de 2026. **No se creó ni activó ninguna tarea. No se
detuvo, reinició ni ejecutó el bot durante esta preparación.**

## Qué se encontró y qué se añadió

El proyecto tenía `scripts/Validar-JVSupply.ps1`, dedicado a validación; no se
encontró un supervisor ni una tarea de arranque instalable en los scripts revisados.
Se conserva el comando actual y su directorio de trabajo:

```text
C:\ruta\a\JV-Supply\.venv\Scripts\python.exe -m jv_supply
WorkingDirectory: C:\ruta\a\JV-Supply
```

Archivos nuevos:

- `scripts/Supervisar-JVSupply.ps1`: entrada de supervisión y diagnóstico sin arranque.
- `scripts/Configurar-Arranque-JVSupply.ps1`: vista previa por defecto; `-Install`
  registra la tarea únicamente cuando el propietario lo autorice y lo ejecute.
- `scripts/Controlar-Arranque-JVSupply.ps1`: estado, pausa, reanudación y habilitación.
- `scripts/Test-Arranque-JVSupply.ps1`: ensayo con hijos PowerShell ficticios.
- `scripts/windows/JVSupply.Supervision.psm1`: bloqueo, control, logs y reintentos.
- `scripts/windows/JVSupply.Process.cs`: Job Object y creación segura del árbol hijo.
- Este documento.

Los scripts PowerShell usan UTF-8 con BOM para Windows PowerShell 5.1. No se
modificó código Python, `.env`, proveedores, Wallet, pagos ni datos comerciales.

## Comportamiento del supervisor

1. Obtiene un mutex global por proyecto y un bloqueo exclusivo de archivo en
   `.runtime/supervision.lock`. El bloqueo de archivo también evita duplicados si
   la misma carpeta se accede mediante otro alias. No elimina locks por antigüedad:
   Windows libera los handles al terminar el proceso.
2. Comprueba si hay `python*.exe`/`py.exe` ejecutando el módulo `jv_supply`. Solo
   inspecciona metadatos, no imprime líneas de comandos. Un padre y su hijo Python
   pueden producir dos registros del mismo árbol: eso no implica dos bots.
3. Si encuentra un bot ya activo, **termina sin iniciar otro y sin adoptarlo**.
   No mata ni reinicia la instancia manual existente. La recuperación posterior
   solo cubre el árbol que llegue a lanzar el supervisor.
4. Si CIM no permite comprobar procesos, o una línea de comandos Python es
   inaccesible, falla cerrado: **no inicia Python**. Un Python ajeno cuya identidad
   no pueda verificarse puede bloquear el arranque por precaución.
5. Crea el hijo suspendido, lo asigna a un Job Object privado y después lo reanuda.
   Los descendientes de `.venv` quedan dentro de ese árbol. No se utiliza una lista
   de PIDs ajenos para detener procesos.
6. Si el árbol termina sin petición de pausa, registra el código de salida y espera
   15, 30, 60, 120, 240 y hasta 300 segundos entre intentos. Tras cinco minutos de
   funcionamiento se reinicia el contador de fallos rápidos. También un exit 0
   sin pausa se considera fin inesperado del servicio.
7. Entre reintentos vuelve a comprobar otras instancias y la pausa. No instala
   paquetes, activa el venv, ejecuta pruebas ni modifica configuraciones al arrancar.

Los procesos se crean sin ventana. Se conserva un handle al Job, con
`JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`: si el supervisor desaparece, Windows termina
su árbol, evitando un bot huérfano antes de un posible reinicio. No existe fallback
que deje un hijo ejecutándose sin esa protección.
[Job Objects de Microsoft](https://learn.microsoft.com/en-us/windows/win32/procthread/job-objects),
[CreateProcessW](https://learn.microsoft.com/en-us/windows/win32/api/processthreadsapi/nf-processthreadsapi-createprocessw).

### Alcance de la exclusión

El mutex, el lock y `IgnoreNew` impiden supervisores simultáneos en las rutas
gestionadas. La inspección bloquea el arranque ante un bot manual ya visible.
**No hay una exclusión obligatoria dentro del entrypoint Python:** otro operador
todavía podría lanzar manualmente un bot justo después de la comprobación, o usar
un wrapper personalizado que oculte el módulo. No se afirma una garantía absoluta
frente a esos arranques externos no cooperativos. Una vez instalado, utilizar
exclusivamente estos scripts/la tarea; no ejecutar `python -m jv_supply` en paralelo.

## Registros y privacidad

- `.runtime/supervision/YYYY-MM-DD.jsonl`: UTC, código de evento, código numérico
  de error/salida, PID del hijo propio y espera antes del reintento.
- `.runtime/supervision-control.json`: marcador del proyecto y pausa persistente,
  escrito mediante reemplazo atómico. No contiene contraseñas ni claves.
- `.runtime/supervision.lock`: archivo del bloqueo, sin datos comerciales.
- `.runtime/supervision-test-*`: evidencia de los ensayos; se conserva, no se borra
  automáticamente ni se utiliza como configuración del bot.

**No se captura stdout/stderr del bot:** se dirige a NUL para no guardar mensajes,
credenciales o información financiera que pudiera aparecer en una salida imprevista.
Se registran fallos del proceso/códigos Win32, no cuerpos ni excepciones privadas.
Esto limita el diagnóstico de errores internos de la aplicación en segundo plano.
Usar `/restock_status` y las herramientas administrativas existentes para su estado;
una investigación manual posterior requiere coordinar primero la pausa del supervisor.

No hay limpieza automática de logs. Observar el espacio de disco y acordar retención
o archivado manual. No borrar SQLite, backups o historial para resolver un error de
supervisión. `.runtime` ya está excluido de Git.

## Verificación sin interrumpir el bot actual

Desde **PowerShell de la cuenta real del propietario**, sin necesidad de VS Code:

```powershell
Set-Location -LiteralPath 'C:\ruta\a\JV-Supply'
& .\scripts\Supervisar-JVSupply.ps1 -CheckOnly
& .\scripts\Configurar-Arranque-JVSupply.ps1
& .\scripts\Test-Arranque-JVSupply.ps1
```

`-CheckOnly` no ejecuta Python ni toca SQLite. `ProcessDetection` significa:

- `Present`: hay un bot detectado; un arranque supervisado lo respetará y saldrá.
- `Clear`: no se detecta otro módulo en los procesos inspeccionables.
- `Unknown`: falta evidencia; no autorizará arrancar y el diagnóstico devuelve 2.

`PythonExists=True` solo confirma el archivo, no los permisos de ejecución ni la
validez del intérprete base del venv. No se ejecuta el bot para comprobarlo.

El ensayo utiliza únicamente procesos `powershell.exe` con `exit 7` o una espera
ficticia. No consulta procesos reales por CIM, no carga `.env`, no invoca Python,
no abre SQLite y no registra tareas. Las esperas de reinicio se sustituyen por un
registro de los segundos solicitados; la prueba de backoff no consume 45 segundos.

No ejecutar `Supervisar-JVSupply.ps1` sin `-CheckOnly` como una prueba inocua:
ese comando sí está diseñado para arrancar el bot cuando resulte seguro.

## Tarea propuesta e instalación futura

La vista previa muestra un nombre derivado de la ruta, `JVSupply-Autostart-...`.
Se usará la cuenta que ejecute la instalación: **no instalar desde la cuenta
de sandbox de Codex, SYSTEM ni otro usuario distinto del propietario**.

Propiedades preparadas:

| Propiedad | Valor |
| --- | --- |
| Disparador | Inicio de sesión del propietario, retraso 20 s |
| Programa | Ruta absoluta de Windows PowerShell 5.1 |
| Acción | `Supervisar-JVSupply.ps1` con ruta absoluta, sin perfil y ventana oculta |
| Directorio de trabajo | Raíz absoluta de JV Supply |
| Identidad | Interactive, privilegios Limited, sin contraseña guardada |
| Instancias | IgnoreNew |
| Límite de ejecución | Sin el corte automático habitual por duración |
| Si falla el supervisor | Hasta tres reintentos, separados por dos minutos |
| Batería | Puede iniciar/continuar; no modifica el plan energético de Windows |

[Settings del Programador](https://learn.microsoft.com/en-us/powershell/module/scheduledtasks/new-scheduledtasksettingsset),
[principal de la tarea](https://learn.microsoft.com/en-us/powershell/module/scheduledtasks/new-scheduledtaskprincipal).

**Solo cuando el propietario autorice activar el inicio automático: tiempo futuro.**

```powershell
Set-Location -LiteralPath 'C:\ruta\a\JV-Supply'
& .\scripts\Configurar-Arranque-JVSupply.ps1 -Install
```

La instalación registra/habilita para próximos inicios de sesión, pero no inicia
inmediatamente el bot. No se usa `-Force`: una tarea existente no se reemplaza.
Si Windows deniega registrar tareas, revisar permisos con el propietario; si hace
falta elevación, utilizar la misma cuenta. No almacenar su contraseña en scripts.

Para un primer arranque manual de la tarea **posteriormente autorizado**, cuando
ya no exista una instancia manual:

```powershell
$taskName = (& .\scripts\Configurar-Arranque-JVSupply.ps1).TaskName
Start-ScheduledTask -TaskName $taskName
```

Si sigue activo el bot manual, el supervisor saldrá sin adoptarlo; no habrá
recuperación automática de esa instancia manual. La transición debe coordinarla
el propietario, o realizarse en el próximo inicio de sesión. No se hizo ahora.

## Verificar, detener y desactivar

```powershell
# Lectura: no inicia ni detiene el bot.
& .\scripts\Controlar-Arranque-JVSupply.ps1 -Action Status
$taskName = (& .\scripts\Configurar-Arranque-JVSupply.ps1).TaskName
Get-ScheduledTask -TaskName $taskName
Get-ScheduledTaskInfo -TaskName $taskName
Get-Content -LiteralPath (Join-Path '.runtime\supervision' ([DateTime]::UtcNow.ToString('yyyy-MM-dd')+'.jsonl')) -Tail 20
```

Si `TaskState=NotFoundOrUnavailable`, no se ha demostrado si falta la tarea o si
no hay permiso para inspeccionarla. No tratarlo como prueba de un bot detenido.

Cuando se autorice detener **el bot supervisado**:

```powershell
& .\scripts\Controlar-Arranque-JVSupply.ps1 -Action Stop
```

Solicita pausa persistente. El supervisor la comprueba aproximadamente cada medio
segundo mientras sigue al hijo y cada segundo durante backoff, luego termina
**solo su Job** y sale sin relanzar. Si el bot es manual y ajeno al supervisor,
no lo detiene. No actúa por PIDs guardados que puedan haberse reutilizado.

La detención del Job es una terminación del proceso, **no un shutdown graceful
de Telegram**. Puede dejar envíos en estado incierto, que deben conservarse para
la recuperación/revisión existente. No se modificó Python para añadir un canal
de cierre cooperativo. No detener durante trabajo sensible sin coordinación.

Para desactivar la tarea ya instalada y solicitar pausa:

```powershell
& .\scripts\Controlar-Arranque-JVSupply.ps1 -Action Disable
```

Para reanudar posteriormente:

```powershell
# Si la tarea está deshabilitada, Enable la habilita y quita la pausa.
& .\scripts\Controlar-Arranque-JVSupply.ps1 -Action Enable
# Si solo se pausó, Resume quita la pausa sin habilitar una tarea deshabilitada.
& .\scripts\Controlar-Arranque-JVSupply.ps1 -Action Resume
# Ninguno inicia el proceso inmediatamente. Iniciar la tarea solo cuando corresponda.
```

No terminar indiscriminadamente `python.exe`, no usar `taskkill /IM python.exe`,
no borrar locks ni saldos para forzar un arranque. Si se mueve el proyecto,
coordinar la tarea anterior y preparar otra configuración: cambian rutas e identidad
del control. No sobrescribir marcadores incompatibles automáticamente.

## Resultados reales y limitaciones pendientes

- Analizados los cinco archivos PowerShell mediante el parser de PowerShell:
  cero errores de sintaxis en la revisión final; repetir tras cualquier edición.
- Ensayo ampliado completado con **25 comprobaciones OK** en Windows: detección sintética,
  formas de invocar el módulo, mutex/lock, pausa/reanudación, fallo de detección,
  respeto de bot existente, tres reinicios ficticios, códigos de salida/backoff,
  detención sin relanzar y aislamiento entre dos Jobs ficticios.
- Se compiló y ejercitó el helper Win32 con hijos ficticios. No se lanzó Python.
- Vista previa generada sin registrar tarea. Diagnóstico real: archivo Python
  presente y detección `Unknown`, porque CIM devuelve «Acceso denegado» en Codex.
- Las 1,495 pruebas Python se conservan; no se ejecutaron ni se añaden al arranque.
  Las 25 comprobaciones PowerShell son un ensayo separado, no otro total unittest.

Pendiente: comprobar CIM desde la cuenta del propietario, permisos de la tarea,
ejecución real del venv y primer inicio de sesión autorizado. La identidad vista
en Codex es la del sandbox, no la cuenta que debe instalar la tarea. No se afirma
que ya esté instalada ni que el arranque real esté validado.

El ordenador debe estar encendido, la cuenta debe iniciar sesión y debe haber
conectividad. No funciona con el equipo apagado; no evita suspensión/hibernación
ni configura autologin. Tras cerrar sesión puede terminar el proceso Interactive.
La recuperación cubre procesos que terminan, no diagnostica un bot vivo pero
bloqueado. Depende de permisos Win32, Add-Type y políticas de la cuenta; ante un
fallo de esas protecciones no arranca sin ellas. Respetar políticas corporativas
de firma/ejecución: no se usa ExecutionPolicy Bypass ni se desactivan controles.

## Investigación de la salida 3221225786 / 0xC000013A

### Evidencia disponible y límite de la conclusión

El propietario informa una tarea llamada `JVSupply-Autostart`, que pasa de Running
a Ready con `LastTaskResult=3221225786`. En la revisión, el único registro de
supervisión disponible, `.runtime/supervision/2026-11-05.jsonl`, contiene:

- `supervisor_started`: 2026-11-05 00:04:12.752 UTC.
- `child_started`: 2026-11-05 00:04:13.346 UTC.
- Ningún `child_exited`, `restart_wait`, `supervisor_error`, pausa o fallo CIM posterior.

Esas horas equivalen al 4 de noviembre, 18:04, en Honduras. El registro no incluye
el nombre de la tarea ni el PID del supervisor; por tanto, no demuestra por sí
solo que corresponda a la ejecución afectada, ni cuándo terminó. No existe una
marca periódica de actividad. El silencio del archivo durante un funcionamiento
normal tampoco prueba que el monitor esté detenido.

Microsoft define `0xC000013A` como `STATUS_CONTROL_C_EXIT`, terminación de tipo
Ctrl+C. **El código por sí solo no identifica quién la provocó**, ni demuestra
que alguien pulsara Ctrl+C, que fallara Python o que el Programador aplicara un
límite de duración. Un proceso también puede devolver explícitamente ese código.
[NTSTATUS de Microsoft](https://learn.microsoft.com/en-us/openspecs/windows_protocols/ms-erref/596a1078-e883-4972-9bbc-49e60bebca55).

Las consultas de tareas y eventos desde Codex fueron denegadas/no disponibles.
Falta correlacionar la hora de finalización y la instancia de tarea con sus eventos
de Windows. **No se ha identificado una causa raíz suficiente para cambiar el
supervisor o la configuración real.** No se han modificado esos componentes.

### Resultado de revisar los scripts

| Comprobación | Resultado |
| --- | --- |
| Lanzamiento del hijo | `CREATE_NO_WINDOW | CREATE_SUSPENDED`, handles de entrada/salida a NUL; asignación al Job antes de reanudar. No hay llamada que genere Ctrl+C. |
| Consola del supervisor | PowerShell oculto no equivale a un servicio independiente de la sesión. Falta conocer la acción y el contexto reales registrados. |
| Árbol del proceso | Se sigue `activeProcesses` del Job, no solo al lanzador `.venv`. Un descendiente vivo mantiene la supervisión. |
| Fin inesperado del hijo | Se registra y reintenta con backoff, incluido el código `0xC000013A`. No se propaga su código como salida del supervisor. |
| CIM | Se consulta antes de cada lanzamiento, no periódicamente mientras el hijo está activo. Si falla, registra `process_detection_unavailable` y sale con 2. No coincide con el código informado. |
| Otra instancia | Se respeta, registra `existing_bot_no_takeover` y sale con 0. No explica por sí sola `0xC000013A`. |
| Pausa | Es persistente y produce salida normal. No se encontró un archivo de pausa en la revisión. No se creó ninguno. |
| Excepciones | Hay capturas y liberación de recursos, pero una terminación forzada del host no garantiza ejecutar catch/finally ni escribir el último log. |
| Host desaparecido | `KILL_ON_JOB_CLOSE` termina su árbol. Esto evita huérfanos, pero explica que el bot también desaparezca si muere el supervisor. No es evidencia del origen del cierre. |
| Límites de tarea | Los valores comunicados descartan el límite de duración/batería como explicación evidente; no sustituyen la inspección de la tarea real. |
| Reinicio de tarea | Lo gestiona Windows, fuera del bucle del script. Falta comprobar si hubo cancelación externa, cierre de sesión o intentos de recuperación. |

`CREATE_NO_WINDOW` evita una consola al crear el hijo, pero la propia aplicación
puede crear/adjuntar una después. El ensayo PowerShell ficticio verifica que no
comparte la consola del ensayo; no se ejecutó Python para investigar su runtime.
[Flags oficiales de creación](https://learn.microsoft.com/en-us/windows/win32/procthread/process-creation-flags).

La hipótesis compatible con los datos es una interrupción del host o de su contexto
de sesión, no demostrada aún. Investigar: cierre/cancelación de consola, fin de
sesión, terminación solicitada al Programador, wrapper de lanzamiento distinto del
previsto o cierre externo. Suspensión/reinicio deben correlacionarse con eventos;
el mero silencio de Telegram no permite distinguirlos.

### Ensayo ampliado, sin bot ni señales reales

```powershell
& .\scripts\Test-Arranque-JVSupply.ps1
```

Además de las 20 comprobaciones originales, hay cinco nuevas:

1. Conservación de `0xC000013A` devuelto por un hijo PowerShell ficticio.
2. El supervisor reintenta después de esa salida, sin finalizar por ese código.
3. El hijo ficticio no comparte la consola del proceso de ensayo.
4. Un lanzador ficticio que termina deja su Job activo si vive su descendiente.
5. La detención de ese Job termina también su descendiente propio.

Resultado real: **25 comprobaciones OK**, en aproximadamente 8.7 segundos en
Codex. No se envió Ctrl+C, no se adjuntó ninguna consola y no se mataron procesos
existentes. Devolver un código sintético **no reproduce la señal ni el cierre de
sesión real**. Los ensayos iniciales detectaron errores en el nuevo probe de
consola; se corrigió el probe antes del resultado final. No se cambió producción.

### Evidencia pendiente: recoger desde PowerShell del propietario

Todos los siguientes comandos son de consulta. No habilitan historial, no arrancan
el bot ni cambian la tarea. Si Windows deniega una consulta, conservar el error y
consultar el Visor de eventos con la cuenta autorizada; no desactivar seguridad.

```powershell
Set-Location -LiteralPath 'C:\ruta\a\JV-Supply'
# Confirmar el nombre exacto y la carpeta: el instalador genera un sufijo hash.
Get-ScheduledTask -TaskName 'JVSupply-Autostart*' |
    Select-Object TaskPath,TaskName,State

$taskName = 'JVSupply-Autostart' # Usar exactamente el nombre encontrado arriba.
$taskPath = '\'                # Ajustar solo si figura en otra carpeta.
$task = Get-ScheduledTask -TaskName $taskName -TaskPath $taskPath -ErrorAction Stop
$info = $task | Get-ScheduledTaskInfo
$info | Select-Object LastRunTime,LastTaskResult,NextRunTime,NumberOfMissedRuns
$task.Settings | Select-Object ExecutionTimeLimit,RestartCount,RestartInterval,
    MultipleInstances,DisallowStartIfOnBatteries,StopIfGoingOnBatteries
$task.Principal | Select-Object LogonType,RunLevel
# Revisar localmente en Propiedades > Acciones que se ejecuta powershell.exe
# directamente, -File al supervisor absoluto, y con el directorio del proyecto.
# No publicar acciones completas ni XML si contienen datos personales/secretos.

& .\scripts\Supervisar-JVSupply.ps1 -CheckOnly
```

El nombre informado por `-CheckOnly` es el esperado por los scripts, no una lectura
del nombre instalado. **Si la tarea real es `JVSupply-Autostart` sin sufijo, los
comandos de Controlar-Arranque que habilitan/deshabilitan podrían dirigirse a otro
nombre.** Esto es una posible discrepancia administrativa, no una causa demostrada
del cierre. No registrar otra tarea, cambiar nombres ni ejecutar el instalador
para repararla sin revisar primero la acción real.

Eventos del Programador: filtrar por la ruta exacta y mostrar solo datos de control,
sin mensajes completos ni identidades. Las horas se muestran en UTC para compararlas
con los JSONL.

```powershell
$fullTaskName = $taskPath + $taskName
$since = (Get-Date).AddDays(-2)
Get-WinEvent -FilterHashtable @{
    LogName='Microsoft-Windows-TaskScheduler/Operational'; StartTime=$since
} -ErrorAction Stop | ForEach-Object {
    $eventXml = [xml]$_.ToXml()
    $fields = @{}
    foreach ($field in $eventXml.Event.EventData.Data) {
        $fields[[string]$field.Name] = [string]$field.'#text'
    }
    if ($fields['TaskName'] -eq $fullTaskName) {
        [PSCustomObject]@{
            UTC=$_.TimeCreated.ToUniversalTime().ToString('o'); EventId=$_.Id
            Instance=$fields['InstanceId']; TaskInstance=$fields['TaskInstanceId']
            Result=$fields['ResultCode']; ProcessId=$fields['ProcessId']
            EnginePid=$fields['EnginePID']
        }
    }
} | Sort-Object UTC | Format-Table -AutoSize
```

Buscar el inicio/fin de la misma instancia, eventos de terminación o errores y
reinicios posteriores. Si el canal estaba deshabilitado, no habrá historia
retroactiva: habilitarlo sería una acción futura del propietario. Consultar también
Sistema para cierre/reinicio/suspensión y, si existe auditoría autorizada, cierre de
sesión. No publicar mensajes de Seguridad ni datos de cuenta. La ausencia de esos
eventos no demuestra que no hubiera intervención externa.
[Procedimiento oficial de diagnóstico](https://learn.microsoft.com/en-us/troubleshoot/windows-server/system-management-components/troubleshoot-scheduled-tasks-not-running).

### Corrección mínima propuesta y aplicación segura

**Ahora: ninguna modificación del supervisor en ejecución o de la tarea.** Solo se
amplió el ensayo y este documento. No hay un parche causal demostrado que aplicar.

- Si los eventos prueban cierre de sesión: la tarea Interactive depende de esa
  sesión; una ejecución independiente requiere decidir y configurar un contexto
  no interactivo/servicio con los permisos apropiados. No hacerlo automáticamente
  ni guardar contraseñas en scripts. Mientras tanto, permanecer en la sesión.
- Si prueban un wrapper/consola compartida: corregir solo la acción para invocar
  directamente el PowerShell absoluto y el supervisor; no añadir wrappers, `cmd`
  ni señales ignoradas sin necesidad.
- Si aparece un error interno: usar el evento/código concreto para un parche
  focalizado. Si falta información, proponer primero metadatos saneados del host
  y de su salida; no activar transcripciones ni guardar stdout del bot sin revisión.
- Si se confirma cancelación externa: resolver la fuente de cancelación. Más
  reintentos dentro del script no reparan un PowerShell que Windows ha terminado.

Aplicación futura: conservar localmente la configuración anterior, revisar el
cambio concreto, ejecutar el ensayo, coordinar con el propietario una ventana sin
otra instancia activa y actualizar **la tarea existente**, no registrar una segunda.
Una vez autorizado, probar con la cuenta real. No cambiar `KILL_ON_JOB_CLOSE` para
dejar Python huérfano ni usar `Stop-Process` contra todos los Python. Ninguna de
estas operaciones se realizó durante el diagnóstico.

### Observación de estabilidad durante diez minutos

Este muestreo es de lectura y **no inicia la tarea**. Ejecutarlo cuando el
propietario ya tenga una ejecución autorizada en Running. Mantener Windows
encendido, conectado y la misma sesión abierta. No cerrar deliberadamente la
sesión, la consola del supervisor ni finalizar la tarea como parte del ensayo.

```powershell
# Reutiliza $taskName y $taskPath de la consulta anterior.
$initialRun = (Get-ScheduledTaskInfo -TaskName $taskName -TaskPath $taskPath).LastRunTime
for ($sample=0; $sample -le 20; $sample++) {
    $observedTask = Get-ScheduledTask -TaskName $taskName -TaskPath $taskPath -ErrorAction Stop
    $observedInfo = $observedTask | Get-ScheduledTaskInfo
    [PSCustomObject]@{
        UTC=[DateTime]::UtcNow.ToString('o'); State=$observedTask.State
        LastResult=$observedInfo.LastTaskResult
        SameRun=($observedInfo.LastRunTime -eq $initialRun)
    }
    if ($sample -lt 20) { Start-Sleep -Seconds 30 }
}
```

Criterios: 21 muestras durante al menos diez minutos, siempre Running y la misma
ejecución; ningún `child_exited`/`restart_wait` nuevo en el JSONL; comprobación manual
de respuesta del bot al comienzo y al final sin pagos ni mensajes a otros usuarios.
`LastTaskResult` mientras corre no es por sí solo un indicador de salud. Si cambia
LastRunTime, hubo un reinicio y no se considera estabilidad continua. Si pasa a
Ready o deja de responder, correlacionar inmediatamente la hora con los eventos.
Estos criterios no prueban ausencia de bloqueos internos ni estabilidad prolongada.

**Pendiente:** esta observación real de diez minutos y la correlación de eventos.
No se ejecutaron desde Codex ni se declara resuelto el cierre informado.
