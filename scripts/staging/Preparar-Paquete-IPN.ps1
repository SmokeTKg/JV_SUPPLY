#Requires -Version 5.1
[CmdletBinding()]
param([switch]$Build, [string]$Destination)
$ErrorActionPreference='Stop'
$sourceRoot=[IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..\..'))
$modules=@('__init__.py','ipn_staging_hardened.py','ipn_local_staging.py','ipn_server.py',
    'nowpayments.py','nowpayments_flow.py','nowpayments_pricing.py','bep20.py',
    'payment_verification.py','payments.py','wallet.py','money.py','security.py','users.py',
    'db/__init__.py','db/database.py')
$schemas=@('schema.sql','wallet.sql','storefront.sql','restock.sql','notifications.sql',
    'operational_chats.sql','legacy_recipients.sql','payment_attempts.sql','payment_attempts_v9.sql',
    'checkout.sql','catalog_cache.sql','purchase_jobs.sql','personal_pay_reviews.sql',
    'personal_pay_amounts.sql','personal_pay_state.sql','wallet_bep20.sql','bep20_shared.sql','nowpayments_demo.sql')
$files=@($modules | ForEach-Object { 'jv_supply/'+$_ }) + @($schemas | ForEach-Object { 'jv_supply/db/'+$_ })
$toolNames=@('Verificar-IPN-Aislado.ps1','Iniciar-IPN-Aislado.ps1','Probar-IPN-Aislado.ps1','run_isolated_ipn.py')
foreach($relative in $files) {
    $item=Get-Item -LiteralPath (Join-Path $sourceRoot $relative) -ErrorAction Stop
    if($item.Attributes -band [IO.FileAttributes]::ReparsePoint) { throw 'Source reparse point rejected.' }
}
if(-not $Build) {
    [PSCustomObject]@{Mode='PLAN_ONLY';PythonModules=$modules.Count;SchemaFiles=$schemas.Count;
        CopiesCommercialData=$false;CreatesWindowsUser=$false;ChangesAclOrFirewall=$false;
        Requires='Explicit approval before copying, identity, ACL and network setup'}
    return
}
if(-not $Destination -or -not [IO.Path]::IsPathRooted($Destination)) { throw 'An absolute new destination is required.' }
$target=[IO.Path]::GetFullPath($Destination).TrimEnd('\')
if($target -eq [IO.Path]::GetPathRoot($target).TrimEnd('\') -or
   $target.Equals($sourceRoot,[StringComparison]::OrdinalIgnoreCase) -or
   $target.StartsWith($sourceRoot+'\',[StringComparison]::OrdinalIgnoreCase) -or
   $sourceRoot.StartsWith($target+'\',[StringComparison]::OrdinalIgnoreCase) -or (Test-Path -LiteralPath $target)) {
    throw 'Destination must be new and outside all commercial project ancestors.'
}
$ancestor=Get-Item -LiteralPath (Split-Path -Parent $target) -ErrorAction Stop
while($null -ne $ancestor) {
    if($ancestor.Attributes -band [IO.FileAttributes]::ReparsePoint) { throw 'Destination reparse point rejected.' }
    $ancestor=$ancestor.Parent
}
$null=New-Item -ItemType Directory -Path $target
$manifest=@()
foreach($relative in $files) {
    $output=Join-Path (Join-Path $target 'app') $relative
    $null=[IO.Directory]::CreateDirectory((Split-Path -Parent $output))
    Copy-Item -LiteralPath (Join-Path $sourceRoot $relative) -Destination $output
    $manifest += [PSCustomObject]@{Path=('app/'+$relative);SHA256=(Get-FileHash -LiteralPath $output -Algorithm SHA256).Hash}
}
foreach($name in $toolNames) {
    $output=Join-Path (Join-Path $target 'tools') $name
    $null=[IO.Directory]::CreateDirectory((Split-Path -Parent $output))
    Copy-Item -LiteralPath (Join-Path $PSScriptRoot $name) -Destination $output
    $manifest += [PSCustomObject]@{Path=('tools/'+$name);SHA256=(Get-FileHash -LiteralPath $output -Algorithm SHA256).Hash}
}
Copy-Item -LiteralPath (Join-Path $sourceRoot 'deploy/ipn-isolated/policy.example.json') -Destination (Join-Path $target 'policy.json')
[IO.File]::WriteAllText((Join-Path $target 'files.json'),($manifest | ConvertTo-Json -Depth 3),(New-Object Text.UTF8Encoding($false)))
[IO.File]::WriteAllText((Join-Path $target 'requirements-staging.txt'),"uvicorn==0.54.0`nhttpx==0.28.1`n",(New-Object Text.UTF8Encoding($false)))
Write-Output 'Bundle created. NOT APPROVED: identity, ACL, venv, run directory and network policy remain pending.'
