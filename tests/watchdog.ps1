# No elevation, network configuration, or scheduled tasks. Only fake calls to WinRT tethering.
#requires -Version 5.1
$ErrorActionPreference = 'Stop'
$work = Join-Path (Split-Path -Parent $PSScriptRoot) ".work\watchdog-$([guid]::NewGuid())"
$null = [IO.Directory]::CreateDirectory($work)
. "$PSScriptRoot\..\scripts\watchdog.ps1" -Root $work

function Assert-Result([bool]$Ok, [string]$Case) {
    if (!$Ok) { throw "Failed: $Case" }
}

# Substitute the device, ICS adapter and process. Keep the real watchdog loop,
# heartbeat reader, JSON serialization, OUI lookup and DPAPI round trip.
function Start-MobileHotspot($Manager, $Session) {
    $Manager.TetheringOperationalState = 'On'
    $Manager.Started = $true
}

function Stop-MobileHotspot($Manager) {
    if ($Manager.TetheringOperationalState -eq 'On' -and $Manager.Retries -gt 0) {
        $Manager.Retries--
        throw 'Temporary failure'
    }
    $Manager.TetheringOperationalState = 'Off'
}

function Get-HotspotIndex { return 123 }
function Get-NetNeighbor { return @() }

$manager = [pscustomobject]@{
    ClientCount = 0
    TetheringOperationalState = 'Off'
    Started = $false
    FailSnapshot = $false
    Retries = 0
}
$manager | Add-Member ScriptMethod GetCurrentAccessPointConfiguration {
    [pscustomobject]@{ Ssid = 'fixture'; Band = 'Auto'; AuthenticationKind = 'Wpa2' }
}
$manager | Add-Member ScriptMethod GetTetheringClients {
    if ($this.FailSnapshot) { throw 'Simulated device query failure' }
    [pscustomobject]@{
        MacAddress = '02' + ('-00' * 5)
        HostNames = @(
            @{ Type = 'DomainName'; DisplayName = 'phone.test' },
            @{ Type = 'Ipv4'; CanonicalName = '192.0.2.2' }
        )
    }
}
$process = [pscustomobject]@{
    Id = $PID
    StartTime = (Get-Date).AddMinutes(-1)
    HasExited = $false
}
$process | Add-Member ScriptMethod WaitForExit {
    $state = [IO.File]::ReadAllText("$work/status.json") | ConvertFrom-Json
    Assert-Result ($state.hotspot -and $state.ifindex -eq 123) 'active hotspot interface'
    $clients = [IO.File]::ReadAllText("$work/devices.json")
    Assert-Result ($clients.StartsWith('[{') -and $clients.EndsWith('}]')) 'single client stays an array'
    $client = $clients | ConvertFrom-Json
    Assert-Result ($client.mac -eq ('02' + (':00' * 5)) -and $client.ip -eq '192.0.2.2' -and $client.hostname -eq 'phone.test') 'client identity'
    $this.HasExited = $true
    return $true
}

$heartbeat = Join-Path $work 'heartbeat.txt'
$access = Join-Path $work 'access-point.dpapi'
try {
    $vendors = Import-HotspotVendors
    Assert-Result ($vendors.Count -gt 6000 -and !$vendors.ContainsKey('020000')) 'public prefixes only'
    $candidate = @{ssid = [guid]::NewGuid().ToString('N'); password = [guid]::NewGuid().ToString('N')}
    Save-AccessPoint $access ($candidate | ConvertTo-Json)
    $session = Get-AccessPoint $access
    Assert-Result ($session.Ssid -ceq $candidate.ssid -and $session.Passphrase -ceq $candidate.password) 'DPAPI round trip'
    $candidate.ssid += 'x'
    $rejected = $false
    try { Save-AccessPoint $access ($candidate | ConvertTo-Json) } catch { $rejected = $true }
    Assert-Result $rejected 'reject invalid SSID'

    Assert-Result (!(Test-EngineHeartbeat $process $heartbeat)) 'missing heartbeat'
    [IO.File]::WriteAllText($heartbeat, '0')
    Assert-Result (!(Test-EngineHeartbeat $process $heartbeat)) 'wrong process'
    [IO.File]::WriteAllText($heartbeat, "$PID")
    [IO.File]::SetLastWriteTimeUtc($heartbeat, [datetime]::UtcNow.AddSeconds(-31))
    $rejected = $false
    try { Invoke-HotspotWatchdog $process $manager $work } catch { $rejected = $true }
    Assert-Result ($rejected -and !$manager.Started) 'stale heartbeat prevents startup'
    [IO.File]::WriteAllText($heartbeat, "$PID")
    # exFAT may round a write timestamp into the next two-second interval.
    # Model a recent heartbeat without changing the production freshness check.
    [IO.File]::SetLastWriteTimeUtc($heartbeat, [datetime]::UtcNow.AddSeconds(-3))
    $manager.Retries = 1
    Invoke-HotspotWatchdog $process $manager $work
    $final = [IO.File]::ReadAllText("$work/status.json") | ConvertFrom-Json
    Assert-Result ($manager.Started -and !$final.hotspot -and $final.reason -eq 'Engine stopped') 'engine exit and stop retry'
    Assert-Result ([IO.File]::ReadAllText("$work/devices.json") -eq '[]') 'clear stale clients'
    $process.HasExited = $false
    $manager.FailSnapshot = $true
    $rejected = $false
    try { Invoke-HotspotWatchdog $process $manager $work } catch { $rejected = $true }
    $final = [IO.File]::ReadAllText("$work/status.json") | ConvertFrom-Json
    Assert-Result ($rejected -and !$final.hotspot -and $final.reason -eq 'Device monitor failed') 'monitor exception closes sharing'
    Write-Output 'Watchdog, device snapshot and credentials checks passed.'
} finally {
    foreach ($name in 'access-point.dpapi','heartbeat.txt','status.json','devices.json') {
        [IO.File]::Delete((Join-Path $work $name))
    }
    [IO.Directory]::Delete($work)
}
