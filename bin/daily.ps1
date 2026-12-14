param(
    [switch]$Check,
    [switch]$AlertTest,
    [switch]$Force,
    [ValidateSet("main", "retry")]
    [string]$Mode = "main"
)

$ErrorActionPreference = "Continue"
$Root = Split-Path -Parent $PSScriptRoot
$Bin = $PSScriptRoot
$Py = "python"
$ReportsDir = Join-Path $Root "reports"
$StateDir = Join-Path $Root "state"
$SummaryPath = Join-Path $ReportsDir "daily-summary.json"
$HeartbeatPath = Join-Path $StateDir "heartbeat.json"
$LockDir = Join-Path $Root ".daily.lock"

New-Item -ItemType Directory -Force -Path $ReportsDir, $StateDir | Out-Null

function Get-TodayBJ {
    return (Get-Date).ToUniversalTime().AddHours(8).ToString("yyyy-MM-dd")
}

function Get-NowIsoBJ {
    return (Get-Date).ToUniversalTime().AddHours(8).ToString("yyyy-MM-ddTHH:mm:ss+08:00")
}

function Write-Heartbeat([string]$Status, [string]$Detail) {
    $hb = @{
        date   = Get-TodayBJ
        at     = Get-NowIsoBJ
        status = $Status
        detail = $Detail
        pid    = $PID
    }
    $hb | ConvertTo-Json -Depth 5 | Set-Content -Path $HeartbeatPath -Encoding UTF8
}

function Write-Summary($Result, $ExitCode, $AccountsObj, $NeedsHuman, $NextAction, $RunCount = 1) {
    $summary = @{
        date        = Get-TodayBJ
        at          = Get-NowIsoBJ
        result      = $Result
        exit        = $ExitCode
        run_count   = $RunCount
        accounts    = $AccountsObj
        needs_human = $NeedsHuman
        next_action = $NextAction
    }
    $summary | ConvertTo-Json -Depth 10 | Set-Content -Path $SummaryPath -Encoding UTF8
}

# 1. Alert pipeline self-test (no account touched)
if ($AlertTest) {
    & $Py "$Bin\notify.py" --alert-test
    exit $LASTEXITCODE
}

# 2. Empty-account guard + environment preflight
$preflightJson = & $Py "$Bin\preflight.py"
$preflightExit = $LASTEXITCODE
if ($preflightExit -ne 0) {
    Write-Output $preflightJson
    if (-not $Check) {
        Write-Summary "ENV_ERROR" 40 @{} "preflight failed" "fix_env" 0
        Write-Heartbeat "ENV_ERROR" "preflight failed"
    }
    exit 40
}
$preflight = $preflightJson | ConvertFrom-Json
$accounts = @($preflight.accounts)

# 3. Read-only --check mode
if ($Check) {
    $allOk = $true
    $results = @{}
    foreach ($acct in $accounts) {
        $chkRaw = & $Py "$Bin\login_ctl.py" --account $acct --check
        $chkExit = $LASTEXITCODE
        $verRaw = & $Py "$Bin\browserctl.py" verify-cookies --account $acct
        $stRaw  = & $Py "$Bin\browserctl.py" status --account $acct
        $results[$acct] = @{
            login  = ($chkRaw | ConvertFrom-Json)
            cookie = ($verRaw | ConvertFrom-Json)
            browser = ($stRaw | ConvertFrom-Json)
        }
        if ($chkExit -ne 0) { $allOk = $false }
    }
    $out = @{
        env_ok   = $preflight.env_ok
        accounts = $results
    }
    $out | ConvertTo-Json -Depth 10 | Write-Output
    if ($allOk) { exit 0 } else { exit 10 }
}

