#Requires -Version 5.1
[CmdletBinding(SupportsShouldProcess=$true)]
param([switch]$Install)

$ErrorActionPreference='Stop'
Import-Module (Join-Path $PSScriptRoot 'windows\JVSupply.Supervision.psm1') -Force
$context=New-JVContext (Split-Path -Parent $PSScriptRoot)
$hostExe=Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
$supervisor=Join-Path $PSScriptRoot 'Supervisar-JVSupply.ps1'
$arguments='-NoProfile -NonInteractive -WindowStyle Hidden -ExecutionPolicy RemoteSigned -File "'+$supervisor+'"'
$identity=[Security.Principal.WindowsIdentity]::GetCurrent().Name
if (-not $Install) {
    [PSCustomObject]@{Mode='PREVIEW_NO_TASK_CREATED';TaskName=$context.TaskName;AtLogon=$identity;
        Executable=$hostExe;Arguments=$arguments;WorkingDirectory=$context.Root;
        LogonType='Interactive';RunLevel='Limited';MultipleInstances='IgnoreNew';Delay='20 seconds';
        ExecutionTimeLimit='None';SupervisorRestart='3 retries, 2 minutes apart'}
    return
}
if ($PSCmdlet.ShouldProcess($context.TaskName,'Registrar y habilitar para próximos inicios de sesión; no iniciar ahora')) {
    $action=New-ScheduledTaskAction -Execute $hostExe -Argument $arguments -WorkingDirectory $context.Root
    $trigger=New-ScheduledTaskTrigger -AtLogOn -User $identity
    $trigger.Delay='PT20S'
    $principal=New-ScheduledTaskPrincipal -UserId $identity -LogonType Interactive -RunLevel Limited
    $settings=New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -ExecutionTimeLimit ([TimeSpan]::Zero) `
        -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 2) -StartWhenAvailable `
        -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
    # Sin -Force: nunca reemplazar una tarea existente por sorpresa.
    Register-ScheduledTask -TaskName $context.TaskName -Action $action -Trigger $trigger -Principal $principal `
        -Settings $settings -Description 'JV Supply: supervisor aislado del editor, sin cambios financieros.' -ErrorAction Stop | Out-Null
    Write-Output 'Tarea registrada para próximos inicios de sesión. No se inició el bot.'
}
