"""Centralized account context, config loader, and cross-platform helpers."""

from __future__ import annotations

import datetime as dt
import json
import os
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

ROOT_DIR = Path(os.environ.get("GROW_HOME", Path(__file__).resolve().parent.parent))
BJ_TZ = dt.timezone(dt.timedelta(hours=8))


def now_bj() -> dt.datetime:
    return dt.datetime.now(BJ_TZ)


def today_bj() -> str:
    return now_bj().strftime("%Y-%m-%d")


def load_dotenv(env_path: Path | None = None) -> dict[str, str]:
    path = env_path or (ROOT_DIR / ".env")
    values: dict[str, str] = {}
    if not path.exists():
        return values
    for raw in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k, v = k.strip(), v.strip().strip('"').strip("'")
        values[k] = v
        os.environ.setdefault(k, v)
    return values


def _detect_chrome(configured: str) -> str:
    if configured and Path(configured).exists():
        return configured
    import shutil
    candidates = [
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        "/usr/bin/google-chrome",
        "/usr/bin/google-chrome-stable",
        "/usr/bin/chromium",
        "/usr/bin/chromium-browser",
    ]
    for c in candidates:
        if Path(c).exists():
            return c
    for name in ("google-chrome", "chromium", "chromium-browser", "chrome"):
        found = shutil.which(name)
        if found:
            return found
    return configured


def load_config() -> dict[str, Any]:
    load_dotenv()
    cfg_path = ROOT_DIR / "config.json"
    cfg: dict[str, Any] = {}
    if cfg_path.exists():
        cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
    if os.environ.get("CHROME_PATH"):
        cfg["chrome_path"] = os.environ["CHROME_PATH"]
    cfg["chrome_path"] = _detect_chrome(cfg.get("chrome_path", ""))
    if "USE_PROXY" in os.environ:
        cfg["use_proxy"] = os.environ["USE_PROXY"].strip() in ("1", "true", "True", "yes")
    return cfg


def resolve_accounts(raw_env: str | None = None) -> tuple[list[str], str | None]:
    """Resolve account list with strict empty-account guard.

    - Unset env -> fallback to config.json accounts.
    - Set to whitespace-only string (e.g. ' ') -> ENV_ERROR (guards accidental blank override).
    """
    if raw_env is None:
        raw_env = os.environ.get("ACCOUNTS")
    if raw_env is not None:
        parts = [p.strip() for p in raw_env.replace(",", " ").split() if p.strip()]
        if not parts:
            return [], "ACCOUNTS is set but empty/whitespace"
        return parts, None
    cfg = load_config()
    accounts = [str(a).strip() for a in cfg.get("accounts", ["1"]) if str(a).strip()]
    if not accounts:
        return [], "No accounts configured in config.json"
    return accounts, None


@dataclass(frozen=True)
class AccountContext:
    account_id: str
    index: int
    profile_dir: Path
    state_dir: Path
    logs_dir: Path
    cdp_port: int
    chrome_path: str
    use_proxy: bool

    @property
    def cdp_url(self) -> str:
        return f"http://127.0.0.1:{self.cdp_port}"

    @property
    def star_ledger_path(self) -> Path:
        return self.state_dir / "star-ledger.json"

    @property
    def practice_ledger_path(self) -> Path:
        return self.state_dir / "practice-ledger.json"

    @property
    def issue_ledger_path(self) -> Path:
        return self.state_dir / "issue-ledger.json"

    @property
    def relogin_gate_path(self) -> Path:
        return self.state_dir / "relogin-gate.json"

    @property
    def login_status_path(self) -> Path:
        return self.state_dir / "login-status.txt"

    @property
    def cookie_db_path(self) -> Path:
        return self.profile_dir / "Default" / "Network" / "Cookies"

    def ensure_dirs(self) -> None:
        self.profile_dir.mkdir(parents=True, exist_ok=True)
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.logs_dir.mkdir(parents=True, exist_ok=True)
        (ROOT_DIR / "reports").mkdir(parents=True, exist_ok=True)


def get_account_ctx(account_id: str) -> AccountContext:
    cfg = load_config()
    try:
        idx = int(account_id)
    except ValueError:
        idx = 1
    suffix = "" if idx == 1 else str(idx)
    base_port = int(os.environ.get("BASE_CDP_PORT", cfg.get("base_cdp_port", 9222)))
    cdp_port = int(os.environ.get(f"CDP_PORT_{idx}", base_port + (idx - 1)))

    profile_dir = Path(os.environ.get(f"PROFILE_DIR_{idx}", ROOT_DIR / f"browser-profile{suffix}"))
    state_dir = Path(os.environ.get(f"STATE_DIR_{idx}", ROOT_DIR / f"state{suffix}"))
    logs_dir = Path(os.environ.get(f"LOGS_DIR_{idx}", ROOT_DIR / "logs" / f"acct{idx}"))
    chrome_path = cfg.get("chrome_path", r"C:\Program Files\Google\Chrome\Application\chrome.exe")
    use_proxy = bool(cfg.get("use_proxy", False))

    ctx = AccountContext(
        account_id=str(account_id),
        index=idx,
        profile_dir=profile_dir,
        state_dir=state_dir,
        logs_dir=logs_dir,
        cdp_port=cdp_port,
        chrome_path=chrome_path,
        use_proxy=use_proxy,
    )
    ctx.ensure_dirs()
    return ctx


def run_utf8(cmd: list[str], timeout: int = 60, cwd: Path | None = None) -> tuple[int, str, str]:
    """Windows-safe subprocess wrapper: never uses text=True (avoids GBK decode crash) and never raises on timeout."""
    try:
        p = subprocess.run(
            cmd,
            cwd=str(cwd or ROOT_DIR),
            capture_output=True,
            timeout=timeout,
        )
        stdout = (p.stdout or b"").decode("utf-8", "replace")
        stderr = (p.stderr or b"").decode("utf-8", "replace")
        return p.returncode, stdout, stderr
    except subprocess.TimeoutExpired as exc:
        out_b = exc.stdout if isinstance(exc.stdout, (bytes, bytearray)) else (exc.stdout or "").encode("utf-8", "replace")
        err_b = exc.stderr if isinstance(exc.stderr, (bytes, bytearray)) else (exc.stderr or "").encode("utf-8", "replace")
        stdout = out_b.decode("utf-8", "replace")
        stderr = f"TIMEOUT after {timeout}s\n" + err_b.decode("utf-8", "replace")
        return -124, stdout, stderr


def read_json(path: Path, default: Any) -> Any:
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "resolve-accounts":
        accts, err = resolve_accounts()
        print(json.dumps({"accounts": accts, "error": err}, ensure_ascii=False))
        sys.exit(0 if not err else 40)
    ctx = get_account_ctx(sys.argv[1] if len(sys.argv) > 1 else "1")
    print(json.dumps({
        "account_id": ctx.account_id,
        "profile_dir": str(ctx.profile_dir),
        "state_dir": str(ctx.state_dir),
        "logs_dir": str(ctx.logs_dir),
        "cdp_port": ctx.cdp_port,
        "chrome_path": ctx.chrome_path,
        "use_proxy": ctx.use_proxy,
    }, ensure_ascii=False, indent=2))
