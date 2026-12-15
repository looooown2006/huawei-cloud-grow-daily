"""Login status checker, interactive QR-login helper, and guarded password auto-heal."""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from pathlib import Path

from account_ctx import AccountContext, get_account_ctx, load_config, load_dotenv, now_bj, read_json, today_bj, write_json
from browserctl import is_running, pin_cookies, start_browser, stop_browser, verify_cookies_db
import mail_otp

LOGIN_URL_RE = re.compile(r"auth\.huaweicloud\.com|id\d*\.cloud\.huawei\.com|uniportal", re.I)
MFA_GUIDE_RE = re.compile(r"未开启登录保护|MFA设备类型|暂不绑定")
REAL_MFA_WALL_RE = re.compile(r"请输入短信验证码|获取验证码|短信验证|安全验证|拖动滑块|拼图验证|图形验证码")
BAD_CRED_RE = re.compile(r"账号或密码错误|用户名或密码不正确|密码错误|账号不存在")


def _visible_body_text(page) -> str:
    try:
        return page.evaluate("() => (document.body && document.body.innerText) ? document.body.innerText : ''")
    except Exception:
        return ""


def _has_visible_risk_wall(page) -> bool:
    """Require element to be VISIBLE (never trigger on hidden display:none risk panels)."""
    selectors = [
        "text=请输入短信验证码",
        "text=获取验证码",
        "text=拖动滑块",
        "text=拼图验证",
        ".verify-panel",
        ".captcha-container",
        "#captcha",
    ]
    for sel in selectors:
        try:
            loc = page.locator(sel)
            count = loc.count()
            for i in range(min(count, 5)):
                if loc.nth(i).is_visible():
                    return True
        except Exception:
            continue
    return False


def _handle_mfa_bind_guide(page) -> bool:
    """Handle Huawei Cloud MFA binding guide ('暂不绑定'), distinct from real MFA wall."""
    url = page.url or ""
    text = _visible_body_text(page)
    if "loginBindMfa" in url and MFA_GUIDE_RE.search(text):
        # Tick 30-day checkbox if present (never uncheck if already checked)
        for cb_sel in ["input[type='checkbox']", ".checkbox", "text=30天内不再提示", "text=我已了解"]:
            try:
                loc = page.locator(cb_sel).first
                if loc.is_visible():
                    if cb_sel == "input[type='checkbox']":
                        try:
                            if loc.is_checked():
                                break
                        except Exception:
                            pass
                    loc.click(timeout=3000)
                    time.sleep(0.5)
                    break
            except Exception:
                continue

        # Click '暂不绑定' (verified selector: div.btnDiv.cancelBtn)
        for btn_sel in ["div.btnDiv.cancelBtn", "text=暂不绑定"]:
            try:
                btn = page.locator(btn_sel).first
                if btn.is_visible():
                    cls = btn.get_attribute("class") or ""
                    if "cancelBtnDisbaled" in cls or "disabled" in cls.lower():
                        # Try ticking checkbox label once more
                        page.locator("label, input[type='checkbox']").first.click(timeout=2000)
                        time.sleep(0.5)
                    btn.click(timeout=4000)
                    time.sleep(2.5)
                    return True
            except Exception:
                continue
    return False


