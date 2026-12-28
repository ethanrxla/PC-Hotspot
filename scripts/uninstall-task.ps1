#requires -Version 5.1
#requires -RunAsAdministrator
$ErrorActionPreference = 'Stop'
$task = Get-ScheduledTask -TaskPath '\' -TaskName 'PC-Hotspot'
$install = Join-Path ([Environment]::GetFolderPath('ProgramFiles')) 'PC-Hotspot'
if ($task.Actions.Count -ne 1 -or $task.Actions[0].Execute -ne (Join-Path $install 'pc-hotspot.exe') -or $task.Actions[0].Arguments -ne 'run') {
    throw 'Unexpected task command. Leaving the task alone.'
}
$running = $task.State -in 'Running','Queued'
Disable-ScheduledTask -InputObject $task | Out-Null
if ($running) {
    # Ending a task can also kill its watchdog. Stop sharing before capture.
    & "$PSScriptRoot\hotspot.ps1" stop | Out-Null
    Stop-ScheduledTask -InputObject $task
}
Unregister-ScheduledTask -InputObject $task -Confirm:$false
Write-Output 'Boot task removed. Application files, local logs and encrypted configuration were retained.'
