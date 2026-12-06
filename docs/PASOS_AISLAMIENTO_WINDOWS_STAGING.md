# Pasos manuales de aislamiento Windows para IPN staging

**5 de noviembre de 2026 — SOLO DOCUMENTACIÓN. Estado actual: NO APTO.**
Los comandos de creación, instalación, ACL, firewall y arranque de esta guía
**no se ejecutaron**. Cada bloque marcado ADMIN requiere autorización previa y
PowerShell de 64 bits elevado. No pegar toda la guía como un solo script.

## Secuencia breve y puntos de autorización

| Paso | Acción futura | Privilegios / autorización | Condición para continuar |
| --- | --- | --- | --- |
| 1 | Identificar cuenta comercial, rutas reales y directorio nuevo | Lectura; aprobar cobertura | Backups e inventario externos incluidos |
| 2 | Crear usuario estándar y preparar copia/venv | ADMIN; autorizar cuenta e instalación | Identidad nueva; sin reutilizar Python/venv comercial |
| 3 | Proteger código, run y recursos comerciales | ADMIN; autorizar ACL por rutas | DACL respaldadas; solo se deniega al SID nuevo |
| 4 | Crear regla de salida desactivada, revisar y habilitar | ADMIN; autorización de red separada | Filtro SID correcto; no bloqueo global |
| 5 | Ejecutar negativos bajo el usuario staging | Usuario staging; sin elevación | Acceso denegado real y política de red verificable |
| 6 | Solo entonces ensayar receptor y detenerlo | Autorización de arranque local | PID/token, rutas y límites comprobados; sin túnel |

Si falla una condición, parar allí. No habilitar Cloudflare, elevar el verificador
para que pase ni eliminar controles. Esta guía no concede autorización implícita.

## Compatibilidad comprobada y límites en Windows 11 Home

En esta auditoría de lectura se observó: EditionID `CoreSingleLanguage`, volumen
C: **NTFS**, PowerShell **5.1 de 64 bits**, cmdlets LocalAccounts disponibles y
NetSecurity con parámetro `New-NetFirewallRule -LocalUser`. También están presentes
los filtros de usuario/interfaz requeridos por el verificador. No se necesita
`lusrmgr.msc`, `gpedit.msc`, dominio, MDM o actualizar a Pro para estos pasos básicos.

Esto comprueba disponibilidad, **no permisos administrativos ni eficacia de una
regla por SID**. No se crearon cuentas/reglas para probarla. La consulta ActiveStore
desde un usuario estándar, el rechazo 10013 y el comportamiento IPv6/loopback
siguen pendientes. Windows Sandbox no está soportado en Home; no es alternativa
lista para usar aquí. Las 67 pruebas aprobadas comunicadas por el propietario
validan el código del ensayo, no la seguridad de Windows.

## 1. Preparación e inventario — sin leer secretos

Abrir una terminal nueva bajo la cuenta que ejecuta el bot, sin interrumpir su
terminal. Registrar localmente su SID (no contraseña ni token):

```powershell
$commercialOwnerSid = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
```

Conservar ese SID antes de elevar: UAC puede utilizar otra cuenta administrativa.
No sustituirlo por el SID del auditor ni deducirlo del propietario del archivo.

En la futura terminal administrativa, tras autorización, preparar estas variables.
La ubicación de staging es una **propuesta nueva**, no una configuración aplicada:

```powershell
$ErrorActionPreference = 'Stop'
$commercialRoot = 'C:\ruta\a\JV-Supply'
$stageRoot = 'C:\JVSupply-IPN-Staging'
$stageUser = 'JVSupplyIPNStage'
$commercialOwnerSid = Read-Host 'SID real de la cuenta del bot, registrado antes de elevar'
$databaseFile = (Resolve-Path -LiteralPath (Read-Host 'Ruta absoluta de SQLite comercial')).Path
$backupRoot = (Resolve-Path -LiteralPath (Read-Host 'Directorio real de backups, o su contenedor protegido existente')).Path
$inventoryRoot = (Resolve-Path -LiteralPath (Read-Host 'Directorio real de inventario/extraccion')).Path
$aclRecovery = (Resolve-Path -LiteralPath (Read-Host 'Directorio privado existente para respaldos de DACL')).Path
```

