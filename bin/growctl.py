"""Unified JSON-first operator CLI for MuseAI and human operators.

Wraps the 3-layer architecture (daily.ps1 / run-account.ps1 / atomic bin/*.py)
without duplicating orchestration logic. Every subcommand outputs clean JSON.
"""

from __future__ import annotations

import argparse
import imaplib
import json
import os
import sys
from pathlib import Path

from account_ctx import ROOT_DIR, get_account_ctx, load_dotenv, read_json, resolve_accounts, run_utf8, today_bj
from browserctl import is_running, verify_cookies_db
from preflight import run_preflight

BIN_DIR = Path(__file__).resolve().parent


def _pwsh_exe() -> str:
    import shutil
    return shutil.which("pwsh") or "powershell"


def _scheduled_tasks_info() -> list[dict]:
    ps = (
        '@("HuaweiGrow-Main","HuaweiGrow-Retry","HuaweiGrow-Watchdog") | ForEach-Object { '
        '$i = Get-ScheduledTaskInfo -TaskName $_ -ErrorAction SilentlyContinue; '
        'if ($i) { [PSCustomObject]@{ name=$_; last_run=$i.LastRunTime.ToString("s"); '
        'last_result=$i.LastTaskResult; next_run=$i.NextRunTime.ToString("s") } } '
        '} | ConvertTo-Json -Compress'
    )
    rc, out, _ = run_utf8([_pwsh_exe(), "-NoProfile", "-Command", ps], timeout=20)
    if rc != 0 or not out.strip():
        return []
    try:
        data = json.loads(out)
        return data if isinstance(data, list) else [data]
    except Exception:
        return []


def cmd_status(_args) -> int:
    """Instant 0s read-only snapshot (never launches Chrome)."""
    accounts, err = resolve_accounts()
    acct_info = {}
    for a in accounts:
        ctx = get_account_ctx(a)
        running, _ = is_running(ctx)
        acct_info[a] = {
            "cdp_port": ctx.cdp_port,
            "browser_running": running,
            "login_status_file": ctx.login_status_path.read_text(encoding="utf-8").strip() if ctx.login_status_path.exists() else None,
            "relogin_gate": read_json(ctx.relogin_gate_path, {}),
            "star_ledger_counts": {
                k: len(v) for k, v in read_json(ctx.star_ledger_path, {"harmony": [], "agent": []}).items()
            },
            "issue_count": len(read_json(ctx.issue_ledger_path, {"submitted": []}).get("submitted", [])),
            "practice_count": len(read_json(ctx.practice_ledger_path, {"records": []}).get("records", [])),
            "cookies_db": verify_cookies_db(ctx) if not running else {"skipped": "browser_running"},
        }

    out = {
        "today": today_bj(),
        "accounts_error": err,
        "summary": read_json(ROOT_DIR / "reports" / "daily-summary.json", None),
        "heartbeat": read_json(ROOT_DIR / "state" / "heartbeat.json", None),
        "lock_active": (ROOT_DIR / ".daily.lock").exists(),
        "scheduled_tasks": _scheduled_tasks_info(),
        "accounts": acct_info,
    }
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


def cmd_test_imap(_args) -> int:
    load_dotenv()
    user = os.environ.get("QQ_IMAP_USER", "").strip()
    code = os.environ.get("QQ_IMAP_AUTH_CODE", "").strip()
    host = os.environ.get("QQ_IMAP_HOST", "imap.qq.com").strip()
    if not user or not code:
        print(json.dumps({"ok": False, "configured": False, "error": "QQ_IMAP_USER or QQ_IMAP_AUTH_CODE missing in .env"}, ensure_ascii=False))
        return 1
    try:
        with imaplib.IMAP4_SSL(host, 993) as imap:
            st, _ = imap.login(user, code)
            st2, cnt = imap.select("INBOX", readonly=True)
            print(json.dumps({"ok": True, "configured": True, "user": user, "inbox_count": int(cnt[0].decode()), "status": f"{st}/{st2}"}, ensure_ascii=False))
            return 0
    except Exception as exc:
        print(json.dumps({"ok": False, "configured": True, "user": user, "error": str(exc)}, ensure_ascii=False))
        return 1


def cmd_test_alert(_args) -> int:
    rc, out, err = run_utf8([sys.executable, str(BIN_DIR / "notify.py"), "--alert-test"], timeout=45)
    print(out.strip() or json.dumps({"ok": rc == 0, "stderr": err.strip()}, ensure_ascii=False))
    return rc