def check_login(ctx: AccountContext, headless: bool = False) -> dict:
    """Read-only check of Grow platform + GitCode login state."""
    cfg = load_config()
    grow_url = cfg.get("grow_url", "https://grow.developer.huaweicloud.com/")
    gitcode_url = cfg.get("gitcode_url", "https://gitcode.com/")

    started_here = False
    running, _ = is_running(ctx)
    if not running:
        start_res = start_browser(ctx, headless=headless)
        if not start_res.get("ok"):
            return {"state": "env_error", "logged_in": False, "error": start_res.get("error")}
        started_here = True

    from playwright.sync_api import sync_playwright

    logged_in = False
    gitcode_logged_in = False
    final_url = ""
    reason = "unknown"

    try:
        with sync_playwright() as p:
            browser = p.chromium.connect_over_cdp(ctx.cdp_url)
            context = browser.contexts[0] if browser.contexts else browser.new_context()
            page = context.pages[0] if context.pages else context.new_page()

            page.goto(grow_url, wait_until="domcontentloaded", timeout=30000)
            try:
                page.locator("text=登录/注册查看您的积分, text=已完成 0/1, text=已完成 1/1").first.wait_for(
                    state="visible", timeout=15000
                )
            except Exception:
                time.sleep(4.0)
            final_url = page.url or ""
            text = _visible_body_text(page)

            login_a = page.locator("a.js-login")
            login_a_vis = login_a.count() > 0 and login_a.first.is_visible()
            if LOGIN_URL_RE.search(final_url):
                logged_in = False
                reason = "redirected_to_login"
            elif "登录/注册查看您的积分" in text:
                logged_in = False
                reason = "logged_out_prompt"
            elif login_a_vis:
                logged_in = False
                reason = "js_login_visible"
            elif any(k in text for k in ("积分明细", "我的积分", "每日签到", "任务清单", "去完成")):
                logged_in = True
                reason = "ok"
            else:
                login_btn = page.locator("a:has-text('登录'), button:has-text('登录')")
                if login_btn.count() > 0 and login_btn.first.is_visible():
                    logged_in = False
                    reason = "login_button_visible"
                else:
                    logged_in = True
                    reason = "ok_inferred"

            # Check GitCode / AtomGit session (supports both zh-CN and en-US locales)
            try:
                gc_page = context.new_page()
                gc_page.goto(gitcode_url, wait_until="domcontentloaded", timeout=25000)
                time.sleep(2.5)
                gc_url = (gc_page.url or "").lower()
                gc_text = _visible_body_text(gc_page)
                gc_login = gc_page.locator(
                    "a:has-text('登录'), button:has-text('登录'), "
                    "a:has-text('Sign in'), button:has-text('Sign in'), "
                    "a:has-text('Log in'), button:has-text('Log in')"
                )
                has_login_btn = gc_login.count() > 0 and gc_login.first.is_visible()
                has_signup = any(k in gc_text for k in ("注册", "Sign up", "Register", "扫码登录", "Scan QR"))
                on_login_url = any(k in gc_url for k in ("/login", "/sign_in", "passport.", "oauth", "auth.atomgit", "auth.gitcode"))
                gitcode_logged_in = not (on_login_url or (has_login_btn and has_signup))
                gc_page.close()
            except Exception:
                gitcode_logged_in = False
    finally:
        if started_here:
            stop_browser(ctx)

    status_line = f"{now_bj().isoformat()} state={'ok' if logged_in else 'needs_login'} reason={reason} gitcode={gitcode_logged_in}"
    ctx.login_status_path.write_text(status_line + "\n", encoding="utf-8")

    return {
        "account": ctx.account_id,
        "state": "ok" if logged_in else "needs_login",
        "logged_in": logged_in,
        "gitcode_logged_in": gitcode_logged_in,
        "url": final_url,
        "reason": reason,
    }


def _load_credentials(ctx: AccountContext) -> tuple[str | None, str | None, str | None]:
    """Load username/password from state/*-password; abort if ambiguous."""
    pw_files = sorted(ctx.state_dir.glob("*-password"))
    if not pw_files:
        return None, None, "cred_file_read=false (no *-password file in state dir)"
    if len(pw_files) > 1:
        return None, None, f"ambiguous_cred_files: {[f.name for f in pw_files]}"
    lines = [ln.strip() for ln in pw_files[0].read_text(encoding="utf-8").splitlines() if ln.strip()]
    if len(lines) < 2:
        return None, None, "cred_file_read=false (expected line1=username, line2=password)"
    return lines[0], lines[1], None


def save_credentials(ctx: AccountContext, username: str, password: str) -> dict:
    """Safely save username/password to state*/account-password (never logs or echoes password)."""
    user_clean = username.strip()
    pwd_clean = password.strip()
    if not user_clean or not pwd_clean:
        return {"ok": False, "error": "username and password must be non-empty"}
    extra_files = [f.name for f in sorted(ctx.state_dir.glob("*-password")) if f.name != "account-password"]
    target = ctx.state_dir / "account-password"
    target.write_text(f"{user_clean}\n{pwd_clean}\n", encoding="utf-8")
    if sys.platform != "win32":
        try:
            os.chmod(target, 0o600)
        except Exception:
            pass
    return {
        "ok": True,
        "account": ctx.account_id,
        "username": user_clean,
        "path": str(target),
        "ambiguous_files_warning": extra_files,
    }


