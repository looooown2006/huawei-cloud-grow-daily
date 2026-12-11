<#
Registers the 3-layer Windows Scheduled Tasks (InteractiveToken, StartWhenAvailable, WakeToRun):
  1. HuaweiGrow-Main     05:10 daily (daily.ps1 -Mode main)
  2. HuaweiGrow-Retry    07:20 daily (daily.ps1 -Mode retry)
  3. HuaweiGrow-Watchdog 09:00 daily (watchdog.ps1, read-only)
#>

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
$Bin = $PSScriptRoot
$PsExe = (Get-Command pwsh -ErrorAction SilentlyContinue).Source
if (-not $PsExe) { $PsExe = "$env:SystemRoot\System32\WindowsPowerShell\v1.0\powershell.exe" }

$Principal = New-ScheduledTaskPrincipal -UserId "$env:USERDOMAIN\$env:USERNAME" -LogonType Interactive -RunLevel Limited
$Settings = New-ScheduledTaskSettingsSet `
    -StartWhenAvailable `
    -WakeToRun `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -ExecutionTimeLimit (New-TimeSpan -Hours 1)

$tasks = @(
    @{
        Name = "HuaweiGrow-Main"
        Time = "05:10"
        Args = "-NoProfile -ExecutionPolicy Bypass -File `"$Bin\daily.ps1`" -Mode main"
        Desc = "Huawei Cloud Grow Daily - Layer 1 Main Run (05:10)"
    },
    @{
        Name = "HuaweiGrow-Retry"
        Time = "07:20"
        Args = "-NoProfile -ExecutionPolicy Bypass -File `"$Bin\daily.ps1`" -Mode retry"
        Desc = "Huawei Cloud Grow Daily - Layer 2 Idempotent Retry (07:20)"
    },
    @{
        Name = "HuaweiGrow-Watchdog"
        Time = "09:00"
        Args = "-NoProfile -ExecutionPolicy Bypass -File `"$Bin\watchdog.ps1`""
        Desc = "Huawei Cloud Grow Daily - Layer 3 Read-Only Watchdog (09:00)"
    }
)

foreach ($t in $tasks) {
    $action = New-ScheduledTaskAction -Execute $PsExe -Argument $t.Args -WorkingDirectory $Root
    $trigger = New-ScheduledTaskTrigger -Daily -At $t.Time
    Register-ScheduledTask -TaskName $t.Name -Action $action -Trigger $trigger -Principal $Principal -Settings $Settings -Description $t.Desc -Force | Out-Null
    Write-Output "Registered: $($t.Name) at $($t.Time)"
}

Write-Output "`nScheduled Task Verification:"
foreach ($t in $tasks) {
    $info = Get-ScheduledTaskInfo -TaskName $t.Name
    Write-Output ("  {0,-22} NextRunTime={1}  LastRunTime={2}  LastTaskResult={3}" -f $t.Name, $info.NextRunTime, $info.LastRunTime, $info.LastTaskResult)
}
