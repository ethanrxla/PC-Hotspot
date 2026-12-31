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
    if ($Manager.RestartTest) {
        Assert-Result ([IO.File]::ReadAllText("$work/devices.json") -eq '[]') 'restart starts empty'
        Assert-Result ($Manager.Acknowledged) 'capture cleared before sharing'
        $Manager.Delay = 2
    }
    $Manager.Started = $true
}

function Stop-MobileHotspot($Manager) {
    if ($Manager.TetheringOperationalState -eq 'On' -and $Manager.Retries -gt 0) {
        $Manager.Retries--
        throw 'Temporary failure'
    }
    $Manager.TetheringOperationalState = 'Off'
}

function Get-HotspotIndex {
    if ($manager.Delay -gt 0) { $manager.Delay--; return 0 }
    return 123
}
function Get-NetAdapter { throw "mock" }
function Get-NetNeighbor { return @() }

$manager = [pscustomobject]@{
    ClientCount = 0
    TetheringOperationalState = 'Off'
    Started = $false
    FailSnapshot = $false
    Retries = 0
    RestartTest = $false
    Acknowledged = $false
    Delay = 0
    Polls = 0
    DiscoveryWaits = 0
}
$manager | Add-Member ScriptMethod GetCurrentAccessPointConfiguration {
    [pscustomobject]@{ Ssid = 'fixture'; Band = 'Auto'; AuthenticationKind = 'Wpa2' }
}
$manager | Add-Member ScriptMethod GetTetheringClients {
    if ($this.FailSnapshot) { throw 'Simulated device query failure' }
    [pscustomobject]@{
        MacAddress = if ($this.Acknowledged) { '02' + ('-00' * 4) + '-01' } else { '02' + ('-00' * 5) }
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
    if ($manager.RestartTest) {
        $rows = [IO.File]::ReadAllText("$work/devices.json")
        if ($manager.TetheringOperationalState -eq 'Off') {
            Assert-Result ($rows -eq '[]') 'clear leases before acknowledgment'
            $manager.Polls++
            if ($manager.Polls -eq 2) {
                [IO.File]::Copy("$work/leases.reset", "$work/leases.ack", $true)
                [IO.File]::Delete("$work/leases.reset")
                $manager.Acknowledged = $true
            }
            return $false
        }
        if ($args[0] -eq 250) {
            Assert-Result ($rows -eq '[]') 'no lease during delayed discovery'
            $manager.DiscoveryWaits++
            return $false
        }
        $fresh = $rows | ConvertFrom-Json
        Assert-Result ($fresh.ip -eq '192.0.2.2' -and $fresh.mac -eq ('02' + (':00' * 4) + ':01')) 'fresh owner of reused address'
        return $true
    }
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
    # Exercise the real handle guard with an inert event in place of a
    # capture queue. Either surviving owner keeps the kernel object alive.
    Initialize-CaptureGuard
    foreach ($death in 'engine','monitor') {
        $original = [Threading.ManualResetEvent]::new($true)
        $copy = [Threading.ManualResetEvent]::new($false)
        try {
            $held = [CaptureGuard]::Hold([Diagnostics.Process]::GetCurrentProcess().Handle, $original.SafeWaitHandle.DangerousGetHandle().ToInt64())
            $copy.SafeWaitHandle = [Microsoft.Win32.SafeHandles.SafeWaitHandle]::new($held, $true)
            if ($death -eq 'engine') {
                $original.Dispose()
                Assert-Result $copy.WaitOne(0) 'monitor owns guard after engine exit'
            } else {
                $copy.Dispose()
                Assert-Result $original.WaitOne(0) 'engine still guards after monitor exit'
            }
        } finally { $original.Dispose(); $copy.Dispose() }
    }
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
    $manager.Retries = 4
    Invoke-HotspotWatchdog $process $manager $work
    $final = [IO.File]::ReadAllText("$work/status.json") | ConvertFrom-Json
    Assert-Result ($manager.Started -and !$final.hotspot -and $final.reason -eq 'Engine stopped') 'engine exit and stop retry'
    Assert-Result ([IO.File]::ReadAllText("$work/devices.json") -eq '[]') 'clear stale clients'
    $process.HasExited = $false
    $manager.Retries = 4
    $manager.FailSnapshot = $true
    $rejected = $false
    try { Invoke-HotspotWatchdog $process $manager $work } catch { $rejected = $true }
    $final = [IO.File]::ReadAllText("$work/status.json") | ConvertFrom-Json
    Assert-Result ($rejected -and !$final.hotspot -and $final.reason -eq 'Device monitor failed') 'monitor exception closes sharing'
    $manager.FailSnapshot = $false
    $manager.RestartTest = $true
    $manager.TetheringOperationalState = 'On'
    [IO.File]::WriteAllText("$work/restart", '')
    [IO.File]::WriteAllText("$work/leases.ack", 'previous')
    Invoke-HotspotWatchdog $process $manager $work
    Assert-Result ($manager.DiscoveryWaits -eq 2) 'wait for new adapter'
    Write-Output 'Watchdog, device snapshot and credentials checks passed.'
} finally {
    foreach ($name in 'access-point.dpapi','heartbeat.txt','status.json','devices.json','restart','leases.reset','leases.ack') {
        [IO.File]::Delete((Join-Path $work $name))
    }
    [IO.Directory]::Delete($work)
}
