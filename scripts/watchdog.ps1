#requires -Version 5.1
param(
    [int]$EnginePid,
    [long]$Network, [long]$Forward,
    [string]$Root = (Join-Path ([Environment]::GetFolderPath('CommonApplicationData')) 'PC-Hotspot'),
    [switch]$ScheduledMonitor
)
$ErrorActionPreference = 'Stop'
. "$PSScriptRoot\hotspot.ps1" -Root $Root -EnginePid $EnginePid

function Initialize-CaptureGuard {
        # Keep both capture queues open in the independent monitor. On engine
        # death no reader remains, so queued and overflowing packets drop.
        # Raw handles intentionally live until this process exits after stop.
        Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
public static class CaptureGuard {
    [DllImport("kernel32.dll", SetLastError=true)]
    static extern bool DuplicateHandle(IntPtr source, IntPtr handle, IntPtr target,
        out IntPtr copy, uint access, bool inherit, uint options);
    public static IntPtr Hold(IntPtr source, long value) {
        IntPtr copy;
        if (value <= 0 || !DuplicateHandle(source, new IntPtr(value), new IntPtr(-1),
                out copy, 0, false, 2)) throw new InvalidOperationException("Capture guard unavailable");
        return copy;
    }
}
'@
}

function Invoke-TaskMonitor([string]$ScriptPath, [int]$ProcessId) {
    # Task Scheduler can kill an entire job object. Win32_Process.Create runs
    # outside the caller's job, so this monitor can finish stopping tethering.
    # https://learn.microsoft.com/windows/win32/procthread/job-objects
    $exe = Join-Path ([Environment]::GetFolderPath('System')) 'WindowsPowerShell\v1.0\powershell.exe'
    $startup = New-CimInstance -ClassName Win32_ProcessStartup -ClientOnly -Property @{ShowWindow = [uint16]0}
    $options = @{
        CommandLine = '"{0}" -NoProfile -NonInteractive -ExecutionPolicy Bypass -File "{1}" -EnginePid {2} -ScheduledMonitor -Network {3} -Forward {4}' -f $exe, $ScriptPath, $ProcessId, $Network, $Forward
        CurrentDirectory = Split-Path -Parent $ScriptPath
        ProcessStartupInformation = $startup
    }
    $created = Invoke-CimMethod -ClassName Win32_Process -MethodName Create -Arguments $options
    if ($created.ReturnValue -ne 0) { throw "Watchdog launch failed ($($created.ReturnValue))." }
    $child = [Diagnostics.Process]::GetProcessById($created.ProcessId)
    try {
        # Engine retains a handle to this launcher. Propagate monitor death.
        $null = $child.Handle
        $child.WaitForExit()
        if ($child.ExitCode -ne 0) { throw 'Scheduled monitor failed.' }
    } finally { $child.Dispose() }
}

function Test-EngineHeartbeat($Engine, [string]$Path) {
    # Tolerate a read during the engine's truncate/write window.
    for ($i = 0; $i -lt 4; $i++) {
        if ($Engine.HasExited) { return $false }
        try {
            $stamp = [IO.File]::GetLastWriteTimeUtc($Path)
            $age = ([datetime]::UtcNow - $stamp).TotalSeconds
            if ($age -gt 30 -or $age -lt -1 -or $stamp -lt $Engine.StartTime.ToUniversalTime()) {
                return $false
            }
            $owner = [IO.File]::ReadAllText($Path).Trim()
            if ($owner) { return $owner -eq [string]$Engine.Id }
        } catch [IO.IOException] {}
        Start-Sleep -Milliseconds 25
    }
    return $false
}

# Only capture can confirm that its in-memory leases and tickets are gone.
# A previous restart's acknowledgment must never authorize this start.
function Reset-HotspotLeases($Engine, [string]$Path) {
    Write-HotspotJson "$Path/devices.json" @()
    $generation = [guid]::NewGuid().ToString('N')
    Write-HotspotBytes "$Path/leases.reset" ([Text.Encoding]::ASCII.GetBytes($generation))
    $timer = [Diagnostics.Stopwatch]::StartNew()
    while ($timer.Elapsed.TotalSeconds -lt 10) {
        if ($Engine.WaitForExit(100)) { throw 'Engine exited during lease reset' }
        if ([IO.File]::Exists("$Path/leases.ack") -and
            [IO.File]::ReadAllText("$Path/leases.ack") -ceq $generation) {
            if (Test-EngineHeartbeat $Engine "$Path/heartbeat.txt") { return }
            break
        }
    }
    throw 'Capture did not confirm lease reset'
}

