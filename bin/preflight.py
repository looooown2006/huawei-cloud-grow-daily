"""Environment preflight checks (Windows commit memory, Chrome, Playwright, network)."""

from __future__ import annotations

import ctypes
import json
import sys
import urllib.request
from pathlib import Path

from account_ctx import ROOT_DIR, load_config, resolve_accounts


class _MemoryStatusEx(ctypes.Structure):
    _fields_ = [
        ("dwLength", ctypes.c_ulong),
        ("dwMemoryLoad", ctypes.c_ulong),
        ("ullTotalPhys", ctypes.c_ulonglong),
        ("ullAvailPhys", ctypes.c_ulonglong),
        ("ullTotalPageFile", ctypes.c_ulonglong),
        ("ullAvailPageFile", ctypes.c_ulonglong),
        ("ullTotalVirtual", ctypes.c_ulonglong),
        ("ullAvailVirtual", ctypes.c_ulonglong),
        ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
    ]


def get_commit_avail_gb() -> float:
    if sys.platform == "win32":
        m = _MemoryStatusEx()
        m.dwLength = ctypes.sizeof(m)
        ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m))
        return round(m.ullAvailPageFile / 1e9, 2)
    # Linux / macOS fallback via /proc/meminfo
    meminfo = Path("/proc/meminfo")
    if meminfo.exists():
        avail_kb = 0
        for line in meminfo.read_text(encoding="utf-8", errors="replace").splitlines():
            if line.startswith(("MemAvailable:", "SwapFree:")):
                parts = line.split()
                if len(parts) >= 2 and parts[1].isdigit():
                    avail_kb += int(parts[1])
        if avail_kb > 0:
            return round(avail_kb / 1e6, 2)
    return 99.0


def probe_direct(url: str, timeout: int = 12) -> tuple[bool, int | str]:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    try:
        with opener.open(req, timeout=timeout) as resp:
            return True, resp.status
    except Exception as exc:
        return False, str(exc)


def run_preflight() -> dict:
    cfg = load_config()
    errors: list[str] = []
    warnings: list[str] = []

    accounts, acct_err = resolve_accounts()
    if acct_err:
        errors.append(acct_err)

    commit_gb = get_commit_avail_gb()
    min_gb = float(cfg.get("min_commit_gb", 2.0))
    if commit_gb < min_gb:
        errors.append(f"commit_avail={commit_gb}G < {min_gb}G (Playwright driver may crash)")

    chrome_path = Path(cfg.get("chrome_path", ""))
    if not chrome_path.exists():
        errors.append(f"chrome not found: {chrome_path}")

    try:
        import playwright  # noqa: F401
        pw_ok = True
    except Exception as exc:
        pw_ok = False
        errors.append(f"playwright import failed: {exc}")

    grow_url = cfg.get("grow_url", "https://grow.developer.huaweicloud.com/")
    direct_ok, direct_status = probe_direct(grow_url)
    if not direct_ok:
        warnings.append(f"direct probe failed: {direct_status}")

    result = {
        "env_ok": len(errors) == 0,
        "accounts": accounts,
        "commit_avail_gb": commit_gb,
        "chrome_path": str(chrome_path),
        "playwright_ok": pw_ok,
        "use_proxy": bool(cfg.get("use_proxy", False)),
        "direct_probe": {"ok": direct_ok, "status": direct_status},
        "errors": errors,
        "warnings": warnings,
        "root_dir": str(ROOT_DIR),
    }
    return result


if __name__ == "__main__":
    res = run_preflight()
    print(json.dumps(res, ensure_ascii=False, indent=2))
    sys.exit(0 if res["env_ok"] else 40)