No mostrar `.env`. Confirmar manualmente la ruta de la base y cualquier ubicación
externa sin volcar claves. Se observaron por metadatos `.env`, `data`,
`data/jv_supply.sqlite3`, `data/extraction`, `.runtime` y `assets`. La base observada
es el destino por defecto del código; no se afirmó que una configuración privada
no apunte a otro lugar. `.runtime` no se presume contenedor de todos los backups.

Proteger todo el proyecto cubre billetera/ledger, snapshots, catálogo, cachés,
registros, QR, código, `.venv` y credenciales que estén dentro. Añadir **todas**
las ubicaciones comerciales externas. Como mínimo:

```powershell
$denyRoots = @($commercialRoot, (Split-Path -Parent $databaseFile), $backupRoot,
               $inventoryRoot, $aclRecovery) | Sort-Object -Unique
```

Revisar cada ruta: debe existir, ser exclusiva del ámbito aprobado y no ser una
raíz de unidad ni un directorio de Windows. El paquete no puede estar dentro de
ninguna de ellas, ni viceversa. Examinar reparse points/junctions: si existen,
parar y resolver sus destinos en el inventario antes de una operación recursiva.
No ampliar `$denyRoots` a todo C: o todo Users para ahorrar revisión.

## 2. Cuenta estándar y paquete — ADMIN, autorización A

Crear una cuenta **nueva**; si el nombre ya existe, detenerse en lugar de reutilizarla.
La contraseña solo se introduce localmente como SecureString, sin /savecred:

```powershell
if (Get-LocalUser -Name $stageUser -ErrorAction SilentlyContinue) { throw 'El usuario ya existe: revisar, no reutilizar.' }
$stagePassword = Read-Host 'Contraseña nueva de staging (solo en esta terminal)' -AsSecureString
try {
    $stageAccount = New-LocalUser -Name $stageUser -Password $stagePassword `
        -Description 'JV Supply IPN ficticio, sin acceso comercial' `
        -AccountExpires ((Get-Date).AddDays(7))
} finally { $stagePassword.Dispose(); $stagePassword = $null }
$stageSid = $stageAccount.SID.Value
if ($stageSid -eq $commercialOwnerSid) { throw 'Las identidades deben ser distintas.' }
$usersGroup = Get-LocalGroup -SID 'S-1-5-32-545'
if (-not (Get-LocalGroupMember -Group $usersGroup.Name | Where-Object { $_.SID.Value -eq $stageSid })) {
    Add-LocalGroupMember -Group $usersGroup.Name -Member $stageUser
}
```

