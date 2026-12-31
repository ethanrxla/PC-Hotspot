#requires -Version 5.1
#requires -RunAsAdministrator
# Run only from a trusted build. Never launch SYSTEM out of a user-writable checkout.
$ErrorActionPreference = 'Stop'
if (![Environment]::Is64BitProcess) { throw 'Run 64-bit Windows PowerShell.' }
$taskName = 'PC-Hotspot'
if (Get-ScheduledTask -TaskPath '\' -TaskName $taskName -ErrorAction SilentlyContinue) {
    throw 'Task already exists. Uninstall it before reinstalling.'
}
$repo = Split-Path -Parent $PSScriptRoot
$install = Join-Path ([Environment]::GetFolderPath('ProgramFiles')) $taskName
$files = @(
    'build\pc-hotspot.exe', 'build\WinDivert.dll', 'build\WinDivert64.sys',
    'build\WinDivert-LICENSE.txt', 'data\oui.tsv', 'scripts\hotspot.ps1',
    'scripts\watchdog.ps1', 'scripts\state.ps1', 'scripts\prepare-data.ps1', 'scripts\uninstall-task.ps1'
)
if (Test-Path -LiteralPath (Join-Path $repo 'build\tor\tor.exe')) {
    $files += @('tor.exe','tor.txt','libevent.txt','openssl.txt','zlib.txt' | ForEach-Object { "build\tor\$_" })
}
if (Test-Path -LiteralPath (Join-Path $repo 'build\hotspot_wg.dll')) {
    $files += @('build\hotspot_wg.dll', 'build\WireGuard-LICENSE.txt')
}
$files += @("index.html","surface.wasm","host.js","window.js","render.js","abi.js","trap.js","editor.js","bridge.js" | ForEach-Object { "build\web\$_" })
foreach ($file in $files) {
    if (!(Test-Path -LiteralPath (Join-Path $repo $file) -PathType Leaf)) { throw "Missing $file" }
}
. "$PSScriptRoot\prepare-data.ps1"
Initialize-PrivateDirectory $install
foreach ($file in $files) {
    $target = Join-Path $install ($file -replace '^build\\(?!web)', '')
    $null = [IO.Directory]::CreateDirectory([IO.Path]::GetDirectoryName($target))
    [IO.File]::Copy((Join-Path $repo $file), $target, $true)
}

$action = New-ScheduledTaskAction -Execute (Join-Path $install 'pc-hotspot.exe') -Argument 'run' -WorkingDirectory $install
$trigger = New-ScheduledTaskTrigger -AtStartup
$identity = New-ScheduledTaskPrincipal -UserId 'SYSTEM' -LogonType ServiceAccount -RunLevel Highest
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -MultipleInstances IgnoreNew -ExecutionTimeLimit ([TimeSpan]::Zero) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -RestartCount 5 -RestartInterval (New-TimeSpan -Minutes 1)
Register-ScheduledTask -TaskPath '\' -TaskName $taskName -Action $action -Trigger $trigger -Settings $settings -Principal $identity -Description 'PC-Hotspot filtering engine and tethering watchdog' | Out-Null
Write-Output 'Registered for next boot. To run now, use Start-ScheduledTask -TaskName PC-Hotspot.'
