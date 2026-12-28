#requires -Version 5.1
# Use 64-bit Windows PowerShell. Only the watchdog starts sharing.
param(
    [ValidateSet('start','on','stop','off','status','devices','configure')]
    [string]$Action = 'status',
    [string]$Root = (Join-Path ([Environment]::GetFolderPath('CommonApplicationData')) 'PC-Hotspot'),
    [int]$EnginePid
)
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Runtime.WindowsRuntime
Add-Type -AssemblyName System.Security
. "$PSScriptRoot\state.ps1"

function Get-HotspotManager {
    $network = [Windows.Networking.Connectivity.NetworkInformation,Windows.Networking.Connectivity,ContentType=WindowsRuntime]
    $type = [Windows.Networking.NetworkOperators.NetworkOperatorTetheringManager,Windows.Networking.NetworkOperators,ContentType=WindowsRuntime]
    $adapter = [guid](Get-NetAdapter -Name Ethernet).InterfaceGuid
    $uplink = $network::GetConnectionProfiles() | Where-Object {
        $_.NetworkAdapter.NetworkAdapterId -eq $adapter
    } | Select-Object -First 1
    if (!$uplink) { throw 'No Ethernet connection profile.' }
    $type::CreateFromConnectionProfile($uplink)
}

function Wait-TetheringOperation($Operation) {
    $result = [Windows.Networking.NetworkOperators.NetworkOperatorTetheringOperationResult,Windows.Networking.NetworkOperators,ContentType=WindowsRuntime]
    $bridge = [System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
        $_.Name -eq 'AsTask' -and $_.IsGenericMethod -and $_.GetParameters().Count -eq 1 -and
        $_.GetParameters()[0].ParameterType.Name -like 'IAsyncOperation?1'
    } | Select-Object -First 1
    $task = $bridge.MakeGenericMethod($result).Invoke($null, @($Operation))
    if (!$task.Wait(20000)) {
        $Operation.Cancel()
        throw 'WinRT tethering timed out.'
    }
    if ($task.Result.Status -ne 'Success') { throw "Tethering operation failed ($($task.Result.Status))." }
}

function Stop-MobileHotspot($Manager) {
    if ($Manager.TetheringOperationalState -ne 'Off') {
        Wait-TetheringOperation ($Manager.StopTetheringAsync())
        if ($Manager.TetheringOperationalState -ne 'Off') { throw 'Could not confirm Mobile Hotspot is off.' }
    }
}

function Read-AccessPoint([string]$Json) {
    try {
        $config = ConvertFrom-Json -InputObject $Json
        if ($config.ssid -isnot [string] -or !$config.ssid -or $config.ssid -match '[\x00-\x1F\x7F]' -or
            [Text.Encoding]::UTF8.GetByteCount($config.ssid) -gt 32 -or
            $config.password -isnot [string] -or $config.password -notmatch '\A[ -~]{8,63}\z') {
            throw 'Invalid access point.'
        }
        $session = [Windows.Networking.NetworkOperators.NetworkOperatorTetheringSessionAccessPointConfiguration,Windows.Networking.NetworkOperators,ContentType=WindowsRuntime]::new()
        $session.Ssid = $config.ssid
        $session.Passphrase = $config.password
        $session
    } catch {
        # A JSON parser or WinRT exception may include credentials.
        throw 'Expected an SSID (1-32 UTF-8 bytes) and password (8-63 printable ASCII characters).'
    }
}

function Save-AccessPoint([string]$Path, [string]$Json) {
    $null = Read-AccessPoint $Json
    $bytes = [Text.Encoding]::UTF8.GetBytes($Json)
    try {
        # SYSTEM must be able to decrypt at boot. The private directory ACL
        # protects the machine-scoped blob against other users on this PC.
        $blob = [Security.Cryptography.ProtectedData]::Protect($bytes, $null, 'LocalMachine')
        Write-HotspotBytes $Path $blob
    } finally { [Array]::Clear($bytes, 0, $bytes.Length) }
}

function Get-AccessPoint([string]$Path) {
    if (![IO.File]::Exists($Path)) { return }
    $bytes = [Security.Cryptography.ProtectedData]::Unprotect([IO.File]::ReadAllBytes($Path), $null, 'LocalMachine')
    try { Read-AccessPoint ([Text.Encoding]::UTF8.GetString($bytes)) }
    finally { [Array]::Clear($bytes, 0, $bytes.Length) }
}

function Start-MobileHotspot($Manager, $Session) {
    if ($Session) {
        # Windows 11 24H2 or newer. Do not overwrite the user's persistent settings.
        Wait-TetheringOperation ($Manager.StartTetheringAsync($Session))
    } else {
        Wait-TetheringOperation ($Manager.StartTetheringAsync())
    }
    if ($Manager.TetheringOperationalState -ne 'On') { throw 'Mobile Hotspot failed to start.' }
}

function Get-HotspotIndex {
    # Fail closed on a different ICS subnet. The engine expects this /24.
    $nic = @(Get-NetIPAddress -AddressFamily IPv4 -IPAddress '192.168.137.1' -PrefixLength 24 -ErrorAction SilentlyContinue)
    if ($nic.Count -eq 1 -and $nic[0].InterfaceIndex -in @(Get-WifiDirectIndexes)) {
        return [int]$nic[0].InterfaceIndex
    }
    return 0
}

