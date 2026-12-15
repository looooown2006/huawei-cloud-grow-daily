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
    if sys.platform != "win32":
        rc, out, _ = run_utf8(["crontab", "-l"], timeout=10)
        if rc == 0 and out.strip():
            lines = [ln.strip() for ln in out.splitlines() if "growctl" in ln or "daily" in ln]
            return [{"crontab": lines}]
        return []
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


def _doctor_native_linux(pf: dict) -> tuple[int, dict]:
    """Pure-Python read-only check for Linux/macOS cloud agents without PowerShell."""
    all_ok = True
    results = {}
    for acct in pf.get("accounts", []):
        rc_l, out_l, _ = run_utf8([sys.executable, str(BIN_DIR / "login_ctl.py"), "--account", acct, "--check"], timeout=60)
        _, out_v, _ = run_utf8([sys.executable, str(BIN_DIR / "browserctl.py"), "verify-cookies", "--account", acct], timeout=20)
        _, out_s, _ = run_utf8([sys.executable, str(BIN_DIR / "browserctl.py"), "status", "--account", acct], timeout=15)
        try:
            login_d = json.loads(out_l)
        except Exception:
            login_d = {"raw": out_l.strip()}
        try:
            cookie_d = json.loads(out_v)
        except Exception:
            cookie_d = {"raw": out_v.strip()}
        try:
            browser_d = json.loads(out_s)
        except Exception:
            browser_d = {"raw": out_s.strip()}
        results[acct] = {"login": login_d, "cookie": cookie_d, "browser": browser_d}
        if rc_l != 0:
            all_ok = False
    return (0 if all_ok else 10), {"env_ok": pf.get("env_ok", False), "accounts": results}


