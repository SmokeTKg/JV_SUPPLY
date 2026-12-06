#Requires -Version 5.1
[CmdletBinding(SupportsShouldProcess=$true)]
param([ValidateSet('Status','Stop','Resume','Disable','Enable')][string]$Action='Status')

$ErrorActionPreference='Stop'
Import-Module (Join-Path $PSScriptRoot 'windows\JVSupply.Supervision.psm1') -Force
$context=New-JVContext (Split-Path -Parent $PSScriptRoot)
if ($Action -eq 'Status') {
    $state='NotFoundOrUnavailable'
    try { $task=Get-ScheduledTask -TaskName $context.TaskName -ErrorAction Stop; $state=[string]$task.State }
    catch { $state='NotFoundOrUnavailable' }
    [PSCustomObject]@{TaskName=$context.TaskName;TaskState=$state;Paused=(Get-JVPaused $context);
        PythonProcessDetection=(Get-JVPresence);LogDirectory=$context.Logs}
    return
}
if ($PSCmdlet.ShouldProcess($context.TaskName,$Action)) {
    switch ($Action) {
        'Stop' { Set-JVPaused $context $true }
        'Resume' { Set-JVPaused $context $false }
        'Disable' {
            Disable-ScheduledTask -TaskName $context.TaskName -ErrorAction Stop | Out-Null
            Set-JVPaused $context $true
        }
        'Enable' {
            Enable-ScheduledTask -TaskName $context.TaskName -ErrorAction Stop | Out-Null
            Set-JVPaused $context $false
        }
    }
    Write-Output 'Control actualizado. No se inicia ningún bot ni se actúa sobre procesos ajenos.'
}