function Invoke-HotspotWatchdog($Engine, $Manager, [string]$Path) {
    $heartbeat = Join-Path $Path 'heartbeat.txt'
    $devices = Join-Path $Path 'devices.json'
    $status = Join-Path $Path 'status.json'
    $reason = 'Hotspot initialization failed'
    try {
        # Keep a hotspot that is already on: Windows sets up its internet sharing
        # when sharing starts. Cold startup can fail after driver load. Fail closed.
        $adopt = $Manager.TetheringOperationalState -eq 'On'
        if (!$adopt) { Stop-MobileHotspot $Manager }
        Write-HotspotJson $devices @()
        Write-HotspotJson $status (Get-HotspotStatus $Manager 0 'Starting')
        $vendors = Import-HotspotVendors
        $session = Get-AccessPoint (Join-Path $Path 'access-point.dpapi')
        if (!(Test-EngineHeartbeat $Engine $heartbeat)) {
            $reason = 'Engine not ready'
            throw $reason
        }
        if (!$adopt) { Start-MobileHotspot $Manager $session }

        $waiting = [Diagnostics.Stopwatch]::StartNew()
        $index = 0
        while ($true) {
            $reason = 'Engine stopped'
            if ($Engine.HasExited) { break }
            $reason = 'Engine heartbeat expired'
            if (!(Test-EngineHeartbeat $Engine $heartbeat)) { break }
            $reason = 'Mobile Hotspot turned off'
            if ($Manager.TetheringOperationalState -eq 'Off') {
                Reset-HotspotLeases $Engine $Path
                if ($Engine.WaitForExit(2000) -or !(Test-EngineHeartbeat $Engine $heartbeat)) { break }
                Start-MobileHotspot $Manager $session
                $index = 0
                $waiting.Restart()
                continue
            }
            if ($Manager.TetheringOperationalState -ne 'On') { break }
            $reason = 'Unexpected ICS adapter or subnet'
            $current = Get-HotspotIndex
            if (!$index -and !$current -and $waiting.Elapsed.TotalSeconds -lt 10) {
                $reason = 'Engine stopped'
                if ($Engine.WaitForExit(250)) { break }
                continue
            }
            if (!$current -or ($index -and $current -ne $index)) { break }
            $index = $current
            if ($Engine -is [Diagnostics.Process]) {
                $covered = [IO.File]::ReadAllText("$Path/captured.json") | ConvertFrom-Json
                if ($index -notin @($covered)) { break }
            }
            $reason = 'Device monitor failed'
            $clients = @(Get-HotspotDevices $Manager $index $vendors)
            Write-HotspotJson $devices $clients
            Write-HotspotJson $status (Get-HotspotStatus $Manager $index '' $session.Ssid)
            # The dashboard queues a restart (stop and start sharing) with a flag file.
            $restart = Join-Path $Path 'restart'
            if ([IO.File]::Exists($restart)) {
                [IO.File]::Delete($restart)
                $reason = 'Hotspot restart failed'
                $access = Join-Path $Path 'access-point.dpapi'
                $rename = Join-Path $Path 'ap-rename'
                if ([IO.File]::Exists($rename)) {
                    # Rename keeps the saved password.
                    $ssid = [IO.File]::ReadAllText($rename) | ConvertFrom-Json
                    [IO.File]::Delete($rename)
                    $old = Get-AccessPoint $access
                    if ($old -and $ssid -is [string]) {
                        Save-AccessPoint $access (@{ ssid = $ssid; password = $old.Passphrase } | ConvertTo-Json -Compress)
                    }
                }
                $session = Get-AccessPoint $access
                Stop-MobileHotspot $Manager
                Reset-HotspotLeases $Engine $Path
                Start-MobileHotspot $Manager $session
                $index = 0
                $waiting.Restart()
                continue
            }
            $reason = 'Engine stopped'
            if ($Engine.WaitForExit(2000)) { break }
        }
    } finally {
        # Never let a file error, stale PID, or failed device refresh bypass stop.
        while ($true) {
            try { Stop-MobileHotspot $Manager; break }
            catch {
                Start-Sleep -Milliseconds 500
            }
        }
        Write-HotspotJson $status (Get-HotspotStatus $Manager 0 $reason)
        Write-HotspotJson $devices @()
    }
}

if ($MyInvocation.InvocationName -eq '.') { return }
& "$PSScriptRoot\prepare-data.ps1" -Root $Root
if ([Security.Principal.WindowsIdentity]::GetCurrent().IsSystem -and !$ScheduledMonitor) {
    Invoke-TaskMonitor $PSCommandPath $EnginePid
    return
}
$engine = [Diagnostics.Process]::GetProcessById($EnginePid)
try {
    # Hold the process handle throughout to avoid PID reuse races.
    $null = $engine.Handle
    if ($engine.ProcessName -ne 'pc-hotspot') { throw 'Unexpected engine process.' }
    $manager = Get-HotspotManager
    try {
        Initialize-CaptureGuard
        $null = [CaptureGuard]::Hold($engine.Handle, $Network)
        $null = [CaptureGuard]::Hold($engine.Handle, $Forward)
        Invoke-HotspotWatchdog $engine $manager $Root
    } finally {
        while ($true) {
            try { Stop-MobileHotspot $manager; break }
            catch { Start-Sleep -Milliseconds 500 }
        }
    }
} finally { $engine.Dispose() }