def cmd_doctor(_args) -> int:
    """Full live read-only diagnostics (Windows PowerShell or native Linux Python)."""
    pf = run_preflight()
    if sys.platform == "win32":
        rc_chk, out_chk, err_chk = run_utf8(
            [_pwsh_exe(), "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(BIN_DIR / "daily.ps1"), "-Check"],
            timeout=90,
        )
        try:
            check_data = json.loads(out_chk) if out_chk.strip() else {"raw": err_chk.strip()}
        except Exception:
            check_data = {"raw": out_chk.strip(), "stderr": err_chk.strip()}
    else:
        rc_chk, check_data = _doctor_native_linux(pf)

    load_dotenv()
    imap_configured = bool(os.environ.get("QQ_IMAP_USER", "").strip() and os.environ.get("QQ_IMAP_AUTH_CODE", "").strip())
    report = {
        "ok": pf.get("env_ok", False) and rc_chk == 0,
        "platform": sys.platform,
        "preflight": pf,
        "check_rc": rc_chk,
        "check": check_data,
        "imap_configured": imap_configured,
        "scheduled_tasks": _scheduled_tasks_info(),
        "summary": read_json(ROOT_DIR / "reports" / "daily-summary.json", None),
    }
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["ok"] else (rc_chk or 40)


def _run_native_linux(args) -> int:
    """Pure-Python orchestration for Linux/macOS cloud agents (mirrors daily.ps1 semantics)."""
    import random
    import time
    from account_ctx import now_bj, write_json

    pf = run_preflight()
    summary_path = ROOT_DIR / "reports" / "daily-summary.json"
    hb_path = ROOT_DIR / "state" / "heartbeat.json"
    lock_dir = ROOT_DIR / ".daily.lock"
    today = today_bj()

    if not pf.get("env_ok"):
        summary = {"date": today, "at": now_bj().isoformat(), "result": "ENV_ERROR", "exit": 40, "accounts": {}, "needs_human": "preflight failed", "next_action": "fix_env", "run_count": 0}
        write_json(summary_path, summary)
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        return 40

    prev = read_json(summary_path, {})
    prev_runs = int(prev.get("run_count", 0)) if prev.get("date") == today else 0
    if prev.get("date") == today and prev.get("result") == "OK" and not args.force:
        print(json.dumps({"exit": 0, "skipped": "today_already_ok", "summary": prev}, ensure_ascii=False, indent=2))
        return 0
    if args.mode == "retry" and prev.get("date") == today and not args.force:
        if prev_runs >= 2:
            print(json.dumps({"exit": 0, "skipped": "max_2_runs_per_day", "summary": prev}, ensure_ascii=False, indent=2))
            return 0
        incomplete = prev.get("result") in ("ENV_ERROR", "SKIP_BUSY", "NEEDS_LOGIN")
        if not incomplete and isinstance(prev.get("accounts"), dict):
            for info in prev["accounts"].values():
                if not isinstance(info, dict) or len(info.get("steps") or {}) < 4:
                    incomplete = True
        if not incomplete:
            print(json.dumps({"exit": 0, "skipped": "real_action_failure_no_blind_retry", "summary": prev}, ensure_ascii=False, indent=2))
            return 0

    if lock_dir.exists():
        age_min = (time.time() - lock_dir.stat().st_mtime) / 60.0
        if age_min < 90:
            print(json.dumps({"exit": 50, "result": "SKIP_BUSY"}, ensure_ascii=False))
            return 50
        lock_dir.rmdir()
    lock_dir.mkdir(parents=True, exist_ok=True)

    overall_result, overall_exit, needs_human = "OK", 0, None
    acct_summary = {}
    try:
        write_json(hb_path, {"date": today, "at": now_bj().isoformat(), "status": "RUNNING", "pid": os.getpid()})
        accounts = pf.get("accounts", [])
        for idx, acct in enumerate(accounts):
            if idx > 0:
                time.sleep(random.randint(60, 180))

            def _exec_one() -> tuple[int, str | None]:
                rc_s, _, _ = run_utf8([sys.executable, str(BIN_DIR / "browserctl.py"), "start", "--account", acct], timeout=35)
                if rc_s != 0:
                    return 3, "browser_start_failed"
                try:
                    rc_t, _, _ = run_utf8([sys.executable, str(BIN_DIR / "tasks.py"), "--account", acct], timeout=900)
                finally:
                    run_utf8([sys.executable, str(BIN_DIR / "browserctl.py"), "finalize", "--account", acct], timeout=45)
                if rc_t == -124:
                    return 3, "tasks_timeout_900s"
                return (2 if rc_t == 2 else (0 if rc_t == 0 else 3)), None

            rc, exec_abort = _exec_one()
            if rc == 2:
                rc_h, _, _ = run_utf8([sys.executable, str(BIN_DIR / "login_ctl.py"), "--account", acct, "--auto-heal"], timeout=180)
                if rc_h == 0:
                    rc, exec_abort = _exec_one()

            ctx = get_account_ctx(acct)
            lr = read_json(ctx.state_dir / "last-run.json", None)
            if isinstance(lr, dict) and lr.get("date") == today:
                if exec_abort and not lr.get("abort"):
                    lr["abort"] = exec_abort
                acct_summary[acct] = lr
            else:
                acct_summary[acct] = {
                    "account": acct,
                    "date": today,
                    "at": now_bj().isoformat(),
                    "points_before": 0,
                    "points_after": 0,
                    "delta": 0,
                    "steps": {},
                    "step_details": {},
                    "abort": exec_abort or "stale_or_missing_last_run",
                    "needs_human": rc == 2,
                }
            if rc == 2:
                overall_result, overall_exit = "NEEDS_LOGIN", 10
                needs_human = f"账号 {acct} 需要人工登录（运行 python3 bin/login_ctl.py --account {acct} --interactive）"
            elif rc != 0 and overall_result == "OK":
                overall_result, overall_exit = "PARTIAL_FAIL", 20

        summary = {
            "date": today,
            "at": now_bj().isoformat(),
            "result": overall_result,
            "exit": overall_exit,
            "run_count": prev_runs + 1,
            "accounts": acct_summary,
            "needs_human": needs_human,
            "next_action": "interactive_login" if overall_result == "NEEDS_LOGIN" else ("check_logs" if overall_result == "PARTIAL_FAIL" else "none"),
        }
        write_json(summary_path, summary)
        write_json(hb_path, {"date": today, "at": now_bj().isoformat(), "status": overall_result, "detail": f"exit={overall_exit}"})
        run_utf8([sys.executable, str(BIN_DIR / "notify.py"), "--summary", str(summary_path)], timeout=45)
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        return overall_exit
    finally:
        try:
            lock_dir.rmdir()
        except Exception:
            pass


def cmd_run(args) -> int:
    """Delegate execution to canonical daily.ps1 on Windows or native Python orchestrator on Linux/macOS."""
    if sys.platform != "win32":
        return _run_native_linux(args)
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
    rc, out, err = run_utf8(cmd, timeout=1080)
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
    cmd = [
        sys.executable,
        str(BIN_DIR / "login_ctl.py"),
        "--account",
        args.account,
        "--auto-heal",
        "--login-mode",
        args.login_mode,
    ]
    if args.headless:
        cmd.append("--headless")
    rc, out, err = run_utf8(cmd, timeout=180)
    print(out.strip() or json.dumps({"ok": rc == 0, "stderr": err.strip()}, ensure_ascii=False))
    return rc


def cmd_set_creds(args) -> int:
    """Safely save account username & password to state*/account-password (never prints password)."""
    import getpass
    from login_ctl import save_credentials

    ctx = get_account_ctx(args.account)
    pwd = args.password
    if not pwd and args.password_env:
        pwd = os.environ.get(args.password_env, "")
    if not pwd:
        if sys.stdin.isatty():
            pwd = getpass.getpass("Huawei Cloud password: ")
        else:
            pwd = sys.stdin.readline().strip()
    res = save_credentials(ctx, args.username, pwd or "")
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if res.get("ok") else 1


def cmd_watchdog(_args) -> int:
    """Layer-3 read-only watchdog (cross-platform, for Linux crontab & Windows parity).

    Alerts ONLY on 3 conditions:
    1) No summary for today
    2) Today's summary result != OK
    3) Heartbeat RUNNING stale > 60 min (stuck process)
    Defers cleanly if .daily.lock is active and < 30 min old.
    """
    import time

    today = today_bj()
    lock_dir = ROOT_DIR / ".daily.lock"
    if lock_dir.exists():
        age_min = (time.time() - lock_dir.stat().st_mtime) / 60.0
        if age_min < 30:
            print(json.dumps({"ok": True, "deferred": True, "reason": f"lock_active_{age_min:.1f}m"}, ensure_ascii=False))
            return 0

    summary_path = ROOT_DIR / "reports" / "daily-summary.json"
    hb_path = ROOT_DIR / "state" / "heartbeat.json"
    summary = read_json(summary_path, None)
    hb = read_json(hb_path, None)

    issues: list[str] = []
    if not summary or summary.get("date") != today:
        issues.append(f"今日 ({today}) 无运行记录，主跑与补跑可能均未执行")
    elif summary.get("result") != "OK":
        issues.append(
            f"今日运行结果异常：{summary.get('result')} (exit={summary.get('exit')})，需要处理：{summary.get('needs_human') or '查看日志'}"
        )

    if hb and hb.get("status") == "RUNNING" and hb_path.exists():
        hb_age = (time.time() - hb_path.stat().st_mtime) / 60.0
        if hb_age > 60:
            issues.append(f"心跳停留在 RUNNING 超过 {hb_age:.0f} 分钟，进程可能卡死")

    if not issues:
        print(json.dumps({"ok": True, "date": today, "alert_sent": False}, ensure_ascii=False))
        return 0

    title = f"华为云成长中心 · 兜底告警 ({today})"
    content = "\n".join(["检测到以下异常：", *[f"- {i}" for i in issues]])
    rc, out, err = run_utf8(
        [sys.executable, str(BIN_DIR / "notify.py"), "--title", title, "--content", content],
        timeout=45,
    )
    print(json.dumps({"ok": False, "date": today, "issues": issues, "alert_sent": rc == 0, "notify_out": out.strip() or err.strip()}, ensure_ascii=False, indent=2))
    return 10 if rc == 0 else 40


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
    sub.add_parser("watchdog", help="Layer-3 read-only watchdog (alerts only if missed/failed/stuck)")
    sub.add_parser("test-imap", help="Verify QQ Mail IMAP SSL credentials")
    sub.add_parser("test-alert", help="Send PushPlus test notification")

    p_creds = sub.add_parser("set-creds", help="Safely save account username/password to state*/account-password")
    p_creds.add_argument("--account", default="1")
    p_creds.add_argument("--username", required=True)
    p_creds.add_argument("--password", help="Password (prefer --password-env or stdin on shared hosts)")
    p_creds.add_argument("--password-env", help="Read password from environment variable")

    p_run = sub.add_parser("run", help="Run daily orchestration via canonical daily.ps1")
    p_run.add_argument("--mode", choices=["main", "retry"], default="main")
    p_run.add_argument("--force", action="store_true", help="Run even if today is already OK")

    p_heal = sub.add_parser("heal", help="Run two-stage auto-heal (free SSO refresh -> guarded password/email + IMAP OTP)")
    p_heal.add_argument("--account", default="1")
    p_heal.add_argument("--headless", action="store_true")
    p_heal.add_argument("--login-mode", choices=["auto", "password", "email"], default="auto")

    p_step = sub.add_parser("step", help="Run a single task step with automatic browser start & CDP finalize")
    p_step.add_argument("name", choices=["checkin", "devspace", "harmony_browse", "harmony_star", "agent_star", "agent_issue", "cloud_practice"])
    p_step.add_argument("--account", default="1")

    args = parser.parse_args()
    dispatch = {
        "status": cmd_status,
        "doctor": cmd_doctor,
        "watchdog": cmd_watchdog,
        "set-creds": cmd_set_creds,
        "test-imap": cmd_test_imap,
        "test-alert": cmd_test_alert,
        "run": cmd_run,
        "heal": cmd_heal,
        "step": cmd_step,
    }
    return dispatch[args.cmd](args)


if __name__ == "__main__":
    sys.exit(main())