def _switch_to_email_verification(page) -> bool:
    """Switch Huawei Cloud secondary verification or OTP login from SMS to Email."""
    load_dotenv()
    imap_user = os.environ.get("QQ_IMAP_USER", "").strip()
    email_domain = "@" + imap_user.split("@", 1)[1] if "@" in imap_user else "@qq.com"

    switched = False
    # 1. Click '其他验证方式' / '切换验证方式' / '邮箱验证' triggers
    selectors = [
        "text=切换验证方式",
        "text=其他验证方式",
        "text=使用其他验证方式",
        "text=邮箱验证",
        "text=使用邮箱验证",
        "text=邮箱验证码",
        "text=安全邮箱",
    ]
    if imap_user:
        selectors.append(f"text={imap_user}")
    selectors.append(f"text={email_domain}")

    for esel in selectors:
        try:
            el = page.locator(esel).first
            if el.count() > 0 and el.is_visible():
                el.click(timeout=3000)
                time.sleep(1.2)
                switched = True
        except Exception:
            continue

    # 2. Check native <select> dropdowns for an email option
    try:
        selects = page.locator("select:visible")
        for i in range(min(selects.count(), 4)):
            sel = selects.nth(i)
            opt_val = sel.evaluate(
                """(s) => {
                    for (const o of s.options) {
                        const t = (o.textContent || '') + ' ' + (o.value || '');
                        if (/邮箱|email|@/i.test(t)) return o.value;
                    }
                    return null;
                }"""
            )
            if opt_val is not None:
                sel.select_option(value=opt_val)
                time.sleep(1.2)
                switched = True
    except Exception:
        pass

    return switched


def _is_grow_actually_logged_in(page, wait_ms: int = 12000) -> bool:
    """Confirm Grow page is genuinely authenticated (never fooled by guest-mode redirect)."""
    if "grow.developer.huaweicloud.com" not in (page.url or ""):
        return False
    try:
        page.locator("text=登录/注册查看您的积分, text=已完成 0/1, text=已完成 1/1").first.wait_for(
            state="visible", timeout=wait_ms
        )
    except Exception:
        time.sleep(3.0)
    body_txt = _visible_body_text(page)
    if "登录/注册查看您的积分" in body_txt:
        return False
    try:
        login_a = page.locator("a.js-login")
        if login_a.count() > 0 and login_a.first.is_visible():
            return False
    except Exception:
        pass
    return ("已完成 0/1" in body_txt) or ("已完成 1/1" in body_txt)


def _find_first_visible(page, selectors: list[str], wait_timeout_ms: int = 0):
    """Return the first visible locator matching selectors in strict priority order (never CSS comma DOM order)."""
    deadline = time.time() + max(0.0, wait_timeout_ms / 1000.0)
    while True:
        for sel in selectors:
            try:
                loc = page.locator(sel)
                cnt = loc.count()
                for i in range(min(cnt, 5)):
                    cand = loc.nth(i)
                    if cand.is_visible():
                        return cand
            except Exception:
                continue
        if time.time() >= deadline:
            return None
        time.sleep(0.3)


def _log_auto_login(ctx: AccountContext, record: dict) -> None:
    log_file = ctx.logs_dir / f"auto-login-{today_bj()}.jsonl"
    record = {"at": now_bj().isoformat(), **record}
    with log_file.open("a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")


