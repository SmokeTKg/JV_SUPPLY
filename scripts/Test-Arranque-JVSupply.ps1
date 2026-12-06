#Requires -Version 5.1
# Ensayo explícito: hijos powershell.exe ficticios, nunca python, Telegram o SQLite.
[CmdletBinding()]
param()

$ErrorActionPreference='Stop'
Import-Module (Join-Path $PSScriptRoot 'windows\JVSupply.Supervision.psm1') -Force
$testRoot=Join-Path (Split-Path -Parent $PSScriptRoot) ('.runtime\supervision-test-'+[Guid]::NewGuid().ToString('N'))
[IO.Directory]::CreateDirectory($testRoot) | Out-Null
$context=New-JVContext $testRoot
$hostExe=Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
$script:checks=0
function Assert-Case([bool]$Condition,[string]$Name) {
    if (-not $Condition) { throw ('selftest_failed_'+$Name) }
    $script:checks++
    Write-Output ('OK '+$Name)
}
function Read-Events($ctx) {
    @(Get-ChildItem -LiteralPath $ctx.Logs -Filter '*.jsonl' | ForEach-Object {
        Get-Content -LiteralPath $_.FullName -Encoding UTF8 | ForEach-Object { $_ | ConvertFrom-Json }
    })
}

try {
    Assert-Case ((Get-JVPresenceFromRecords @()) -eq 'Clear') 'no_python_records'
    Assert-Case ((Get-JVPresenceFromRecords @([PSCustomObject]@{Name='python.exe';CommandLine='python.exe -m jv_supply'})) -eq 'Present') 'existing_bot_blocks_start'
    Assert-Case ((Get-JVPresenceFromRecords @([PSCustomObject]@{Name='python.exe';CommandLine='python.exe "-m" "jv_supply"'})) -eq 'Present') 'quoted_module_blocks_start'
    Assert-Case ((Get-JVPresenceFromRecords @([PSCustomObject]@{Name='py.exe';CommandLine='py.exe -mjv_supply'})) -eq 'Present') 'compact_module_blocks_start'
    Assert-Case ((Get-JVPresenceFromRecords @([PSCustomObject]@{Name='python.exe';CommandLine='python.exe -m jv_supply.other'})) -eq 'Clear') 'other_module_is_distinct'
    Assert-Case ((Get-JVPresenceFromRecords @([PSCustomObject]@{Name='python.exe';CommandLine=$null})) -eq 'Unknown') 'unreadable_process_blocks_start'
    Assert-Case ((Get-JVBackoff 1) -eq 15 -and (Get-JVBackoff 2) -eq 30 -and (Get-JVBackoff 20) -eq 300) 'bounded_backoff'

    $lease=Enter-JVLease $context
    try { $other=Enter-JVLease $context; Assert-Case ($null -ne $lease -and $null -eq $other) 'exclusive_supervisor' }
    finally { if ($null -ne $other) { Exit-JVLease $other }; Exit-JVLease $lease }
    $lease=Enter-JVLease $context
    try { Assert-Case ($null -ne $lease) 'lease_released' } finally { Exit-JVLease $lease }

    Set-JVPaused $context $true
    Assert-Case (Get-JVPaused $context) 'persistent_pause'
    Set-JVPaused $context $false
    Assert-Case (-not (Get-JVPaused $context)) 'explicit_resume'

    # Ni la detección fallida ni un bot encontrado deben llegar a StartChild.
    $forbidden={ throw 'selftest_must_not_start' }
    $result=Invoke-JVMonitor $context -StartChild $forbidden -Presence { 'Unknown' }
    Assert-Case ($result -eq 2) 'detection_failure_no_start'
    $result=Invoke-JVMonitor $context -StartChild $forbidden -Presence { 'Present' }
    Assert-Case ($result -eq 0) 'existing_bot_no_takeover'

    # Recuperación completa con procesos realmente ficticios; el backoff se
    # registra sin esperar 45 s en el ensayo. No mide latencia del bot.
    $delays=[Collections.Generic.List[int]]::new()
    $start={ Start-JVOwnedJob -Executable $hostExe -Arguments '-NoProfile -NonInteractive -Command "exit 7"' -Directory $testRoot }.GetNewClosure()
    $fakeDelay={ param($ctx,$seconds) $delays.Add($seconds) }.GetNewClosure()
    $result=Invoke-JVMonitor $context -StartChild $start -Presence { 'Clear' } -Delay $fakeDelay -MaxAttempts 3 -PollMilliseconds 20
    $events=Read-Events $context
    Assert-Case ($result -eq 0 -and @($events | Where-Object {$_.event -eq 'child_started'}).Count -eq 3) 'three_owned_fake_attempts'
    Assert-Case (@($events | Where-Object {$_.event -eq 'child_exited' -and $_.code -eq 7}).Count -eq 3) 'fake_exit_codes_recorded'
    Assert-Case ($delays.Count -eq 2 -and $delays[0] -eq 15 -and $delays[1] -eq 30) 'restart_delays_requested'

    # El mismo codigo observado en la tarea, devuelto SOLO por un hijo ficticio,
    # no debe terminar el supervisor ni impedir sus reintentos. No envia Ctrl+C.
    $controlRoot=Join-Path $testRoot 'control-exit-case'
    [IO.Directory]::CreateDirectory($controlRoot) | Out-Null
    $controlContext=New-JVContext $controlRoot
    $controlStart={
        Start-JVOwnedJob $hostExe '-NoProfile -NonInteractive -Command "[Environment]::Exit(-1073741510)"' $controlRoot
    }.GetNewClosure()
    $controlDelays=[Collections.Generic.List[int]]::new()
    $controlDelay={ param($ctx,$seconds) $controlDelays.Add($seconds) }.GetNewClosure()
    $result=Invoke-JVMonitor $controlContext -StartChild $controlStart -Presence { 'Clear' } -Delay $controlDelay -MaxAttempts 2 -PollMilliseconds 20
    $controlEvents=Read-Events $controlContext
    Assert-Case (@($controlEvents | Where-Object {$_.event -eq 'child_exited' -and $_.code -eq 3221225786}).Count -eq 2) 'control_exit_code_preserved'
    Assert-Case ($result -eq 0 -and $controlDelays.Count -eq 1 -and $controlDelays[0] -eq 15) 'child_control_exit_does_not_end_supervisor'

    # PowerShell puede crear su propia consola despues de arrancar. Comprobar
    # que no comparte la del ensayo; nunca adjuntar ni enviar senales a consolas.
    $probe=@'
$ErrorActionPreference='Stop'
Add-Type -TypeDefinition 'using System.Runtime.InteropServices; public static class JVConsoleProbe { [DllImport("kernel32.dll", SetLastError=true)] public static extern uint GetConsoleProcessList([Out] uint[] list, uint count); }'
$members=[uint32[]]::new(1024)
$count=[JVConsoleProbe]::GetConsoleProcessList($members,1024)
if ($count -gt 1024) { exit 18 }
if ($count -eq 0 -and [Runtime.InteropServices.Marshal]::GetLastWin32Error() -ne 6) { exit 18 }
if ($members -contains [uint32]__PARENT_PID__) { exit 19 }
exit 0
'@
    $probe=$probe.Replace('__PARENT_PID__',[string]$PID)
    $encoded=[Convert]::ToBase64String([Text.Encoding]::Unicode.GetBytes($probe))
    $consoleChild=$null
    try {
        $consoleChild=Start-JVOwnedJob $hostExe ('-NoProfile -NonInteractive -EncodedCommand '+$encoded) $testRoot
        $deadline=[Diagnostics.Stopwatch]::StartNew()
        while ($consoleChild.Active -and $deadline.Elapsed.TotalSeconds -lt 15) { Start-Sleep -Milliseconds 20 }
        Assert-Case (-not $consoleChild.Active -and $consoleChild.ExitCode -eq 0) 'owned_child_does_not_share_test_console'
    } finally { if ($null -ne $consoleChild) { $consoleChild.Dispose() } }

    # Un launcher que termina puede dejar un descendiente vivo (como en un venv).
    # Active debe seguir el Job completo, sin iniciar otro arbol por ese motivo.
    $launcher=@'
$exe=Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
$null=Start-Process -FilePath $exe -ArgumentList '-NoProfile -NonInteractive -Command "Start-Sleep -Seconds 30"' -WindowStyle Hidden -PassThru
exit 7
'@
    $encoded=[Convert]::ToBase64String([Text.Encoding]::Unicode.GetBytes($launcher))
    $tree=$null
    try {
        $tree=Start-JVOwnedJob $hostExe ('-NoProfile -NonInteractive -EncodedCommand '+$encoded) $testRoot
        $deadline=[Diagnostics.Stopwatch]::StartNew()
        while ($tree.ExitCode -eq 259 -and $deadline.Elapsed.TotalSeconds -lt 15) { Start-Sleep -Milliseconds 20 }
        Assert-Case ($tree.ExitCode -eq 7 -and $tree.Active) 'live_descendant_keeps_job_active'
        $tree.Stop()
        Assert-Case (-not $tree.Active) 'owned_descendant_stops_with_its_job'
    } finally { if ($null -ne $tree) { $tree.Dispose() } }

    # Una pausa solicitada al crear el hijo ficticio detiene exclusivamente ese Job.
    $pauseRoot=Join-Path $testRoot 'pause-case'
    [IO.Directory]::CreateDirectory($pauseRoot) | Out-Null
    $pauseContext=New-JVContext $pauseRoot
    $pauseStart={
        $owned=Start-JVOwnedJob $hostExe '-NoProfile -NonInteractive -Command "Start-Sleep -Seconds 30"' $pauseRoot
        Set-JVPaused $pauseContext $true
        return $owned
    }.GetNewClosure()
    $result=Invoke-JVMonitor $pauseContext -StartChild $pauseStart -Presence { 'Clear' }
    $pauseEvents=Read-Events $pauseContext
    Assert-Case ($result -eq 0 -and @($pauseEvents | Where-Object {$_.event -eq 'owned_child_stopped'}).Count -eq 1) 'pause_stops_owned_fake_child'
    Assert-Case (@($pauseEvents | Where-Object {$_.event -eq 'restart_wait'}).Count -eq 0) 'intentional_stop_no_restart'

    # Stop afecta solo el Job de este hijo falso. Otro Job falso sigue vivo.
    $first=$null; $second=$null
    try {
        $first=Start-JVOwnedJob $hostExe '-NoProfile -NonInteractive -Command "Start-Sleep -Seconds 30"' $testRoot
        $second=Start-JVOwnedJob $hostExe '-NoProfile -NonInteractive -Command "Start-Sleep -Seconds 30"' $testRoot
        $first.Stop()
        Assert-Case (-not $first.Active -and $second.Active) 'stop_is_scoped_to_owned_job'
    } finally {
        if ($null -ne $first) { $first.Dispose() }
        if ($null -ne $second) { $second.Stop(); $second.Dispose() }
    }
    $record=[IO.File]::ReadAllText((Get-ChildItem -LiteralPath $context.Logs -Filter '*.jsonl' | Select-Object -First 1).FullName)
    Assert-Case ($record -notmatch 'CommandLine|api.key|token|amount|balance|password') 'lifecycle_logs_only'
    Write-Output ('SELFTEST OK | checks='+$script:checks+' | solo procesos ficticios | sin tarea registrada')
    exit 0
} catch {
    Write-Output ('SELFTEST NO COMPLETADO | checks='+$script:checks+' | tipo='+$_.Exception.GetType().Name)
    Write-Output 'Revisar permisos de Add-Type/Win32 y ejecutar este mismo ensayo desde PowerShell local. No se inició Python.'
    exit 1
}
