# AGENTS.md — Repository Rules for AI Agents (MuseAI / Coding Agents)

## Architecture & Entrypoints
- **Single canonical orchestration entrypoint**: `bin/daily.ps1` (also callable via `python bin/growctl.py run`). Never create parallel daily runner scripts.
- **Three layers**:
  1. Orchestration: `bin/daily.ps1` (exit `0/10/20/40/50`)
  2. Execution: `bin/run-account.ps1` (exit `0/2/3`)
  3. Atomic tools: `bin/*.py` (stateless actions; zero hardcoded CDP ports — always resolve via `bin/account_ctx.py`)
- **Operator CLI**: Use `python bin/growctl.py <status|doctor|watchdog|set-creds|run|step|heal|test-imap|test-alert>` for structured JSON output.

## Hard Safety Boundaries (NEVER VIOLATE)
1. **No forceful browser kills**: NEVER run `pkill`, `kill -9`, or `taskkill /F /IM chrome.exe`. Always close Chrome via CDP `Browser.close` (`python bin/browserctl.py finalize --account <N>`).
2. **Zero-spend guarantee**: NEVER pay, enter billing/payment info, or run any HarmonyOS Cloud Practice case that displays `需要付费` / `付费开通` / `费用预估` / `按需购买`.
3. **Never unstar**: NEVER click unstar on any HarmonyOS or Agent GitCode/AtomGit repository. Always record starred repos in `state/star-ledger.json`.
4. **No secrets in code, logs, or git**: NEVER commit or echo `.env`, `state/*-password`, `browser-profile*/`, cookies, PushPlus tokens, or QQ IMAP auth codes.
5. **Account isolation**: Multi-account runs must remain serial with 60–180s random stagger, isolated `browser-profile*`, `state*`, `logs/acct*`, and distinct CDP ports.
6. **Direct egress default**: Chrome launches with `--no-proxy-server` unless `USE_PROXY=1` is explicitly set.

## Mandatory Post-Change Verification
Before concluding any code change, verify all three pass:
1. `python -m py_compile bin\account_ctx.py bin\browserctl.py bin\login_ctl.py bin\mail_otp.py bin\notify.py bin\preflight.py bin\tasks.py bin\growctl.py`
2. `python bin\growctl.py status` (confirm clean JSON, no `.daily.lock`, `browser_running: false`)
3. `python bin\growctl.py doctor` (when testing live browser/login changes)
