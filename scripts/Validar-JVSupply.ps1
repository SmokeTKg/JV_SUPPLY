# Solo validación. No detiene/arranca el bot ni abre SQLite de producción.
[CmdletBinding()]
param([switch]$Focused)

$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path -Parent $PSScriptRoot
$runtimePath = Join-Path $projectRoot '.runtime'
[System.IO.Directory]::CreateDirectory($runtimePath) | Out-Null
$logPath = Join-Path $runtimePath 'ultima_prueba.log'
$utf8 = [System.Text.UTF8Encoding]::new($false)

if (Test-Path -LiteralPath $logPath) {
    $archiveName = 'ultima_prueba.{0}.{1}.log' -f [DateTime]::UtcNow.ToString('yyyyMMdd-HHmmss-fff'), [Guid]::NewGuid().ToString('N').Substring(0, 8)
    Copy-Item -LiteralPath $logPath -Destination (Join-Path $runtimePath $archiveName)
}

$pythonArguments = @('-m', 'unittest')
if ($Focused) {
    $pythonArguments += @(
        'tests.test_database_migrations',
        'tests.test_database',
        'tests.test_payment_attempts',
        'tests.test_wallet.WalletMigrationTests',
        'tests.test_account_history.AccountHistoryTests.test_migration_from_six_is_additive_idempotent_and_preserves_business_rows',
        'tests.test_account_history.AccountHistoryTests.test_failed_storefront_migration_rolls_back_without_locking_sqlite',
        'tests.test_multiprovider.MultiRestockTests.test_migration_from_five_preserves_users_inventory_and_silence',
        'tests.test_notifications_ui.NotificationConfigurationTests.test_version_three_migration_never_announces_historical_new_products',
        '-q'
    )
} else {
    $pythonArguments += @('discover', '-s', 'tests', '-q')
}
$header = 'JV Supply | Validación UTC: {0}{1}python {2}{1}{1}' -f [DateTime]::UtcNow.ToString('o'), [Environment]::NewLine, ($pythonArguments -join ' ')
[System.IO.File]::WriteAllText($logPath, $header, $utf8)
Write-Host ('Ejecutando {0}. Registro completo: {1}' -f $(if ($Focused) { 'pruebas de migración' } else { 'suite completa' }), $logPath)

$process = [System.Diagnostics.Process]::new()
$exitCode = 1
$combined = ''
try {
    $process.StartInfo.FileName = Join-Path $projectRoot '.venv\Scripts\python.exe'
    $process.StartInfo.Arguments = $pythonArguments -join ' '
    $process.StartInfo.WorkingDirectory = $projectRoot
    $process.StartInfo.UseShellExecute = $false
    $process.StartInfo.CreateNoWindow = $true
    $process.StartInfo.RedirectStandardOutput = $true
    $process.StartInfo.RedirectStandardError = $true
    $process.StartInfo.StandardOutputEncoding = $utf8
    $process.StartInfo.StandardErrorEncoding = $utf8
    $process.StartInfo.EnvironmentVariables['PYTHONIOENCODING'] = 'utf-8'
    if (-not $process.Start()) { throw 'No se pudo iniciar el intérprete de pruebas.' }
    # Leer ambos canales simultáneamente evita bloqueos por buffers llenos.
    $stdoutTask = $process.StandardOutput.ReadToEndAsync()
    $stderrTask = $process.StandardError.ReadToEndAsync()
    $process.WaitForExit()
    $combined = $stdoutTask.GetAwaiter().GetResult() + $stderrTask.GetAwaiter().GetResult()
    $exitCode = $process.ExitCode
} catch {
    $combined = 'No se pudieron ejecutar las pruebas: ' + $_.Exception.Message + [Environment]::NewLine
    $exitCode = 1
} finally {
    $process.Dispose()
}

[System.IO.File]::AppendAllText($logPath, $combined, $utf8)
if ($exitCode -eq 0 -and $combined -notmatch '(?m)^OK(?:\s+\([^\r\n]*\))?\s*$') {
    $exitCode = 1
    $reason = [Environment]::NewLine + 'FALLO: el proceso terminó sin confirmar OK de unittest.'
    [System.IO.File]::AppendAllText($logPath, $reason, $utf8)
    $combined += $reason
}
[System.IO.File]::AppendAllText($logPath, [Environment]::NewLine + "Código de salida: $exitCode" + [Environment]::NewLine, $utf8)

if ($exitCode -ne 0) {
    Write-Host 'FALLO. No iniciar JV Supply.' -ForegroundColor Red
    # Omitir ruido previo; conservar todos los tracebacks y el resumen del fallo.
    $tracebackStart = $combined.IndexOf('======================================================================')
    if ($tracebackStart -ge 0) { Write-Host $combined.Substring($tracebackStart) }
    else { Write-Host $combined }
    Write-Host ('Detalles completos: ' + $logPath)
    exit $exitCode
}

$summary = [regex]::Matches($combined, '(?m)^(?:Ran \d+ tests? in [^\r\n]+|OK(?:[^\r\n]*))\r?$')
foreach ($line in $summary) { Write-Host $line.Value.Trim() }
Write-Host 'Validación terminada. Este script no inicia el bot.'
exit 0