function Import-HotspotVendors {
    $vendors = @{}
    foreach ($line in [IO.File]::ReadLines((Join-Path $PSScriptRoot '..\data\oui.tsv'))) {
        if (!$line -or $line.StartsWith('#')) { continue }
        $name, $items = $line -split '\t'
        foreach ($prefix in $items.Split(' ')) { $vendors[$prefix] = $name }
    }
    $vendors
}

function Get-HotspotDevices($Manager, [int]$Index, $Vendors) {
    $neighbors = @()
    if ($Index -gt 0) {
        $neighbors = @(Get-NetNeighbor -InterfaceIndex $Index -AddressFamily IPv4 -ErrorAction SilentlyContinue |
            Where-Object { $_.State -in 'Reachable','Delay','Probe','Stale' })
    }
    foreach ($client in $Manager.GetTetheringClients()) {
        $hex = ($client.MacAddress -replace '[:-]', '').ToLowerInvariant()
        if ($hex -notmatch '^[a-f0-9]{12}$') { continue }
        $ip = ''
        $hostname = ''
        foreach ($name in $client.HostNames) {
            if ($name.Type -eq 'Ipv4') { $ip = $name.CanonicalName }
            if ($name.Type -eq 'DomainName') { $hostname = $name.DisplayName }
        }
        if (!$ip) {
            $matched = @($neighbors | Where-Object { ($_.LinkLayerAddress -replace '[:-]', '') -eq $hex })
            if ($matched.Count -eq 1) { $ip = $matched[0].IPAddress }
        }
        [ordered]@{
            mac = $hex -replace '(..)(?!$)', '$1:'
            ip = [string]$ip
            ipv6 = @($client.HostNames | Where-Object { $_.Type -eq "Ipv6" } | ForEach-Object { ($_.CanonicalName -split "%")[0] })
            hostname = [string]$hostname
            vendor = [string]$Vendors[$hex.Substring(0,6)]
        }
    }
}

function Get-HotspotStatus($Manager, [int]$Index, [string]$Reason = '', [string]$Ssid = '') {
    $on = $Manager.TetheringOperationalState -eq 'On'
    $band = ''
    $security = ''
    if ($on) {
        $config = $Manager.GetCurrentAccessPointConfiguration()
        if (!$Ssid) { $Ssid = $config.Ssid }
        # Band and AuthenticationKind exist on newer Windows 11 builds only.
        try { $band = switch ([string]$config.Band) { 'TwoPointFourGigahertz' { '2.4 GHz' } 'FiveGigahertz' { '5 GHz' } 'SixGigahertz' { '6 GHz' } 'Auto' { 'Auto' } default { '' } } } catch {}
        try { $security = [string]$config.AuthenticationKind } catch {}
    }
    $adapter = ''
    $rx = 0
    $tx = 0
    if ($on -and $Index -gt 0) {
        try {
            $nic = Get-NetAdapter -InterfaceIndex $Index -ErrorAction Stop
            $adapter = [string]$nic.InterfaceDescription
            $stats = $nic | Get-NetAdapterStatistics -ErrorAction Stop
            # Device perspective: bytes the PC sent reached devices (rx), bytes it received came from them (tx).
            $rx = [uint64]$stats.SentBytes
            $tx = [uint64]$stats.ReceivedBytes
        } catch {}
    }
    [ordered]@{
        hotspot = $on
        ssid = if ($on) { $Ssid } else { '' }
        clients = [int]$Manager.ClientCount
        reason = $Reason
        ifindex = if ($on) { $Index } else { 0 }
        adapter = $adapter
        band = $band
        security = $security
        rx = $rx
        tx = $tx
    }
}

if ($MyInvocation.InvocationName -eq '.') { return }
if ($Action -in 'on','start') {
    if ($EnginePid -le 0) { throw 'Use pc-hotspot run to start the engine and its watchdog.' }
    & "$PSScriptRoot\watchdog.ps1" -EnginePid $EnginePid -Root $Root
    return
}
if ($Action -eq 'configure') {
    & "$PSScriptRoot\prepare-data.ps1" -Root $Root
    if (![Console]::IsInputRedirected) { throw 'Provide credentials as UTF-8 JSON on standard input.' }
    $reader = [IO.StreamReader]::new([Console]::OpenStandardInput(), [Text.Encoding]::UTF8)
    try { Save-AccessPoint (Join-Path $Root 'access-point.dpapi') ($reader.ReadToEnd()) }
    finally { $reader.Dispose() }
    return
}
$manager = Get-HotspotManager
if ($Action -in 'off','stop') { Stop-MobileHotspot $manager }
if ($Action -eq 'devices') {
    $devices = @(Get-HotspotDevices $manager (Get-HotspotIndex) (Import-HotspotVendors))
    ConvertTo-Json -InputObject $devices -Compress
} else {
    Get-HotspotStatus $manager (Get-HotspotIndex) | ConvertTo-Json -Compress
}
