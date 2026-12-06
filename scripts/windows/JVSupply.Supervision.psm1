Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

function New-JVContext {
    param([Parameter(Mandatory)][string]$ProjectRoot)
    $root = (Resolve-Path -LiteralPath $ProjectRoot -ErrorAction Stop).ProviderPath
    $hash = [System.Security.Cryptography.SHA256]::Create()
    try { $key = -join ($hash.ComputeHash([Text.Encoding]::UTF8.GetBytes($root.ToUpperInvariant())) | ForEach-Object { $_.ToString('x2') }) }
    finally { $hash.Dispose() }
    $runtime = Join-Path $root '.runtime'
    [PSCustomObject]@{
        Root=$root; Key=$key; Runtime=$runtime
        Python=(Join-Path $root '.venv\Scripts\python.exe')
        Control=(Join-Path $runtime 'supervision-control.json')
        Lock=(Join-Path $runtime 'supervision.lock')
        Logs=(Join-Path $runtime 'supervision')
        TaskName=('JVSupply-Autostart-'+$key.Substring(0,12))
    }
}

function Get-JVPresenceFromRecords {
    param([object[]]$Records=@())
    $unknown = $false
    foreach ($record in $Records) {
        if ($record.Name -notmatch '^(python(?:w|[0-9.]+)?|py)\.exe$') { continue }
        if ([string]::IsNullOrWhiteSpace($record.CommandLine)) { $unknown=$true; continue }
        if ($record.CommandLine -match '(?i)(?:^|\s)(?:"?-m"?\s+"?jv_supply"?|"?-mjv_supply"?)(?=\s|$)') { return 'Present' }
    }
    if ($unknown) { return 'Unknown' }
    return 'Clear'
}

function Get-JVPresence {
    try {
        $records = @(Get-CimInstance Win32_Process -Filter "Name LIKE 'python%.exe' OR Name='py.exe'" -OperationTimeoutSec 10 -ErrorAction Stop)
        Get-JVPresenceFromRecords -Records $records
    } catch { return 'Unknown' } # Sin evidencia suficiente no se inicia otro bot.
}

function Enter-JVLease {
    param([Parameter(Mandatory)]$Context)
    [IO.Directory]::CreateDirectory($Context.Runtime) | Out-Null
    $mutex = [Threading.Mutex]::new($false,('Global\JVSupply-Supervisor-'+$Context.Key))
    $owned = $false
    try {
        try { $owned=$mutex.WaitOne(0) } catch [Threading.AbandonedMutexException] { $owned=$true }
        if (-not $owned) { $mutex.Dispose(); return $null }
        try { $stream=[IO.File]::Open($Context.Lock,[IO.FileMode]::OpenOrCreate,[IO.FileAccess]::ReadWrite,[IO.FileShare]::None) }
        catch [IO.IOException] { $mutex.ReleaseMutex(); $mutex.Dispose(); return $null }
        [PSCustomObject]@{ Mutex=$mutex; Stream=$stream }
    } catch {
        if ($owned) { $mutex.ReleaseMutex() }
        $mutex.Dispose()
        throw
    }
}

function Exit-JVLease {
    param($Lease)
    if ($null -ne $Lease) {
        try { $Lease.Stream.Dispose() } finally { $Lease.Mutex.ReleaseMutex(); $Lease.Mutex.Dispose() }
    }
}

function Get-JVPaused {
    param([Parameter(Mandatory)]$Context)
    if (-not [IO.File]::Exists($Context.Control)) { return $false }
    $stream=[IO.File]::Open($Context.Control,[IO.FileMode]::Open,[IO.FileAccess]::Read,([IO.FileShare]::ReadWrite -bor [IO.FileShare]::Delete))
    $reader=$null
    try {
        $reader=[IO.StreamReader]::new($stream,[Text.Encoding]::UTF8,$true)
        $state=$reader.ReadToEnd() | ConvertFrom-Json
    } finally {
        if ($null -ne $reader) { $reader.Dispose() }
        $stream.Dispose()
    }
    if ($state.schema -ne 1 -or $state.projectKey -ne $Context.Key -or $state.paused -isnot [bool]) {
        throw 'invalid_supervision_control'
    }
    return $state.paused
}

function Set-JVPaused {
    param([Parameter(Mandatory)]$Context,[Parameter(Mandatory)][bool]$Paused)
    [IO.Directory]::CreateDirectory($Context.Runtime) | Out-Null
    if ([IO.File]::Exists($Context.Control)) { $null=Get-JVPaused $Context }
    $temporary = $Context.Control+'.'+[Guid]::NewGuid().ToString('N')+'.tmp'
    $value=@{schema=1;projectKey=$Context.Key;paused=$Paused} | ConvertTo-Json -Compress
    [IO.File]::WriteAllText($temporary,$value,[Text.UTF8Encoding]::new($false))
    if ([IO.File]::Exists($Context.Control)) { [IO.File]::Replace($temporary,$Context.Control,[NullString]::Value) }
    else { [IO.File]::Move($temporary,$Context.Control) }
}

