#Requires -Version 5.1
[CmdletBinding()]
param()

$ErrorActionPreference = 'Stop'
# Destino fijo y loopback. No se admiten URLs públicas ni credenciales del entorno.
$health = Invoke-WebRequest -UseBasicParsing -Uri 'http://127.0.0.1:8765/healthz' -Method Get -TimeoutSec 5 -MaximumRedirection 0
if ($health.StatusCode -ne 200 -or $health.Content.Trim() -ne 'READY_STAGING') {
    throw 'El destino no respondió como receptor de staging.'
}
Write-Output 'SALUD LOCAL: OK'

# Orden ASCII de claves, valores monetarios como strings: JSON canónico del fixture.
$payload = [ordered]@{
    actually_paid = '0.77'
    network = 'bsc'
    order_id = ('e' * 32)
    outcome_amount = '0.77'
    outcome_currency = 'usdtbsc'
    pay_address = ('0x' + ('1' * 40))
    pay_amount = '0.77'
    pay_currency = 'usdtbsc'
    payin_hash = ('0x' + ('2' * 64))
    payment_id = '87650001'
    payment_status = 'finished'
    price_amount = '0.77'
    price_currency = 'usd'
}
$body = $payload | ConvertTo-Json -Compress
$hmac = New-Object Security.Cryptography.HMACSHA512
try {
    $hmac.Key = [Text.Encoding]::UTF8.GetBytes('synthetic-local-ipn-not-for-production')
    $signature = [BitConverter]::ToString($hmac.ComputeHash([Text.Encoding]::UTF8.GetBytes($body))).Replace('-', '').ToLowerInvariant()
} finally { $hmac.Dispose() }
$uri = 'http://127.0.0.1:8765/payments/nowpayments/ipn'
foreach ($attempt in 1..2) {
    $response = Invoke-WebRequest -UseBasicParsing -Uri $uri -Method Post -TimeoutSec 5 -MaximumRedirection 0 `
        -ContentType 'application/json' -Headers @{'x-nowpayments-sig' = $signature} -Body $body
    if ($response.StatusCode -ne 200 -or $response.Content.Trim() -ne 'OK') {
        throw 'El IPN sintético no fue aceptado de forma segura.'
    }
}
Write-Output 'IPN FIRMADO Y REPETIDO: HTTP 200 (recepción; no confirma pago ni entrega)'
$rejected = $false
try {
    $null = Invoke-WebRequest -UseBasicParsing -Uri $uri -Method Post -TimeoutSec 5 -MaximumRedirection 0 `
        -ContentType 'application/json' -Headers @{'x-nowpayments-sig' = ('0' * 128)} -Body $body
} catch {
    if ($null -ne $_.Exception.Response -and [int]$_.Exception.Response.StatusCode -eq 400) {
        $rejected = $true
    } else { throw 'La comprobación de firma inválida no obtuvo HTTP 400.' }
}
if (-not $rejected) { throw 'Firma inválida aceptada: no conectar túnel.' }
Write-Output 'FIRMA INVÁLIDA: RECHAZADA'
Write-Output 'Solo fixture local. Sin conciliador financiero ni llamadas comerciales.'
