#requires -RunAsAdministrator
#requires -Version 5.1
param([switch]$Interactive)
$ErrorActionPreference = 'Stop'
$repo = Split-Path -Parent $PSScriptRoot
Set-Location $repo
. "$PSScriptRoot\hotspot.ps1"
$manager = Get-HotspotManager
if ($manager.TetheringOperationalState -ne 'Off' -or (Get-Process pc-hotspot -ErrorAction SilentlyContinue)) {
    throw 'Stop the existing engine and hotspot before running this smoke test.'
}
$exe = Join-Path $repo 'build\pc-hotspot.exe'
& $exe driver-check
if ($LASTEXITCODE) { throw 'WinDivert check failed.' }
& "$PSScriptRoot\prepare-data.ps1"
$access = Join-Path $Root 'access-point.dpapi'
if ([IO.File]::Exists($access)) { throw 'Run on a clean configuration to avoid replacing saved credentials.' }
$session = @{ssid = [guid]::NewGuid().ToString('N'); password = [guid]::NewGuid().ToString('N')}
$engine = $null
try {
    Save-AccessPoint $access ($session | ConvertTo-Json)
    $engine = Start-Process -FilePath $exe -ArgumentList run -PassThru -NoNewWindow
    $deadline = [datetime]::UtcNow.AddMinutes(16)
    do {
        Start-Sleep 1
        if ($engine.HasExited) { throw "Engine exited ($($engine.ExitCode))" }
        if ([datetime]::UtcNow -gt $deadline) { throw 'Engine startup timed out.' }
        $state = $null
        if (Test-Path "$Root/status.json") { $state = Get-Content -Raw "$Root/status.json" | ConvertFrom-Json }
    } until ($state.hotspot -and $state.ifindex -and $manager.TetheringOperationalState -eq 'On')
    $report = & $exe status | ConvertFrom-Json
    if ($LASTEXITCODE -or !$report.status.hotspot) { throw 'Status request failed.' }
    $null = & $exe devices
    if ($LASTEXITCODE) { throw 'Devices request failed.' }
    $bindings = @(Get-NetTCPConnection -State Listen -LocalPort 9090)
    if ($bindings.Count -ne 1 -or $bindings[0].LocalAddress -ne '127.0.0.1' -or $bindings[0].OwningProcess -ne $engine.Id) {
        throw 'Unexpected control listener.'
    }
    $null = & $exe log tail
    if ($LASTEXITCODE) { throw 'Log request failed.' }
    $response = & $exe mode invalid strict
    if ($LASTEXITCODE -ne 1 -or $response -ne '"invalid policy"') { throw 'Expected rejected policy change.' }
    $request = [Net.HttpWebRequest]::Create('http://127.0.0.1:9090/api/status')
    $request.Proxy = $null
    $request.Timeout = 3000
    try {
        $request.GetResponse().Dispose()
        throw 'Unauthenticated status request succeeded.'
    } catch [Net.WebException] {
        $denied = $_.Exception.Response
        if (!$denied) { throw }
        try { if ([int]$denied.StatusCode -ne 403) { throw 'Expected HTTP 403.' } }
        finally { $denied.Dispose() }
    }
    Write-Output 'Capture, Mobile Hotspot, status, devices, logs, policy validation and loopback authentication passed.'
    if ($Interactive) {
        Write-Host "Temporary network $($session.ssid)  password $($session.password)"
        Write-Host 'Join from a second device. Verify blocked adult DNS via the gateway and 8.8.8.8, Google SafeSearch, Firefox DoH, WireGuard and OpenVPN. Check pc-hotspot log tail.'
        $null = Read-Host 'Press Enter after disconnecting the client'
    }
    $engine.Kill()
    $engine.WaitForExit()
    for ($i=0; $i -lt 35 -and $manager.TetheringOperationalState -ne 'Off'; $i++) { Start-Sleep 1 }
    if ($manager.TetheringOperationalState -ne 'Off') { throw 'Watchdog did not stop sharing.' }
    Write-Output 'Watchdog closed Mobile Hotspot after engine termination.'
} finally {
    if ($engine -and !$engine.HasExited) { $engine.Kill(); $engine.WaitForExit() }
    Stop-MobileHotspot $manager
    [IO.File]::Delete($access)
}
