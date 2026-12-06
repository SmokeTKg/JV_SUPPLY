#Requires -Version 5.1
[CmdletBinding()]
param()
$ErrorActionPreference='Stop'
$root=[IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
$policy=Get-Content -LiteralPath (Join-Path $root 'policy.json') -Raw | ConvertFrom-Json
if([Security.Principal.WindowsIdentity]::GetCurrent().User.Value -ne $policy.ExpectedSid) { throw 'Wrong staging identity.' }
$session=Get-Content -LiteralPath (Join-Path $root 'run\current-session.json') -Raw | ConvertFrom-Json
$health=Invoke-WebRequest -UseBasicParsing -Uri 'http://127.0.0.1:8766/healthz' -TimeoutSec 3 -MaximumRedirection 0
if($health.StatusCode -ne 200 -or $health.Content.Trim() -ne 'READY_STAGING') { throw 'Health not ready.' }
$body=$session.payload | ConvertTo-Json -Compress
$hmac=New-Object Security.Cryptography.HMACSHA512
try {
    $hmac.Key=[Text.Encoding]::UTF8.GetBytes($session.secret)
    $signature=[BitConverter]::ToString($hmac.ComputeHash([Text.Encoding]::UTF8.GetBytes($body))).Replace('-','').ToLowerInvariant()
} finally { $hmac.Dispose() }
foreach($attempt in 1..2) {
    $response=Invoke-WebRequest -UseBasicParsing -Uri 'http://127.0.0.1:8766/payments/nowpayments/ipn' -Method Post `
        -TimeoutSec 3 -MaximumRedirection 0 -ContentType 'application/json' -Headers @{'x-nowpayments-sig'=$signature} -Body $body
    if($response.StatusCode -ne 200) { throw 'Synthetic event not received.' }
}
$rejected=$false
try {
    $null=Invoke-WebRequest -UseBasicParsing -Uri 'http://127.0.0.1:8766/payments/nowpayments/ipn' -Method Post `
        -TimeoutSec 3 -MaximumRedirection 0 -ContentType 'application/json' -Headers @{'x-nowpayments-sig'=('0'*128)} -Body $body
} catch {
    if($null -ne $_.Exception.Response -and [int]$_.Exception.Response.StatusCode -eq 400) { $rejected=$true }
    else { throw 'Invalid signature did not return HTTP 400.' }
}
if(-not $rejected) { throw 'Invalid signature accepted: do not expose.' }
$session=$null; $signature=$null
Write-Output 'Synthetic signed/repeated IPN received. No payment, Wallet credit, purchase or delivery authorized.'
