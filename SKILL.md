---
name: huawei-cloud-grow-daily
description: Operate, diagnose, and maintain the unattended Huawei Cloud Developer Growth Center (grow.developer.huaweicloud.com) daily points automation on Windows. Use when checking daily run results, fixing login expiry, running single tasks, verifying PushPlus/QQ IMAP alerts, or updating selectors after platform UI changes.
---

# Huawei Cloud Grow Daily — MuseAI Operator Skill

## Quick Command Reference (JSON Output)

Always prefer the unified JSON CLI `bin/growctl.py` from the project root (`C:\Users\Lee\.gemini\antigravity\scratch\huawei-cloud-grow-daily`):

| Goal | Command |
| :--- | :--- |
| Instant 0s state check (summary, heartbeat, ledgers, tasks) | `python bin/growctl.py status` |
| Full live read-only health check (preflight + login + cookies) | `python bin/growctl.py doctor` |
| Run full daily workflow (canonical `daily.ps1`) | `python bin/growctl.py run --mode main` |
| Force re-run when today is already `OK` | `python bin/growctl.py run --mode main --force` |
| Run idempotent retry layer | `python bin/growctl.py run --mode retry` |
| Run Layer-3 read-only watchdog (Linux crontab 09:00) | `python bin/growctl.py watchdog` |
| Save Huawei Cloud username/password safely | `python bin/growctl.py set-creds --account 1 --username <user> --password-env HW_PWD` |
| Run two-stage login self-heal (SSO -> password/email + IMAP OTP) | `python bin/growctl.py heal --account 1 [--login-mode auto\|password\|email]` |
| Run/debug a single task step | `python bin/growctl.py step <checkin\|devspace\|harmony_browse\|harmony_star\|agent_star\|agent_issue\|cloud_practice>` |
| Verify PushPlus alert pipeline | `python bin/growctl.py test-alert` |
| Verify QQ Mail IMAP OTP connection | `python bin/growctl.py test-imap` |
| First-time / manual QR login (requires human) | `python bin/login_ctl.py --account 1 --interactive` |

## Standard Operating Procedure (SOP)

1. **Check first, act second**: Always run `python bin/growctl.py status` (0s, no browser) before launching Chrome or retrying tasks.
2. **Interpret exit codes**:
   - Orchestrator (`daily.ps1` / `growctl.py run`): `0` = OK, `10` = `NEEDS_LOGIN`, `20` = `PARTIAL_FAIL`, `40` = `ENV_ERROR`, `50` = `SKIP_BUSY`.
   - Executor (`run-account.ps1` / `tasks.py`): `0` = OK/skipped, `2` = `NEEDS_LOGIN`, `3` = `PARTIAL_FAIL`.
3. **If `NEEDS_LOGIN` (exit 10)**:
   - Run `python bin/growctl.py heal --account 1` (tries free SSO refresh first without consuming the 1/day password-login budget; falls back to password + MFA bind guide skip + optional QQ IMAP 6-digit OTP).
   - If `heal` reports `risk_wall_or_real_mfa` or `paused_bad_credentials_3x`: **STOP** immediately and ask the user to run `python bin/login_ctl.py --account 1 --interactive` (QR scan).
4. **If `PARTIAL_FAIL` (exit 20)**:
   - Inspect `logs/acct1/tasks-YYYY-MM-DD.jsonl` and `reports/daily-summary.json`.
   - Debug only the failed step with `python bin/growctl.py step <step_name>`.
   - Only edit atomic layer `bin/tasks.py` when platform selectors change; never break 3-layer exit code semantics.
5. **After any code edit**:
   - Run `python bin/growctl.py doctor` (must return `ok: true`, `check_rc: 0`).
   - Run `python bin/browserctl.py status --account 1` (must return `running: false`).

## Troubleshooting Matrix

| Symptom | Check First | Action |
| :--- | :--- | :--- |
| `NEEDS_LOGIN` / `not_logged_in` | `logs/acct1/auto-login-YYYY-MM-DD.jsonl` | Run `growctl.py heal`; if risk wall or 3x bad cred, ask user for `--interactive` QR login |
| `Chrome CDP port ... did not open` | `netstat -ano \| findstr :9322` | Check port conflict (Edge/Chrome); adjust `base_cdp_port` in `config.json` |
| `commit_avail < 2.0G` | `preflight.py` output | Free Windows memory before debugging Playwright |
| AtomGit Star fails | `state/star-ledger.json` | Never unstar; verify `--window-size=1440,900` and `.spotlight-guide` dismissal |
| Cloud Practice skips cases | Case page fee banner | Intentional zero-spend guard: skips any case mentioning 付费/费用预估 |
| PushPlus alert failed | `logs/alert-fail.jsonl` | Run `growctl.py test-alert`; verify `PUSHPLUS_TOKEN` in `.env` |