No añadir Administradores, Backup Operators u otros grupos privilegiados. Los SID
de grupos integrados evitan depender del idioma de Windows. Microsoft documenta
[New-LocalUser](https://learn.microsoft.com/en-us/powershell/module/microsoft.powershell.localaccounts/new-localuser?view=powershell-5.1).

Copiar únicamente la allowlist ya preparada y crear un entorno independiente:

```powershell
& "$commercialRoot\scripts\staging\Preparar-Paquete-IPN.ps1" -Build -Destination $stageRoot
$pythonBase = Read-Host 'Python >=3.12 de confianza, absoluto, fuera del perfil/proyecto comercial y administrado'
& $pythonBase -m venv (Join-Path $stageRoot '.venv')
if ($LASTEXITCODE -ne 0) { throw 'Falló la creación del venv independiente.' }
& "$stageRoot\.venv\Scripts\python.exe" -m pip --isolated install -r "$stageRoot\requirements-staging.txt"
if ($LASTEXITCODE -ne 0) { throw 'Falló la instalación independiente.' }
$null = New-Item -ItemType Directory -Path (Join-Path $stageRoot 'run')
```

Si no existe ese Python base, su instalación requiere aprobación adicional.
No usar el Python privado del perfil comercial ni modificar su `.venv`. La
allowlist copia 16 módulos y 18 DDL, nunca SQLite, `.env`, inventario o historial.
Realizar instalaciones como administrador antes de negar la red al SID staging.

## 3. DACL — ADMIN, autorización B por rutas

**Respaldar primero las DACL, no copiar datos ni abrir SQLite.** Verificar rutas
absolutas, ausencia de reparse points y que `$stageRoot` sea el paquete nuevo con
`files.json`, `policy.json`, `app` y `tools`, ajeno a todos los `$denyRoots`.
No continuar ante fallos parciales ni tomar propiedad de archivos comerciales.

```powershell
$index = 0
foreach ($path in $denyRoots) {
    & icacls.exe $path /save (Join-Path $aclRecovery "commercial-$index.dacl") /T /L /Q
    if ($LASTEXITCODE -ne 0) { throw 'No se pudo respaldar toda la DACL: parar.' }
    $index++
}
@{ StageSid=$stageSid; Roots=@($denyRoots) } | ConvertTo-Json -Depth 4 |
    Set-Content -LiteralPath (Join-Path $aclRecovery 'staging-denials.json') -Encoding UTF8
```

Aplicar solo denegaciones para el SID recién creado. `/T` es necesario para que
ACL explícitas/protegidas de descendientes no eludan una denegación heredada.
El trabajo es metadata de permisos y puede ser costoso en árboles grandes;
aprobar esa operación antes de ejecutarla con el bot en marcha:

```powershell
foreach ($path in $denyRoots) {
    & icacls.exe $path /deny ('*'+$stageSid+':(OI)(CI)F') /T /L /Q
    if ($LASTEXITCODE -ne 0) { throw 'Denegación incompleta: no arrancar ni exponer staging.' }
}
```

No se deniega a Everyone/Users, no se cambia el propietario comercial ni se
restablecen sus DACL. Los derechos del usuario del bot no deben variar. Mantener
los respaldos privados; contienen rutas/permisos, no una copia financiera.

Solo en el **paquete nuevo**: propietario Administradores; quitar herencia amplia,
conceder F a SYSTEM/Administradores y RX al usuario staging. En run, conceder M
al usuario staging y conservar únicamente esos tres principales:

```powershell
& icacls.exe $stageRoot /setowner '*S-1-5-32-544' /T /L /Q
if ($LASTEXITCODE -ne 0) { throw 'Propiedad del paquete no verificada.' }
& icacls.exe $stageRoot /inheritance:r /grant:r '*S-1-5-18:(OI)(CI)F' `
    '*S-1-5-32-544:(OI)(CI)F' ('*'+$stageSid+':(OI)(CI)RX') /T /L /Q
if ($LASTEXITCODE -ne 0) { throw 'DACL del paquete incompleta.' }
& icacls.exe (Join-Path $stageRoot 'run') /inheritance:r /grant:r `
    '*S-1-5-18:(OI)(CI)F' '*S-1-5-32-544:(OI)(CI)F' ('*'+$stageSid+':(OI)(CI)M') /L /Q
if ($LASTEXITCODE -ne 0) { throw 'DACL privada de run incompleta.' }
```

Son comandos para un paquete nuevo, no una receta de reset comercial. Si quedan
ACE explícitas inesperadas, revisar y corregir **solo ese paquete** con autorización;
no asumir privacidad por el éxito de icacls. Verificar también propietarios de
archivos y base Python. [Sintaxis oficial de icacls](https://learn.microsoft.com/en-us/windows-server/administration/windows-commands/icacls).

Rellenar después `policy.json` del paquete: ExpectedSid y CommercialOwnerSid reales,
CommercialRoot, ProtectedPaths con tags project/env/database/data/backups/inventory,
directorios/archivos correctos y todos los externos. Añadir WAL/SHM cuando existan;
su creación futura debe heredar la denegación del padre. Si desaparecen mientras
se inspeccionan, no inventar un resultado: revisar cobertura de archivo y padre.
Marcar CoverageConfirmedByOwner=true **solo tras esa revisión**. La plantilla vacía
está diseñada para impedir el arranque, no para rellenarla con rutas ficticias.

Ejemplo de carga de los valores ya comprobados, manteniendo la cobertura cerrada:

```powershell
$policyPath = Join-Path $stageRoot 'policy.json'
$policy = Get-Content -LiteralPath $policyPath -Raw | ConvertFrom-Json
$policy.ExpectedSid = $stageSid
$policy.CommercialOwnerSid = $commercialOwnerSid
$policy.CommercialRoot = $commercialRoot
$policy.ProtectedPaths = @(
    @{Tag='project'; Path=$commercialRoot; Directory=$true}
    @{Tag='env'; Path=(Join-Path $commercialRoot '.env'); Directory=$false}
    @{Tag='database'; Path=$databaseFile; Directory=$false}
    @{Tag='data'; Path=(Split-Path -Parent $databaseFile); Directory=$true}
    @{Tag='backups'; Path=$backupRoot; Directory=$true}
    @{Tag='inventory'; Path=$inventoryRoot; Directory=$true}
)
$policy.CoverageConfirmedByOwner = $false
$policy | ConvertTo-Json -Depth 6 | Set-Content -LiteralPath $policyPath -Encoding UTF8
```

Añadir entradas para todo otro recurso externo y el directorio de recuperación
de ACL. Revisar el archivo y autorizar explícitamente el cambio de cobertura a
true antes de intentar el preflight; no lo hace automáticamente este ejemplo.

## 4. Red — ADMIN, autorización C separada

No cambiar perfiles globales ni bloquear Python por la ruta que utiliza el bot.
La regla debe afectar todos los programas de **solo el SID staging**. Crear primero
una regla desactivada y comprobar sus filtros antes de habilitarla:

```powershell
$ruleName = 'JVSupply-IPN-Staging-Account-Outbound-Deny'
if (Get-NetFirewallRule -Name $ruleName -ErrorAction SilentlyContinue) { throw 'Regla existente: revisar, no sustituir.' }
$userSddl = 'D:(A;;CC;;;'+$stageSid+')'
$newRule = New-NetFirewallRule -Name $ruleName -DisplayName $ruleName -Enabled False `
    -Direction Outbound -Action Block -Profile Any -Program Any -Protocol Any -LocalUser $userSddl
$filter = $newRule | Get-NetFirewallSecurityFilter
if ($filter.LocalUser -ne $userSddl) { throw 'Filtro incorrecto: dejar desactivada y parar.' }
$newRule | Get-NetFirewallApplicationFilter
$newRule | Get-NetFirewallPortFilter
$newRule | Get-NetFirewallAddressFilter
```

Revisar también interfaz/tipo/servicio: Any, sin restricciones parciales; ninguna
regla global o sustitución por un filtro vacío. Si las consultas fallan, no habilitar.
Solo después de aprobar esos filtros:

```powershell
Set-NetFirewallRule -Name $ruleName -Enabled True
```

Leer la política efectiva de ActiveStore, no solo PersistentStore. El verificador
preparado exige servicio/perfiles activos, regla y filtros correctos, más rechazo
Windows **10013** de una conexión de ensayo sin DNS/HTTP a TEST-NET. El hijo Python
repite el ensayo con su propio token. Timeout o falta de ruta no prueban bloqueo.

Microsoft documenta [LocalUser como filtro SDDL](https://learn.microsoft.com/en-us/powershell/module/netsecurity/new-netfirewallrule#-localuser).
Su presencia en Home no certifica el resultado de esa regla: falta ensayarlo aquí.
Completar prueba de IPv6 o demostrar su ausencia aplicable y revisar proxies/otros
servicios loopback accesibles. La cuenta dedicada no crea aislamiento de loopback.
Si se rompe asyncio o no se puede probar el bloqueo, parar; no añadir una excepción
amplia de salida. Cloudflared no se inicia y nunca utilizará el SID bloqueado.

## 5. Comprobación bajo la identidad real — sin elevar

Desde una ubicación que staging pueda leer, abrir otra PowerShell con esa identidad:

```powershell
Set-Location -LiteralPath $stageRoot
& "$env:SystemRoot\System32\runas.exe" "/user:$env:COMPUTERNAME\$stageUser" 'powershell.exe -NoProfile -NoExit'
```

Introduce la contraseña solo en el prompt local de runas. **No usar /netonly ni
/savecred**: no equivalen al token local restringido requerido. Si Secondary Logon
impide el arranque, no cambiar servicios sin autorización. No cerrar la sesión
del propietario para probar otra identidad.

En esa nueva terminal, volver a definir `$stageRoot` con la ruta aprobada:

```powershell
$stageRoot = 'C:\JVSupply-IPN-Staging'
whoami /groups
whoami /priv
& "$stageRoot\tools\Verificar-IPN-Aislado.ps1"
```

No debe pertenecer a Administradores ni tener privilegios de backup, restore,
debug, take-ownership u otros que anulen el diseño. No publicar la salida de
identidad o datos de sesión. El verificador realiza esta secuencia negativa:

1. Coincidencia de SID y cobertura de política; rechaza token administrativo.
2. OPEN_EXISTING sobre cada recurso comercial, pidiendo lectura, escritura,
   append, Delete, WriteDac y DeleteChild para directorios: exige ERROR_ACCESS_DENIED.
   No ejecuta ReadFile, WriteFile, truncado, creación o eliminación.
3. Código, política, venv y base Python no modificables; hashes y run privado.
4. Política efectiva de red y rechazo 10013, sin API comercial.

Un handle inesperadamente concedido se cierra **sin escribir** y hace fallar el
ensayo. Un archivo inexistente o sharing violation no se contabiliza como denegado.
No probar con `Set-Content`, créditos ficticios en Wallet comercial o SQLite real.

Si Get-NetFirewall* no permite leer ActiveStore bajo esa cuenta, el script no
puede concluir el preflight. No ejecutarlo como administrador para ocultarlo:
se requiere una revisión posterior del mecanismo de evidencia. **NO APTO** mientras
ese bloqueo u otra condición sigan sin resolver. El mensaje PREFLIGHT PASSED
tampoco constituye por sí solo un dictamen de exposición.

## 6. Ensayo local, parada y reversión

Solo tras autorización de arranque y verificación completa, bajo staging:

```powershell
& "$stageRoot\tools\Iniciar-IPN-Aislado.ps1"
```

En otra PowerShell de la misma identidad y ruta aprobada:

```powershell
$stageRoot = 'C:\JVSupply-IPN-Staging'
& "$stageRoot\tools\Probar-IPN-Aislado.ps1"
```

Exigir health 200, firma correcta/duplicado aceptados, firma incorrecta rechazada,
cuotas/caducidad verificadas y escucha solo 127.0.0.1:8766. Identificar PID/token
del hijo y confirmar que coincide con staging. No usar la salud de 8765 como prueba
del entorno nuevo. Secreto aleatorio en run privado, jamás en consola; ningún
worker comercial, pago o entrega. Máximo de sesión: 15 minutos.

Verificación de PID/token desde la terminal administrativa autorizada, sin
mostrar argumentos o credenciales del proceso:

```powershell
$listeners = @(Get-NetTCPConnection -LocalPort 8766 -State Listen -ErrorAction Stop)
if ($listeners.Count -ne 1 -or $listeners[0].LocalAddress -ne '127.0.0.1') { throw 'Listener no exclusivo o no loopback.' }
$receiverProcess = Get-CimInstance Win32_Process -Filter ('ProcessId='+$listeners[0].OwningProcess) -ErrorAction Stop
$receiverOwner = Invoke-CimMethod -InputObject $receiverProcess -MethodName GetOwnerSid -ErrorAction Stop
if ($receiverOwner.ReturnValue -ne 0 -or $receiverOwner.Sid -ne $stageSid) { throw 'Token del receptor no demostrado.' }
```

Si CIM o NetTCPConnection no son accesibles, registrar la limitación y conservar
NO APTO. No inferir identidad o ausencia de procesos de un resultado incompleto.

**Parada:** Ctrl+C únicamente en la terminal del receptor aislado; cerrar también
sus terminales de diagnóstico. No Stop-Process por nombre ni cierre de la sesión
del propietario. El launcher solo gestiona su hijo; una compra o entrega real no
es parte de ninguna prueba.

**Reversión — ADMIN, autorización D:** confirmar SID y deshabilitar el usuario
tras detener el receptor para impedir nuevos inicios. Después comprobar que no
quedan procesos o terminales con ese token: deshabilitar no revoca tokens abiertos.
Si no puede verificarse su finalización, conservar denegaciones y regla; no
reiniciar Windows ni forzar el cierre de la sesión donde trabaja el bot.

Después de detener el receptor y antes de retirar sus protecciones:

```powershell
if ((Get-LocalUser -Name $stageUser).SID.Value -ne $stageSid) { throw 'SID inesperado: no revertir.' }
Disable-LocalUser -Name $stageUser
# Revisar Name y LocalUser de la regla: debe ser la creada para ESTE SID.
Get-NetFirewallRule -Name $ruleName | Get-NetFirewallSecurityFilter
```

Tras verificar ausencia de tokens activos y correspondencia con el registro
privado `staging-denials.json`, retirar **solo** esa regla y las denegaciones del
SID nuevo. Estas operaciones necesitan revisión y autorización, no son limpieza
automática:

```powershell
$saved = Get-Content -LiteralPath (Join-Path $aclRecovery 'staging-denials.json') -Raw | ConvertFrom-Json
if ($saved.StageSid -ne $stageSid) { throw 'El registro no corresponde a esta identidad.' }
$denyRoots = @($saved.Roots)
$rollbackRule = @(Get-NetFirewallRule -Name $ruleName -ErrorAction Stop)
if ($rollbackRule.Count -ne 1 -or
    ($rollbackRule[0] | Get-NetFirewallSecurityFilter).LocalUser -ne ('D:(A;;CC;;;'+$stageSid+')')) {
    throw 'La regla no corresponde exclusivamente a staging: no retirarla.'
}
$rollbackRule | Remove-NetFirewallRule
foreach ($path in $denyRoots) {
    & icacls.exe $path /remove:d ('*'+$stageSid) /T /L /Q
    if ($LASTEXITCODE -ne 0) { throw 'Reversión parcial: revisar, no resetear ACL.' }
}
Remove-LocalUser -Name $stageUser
```

Como la identidad era nueva, esas denegaciones se atribuyen a este ensayo;
comparar siempre con los respaldos antes de retirarlas. Si hubo cambios posteriores
no atribuibles al ensayo, no ejecutar una eliminación indiscriminada ni restaurar
DACL antiguas sobre cambios legítimos. Nunca usar icacls /reset comercial.
Conservar el paquete aislado hasta revisar PID/rutas y autorizar su eliminación
aparte; no incluye instrucciones de borrado recursivo ni de datos financieros.

## Dictamen y siguiente decisión

Los componentes básicos están disponibles en Windows 11 Home. **No hay evidencia
nueva de cuenta/ACL/firewall aplicados**, pues no se autorizaron ni ejecutaron.
Solo se creó este documento; no se modificaron scripts ni pruebas existentes.

APTO requiere: token real conocido, accesos comerciales denegados, red efectiva
restringida incluyendo casos IPv6/loopback relevantes, código no modificable,
run privado, solo rutas necesarias y ensayo local completo aprobado. Después se
solicita autorización separada de exposición; no se proporciona ni ejecuta un
comando de Cloudflare en esta fase.

Si no puede acreditarse esa separación en Home, mantener NO APTO y usar la VM
Linux desechable sin datos/carpetas comerciales compartidas propuesta en
`ENDURECIMIENTO_IPN_STAGING.md`. Offline sirve para ensayos; publicar después
requiere un diseño de red aislado adicional, no activar NAT sin revisión.