def auto_heal(ctx: AccountContext, headless: bool = False, login_mode: str = "auto") -> dict:
    """Two-stage self-healing:
    Stage 1 (free): Huawei SSO redirect refresh (never burns daily password-login budget).
    Stage 2 (guarded): Password or Email-OTP login (max 1/day, pauses after 3 consecutive bad_credentials,
                       skips MFA bind guide, switches to Email verification + QQ IMAP OTP if configured).
    """
    gate = read_json(ctx.relogin_gate_path, {"last_date": "", "today_count": 0, "consecutive_bad_cred": 0})
    today = today_bj()
    if gate.get("last_date") != today:
        gate["last_date"] = today
        gate["today_count"] = 0

    start_res = start_browser(ctx, headless=headless)
    if not start_res.get("ok"):
        res = {"ok": False, "reason": f"browser_start_failed: {start_res.get('error')}", "needs_human": False}
        _log_auto_login(ctx, res)
        return res

    from playwright.sync_api import sync_playwright

    mfa_guide_skipped = False
    attempts = 0
    last_reason = "unknown"
    succeeded = False
    auth_url = "https://auth.huaweicloud.com/authui/login?service=https%3A%2F%2Fgrow.developer.huaweicloud.com%2F&locale=zh-cn"

    try:
        # Stage 1: Free SSO redirect refresh (does NOT count toward daily password-login limit)
        sso_ok = False
        with sync_playwright() as p:
            browser = p.chromium.connect_over_cdp(ctx.cdp_url)
            context = browser.contexts[0] if browser.contexts else browser.new_context()
            page = context.pages[0] if context.pages else context.new_page()
            try:
                page.goto(auth_url, wait_until="domcontentloaded", timeout=30000)
                time.sleep(3.5)
                if _is_grow_actually_logged_in(page, wait_ms=15000):
                    sso_ok = True
            except Exception as exc:
                last_reason = f"sso_probe_error: {exc}"

        if sso_ok:
            gate["consecutive_bad_cred"] = 0
            write_json(ctx.relogin_gate_path, gate)
            pin_cookies(ctx)
            res = {"ok": True, "reason": "sso_refresh_ok", "mfa_guide_skipped": False}
            _log_auto_login(ctx, res)
            return res

        # Stage 2: Guarded password login (enforce anti-loop & anti-lockout gates)
        if gate.get("consecutive_bad_cred", 0) >= 3:
            res = {"ok": False, "reason": "paused_bad_credentials_3x", "needs_human": True}
            _log_auto_login(ctx, res)
            return res

        if gate.get("today_count", 0) >= 1:
            res = {"ok": False, "reason": "daily_relogin_limit_reached", "needs_human": True}
            _log_auto_login(ctx, res)
            return res

        username, password, cred_err = _load_credentials(ctx)
        if login_mode == "email":
            load_dotenv()
            email_addr = os.environ.get("QQ_IMAP_USER", "").strip()
            if not email_addr and username and "@" in username:
                email_addr = username
            if not email_addr or not mail_otp.is_configured():
                res = {"ok": False, "reason": "email_login_requires_qq_imap_config", "needs_human": True}
                _log_auto_login(ctx, res)
                return res
        elif cred_err or not username or not password:
            res = {"ok": False, "reason": cred_err or "cred_file_read=false", "needs_human": True}
            _log_auto_login(ctx, res)
            return res

        gate["today_count"] = int(gate.get("today_count", 0)) + 1
        write_json(ctx.relogin_gate_path, gate)

        while attempts < 2:
            attempts += 1
            with sync_playwright() as p:
                browser = p.chromium.connect_over_cdp(ctx.cdp_url)
                context = browser.contexts[0] if browser.contexts else browser.new_context()
                page = context.pages[0] if context.pages else context.new_page()

                try:
                    page.goto(auth_url, wait_until="domcontentloaded", timeout=30000)
                    time.sleep(3.5)

                    # Check if genuinely logged in; if bounced to Grow guest mode, click Grow's login button
                    if "grow.developer.huaweicloud.com" in (page.url or ""):
                        if _is_grow_actually_logged_in(page, wait_ms=12000):
                            gate["consecutive_bad_cred"] = 0
                            write_json(ctx.relogin_gate_path, gate)
                            succeeded = True
                            last_reason = "already_logged_in"
                            break
                        clicked_login = False
                        for lsel in ["a.js-login", "text=登录/注册查看您的积分", "a:has-text('登录')", "button:has-text('登录')"]:
                            try:
                                lbtn = page.locator(lsel).first
                                if lbtn.count() > 0 and lbtn.is_visible():
                                    lbtn.click(timeout=5000)
                                    time.sleep(4.0)
                                    clicked_login = True
                                    break
                            except Exception:
                                continue
                        if not clicked_login or "grow.developer.huaweicloud.com" in (page.url or ""):
                            page.goto(
                                "https://auth.huaweicloud.com/authui/login.html?service=https%3A%2F%2Fgrow.developer.huaweicloud.com%2F#/login",
                                wait_until="domcontentloaded",
                                timeout=30000,
                            )
                            time.sleep(4.0)

                    if "grow.developer.huaweicloud.com" in (page.url or ""):
                        page.goto(
                            "https://auth.huaweicloud.com/authui/login.html?service=https%3A%2F%2Fgrow.developer.huaweicloud.com%2F#/login",
                            wait_until="domcontentloaded",
                            timeout=30000,
                        )
                        try:
                            page.wait_for_load_state("networkidle", timeout=10000)
                        except Exception:
                            pass
                        time.sleep(2.5)

                    pwd_selectors = [
                        "input.hwid-input-pwd",
                        "input[ht='input_pwdlogin_pwd']",
                        "input[type='password']",
                    ]
                    pwd_inp = _find_first_visible(page, pwd_selectors)
                    if login_mode == "email":
                        # Switch to email / verification-code login tab
                        for tab_sel in ["text=邮箱登录", "text=验证码登录", "text=短信/邮箱登录", "text=邮箱验证码登录"]:
                            try:
                                tloc = page.locator(tab_sel).first
                                if tloc.count() > 0 and tloc.is_visible():
                                    tloc.click(timeout=3000)
                                    time.sleep(1.2)
                                    break
                            except Exception:
                                continue
                        _switch_to_email_verification(page)
                        email_inp = _find_first_visible(
                            page,
                            [
                                "input[placeholder*='邮箱']",
                                "input[type='email']",
                                "input[name='userAccount']",
                                "input[placeholder*='账号']",
                                "form input[type='text']:not([placeholder*='搜索']):not([name*='search']):not([id*='search'])",
                            ],
                            wait_timeout_ms=12000,
                        )
                        if email_inp is None:
                            raise RuntimeError(f"email_input_not_found url={page.url}")
                        email_inp.click(timeout=3000)
                        email_inp.fill(email_addr)
                        send_ts = time.time()
                        get_btn = page.locator("text=获取验证码, button:has-text('获取验证码')").first
                        get_btn.wait_for(state="visible", timeout=8000)
                        get_btn.click(timeout=5000)
                        code = mail_otp.fetch_huawei_otp(send_ts, timeout_sec=75)
                        if not code:
                            res = {"ok": False, "reason": "email_otp_timeout", "needs_human": True}
                            _log_auto_login(ctx, res)
                            return res
                        otp_inp = _find_first_visible(
                            page,
                            [
                                "input[placeholder*='验证码']",
                                "input[name*='code']",
                                "input[name*='authCode']",
                                "form input[type='text']:not([placeholder*='搜索']):not([name*='search']):not([id*='search'])",
                            ],
                            wait_timeout_ms=8000,
                        )
                        if otp_inp is None:
                            raise RuntimeError(f"otp_input_not_found url={page.url}")
                        otp_inp.fill(code)
                        submit = (
                            page.locator("span.hwid-text-container, button, div.btnDiv, #btn_submit")
                            .filter(has_text=re.compile(r"^\s*登录\s*$"))
                            .locator("visible=true")
                            .first
                        )
                        if submit.count() > 0:
                            submit.click(timeout=5000)
                        else:
                            otp_inp.press("Enter")
                        time.sleep(4)
                    else:
                        # Switch to password login tab if QR tab is shown
                        for tab_sel in ["text=账号密码登录", "text=密码登录", "text=华为账号登录"]:
                            try:
                                tloc = page.locator(tab_sel).first
                                if tloc.count() > 0 and tloc.is_visible():
                                    tloc.click(timeout=3000)
                                    time.sleep(1.0)
                                    break
                            except Exception:
                                continue

                        # Fill username & password (in-memory only; strict priority avoids top search box)
                        user_inp = _find_first_visible(
                            page,
                            [
                                "input[name='userAccount']",
                                "input.userAccount",
                                "input.hwid-input-userAccount",
                                "input[ht='input_pwdlogin_account']",
                                "input[placeholder*='华为账号']",
                                "input[placeholder*='手机号']",
                                "input[placeholder*='账号']",
                                "input[placeholder*='邮箱']",
                                "form input[type='text']:not([placeholder*='搜索']):not([name*='search']):not([id*='search'])",
                            ],
                            wait_timeout_ms=12000,
                        )
                        pwd_inp = _find_first_visible(page, pwd_selectors, wait_timeout_ms=8000)
                        if user_inp is None or pwd_inp is None:
                            raise RuntimeError(
                                f"login_inputs_not_found user={user_inp is not None} pwd={pwd_inp is not None} url={page.url}"
                            )
                        user_inp.click(timeout=3000)
                        user_inp.fill(username)
                        pwd_inp.click(timeout=3000)
                        pwd_inp.fill(password)
                        time.sleep(0.8)

                        submit = (
                            page.locator("span.hwid-text-container, button, div.btnDiv, #btn_submit")
                            .filter(has_text=re.compile(r"^\s*登录\s*$"))
                            .locator("visible=true")
                            .first
                        )
                        if submit.count() > 0:
                            submit.click(timeout=5000)
                        else:
                            pwd_inp.press("Enter")
                        time.sleep(4)

                    # Check MFA binding guide first (NOT a real verification wall!)
                    if _handle_mfa_bind_guide(page):
                        mfa_guide_skipped = True
                        time.sleep(3)

                    # If security verification wall appears and QQ IMAP is configured, switch to email verification & auto-complete OTP
                    text = _visible_body_text(page)
                    if (_has_visible_risk_wall(page) or (REAL_MFA_WALL_RE.search(text) and LOGIN_URL_RE.search(page.url or ""))):
                        email_otp_done = False
                        if mail_otp.is_configured():
                            _switch_to_email_verification(page)
                            send_ts = time.time()
                            get_btn = page.locator("text=获取验证码, button:has-text('获取验证码')").first
                            if get_btn.count() > 0 and get_btn.is_visible():
                                get_btn.click(timeout=5000)
                                code = mail_otp.fetch_huawei_otp(send_ts, timeout_sec=75)
                                if code:
                                    otp_inp = _find_first_visible(
                                        page,
                                        [
                                            "input[placeholder*='验证码']",
                                            "input[name*='code']",
                                            "input[name*='authCode']",
                                            "form input[type='text']:not([placeholder*='搜索']):not([name*='search']):not([id*='search'])",
                                        ],
                                        wait_timeout_ms=6000,
                                    )
                                    if otp_inp is None:
                                        raise RuntimeError(f"mfa_otp_input_not_found url={page.url}")
                                    otp_inp.fill(code)
                                    ok_btn = page.locator(
                                        "button:has-text('确定'):visible, button:has-text('验证'):visible, button:has-text('下一步'):visible, div.btnDiv:has-text('确定'):visible"
                                    ).first
                                    if ok_btn.count() > 0 and ok_btn.is_visible():
                                        ok_btn.click(timeout=5000)
                                        time.sleep(4)
                                        if _handle_mfa_bind_guide(page):
                                            mfa_guide_skipped = True
                                            time.sleep(3)
                                        email_otp_done = True

                        if not email_otp_done:
                            try:
                                if pwd_inp is not None and pwd_inp.is_visible():
                                    pwd_inp.fill("")
                            except Exception:
                                pass
                            shot = ctx.logs_dir / f"risk-wall-{today_bj()}.png"
                            page.screenshot(path=str(shot))
                            res = {
                                "ok": False,
                                "reason": "risk_wall_or_real_mfa",
                                "needs_human": True,
                                "mfa_guide_skipped": mfa_guide_skipped,
                                "screenshot": str(shot),
                            }
                            _log_auto_login(ctx, res)
                            return res

                    if BAD_CRED_RE.search(_visible_body_text(page)):
                        gate["consecutive_bad_cred"] = int(gate.get("consecutive_bad_cred", 0)) + 1
                        write_json(ctx.relogin_gate_path, gate)
                        res = {"ok": False, "reason": "bad_credentials", "needs_human": True}
                        _log_auto_login(ctx, res)
                        return res

                    # Wait for redirect back to grow.developer.huaweicloud.com & verify real login
                    deadline = time.time() + 20
                    while time.time() < deadline:
                        if "grow.developer.huaweicloud.com" in (page.url or ""):
                            if _is_grow_actually_logged_in(page, wait_ms=10000):
                                gate["consecutive_bad_cred"] = 0
                                write_json(ctx.relogin_gate_path, gate)
                                succeeded = True
                                last_reason = "email_login_ok" if login_mode == "email" else "password_login_ok"
                                break
                        if _handle_mfa_bind_guide(page):
                            mfa_guide_skipped = True
                        time.sleep(1)

                    if succeeded:
                        break
                    last_reason = f"login_timeout_url={page.url}"
                except Exception as exc:
                    shot_name = ""
                    try:
                        for p_el in page.locator("input[type='password']").all():
                            if p_el.is_visible():
                                p_el.fill("")
                    except Exception:
                        pass
                    try:
                        ts = now_bj().strftime("%Y%m%d-%H%M%S")
                        shot = ctx.logs_dir / f"heal-fail-{ts}.png"
                        page.screenshot(path=str(shot), full_page=False, timeout=5000)
                        shot_name = shot.name
                    except Exception:
                        pass
                    last_reason = f"non_risk_error: {str(exc).splitlines()[0][:140]} url={page.url} shot={shot_name}"

        if succeeded:
            pin_cookies(ctx)
            res = {"ok": True, "reason": last_reason, "mfa_guide_skipped": mfa_guide_skipped}
            _log_auto_login(ctx, res)
            return res
    finally:
        stop_browser(ctx)

    res = {"ok": False, "reason": last_reason, "needs_human": True, "mfa_guide_skipped": mfa_guide_skipped}
    _log_auto_login(ctx, res)
    return res


