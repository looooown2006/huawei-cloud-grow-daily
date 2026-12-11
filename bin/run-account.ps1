param(
    [Parameter(Mandatory = $false)]
    [string]$Account = "1"
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
$Bin = $PSScriptRoot
$Py = "python"

# Ensure browser is running for this account (visible by default)
& $Py "$Bin\browserctl.py" start --account $Account | Out-Null
if ($LASTEXITCODE -ne 0) {
    Write-Output '{"error":"browser_start_failed"}'
    exit 3
}

$taskExit = 0
try {
    & $Py "$Bin\tasks.py" --account $Account
    $taskExit = $LASTEXITCODE
} finally {
    # Always pin cookies -> CDP Browser.close -> verify SQLite DB
    & $Py "$Bin\browserctl.py" finalize --account $Account | Out-Null
}

# Execution layer exit codes: 0 (OK/skipped), 2 (NEEDS_LOGIN), 3 (PARTIAL_FAIL)
if ($taskExit -eq 2) { exit 2 }
if ($taskExit -ne 0) { exit 3 }
exit 0
