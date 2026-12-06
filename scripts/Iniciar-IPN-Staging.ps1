#Requires -Version 5.1
[CmdletBinding()]
param([switch]$CheckOnly)

$ErrorActionPreference = 'Stop'
$projectRoot = [IO.Path]::GetFullPath((Split-Path -Parent $PSScriptRoot))
$python = Join-Path $projectRoot '.venv\Scripts\python.exe'
$bootstrap = Join-Path $PSScriptRoot 'run_ipn_staging_local.py'
if (-not [IO.File]::Exists($python) -or -not [IO.File]::Exists($bootstrap)) {
    throw 'Falta Python de .venv o el bootstrap local. No se instalaron paquetes.'
}

$start = New-Object Diagnostics.ProcessStartInfo
$start.FileName = $python
# UseShellExecute=False: esto es un argumento de proceso, no código de shell.
$start.Arguments = '-I -B "' + $bootstrap + '"'
if ($CheckOnly) { $start.Arguments += ' --check' }
$start.UseShellExecute = $false
$start.WorkingDirectory = [IO.Path]::GetTempPath()
# Nunca heredar tokens, NOWPayments, Telegram, RPC, DATABASE_PATH, proxies o PYTHONPATH.
$start.EnvironmentVariables.Clear()
foreach ($variable in @('SystemRoot', 'WINDIR', 'COMSPEC', 'TEMP', 'TMP',
                        'USERPROFILE', 'LOCALAPPDATA', 'APPDATA')) {
    $value = [Environment]::GetEnvironmentVariable($variable, 'Process')
    if ($null -ne $value) { $start.EnvironmentVariables[$variable] = $value }
}
$process = New-Object Diagnostics.Process
$process.StartInfo = $start
try {
    if (-not $process.Start()) { throw 'No se pudo iniciar el hijo de staging.' }
    $process.WaitForExit()
    if ($process.ExitCode -ne 0) {
        throw 'Staging no disponible. Revisar dependencia ipn-server, permisos Python o puerto 8765. No se inició un túnel.'
    }
} finally {
    # Solo el hijo creado por ESTA invocación; nunca buscar/matar otros Python.
    try {
        if (-not $process.HasExited) { $process.Kill(); $process.WaitForExit() }
    } catch { }
    $process.Dispose()
}
