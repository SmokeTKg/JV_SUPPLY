#Requires -Version 5.1
[CmdletBinding()]
param()
$ErrorActionPreference='Stop'
$root=[IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
# Must be called under the dedicated identity. This does not create users or ACLs.
& (Join-Path $PSScriptRoot 'Verificar-IPN-Aislado.ps1')
$python=Join-Path $root '.venv\Scripts\python.exe'
if(-not [IO.File]::Exists($python)) { throw 'Dedicated venv missing.' }
$start=New-Object Diagnostics.ProcessStartInfo
$start.FileName=$python
$start.Arguments='-I -B "'+(Join-Path $PSScriptRoot 'run_isolated_ipn.py')+'"'
$start.UseShellExecute=$false
$start.WorkingDirectory=Join-Path $root 'run'
$start.EnvironmentVariables.Clear()
foreach($name in @('SystemRoot','WINDIR','COMSPEC','USERPROFILE','LOCALAPPDATA','APPDATA')) {
    $value=[Environment]::GetEnvironmentVariable($name,'Process')
    if($null -ne $value) { $start.EnvironmentVariables[$name]=$value }
}
$start.EnvironmentVariables['TEMP']=$start.WorkingDirectory
$start.EnvironmentVariables['TMP']=$start.WorkingDirectory
$child=New-Object Diagnostics.Process
$child.StartInfo=$start
try {
    if(-not $child.Start()) { throw 'Staging child not started.' }
    $child.WaitForExit()
    if($child.ExitCode -ne 0) { throw 'Isolated receiver refused startup or failed. No tunnel opened.' }
} finally {
    try { if(-not $child.HasExited) { $child.Kill(); $child.WaitForExit() } } catch { }
    $child.Dispose()
}
