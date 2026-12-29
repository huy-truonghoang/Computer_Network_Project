[CmdletBinding(SupportsShouldProcess)]
param(
    [ValidateSet('Status', 'Apply', 'Rollback')]
    [string]$Action = 'Status',
    [ValidateRange(0, 2147483647)]
    [int]$InterfaceIndex = 0,
    [guid]$AdapterGuid = [guid]::Empty,
    [string]$BackupPath = (Join-Path $env:LOCALAPPDATA 'OpenGuardKids\dns-backup.json'),
    [string]$ProbeName = 'health.openguard.internal',
    [switch]$OnlyIfOwned
)

$ErrorActionPreference = 'Stop'
$loopback = @{ IPv4 = '127.0.0.1'; IPv6 = '::1' }

function Get-StaticDns([guid]$AdapterGuid, [string]$Family) {
    $service = if ($Family -eq 'IPv4') { 'Tcpip' } else { 'Tcpip6' }
    $key = "HKLM:\SYSTEM\CurrentControlSet\Services\$service\Parameters\Interfaces\$($AdapterGuid.ToString('B'))"
    if (Test-Path -LiteralPath $key) {
        $settings = Get-ItemProperty -LiteralPath $key
        if ($settings.ProfileNameServer) {
            throw "The $Family adapter has a DNS profile override; it must be handled separately."
        }
        foreach ($value in ([string]$settings.NameServer -split '[,\s]+')) {
            if ($value) { ([ipaddress]$value).ToString() }
        }
    }
}

function Get-DnsRecord([int]$Index, [string]$Family) {
    $records = @(Get-DnsClientServerAddress -InterfaceIndex $Index -AddressFamily $Family)
    if ($records.Count -ne 1) {
        throw "Expected one $Family DNS setting for adapter $Index."
    }
    return $records[0]
}

function Assert-Administrator {
    $identity = [Security.Principal.WindowsIdentity]::GetCurrent()
    $principal = [Security.Principal.WindowsPrincipal]::new($identity)
    if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
        throw 'Run Apply or Rollback in an elevated PowerShell.'
    }
}

function Save-DnsBackup([object]$Snapshot, [string]$Path) {
    $folder = Split-Path -Parent $Path
    [IO.Directory]::CreateDirectory($folder) | Out-Null
    $stream = [IO.File]::Open($Path, [IO.FileMode]::CreateNew, [IO.FileAccess]::Write)
    try {
        $json = $Snapshot | ConvertTo-Json -Depth 6
        $bytes = [Text.Encoding]::UTF8.GetBytes($json)
        $stream.Write($bytes, 0, $bytes.Length)
        $stream.Flush($true)
    } finally {
        $stream.Dispose()
    }
}

function Restore-AdapterDns([object]$Adapter, [object[]]$Families) {
    $index = $Adapter.ifIndex
    $guid = [guid]$Adapter.InterfaceGuid
    $settings = foreach ($item in $Families) {
        if ($item.Family -notin @('IPv4', 'IPv6')) {
            throw 'Backup has an invalid address family.'
        }
        $addresses = @($item.StaticAddresses | ForEach-Object {
            $ip = [ipaddress]$_
            $expected = if ($item.Family -eq 'IPv4') { 'InterNetwork' } else { 'InterNetworkV6' }
            if ($ip.AddressFamily -ne $expected) { throw 'Backup address family does not match its entry.' }
            $ip.ToString()
        })
        $null = @(Get-StaticDns $guid $item.Family)
        $record = Get-DnsRecord $index $item.Family
        $alreadyRestored = $false
        if ($OnlyIfOwned) {
            $currentStatic = @(Get-StaticDns $guid $item.Family)
            $alreadyRestored = ($currentStatic -join ',') -eq ($addresses -join ',')
            $current = @($record.ServerAddresses | ForEach-Object { ([ipaddress]$_).ToString() })
            if (-not $alreadyRestored -and (($current -join ',') -ne $loopback[$item.Family])) {
                throw "DNS for $($item.Family) changed outside OpenGuard; saved backup retained without overwriting it."
            }
        }
        [pscustomobject]@{ Family = $item.Family; Addresses = $addresses; Record = $record; AlreadyRestored = $alreadyRestored }
    }
    $restoreErrors = @()
    foreach ($setting in $settings) {
        try {
            if ($setting.AlreadyRestored) { continue }
            if ($setting.Addresses.Count -gt 0) {
                Set-DnsClientServerAddress -InputObject $setting.Record -ServerAddresses $setting.Addresses -Confirm:$false
            } else {
                Set-DnsClientServerAddress -InputObject $setting.Record -ResetServerAddresses -Confirm:$false
            }
            $current = @(Get-StaticDns $guid $setting.Family)
            if (($current -join ',') -ne ($setting.Addresses -join ',')) {
                throw "Verification failed for $($setting.Family)."
            }
        } catch {
            $restoreErrors += $_.Exception.Message
        }
    }
    if ($restoreErrors.Count -gt 0) { throw ($restoreErrors -join ' ') }
    Clear-DnsClientCache
}

