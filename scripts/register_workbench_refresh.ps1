param([string]$Python = (Get-Command python.exe -ErrorAction Stop).Source)

$ErrorActionPreference = 'Stop'
if (-not (Test-Path -LiteralPath $Python -PathType Leaf)) { throw 'Python executable is missing' }
$runner = Join-Path $PSScriptRoot 'run_workbench_refresh.ps1'
$project = Split-Path -Parent $PSScriptRoot
$taskName = 'RubberPriceWorkbench-Refresh'
$me = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
$hours = @('08:20', '17:30')
$beijing = [TimeZoneInfo]::FindSystemTimeZoneById('China Standard Time')
$local = [TimeZoneInfo]::Local
$triggers = foreach ($clock in $hours) {
    $beijingTime = [DateTime]::ParseExact($clock, 'HH:mm', [Globalization.CultureInfo]::InvariantCulture)
    $start = [TimeZoneInfo]::ConvertTime([DateTime]::SpecifyKind($beijingTime, 'Unspecified'),$beijing,$local)
    New-ScheduledTaskTrigger -Daily -At $start
}
$params = @{
    Execute = 'powershell.exe'; WorkingDirectory = $project
    Argument = ('-NoProfile -NonInteractive -WindowStyle Hidden -File "{0}" -Python "{1}"' -f $runner,$Python)
}
$action = New-ScheduledTaskAction @params
$principal = New-ScheduledTaskPrincipal -UserId $me -LogonType Interactive -RunLevel Limited
$options = @{
    StartWhenAvailable = $true; MultipleInstances = 'IgnoreNew'
    ExecutionTimeLimit = (New-TimeSpan -Minutes 20); RestartCount = 2; RestartInterval = (New-TimeSpan -Minutes 15)
    AllowStartIfOnBatteries = $true; DontStopIfGoingOnBatteries = $true
}
$settings = New-ScheduledTaskSettingsSet @options
$task = Get-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue
if ($task -and ($task.Actions.Arguments -notlike ('*' + $runner + '*'))) {
    throw 'This task name is already used by another checkout'
}
$null = Register-ScheduledTask -TaskName $taskName -Action $action -Trigger $triggers -Principal $principal -Settings $settings -Description 'Update public rubber prices and backfill matured forecasts' -Force
$verified = Get-ScheduledTask -TaskName $taskName
$info = Get-ScheduledTaskInfo -TaskName $taskName
$state = Join-Path $project 'data/workbench_live'
$null = New-Item -ItemType Directory -Force -Path $state
[ordered]@{ task = $taskName; times = $hours; timezone = 'Asia/Shanghai'
            verified_at = (Get-Date -Format o); registration = $verified.State.ToString()
            next_run = $info.NextRunTime.ToString('o') } |
    ConvertTo-Json | Set-Content -LiteralPath (Join-Path $state 'schedule.json') -Encoding utf8
$verified | Select-Object TaskName, State
$info | Select-Object LastRunTime, NextRunTime, LastTaskResult