# 4. Idempotent guard (skip redundant same-day main/retry when today already OK)
$today = Get-TodayBJ
$prevRunCount = 0
if (Test-Path $SummaryPath) {
    try {
        $prev = Get-Content $SummaryPath -Raw -Encoding UTF8 | ConvertFrom-Json
        if ($prev.date -eq $today) {
            $prevRunCount = [int]($prev.run_count)
            if ($prev.result -eq "OK" -and -not $Force) {
                Write-Output "[$Mode] Today already OK, skipping (pass -Force to override)."
                exit 0
            }
            if ($Mode -eq "retry") {
                if ($prevRunCount -ge 2) {
                    Write-Output "[retry] Max 2 runs/day reached, skipping."
                    exit 0
                }
                $incomplete = ($prev.result -in @("ENV_ERROR", "SKIP_BUSY", "NEEDS_LOGIN"))
                if (-not $incomplete -and $prev.accounts) {
                    foreach ($p in $prev.accounts.PSObject.Properties) {
                        $stCount = if ($p.Value.steps) { @($p.Value.steps.PSObject.Properties).Count } else { 0 }
                        if ($stCount -lt 4) { $incomplete = $true }
                    }
                }
                if (-not $incomplete) {
                    Write-Output "[retry] Previous run completed steps (real action failure), not retrying blindly."
                    exit 0
                }
            }
        }
    } catch {}
}

# 5. Lockfile guard (auto-expire stale lock > 90 min)
if (Test-Path $LockDir) {
    $ageMin = ((Get-Date) - (Get-Item $LockDir).LastWriteTime).TotalMinutes
    if ($ageMin -lt 90) {
        Write-Output "[daily] Lock active (${ageMin}m), exiting SKIP_BUSY (50)."
        Write-Summary "SKIP_BUSY" 50 @{} $null "wait_current_run" $prevRunCount
        exit 50
    } else {
        Remove-Item -Recurse -Force $LockDir -ErrorAction SilentlyContinue
    }
}
New-Item -ItemType Directory -Force -Path $LockDir | Out-Null

$overallResult = "OK"
$overallExit = 0
$needsHumanMsg = $null
$acctSummary = @{}

try {
    Write-Heartbeat "RUNNING" "mode=$Mode accounts=$($accounts -join ',')"

    for ($i = 0; $i -lt $accounts.Count; $i++) {
        $acct = $accounts[$i]
        if ($i -gt 0) {
            $sleepSec = Get-Random -Minimum 60 -Maximum 181
            Start-Sleep -Seconds $sleepSec
        }

        & "$Bin\run-account.ps1" -Account $acct | Out-Null
        $rc = $LASTEXITCODE

        # Self-heal once if NEEDS_LOGIN (rc=2)
        if ($rc -eq 2) {
            & $Py "$Bin\login_ctl.py" --account $acct --auto-heal | Out-Null
            if ($LASTEXITCODE -eq 0) {
                & "$Bin\run-account.ps1" -Account $acct | Out-Null
                $rc = $LASTEXITCODE
            }
        }

        $suffix = if ($acct -eq "1") { "" } else { "$acct" }
        $lastRunPath = Join-Path (Join-Path $Root "state$suffix") "last-run.json"
        $lrObj = $null
        if (Test-Path $lastRunPath) {
            try { $lrObj = (Get-Content $lastRunPath -Raw -Encoding UTF8 | ConvertFrom-Json) } catch {}
        }
        if ($lrObj -and $lrObj.date -eq $today) {
            $acctSummary[$acct] = $lrObj
        } else {
            $acctSummary[$acct] = @{ account = $acct; date = $today; points_before = 0; points_after = 0; delta = 0; steps = @{}; step_details = @{}; abort = "stale_or_missing_last_run"; needs_human = ($rc -eq 2) }
        }

        if ($rc -eq 2) {
            $overallResult = "NEEDS_LOGIN"
            $overallExit = 10
            $needsHumanMsg = "账号 $acct 需要人工扫码登录（运行 python bin\login_ctl.py --account $acct --interactive）"
        } elseif ($rc -ne 0 -and $overallResult -eq "OK") {
            $overallResult = "PARTIAL_FAIL"
            $overallExit = 20
        }
    }

    $nextAction = if ($overallResult -eq "NEEDS_LOGIN") { "interactive_login" } elseif ($overallResult -eq "PARTIAL_FAIL") { "check_logs" } else { "none" }
    Write-Summary $overallResult $overallExit $acctSummary $needsHumanMsg $nextAction ($prevRunCount + 1)
    Write-Heartbeat $overallResult "exit=$overallExit"

    # Always send daily report via PushPlus
    & $Py "$Bin\notify.py" --summary $SummaryPath | Out-Null
} finally {
    Remove-Item -Recurse -Force $LockDir -ErrorAction SilentlyContinue
}

exit $overallExit