def interactive_login(ctx: AccountContext) -> dict:
    """Open visible Chrome for first-time QR-code login to Huawei Cloud Grow + GitCode, then pin & verify cookies."""
    cfg = load_config()
    grow_url = cfg.get("grow_url", "https://grow.developer.huaweicloud.com/")
    gitcode_url = cfg.get("gitcode_url", "https://gitcode.com/")

    start_res = start_browser(ctx, headless=False, url=grow_url)
    if not start_res.get("ok"):
        return {"ok": False, "error": start_res.get("error")}

    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        browser = p.chromium.connect_over_cdp(ctx.cdp_url)
        context = browser.contexts[0] if browser.contexts else browser.new_context()
        gc_page = context.new_page()
        gc_page.goto(gitcode_url, wait_until="domcontentloaded", timeout=30000)

    print("\n" + "=" * 60)
    print(f"[账号 {ctx.account_id}] 浏览器已打开（直连模式，端口 {ctx.cdp_port}）：")
    print(f"  1. 在标签页 1 ({grow_url}) 使用手机华为云 App 扫码登录")
    print(f"     （如遇「请选择参与账号」弹窗，请亲自选择后确认）")
    print(f"  2. 在标签页 2 ({gitcode_url}) 用华为账号登录 GitCode")
    print("  3. 确认两个站点都已登录后，回到本窗口按回车键（不要手动点右上角 X 关闭浏览器）")
    print("=" * 60)
    input("完成后按 Enter 固定 Cookie 并安全关闭浏览器...")

    pin_res = pin_cookies(ctx)
    stop_res = stop_browser(ctx)
    verify_res = verify_cookies_db(ctx)
    return {"ok": stop_res.get("ok", False) and verify_res.get("ok", False), "pin": pin_res, "stop": stop_res, "verify": verify_res}


def main() -> int:
    parser = argparse.ArgumentParser(description="Login status & self-heal controller")
    parser.add_argument("--account", default="1")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check", action="store_true")
    mode.add_argument("--auto-heal", action="store_true")
    mode.add_argument("--interactive", action="store_true")
    parser.add_argument("--headless", action="store_true", help="Run headless (default is visible --show)")
    parser.add_argument("--login-mode", choices=["auto", "password", "email"], default="auto", help="Auto-heal login mode")
    args = parser.parse_args()

    ctx = get_account_ctx(args.account)
    if args.check:
        res = check_login(ctx, headless=args.headless)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res.get("logged_in") else 2

    if args.auto_heal:
        res = auto_heal(ctx, headless=args.headless, login_mode=args.login_mode)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res.get("ok") else 2

    if args.interactive:
        res = interactive_login(ctx)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res.get("ok") else 1

    return 2


if __name__ == "__main__":
    sys.exit(main())
