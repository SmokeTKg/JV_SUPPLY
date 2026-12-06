#Requires -Version 5.1
[CmdletBinding()]
param([switch]$CheckOnly)

$ErrorActionPreference='Stop'
Import-Module (Join-Path $PSScriptRoot 'windows\JVSupply.Supervision.psm1') -Force
$context=New-JVContext (Split-Path -Parent $PSScriptRoot)
if ($CheckOnly) {
    # Solo metadatos de archivo/procesos: no ejecutar Python ni leer .env/SQLite.
    $detection=Get-JVPresence
    [PSCustomObject]@{Project=$context.Root;PythonExists=[IO.File]::Exists($context.Python);
        ProcessDetection=$detection;Paused=(Get-JVPaused $context);TaskName=$context.TaskName}
    if ($detection -eq 'Unknown') { exit 2 }
    exit 0
}
try {
    if (-not [IO.File]::Exists($context.Python)) { Write-JVEvent $context 'python_missing'; exit 2 }
    $start={ Start-JVOwnedJob -Executable $context.Python -Arguments '-m jv_supply' -Directory $context.Root }.GetNewClosure()
    $result=Invoke-JVMonitor -Context $context -StartChild $start
    exit $result
} catch {
    try { Write-JVEvent $context 'supervisor_error' -Code $_.Exception.HResult } catch {}
    Write-Error 'JV Supply: supervisión detenida de forma segura; revisar permisos y registros de ciclo de vida.'
    exit 2
}
