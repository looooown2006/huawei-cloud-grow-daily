"""Browser lifecycle controller via CDP (Windows-safe detached launch, cookie pin, graceful close, SQLite verify)."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

from account_ctx import AccountContext, get_account_ctx

PIN_DOMAINS = ("huaweicloud.com", "huawei.com", "gitcode.com", "gitcode.net")
PIN_DAYS = 180


def _cdp_get(url: str, timeout: float = 2.0) -> dict | None:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(url, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8", "replace"))
    except Exception:
        return None


def is_running(ctx: AccountContext) -> tuple[bool, dict | None]:
    info = _cdp_get(f"{ctx.cdp_url}/json/version", timeout=1.5)
    return (info is not None), info


def start_browser(ctx: AccountContext, headless: bool = False, url: str = "about:blank") -> dict:
    running, info = is_running(ctx)
    if running:
        return {"ok": True, "already_running": True, "cdp_port": ctx.cdp_port, "version": info}

    chrome = Path(ctx.chrome_path)
    if not chrome.exists():
        return {"ok": False, "error": f"Chrome not found: {chrome}"}

    args = [
        str(chrome),
        f"--remote-debugging-port={ctx.cdp_port}",
        "--remote-debugging-address=127.0.0.1",
        "--window-size=1440,900",
        "--lang=zh-CN",
        f"--user-data-dir={ctx.profile_dir}",
        "--no-first-run",
        "--no-default-browser-check",
        "--disable-background-timer-throttling",
        "--disable-renderer-backgrounding",
    ]
    if not ctx.use_proxy:
        args.append("--no-proxy-server")
    if sys.platform != "win32":
        # Cloud Linux / container safety: prevent sandbox & /dev/shm crashes
        args.extend(["--no-sandbox", "--disable-dev-shm-usage"])
        if not headless and not os.environ.get("DISPLAY") and not os.environ.get("WAYLAND_DISPLAY"):
            headless = True
    if headless:
        args.append("--headless=new")
    args.append(url)

    creationflags = 0
    if sys.platform == "win32":
        creationflags = (
            getattr(subprocess, "DETACHED_PROCESS", 0x00000008)
            | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
        )

    subprocess.Popen(
        args,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        stdin=subprocess.DEVNULL,
        creationflags=creationflags,
        close_fds=True,
    )

    deadline = time.time() + 20.0
    while time.time() < deadline:
        running, info = is_running(ctx)
        if running:
            return {"ok": True, "already_running": False, "cdp_port": ctx.cdp_port, "version": info}
        time.sleep(0.4)

    return {"ok": False, "error": f"Chrome CDP port {ctx.cdp_port} did not open within 20s"}


def pin_cookies(ctx: AccountContext) -> dict:
    """Extend session/short-lived cookies for key domains via CDP Network.setCookie before closing."""
    running, _ = is_running(ctx)
    if not running:
        return {"ok": False, "pinned": 0, "error": "browser not running"}

    from playwright.sync_api import sync_playwright

    target_expires = time.time() + PIN_DAYS * 86400
    min_expires = time.time() + 90 * 86400
    pinned = 0
    total_matched = 0

    with sync_playwright() as p:
        browser = p.chromium.connect_over_cdp(ctx.cdp_url)
        context = browser.contexts[0] if browser.contexts else browser.new_context()
        page = context.pages[0] if context.pages else context.new_page()
        cdp = context.new_cdp_session(page)
        cookies = cdp.send("Network.getAllCookies").get("cookies", [])

        for c in cookies:
            domain = c.get("domain", "").lstrip(".")
            if not any(domain == d or domain.endswith("." + d) for d in PIN_DOMAINS):
                continue
            total_matched += 1
            exp = float(c.get("expires", -1))
            if exp <= 0 or exp < min_expires:
                params = {
                    "name": c["name"],
                    "value": c["value"],
                    "domain": c["domain"],
                    "path": c.get("path", "/"),
                    "secure": bool(c.get("secure", False)),
                    "httpOnly": bool(c.get("httpOnly", False)),
                    "expires": target_expires,
                }
                if c.get("sameSite") in ("Strict", "Lax", "None"):
                    params["sameSite"] = c["sameSite"]
                try:
                    res = cdp.send("Network.setCookie", params)
                    if res.get("success", True):
                        pinned += 1
                except Exception:
                    pass
        cdp.detach()

    return {"ok": True, "pinned": pinned, "total_matched": total_matched}


def stop_browser(ctx: AccountContext) -> dict:
    """Gracefully close browser via CDP Browser.close (never pkill / taskkill /F)."""
    running, _ = is_running(ctx)
    if not running:
        return {"ok": True, "was_running": False}

    from playwright.sync_api import sync_playwright

    try:
        with sync_playwright() as p:
            browser = p.chromium.connect_over_cdp(ctx.cdp_url)
            cdp = browser.new_browser_cdp_session()
            cdp.send("Browser.close")
    except Exception:
        pass

    deadline = time.time() + 15.0
    while time.time() < deadline:
        running, _ = is_running(ctx)
        if not running:
            time.sleep(0.5)  # allow SQLite WAL flush
            return {"ok": True, "was_running": True}
        time.sleep(0.4)

    return {"ok": False, "was_running": True, "error": f"CDP port {ctx.cdp_port} still open after Browser.close"}


def verify_cookies_db(ctx: AccountContext) -> dict:
    """Verify persisted Huawei Cloud & GitCode cookies in Chrome SQLite DB after close."""
    db_path = ctx.cookie_db_path
    if not db_path.exists():
        # Fallback for older Chrome layout
        alt = ctx.profile_dir / "Default" / "Cookies"
        if alt.exists():
            db_path = alt
        else:
            return {"ok": False, "error": f"cookie db not found: {db_path}", "huawei_count": 0, "gitcode_count": 0}

    with tempfile.TemporaryDirectory() as td:
        tmp_db = Path(td) / "Cookies"
        shutil.copy2(db_path, tmp_db)
        conn = sqlite3.connect(str(tmp_db))
        try:
            cur = conn.cursor()
            cur.execute("SELECT COUNT(*) FROM cookies WHERE host_key LIKE '%huaweicloud.com%' OR host_key LIKE '%huawei.com%'")
            huawei_count = int(cur.fetchone()[0])
            cur.execute("SELECT COUNT(*) FROM cookies WHERE host_key LIKE '%gitcode.com%' OR host_key LIKE '%gitcode.net%'")
            gitcode_count = int(cur.fetchone()[0])
            cur.execute(
                "SELECT COUNT(*) FROM cookies WHERE (host_key LIKE '%huaweicloud.com%' OR host_key LIKE '%huawei.com%') AND expires_utc > 0"
            )
            huawei_persistent = int(cur.fetchone()[0])
        finally:
            conn.close()

    return {
        "ok": huawei_count > 0,
        "huawei_count": huawei_count,
        "huawei_persistent": huawei_persistent,
        "gitcode_count": gitcode_count,
        "db_path": str(db_path),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="CDP browser lifecycle controller")
    parser.add_argument("action", choices=["status", "start", "stop", "pin-cookies", "verify-cookies", "finalize"])
    parser.add_argument("--account", default="1", help="Account ID (default: 1)")
    parser.add_argument("--headless", action="store_true", help="Launch headless (default: visible)")
    parser.add_argument("--url", default="about:blank", help="Initial URL for start")
    args = parser.parse_args()

    ctx = get_account_ctx(args.account)

    if args.action == "status":
        running, info = is_running(ctx)
        print(json.dumps({"account": ctx.account_id, "cdp_port": ctx.cdp_port, "running": running, "version": info}, ensure_ascii=False))
        return 0

    if args.action == "start":
        res = start_browser(ctx, headless=args.headless, url=args.url)
        print(json.dumps(res, ensure_ascii=False))
        return 0 if res.get("ok") else 1

    if args.action == "pin-cookies":
        res = pin_cookies(ctx)
        print(json.dumps(res, ensure_ascii=False))
        return 0 if res.get("ok") else 1

    if args.action == "stop":
        res = stop_browser(ctx)
        print(json.dumps(res, ensure_ascii=False))
        return 0 if res.get("ok") else 1

    if args.action == "verify-cookies":
        res = verify_cookies_db(ctx)
        print(json.dumps(res, ensure_ascii=False))
        return 0 if res.get("ok") else 1

    if args.action == "finalize":
        pin_res = pin_cookies(ctx)
        stop_res = stop_browser(ctx)
        verify_res = verify_cookies_db(ctx)
        ok = stop_res.get("ok", False) and verify_res.get("ok", False)
        print(json.dumps({"ok": ok, "pin": pin_res, "stop": stop_res, "verify": verify_res}, ensure_ascii=False))
        return 0 if ok else 1

    return 2


if __name__ == "__main__":
    sys.exit(main())