def cmd_doctor(_args) -> int:
    """Full live read-only diagnostics."""
    pf = run_preflight()
    rc_chk, out_chk, err_chk = run_utf8(
        [_pwsh_exe(), "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(BIN_DIR / "daily.ps1"), "-Check"],
        timeout=90,
    )
    try:
        check_data = json.loads(out_chk) if out_chk.strip() else {"raw": err_chk.strip()}
    except Exception:
        check_data = {"raw": out_chk.strip(), "stderr": err_chk.strip()}

    load_dotenv()
    imap_configured = bool(os.environ.get("QQ_IMAP_USER", "").strip() and os.environ.get("QQ_IMAP_AUTH_CODE", "").strip())
    report = {
        "ok": pf.get("env_ok", False) and rc_chk == 0,
        "preflight": pf,
        "check_rc": rc_chk,
        "check": check_data,
        "imap_configured": imap_configured,
        "scheduled_tasks": _scheduled_tasks_info(),
        "summary": read_json(ROOT_DIR / "reports" / "daily-summary.json", None),
    }
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["ok"] else (rc_chk or 40)


def cmd_run(args) -> int:
    """Delegate execution to canonical daily.ps1 entrypoint."""
    cmd = [
        _pwsh_exe(),
        "-NoProfile",
        "-ExecutionPolicy",
        "Bypass",
        "-File",
        str(BIN_DIR / "daily.ps1"),
        "-Mode",
        args.mode,
    ]
    if args.force:
        cmd.append("-Force")
    rc, out, err = run_utf8(cmd, timeout=900)
    summary = read_json(ROOT_DIR / "reports" / "daily-summary.json", None)
    print(json.dumps({
        "exit": rc,
        "mode": args.mode,
        "stdout": out.strip()[-500:],
        "stderr": err.strip()[-500:],
        "summary": summary,
    }, ensure_ascii=False, indent=2))
    return rc


def cmd_heal(args) -> int:
    cmd = [sys.executable, str(BIN_DIR / "login_ctl.py"), "--account", args.account, "--auto-heal"]
    if args.headless:
        cmd.append("--headless")
    rc, out, err = run_utf8(cmd, timeout=180)
    print(out.strip() or json.dumps({"ok": rc == 0, "stderr": err.strip()}, ensure_ascii=False))
    return rc


def cmd_step(args) -> int:
    """Run one atomic task step with guaranteed browser start and CDP finalize."""
    rc_s, out_s, err_s = run_utf8([sys.executable, str(BIN_DIR / "browserctl.py"), "start", "--account", args.account], timeout=35)
    if rc_s != 0:
        print(json.dumps({"ok": False, "stage": "start", "out": out_s.strip(), "err": err_s.strip()}, ensure_ascii=False))
        return 3
    try:
        rc_t, out_t, err_t = run_utf8(
            [sys.executable, str(BIN_DIR / "tasks.py"), "--account", args.account, "--step", args.name],
            timeout=240,
        )
    finally:
        run_utf8([sys.executable, str(BIN_DIR / "browserctl.py"), "finalize", "--account", args.account], timeout=45)

    print(out_t.strip() or json.dumps({"ok": rc_t == 0, "stderr": err_t.strip()}, ensure_ascii=False))
    return rc_t


def main() -> int:
    parser = argparse.ArgumentParser(description="MuseAI unified operator CLI for huawei-cloud-grow-daily")
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("status", help="Instant 0s read-only snapshot (no browser launch)")
    sub.add_parser("doctor", help="Full live read-only diagnostics")
    sub.add_parser("test-imap", help="Verify QQ Mail IMAP SSL credentials")
    sub.add_parser("test-alert", help="Send PushPlus test notification")

    p_run = sub.add_parser("run", help="Run daily orchestration via canonical daily.ps1")
    p_run.add_argument("--mode", choices=["main", "retry"], default="main")
    p_run.add_argument("--force", action="store_true", help="Run even if today is already OK")

    p_heal = sub.add_parser("heal", help="Run two-stage auto-heal (free SSO refresh -> guarded password + IMAP OTP)")
    p_heal.add_argument("--account", default="1")
    p_heal.add_argument("--headless", action="store_true")

    p_step = sub.add_parser("step", help="Run a single task step with automatic browser start & CDP finalize")
    p_step.add_argument("name", choices=["checkin", "devspace", "harmony_browse", "harmony_star", "agent_star", "agent_issue", "cloud_practice"])
    p_step.add_argument("--account", default="1")

    args = parser.parse_args()
    dispatch = {
        "status": cmd_status,
        "doctor": cmd_doctor,
        "test-imap": cmd_test_imap,
        "test-alert": cmd_test_alert,
        "run": cmd_run,
        "heal": cmd_heal,
        "step": cmd_step,
    }
    return dispatch[args.cmd](args)


if __name__ == "__main__":
    sys.exit(main())
