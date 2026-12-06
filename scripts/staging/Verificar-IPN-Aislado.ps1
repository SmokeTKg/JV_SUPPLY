#Requires -Version 5.1
[CmdletBinding()]
param()
$ErrorActionPreference='Stop'
$root=[IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
$ancestor=Get-Item -LiteralPath $root -ErrorAction Stop
while($null -ne $ancestor) {
    if($ancestor.Attributes -band [IO.FileAttributes]::ReparsePoint) { throw 'NO APTO: bundle reparse point.' }
    $ancestor=$ancestor.Parent
}
$policy=Get-Content -LiteralPath (Join-Path $root 'policy.json') -Raw | ConvertFrom-Json
$identity=[Security.Principal.WindowsIdentity]::GetCurrent()
$sid=$identity.User.Value
if($policy.Version -ne 1 -or $policy.ExpectedSid -notmatch '^S-1-5-21-(\d+-){3}\d+$' -or
   $policy.CommercialOwnerSid -notmatch '^S-1-5-21-(\d+-){3}\d+$' -or
   $sid -ne $policy.ExpectedSid -or $sid -eq $policy.CommercialOwnerSid -or
   -not $policy.CoverageConfirmedByOwner -or
   @($identity.Groups | Where-Object { $_.Value -eq 'S-1-5-32-544' }).Count -gt 0) {
    throw 'NO APTO: missing policy, wrong identity or administrator token. No server started.'
}
foreach($tag in @('project','env','database','data','backups','inventory')) {
    if(@($policy.ProtectedPaths | Where-Object { $_.Tag -eq $tag -and [IO.Path]::IsPathRooted($_.Path) }).Count -lt 1) {
        throw 'NO APTO: incomplete commercial resource coverage.'
    }
}
if(-not [IO.Path]::IsPathRooted($policy.CommercialRoot)) { throw 'NO APTO: missing commercial root.' }
$commercial=[IO.Path]::GetFullPath($policy.CommercialRoot).TrimEnd('\')
if($root.Equals($commercial,[StringComparison]::OrdinalIgnoreCase) -or
   $root.StartsWith($commercial+'\',[StringComparison]::OrdinalIgnoreCase)) { throw 'NO APTO: bundle inside commercial root.' }

# OPEN_EXISTING only. No ReadFile, WriteFile, create, truncate, rename or delete.
$native=@'
using System;
using System.Runtime.InteropServices;
public static class JVStagingNegativeAccess {
 [DllImport("kernel32.dll",CharSet=CharSet.Unicode,SetLastError=true)]
 static extern IntPtr CreateFileW(string path,uint access,uint share,IntPtr security,uint disposition,uint flags,IntPtr template);
 [DllImport("kernel32.dll")] static extern bool CloseHandle(IntPtr value);
 public static int Probe(string path,uint access,bool directory) {
   IntPtr h=CreateFileW(path,access,7,IntPtr.Zero,3,directory ? 0x02000000u : 0u,IntPtr.Zero);
   if(h==new IntPtr(-1)) return Marshal.GetLastWin32Error();
   CloseHandle(h); return 0;
 }
}
'@
if(-not ('JVStagingNegativeAccess' -as [type])) { Add-Type -TypeDefinition $native }
foreach($resource in $policy.ProtectedPaths) {
    foreach($mask in @(1,2,4,65536,262144)) {
        $result=[JVStagingNegativeAccess]::Probe([IO.Path]::GetFullPath($resource.Path),[uint32]$mask,[bool]$resource.Directory)
        if($result -ne 5) { throw 'NO APTO: commercial access not denied with ERROR_ACCESS_DENIED (missing path/sharing error is not proof).' }
    }
    if($resource.Directory -and [JVStagingNegativeAccess]::Probe($resource.Path,64,$true) -ne 5) {
        throw 'NO APTO: delete-child access not denied.'
    }
}
foreach($relative in @('policy.json','files.json','tools','app','.venv')) {
    $path=Join-Path $root $relative
    foreach($mask in @(2,4,65536,262144)) {
        $directory=$relative -in @('tools','app','.venv')
        if([JVStagingNegativeAccess]::Probe($path,[uint32]$mask,$directory) -ne 5) {
            throw 'NO APTO: code/policy/runtime dependencies are writable or unverified.'
        }
    }
}
$run=Join-Path $root 'run'
$acl=Get-Acl -LiteralPath $run
if(-not $acl.AreAccessRulesProtected) { throw 'NO APTO: run directory must have a private protected DACL.' }
$allowed=@($sid,'S-1-5-18','S-1-5-32-544')
foreach($ace in $acl.GetAccessRules($true,$true,[Security.Principal.SecurityIdentifier])) {
    if($ace.AccessControlType -eq 'Allow' -and $ace.IdentityReference.Value -notin $allowed) {
        throw 'NO APTO: session directory grants access to another principal.'
    }
}
foreach($entry in (Get-Content -LiteralPath (Join-Path $root 'files.json') -Raw | ConvertFrom-Json)) {
    if($entry.Path -match '\.\.' -or [IO.Path]::IsPathRooted($entry.Path)) { throw 'NO APTO: invalid manifest.' }
    $path=Join-Path $root $entry.Path
    foreach($mask in @(2,4,65536,262144)) {
        if([JVStagingNegativeAccess]::Probe($path,[uint32]$mask,$false) -ne 5) { throw 'NO APTO: mutable code/manifest entry.' }
    }
    if((Get-FileHash -LiteralPath $path -Algorithm SHA256).Hash -ne $entry.SHA256) { throw 'NO APTO: bundle changed.' }
}
foreach($file in (Get-ChildItem -LiteralPath (Join-Path $root '.venv') -File -Recurse)) {
    if($file.Attributes -band [IO.FileAttributes]::ReparsePoint) { throw 'NO APTO: runtime reparse point.' }
    foreach($mask in @(2,4,65536,262144)) {
        if([JVStagingNegativeAccess]::Probe($file.FullName,[uint32]$mask,$false) -ne 5) { throw 'NO APTO: mutable dependency.' }
    }
}
$homeLine=@(Get-Content -LiteralPath (Join-Path $root '.venv\pyvenv.cfg') | Where-Object { $_ -match '^home\s*=' })
if($homeLine.Count -ne 1) { throw 'NO APTO: base Python location not verified.' }
$pythonHome=($homeLine[0] -split '=',2)[1].Trim()
if(-not [IO.Path]::IsPathRooted($pythonHome) -or $pythonHome.StartsWith($commercial+'\',[StringComparison]::OrdinalIgnoreCase)) {
    throw 'NO APTO: commercial or unknown base interpreter.'
}
foreach($mask in @(2,4,64,65536,262144)) {
    if([JVStagingNegativeAccess]::Probe($pythonHome,[uint32]$mask,$true) -ne 5) { throw 'NO APTO: base interpreter directory not read-only.' }
}

# Read effective policy only; never create/change a firewall rule in this script.
if((Get-Service -Name MpsSvc).Status -ne 'Running' -or
   @(Get-NetFirewallProfile -PolicyStore ActiveStore | Where-Object { $_.Enabled -ne $true }).Count -gt 0) {
    throw 'NO APTO: firewall service/profiles not verified.'
}
$rule=Get-NetFirewallRule -PolicyStore ActiveStore -Name $policy.OutboundRuleName -ErrorAction Stop
if(@($rule).Count -ne 1 -or $rule.Enabled -ne 'True' -or $rule.Direction -ne 'Outbound' -or
   $rule.Action -ne 'Block' -or [string]$rule.Profile -ne 'Any') { throw 'NO APTO: no effective outbound block.' }
$security=$rule | Get-NetFirewallSecurityFilter
$userFilter='D:(A;;CC;;;'+$sid+')'
$ports=$rule | Get-NetFirewallPortFilter
$addresses=$rule | Get-NetFirewallAddressFilter
if($security.LocalUser -ne $userFilter -or ($rule | Get-NetFirewallApplicationFilter).Program -ne 'Any' -or
   $ports.Protocol -ne 'Any' -or [string]$ports.LocalPort -ne 'Any' -or [string]$ports.RemotePort -ne 'Any' -or
   [string]$addresses.LocalAddress -ne 'Any' -or [string]$addresses.RemoteAddress -ne 'Any' -or
   [string]($rule | Get-NetFirewallInterfaceFilter).InterfaceAlias -ne 'Any' -or
   [string]($rule | Get-NetFirewallInterfaceTypeFilter).InterfaceType -ne 'Any' -or
   [string]($rule | Get-NetFirewallServiceFilter).Service -ne 'Any') {
    throw 'NO APTO: network block is not scoped to this identity for all programs/protocols/destinations.'
}
$socket=New-Object Net.Sockets.Socket([Net.Sockets.AddressFamily]::InterNetwork,[Net.Sockets.SocketType]::Stream,[Net.Sockets.ProtocolType]::Tcp)
try {
    # Reserved TEST-NET address: no commercial service or HTTP/DNS request.
    $task=$socket.ConnectAsync([Net.IPAddress]::Parse('203.0.113.1'),443)
    try {
        if(-not $task.Wait(1500)) { throw 'NO APTO: timeout is not a policy denial.' }
        throw 'NO APTO: outbound connect was not denied.'
    } catch {
        $errorObject=$_.Exception
        while($null -ne $errorObject.InnerException) { $errorObject=$errorObject.InnerException }
        if($errorObject -isnot [Net.Sockets.SocketException] -or $errorObject.NativeErrorCode -ne 10013) {
            throw 'NO APTO: explicit Windows network denial was not demonstrated.'
        }
    }
} finally { $socket.Dispose() }
Write-Output 'PREFLIGHT PASSED for this identity. Not a public-exposure approval; inspect PID/listener and HTTP tests next.'
