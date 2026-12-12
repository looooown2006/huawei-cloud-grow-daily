<#
Read-only watchdog (Layer 3 - 09:00).
NEVER mutates state or runs tasks. Only inspects 3 conditions and alerts via PushPlus if human attention is needed:
  1. No summary record for today -> main & retry never ran
  2. Summary exists for today, but result != OK
  3. Heartbeat says RUNNING and is stale (> 60 minutes) -> process stuck
#>

$ErrorActionPreference = "Continue"
$Root = Split-Path -Parent $PSScriptRoot
$Bin = $PSScriptRoot
$Py = "python"
$SummaryPath = Join-Path $Root "reports\daily-summary.json"
$HeartbeatPath = Join-Path $Root "state\heartbeat.json"
$LockDir = Join-Path $Root ".daily.lock"
$Today = (Get-Date).ToUniversalTime().AddHours(8).ToString("yyyy-MM-dd")

# If main/retry just started (e.g., simultaneous StartWhenAvailable on wake-up), do not false-alert
if (Test-Path $LockDir) {
    $lockAgeMin = ((Get-Date) - (Get-Item $LockDir).LastWriteTime).TotalMinutes
    if ($lockAgeMin -lt 30) {
        Write-Output "[watchdog] Run actively in progress (${lockAgeMin}m), deferring alert."
        exit 0
    }
}

$alerts = @()

# Check 3: stale heartbeat
if (Test-Path $HeartbeatPath) {
    try {
        $hb = Get-Content $HeartbeatPath -Raw -Encoding UTF8 | ConvertFrom-Json
        if ($hb.status -eq "RUNNING") {
            $hbTime = [DateTimeOffset]::Parse($hb.at)
            $ageMin = ([DateTimeOffset]::Now - $hbTime).TotalMinutes
            if ($ageMin -gt 60) {
                $alerts += "心跳停滞在 RUNNING 已超过 $([math]::Round($ageMin)) 分钟（疑似进程卡死，PID=$($hb.pid)）。"
            }
        }
    } catch {
        $alerts += "无法解析 heartbeat.json：$($_.Exception.Message)"
    }
}

# Check 1 & 2: today's summary
if (-not (Test-Path $SummaryPath)) {
    $alerts += "今天 ($Today) 尚无执行记录（主跑与补跑均未产出 daily-summary.json）。"
} else {
    try {
        $summary = Get-Content $SummaryPath -Raw -Encoding UTF8 | ConvertFrom-Json
        if ($summary.date -ne $Today) {
            $alerts += "今天 ($Today) 尚无执行记录（最新记录仍为 $($summary.date)）。"
        } elseif ($summary.result -ne "OK") {
            $reason = if ($summary.needs_human) { $summary.needs_human } else { "result=$($summary.result), exit=$($summary.exit)" }
            $alerts += "今天 ($Today) 任务未成功：$reason"
        }
    } catch {
        $alerts += "无法解析 daily-summary.json：$($_.Exception.Message)"
    }
}

if ($alerts.Count -gt 0) {
    $title = "华为云成长中心 · 兜底告警 ($Today)"
    $body = ($alerts -join "`n") + "`n`n请检查 reports\daily-summary.json 与 logs\。"
    & $Py "$Bin\notify.py" --title $title --content $body
    exit $LASTEXITCODE
}

Write-Output "[watchdog] $Today OK, no alert needed."
exit 0