if ($Action -eq 'Status') {
    if ($InterfaceIndex) {
        Get-DnsClientServerAddress -InterfaceIndex $InterfaceIndex
    } else {
        Get-DnsClientServerAddress
    }
    return
}

$snapshotPath = if ([IO.Path]::IsPathRooted($BackupPath)) {
    [IO.Path]::GetFullPath($BackupPath)
} else {
    [IO.Path]::GetFullPath((Join-Path (Get-Location).ProviderPath $BackupPath))
}
if ($Action -eq 'Rollback') {
    $snapshot = Get-Content -Raw -LiteralPath $snapshotPath -Encoding UTF8 | ConvertFrom-Json
    if ($snapshot.Version -ne 1 -or $snapshot.Computer -ne $env:COMPUTERNAME -or -not $snapshot.Families) {
        throw 'Backup version, computer name, or address families are invalid.'
    }
    $adapterGuid = [guid]$snapshot.AdapterGuid
    $matches = @(Get-NetAdapter -IncludeHidden | Where-Object { [guid]$_.InterfaceGuid -eq $adapterGuid })
    if ($matches.Count -ne 1 -or ($InterfaceIndex -and $matches[0].ifIndex -ne $InterfaceIndex)) {
        throw 'Backup does not match the selected network adapter.'
    }
    $adapter = $matches[0]
} elseif ($AdapterGuid -ne [guid]::Empty) {
    $found = @(Get-NetAdapter -IncludeHidden | Where-Object { [guid]$_.InterfaceGuid -eq $AdapterGuid })
    if ($found.Count -ne 1) { throw "Cannot uniquely resolve adapter GUID $AdapterGuid" }
    $adapter = $found[0]
    Write-Output "DNS GUID=$AdapterGuid configured=$InterfaceIndex current=$($adapter.ifIndex)"
} else {
    if (-not $InterfaceIndex) { throw 'Apply requires -InterfaceIndex.' }
    $adapter = Get-NetAdapter -InterfaceIndex $InterfaceIndex
}

if (-not $PSCmdlet.ShouldProcess($adapter.Name, "$Action OpenGuard DNS configuration")) { return }

Assert-Administrator

if ($Action -eq 'Rollback') {
    Restore-AdapterDns $adapter @($snapshot.Families)
    Write-Output "Original DNS restored on adapter $($adapter.Name). Backup retained at $snapshotPath"
    return
}

if (Test-Path -LiteralPath $snapshotPath) {
    throw "Backup already exists at $snapshotPath. Use a new path or restore the saved configuration first."
}
$families = @(Get-NetIPInterface -InterfaceIndex $adapter.ifIndex |
    Select-Object -ExpandProperty AddressFamily -Unique | ForEach-Object { $_.ToString() })
if ('IPv4' -notin $families) { throw 'The adapter must have an IPv4 interface.' }
$snapshot = [pscustomobject]@{
    Version = 1
    Computer = $env:COMPUTERNAME
    AdapterGuid = [string]$adapter.InterfaceGuid
    Families = @(
        foreach ($family in $families) {
            $null = Get-DnsRecord $adapter.ifIndex $family
            $address = $loopback[$family]
            $null = Resolve-DnsName -Name $ProbeName -Server $address -Type A -DnsOnly -NoHostsFile
            $null = Resolve-DnsName -Name $ProbeName -Server $address -Type A -DnsOnly -NoHostsFile -TcpOnly
            [pscustomobject]@{
                Family = $family
                OriginalAddresses = @((Get-DnsRecord $adapter.ifIndex $family).ServerAddresses)
                StaticAddresses = @(Get-StaticDns ([guid]$adapter.InterfaceGuid) $family)
            }
        }
    )
}
Save-DnsBackup $snapshot $snapshotPath

try {
    foreach ($family in $families) {
        $address = $loopback[$family]
        if ([guid](Get-NetAdapter -InterfaceIndex $adapter.ifIndex).InterfaceGuid -ne [guid]$snapshot.AdapterGuid) {
            throw 'Adapter changed during DNS Apply.'
        }
        Set-DnsClientServerAddress -InputObject (Get-DnsRecord $adapter.ifIndex $family) -ServerAddresses @($address) -Confirm:$false
        $configured = @((Get-DnsRecord $adapter.ifIndex $family).ServerAddresses)
        if ($configured.Count -ne 1 -or ([ipaddress]$configured[0]).ToString() -ne $address) {
            throw "Windows did not retain the loopback DNS server for $family."
        }
    }
    Clear-DnsClientCache
} catch {
    $applyError = $_.Exception.Message
    try {
        Restore-AdapterDns $adapter @($snapshot.Families)
    } catch {
        throw "Apply failed: $applyError. Automatic rollback failed: $($_.Exception.Message). Backup: $snapshotPath"
    }
    throw "Apply failed and the original DNS was restored: $applyError. Backup: $snapshotPath"
}
Write-Output "Loopback DNS applied to $($adapter.Name). Rollback backup: $snapshotPath"