function Write-JVEvent {
    param([Parameter(Mandatory)]$Context,[Parameter(Mandatory)][string]$Event,[long]$Code=0,[long]$Child=0,[int]$Delay=0)
    if ($Event -notmatch '^[a-z_]{1,40}$') { throw 'invalid_event_code' }
    [IO.Directory]::CreateDirectory($Context.Logs) | Out-Null
    $record=@{utc=[DateTime]::UtcNow.ToString('o');event=$Event;code=$Code;child_pid=$Child;delay_seconds=$Delay}
    $path=Join-Path $Context.Logs ([DateTime]::UtcNow.ToString('yyyy-MM-dd')+'.jsonl')
    [IO.File]::AppendAllText($path,(($record | ConvertTo-Json -Compress)+[Environment]::NewLine),[Text.UTF8Encoding]::new($false))
}

function Get-JVNativeError {
    param([Exception]$Exception)
    $current=$Exception
    while ($null -ne $current) {
        if ($current -is [ComponentModel.Win32Exception]) { return [long]$current.NativeErrorCode }
        $current=$current.InnerException
    }
    return [long]$Exception.HResult
}

function Initialize-JVNative {
    if ($null -eq ('JVSupply.Windows.OwnedJob' -as [type])) {
        Add-Type -Path (Join-Path $PSScriptRoot 'JVSupply.Process.cs') -ErrorAction Stop
    }
}

function Start-JVOwnedJob {
    param([Parameter(Mandatory)][string]$Executable,[string]$Arguments,[Parameter(Mandatory)][string]$Directory)
    Initialize-JVNative
    [JVSupply.Windows.OwnedJob]::Start($Executable,$Arguments,$Directory)
}

function Get-JVBackoff {
    param([int]$Failures,[int]$BaseSeconds=15)
    return [int][Math]::Min(300,$BaseSeconds*[Math]::Pow(2,[Math]::Min(5,[Math]::Max(0,$Failures-1))))
}

function Wait-JVRetry {
    param($Context,[int]$Seconds)
    for ($index=0; $index -lt $Seconds; $index++) {
        if (Get-JVPaused $Context) { return }
        Start-Sleep -Seconds 1
    }
}

function Invoke-JVMonitor {
    # Los adaptadores son privados de estos scripts: el ensayo entrega solo hijos
    # PowerShell ficticios. El entrypoint comercial fija python.exe y -m jv_supply.
    param([Parameter(Mandatory)]$Context,[Parameter(Mandatory)][scriptblock]$StartChild,
          [scriptblock]$Presence={ Get-JVPresence },
          [scriptblock]$Delay={ param($ctx,$seconds) Wait-JVRetry $ctx $seconds },
          [ValidateRange(5,300)][int]$BaseSeconds=15,[int]$MaxAttempts=0,
          [ValidateRange(20,1000)][int]$PollMilliseconds=500)
    $lease=Enter-JVLease $Context
    if ($null -eq $lease) { return 0 }
    $child=$null
    $attempts=0; $failures=0
    try {
        Write-JVEvent $Context 'supervisor_started'
        while (-not (Get-JVPaused $Context)) {
            $found=& $Presence
            if ($found -eq 'Present') { Write-JVEvent $Context 'existing_bot_no_takeover'; return 0 }
            if ($found -ne 'Clear') { Write-JVEvent $Context 'process_detection_unavailable'; return 2 }
            $attempts++
            $watch=[Diagnostics.Stopwatch]::StartNew()
            try {
                $child=& $StartChild
                Write-JVEvent $Context 'child_started' -Child $child.ProcessId
                while ($child.Active) {
                    if (Get-JVPaused $Context) {
                        $child.Stop()
                        Write-JVEvent $Context 'owned_child_stopped' -Child $child.ProcessId
                        return 0
                    }
                    Start-Sleep -Milliseconds $PollMilliseconds
                }
                Write-JVEvent $Context 'child_exited' -Code $child.ExitCode -Child $child.ProcessId
            } catch {
                Write-JVEvent $Context 'child_start_or_monitor_error' -Code (Get-JVNativeError $_.Exception)
                # Un fallo durante el seguimiento no autoriza arrancar otro árbol.
                if ($null -ne $child) { $child.Stop() }
            } finally {
                if ($null -ne $child) { $child.Dispose(); $child=$null }
            }
            if (Get-JVPaused $Context) { return 0 }
            if ($MaxAttempts -gt 0 -and $attempts -ge $MaxAttempts) { return 0 }
            if ($watch.Elapsed.TotalSeconds -ge 300) { $failures=0 }
            $failures++
            $seconds=Get-JVBackoff -Failures $failures -BaseSeconds $BaseSeconds
            Write-JVEvent $Context 'restart_wait' -Delay $seconds
            & $Delay $Context $seconds
        }
        Write-JVEvent $Context 'supervisor_paused'
        return 0
    } finally {
        try { if ($null -ne $child) { $child.Dispose() } }
        finally { Exit-JVLease $lease }
    }
}

Export-ModuleMember -Function New-JVContext,Get-JVPresenceFromRecords,Get-JVPresence,Enter-JVLease,Exit-JVLease,Get-JVPaused,Set-JVPaused,Write-JVEvent,Start-JVOwnedJob,Get-JVBackoff,Invoke-JVMonitor
