[CmdletBinding()]
param([switch]$InventoryOnly)
$ErrorActionPreference = 'Stop'

$backend = Split-Path -Parent $PSScriptRoot
$python = Join-Path $backend '.venv\Scripts\pythonw.exe'
$script = Join-Path $PSScriptRoot 'prune_local_downscale.py'
if (!(Test-Path -LiteralPath $python -PathType Leaf) -or !(Test-Path -LiteralPath $script -PathType Leaf)) {
    throw 'The platform Python or custom downscale cleanup script is missing.'
}
if ((Get-TimeZone).Id -ne 'China Standard Time') {
    throw 'The scheduler requires the Windows China Standard Time setting.'
}

$name = 'WindPlatform-CustomDownscaleRetention'
$account = [Security.Principal.WindowsIdentity]::GetCurrent().Name
$trigger = New-ScheduledTaskTrigger -Daily -At '02:00'
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -MultipleInstances IgnoreNew -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit (New-TimeSpan -Minutes 10)
$argsForPython = '"' + $script + '" --record'
if (!$InventoryOnly) {
    $argsForPython += ' --apply'
}
$action = New-ScheduledTaskAction -Execute $python -Argument $argsForPython -WorkingDirectory $backend
$principal = New-ScheduledTaskPrincipal -UserId $account -LogonType Interactive -RunLevel Limited
$description = 'Daily 02:00 (Beijing time) maintenance of the 24-hour custom WRF downscale cache.'
Register-ScheduledTask -TaskName $name -Action $action -Trigger $trigger -Settings $settings -Principal $principal -Description $description -Force -ErrorAction Stop | Out-Null
$task = Get-ScheduledTask -TaskName $name -TaskPath '\'
if (!$task.Settings.StartWhenAvailable -or $task.State -eq 'Disabled' -or $task.Triggers[0].StartBoundary -notmatch 'T02:00:00\+08:00') {
    throw 'The installed cleanup task did not match the schedule.'
}
$task | Get-ScheduledTaskInfo | Select-Object LastRunTime, LastTaskResult, NextRunTime
