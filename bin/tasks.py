"""Atomic task runner for Huawei Cloud Developer Growth Center (grow.developer.huaweicloud.com)."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import sys
import time
from pathlib import Path
from typing import Any

from account_ctx import (
    AccountContext,
    get_account_ctx,
    load_config,
    now_bj,
    read_json,
    today_bj,
    write_json,
)
from login_ctl import LOGIN_URL_RE, _handle_mfa_bind_guide, _visible_body_text

ISSUE_TEMPLATES = [
    (
        "文档补充建议：快速上手环境依赖说明",
        "您好，在按 README 体验本项目时，建议在「快速开始」章节补充本地运行所需的最小依赖版本（如 Python / Node / SDK 版本要求）以及常见初始化报错排查说明，方便新开发者更顺利跑通。感谢维护！",
    ),
    (
        "使用体验建议：补充示例输出与预期效果截图",
        "您好，阅读仓库文档后整体结构很清晰，建议在示例运行章节补充一份典型命令行输出或预期结果说明，便于开发者核对本地运行是否成功。谢谢！",
    ),
    (
        "功能与文档建议：增加参数配置项说明表",
        "您好，在查阅配置流程时发现部分配置项含义需要翻看源码才能确认，建议在文档中增加简明的配置参数说明表及默认值说明，降低初次上手门槛。感谢开源分享！",
    ),
    (
        "文档优化建议：补充依赖安装镜像源配置提示",
        "您好，国内网络环境下安装部分依赖可能较慢，建议在安装指引中补充推荐的国内镜像源配置示例，提升复现效率。感谢维护团队！",
    ),
]


def _dismiss_eco_protocol(page) -> None:
    """Handle Huawei Cloud Developer Ecosystem 2-step protocol modal (#ecoDevUserProtocol) if present."""
    for _ in range(3):
        try:
            modal = page.locator("#ecoDevUserProtocol")
            if modal.count() == 0:
                return
            # Tick checkbox if present and unchecked
            cb = modal.locator("input[type='checkbox']").first
            if cb.count() > 0:
                try:
                    if not cb.is_checked():
                        cb.click(force=True, timeout=3000)
                        time.sleep(0.5)
                except Exception:
                    pass
            btn = modal.locator("#protocol-submit-btn").first
            if btn.count() > 0:
                btn.click(timeout=5000)
                time.sleep(2.5)
            else:
                return
        except Exception:
            return


def _goto_grow(page, grow_url: str) -> bool:
    page.goto(grow_url, wait_until="domcontentloaded", timeout=35000)
    try:
        page.wait_for_load_state("networkidle", timeout=15000)
    except Exception:
        pass
    time.sleep(2.0)
    _handle_mfa_bind_guide(page)
    if LOGIN_URL_RE.search(page.url or ""):
        return False
    _dismiss_eco_protocol(page)
    try:
        page.locator(
            "text=登录/注册查看您的积分, button:has-text('去完成'), button:has-text('签到'), button:has-text('已完成'), button:has-text('已签到')"
        ).first.wait_for(state="visible", timeout=15000)
    except Exception:
        pass
    if "登录/注册查看您的积分" in _visible_body_text(page):
        return False
    return True


def _read_points_detail(page, grow_url: str) -> tuple[int, int]:
    """Open '积分明细' and parse (total_points, today_earned_sum)."""
    _goto_grow(page, grow_url)
    total_pts = 0
    today_sum = 0
    today = today_bj()

    # Click '积分明细' if visible
    for sel in ["text=积分明细", "a:has-text('积分明细')", "button:has-text('积分明细')"]:
        try:
            loc = page.locator(sel).first
            if loc.is_visible():
                loc.click(timeout=5000)
                time.sleep(3.0)
                break
        except Exception:
            continue

    text = _visible_body_text(page)
    # Match total points near '当前积分' / '我的积分' / '总积分' / '可用积分' or '<N>\n积分\n积分明细'
    m_total = re.search(r"(?:当前积分|我的积分|总积分|可用积分)[^\d]{0,12}(\d[\d,]*)", text)
    if not m_total:
        m_total = re.search(r"(\d[\d,]*)\s*\n\s*积分\s*\n\s*积分明细", text)
    if m_total:
        total_pts = int(m_total.group(1).replace(",", ""))

    # Sum all today's +N point records (YYYY-MM-DD or YYYY/MM/DD ... +N)
    today_slash = today.replace("-", "/")
    for line in text.splitlines():
        if today in line or today_slash in line:
            for m in re.finditer(r"\+\s*(\d+)", line):
                today_sum += int(m.group(1))

    return total_pts, today_sum


def _find_task_card_state(page, keywords: list[str]) -> tuple[str, Any]:
    """Locate a task card matching any keyword via JS walk from action buttons.

    Returns ('done'|'todo'|'missing', action_button_locator).
    """
    res = page.evaluate(
        """(keywords) => {
            document.querySelectorAll('[data-grow-target]').forEach(e => e.removeAttribute('data-grow-target'));
            const btns = Array.from(document.querySelectorAll('button, a')).filter(b => {
                const t = (b.innerText || '').trim();
                return /^(签到|立即签到|已签到|去完成|已完成|去体验|去浏览)$/.test(t) && b.offsetParent !== null;
            });
            for (const kw of keywords) {
                for (const b of btns) {
                    let el = b.parentElement;
                    let cardText = '';
                    for (let depth = 0; depth < 6 && el; depth++) {
                        const txt = (el.innerText || '').trim();
                        if (txt.includes(kw) && txt.length < 500) {
                            cardText = txt;
                            break;
                        }
                        el = el.parentElement;
                    }
                    if (!cardText) continue;
                    const m = cardText.match(/已完成\\s*(\\d+)\\s*\\/\\s*(\\d+)/);
                    const btnTxt = (b.innerText || '').trim();
                    if (m) {
                        const done = parseInt(m[1], 10), tot = parseInt(m[2], 10);
                        if (tot > 0 && done >= tot) return {state: 'done', btnTxt};
                        b.setAttribute('data-grow-target', '1');
                        return {state: 'todo', btnTxt};
                    }
                    if (btnTxt === '已完成' || btnTxt === '已签到') return {state: 'done', btnTxt};
                    b.setAttribute('data-grow-target', '1');
                    return {state: 'todo', btnTxt};
                }
            }
            return {state: 'missing', btnTxt: ''};
        }""",
        keywords,
    )
    st = res.get("state", "missing")
    if st == "todo":
        return "todo", page.locator("[data-grow-target='1']").first
    return st, None


def _click_card_action(card_btn) -> bool:
    try:
        card_btn.scroll_into_view_if_needed(timeout=4000)
        card_btn.click(timeout=6000)
        return True
    except Exception:
        try:
            card_btn.click(force=True, timeout=4000)
            return True
        except Exception:
            return False


def _step_checkin(page, grow_url: str) -> str:
    if not _goto_grow(page, grow_url):
        return "needs_login"
    state, card = _find_task_card_state(page, ["每日签到", "签到"])
    if state == "done":
        return "skipped_already_finished"
    if state == "todo" and card is not None:
        if _click_card_action(card):
            time.sleep(3.0)
            return "ok"
    # Direct fallback button
    for sel in ["button:has-text('每日签到')", "button:has-text('立即签到')", "text=每日签到"]:
        try:
            loc = page.locator(sel).first
            if loc.is_visible():
                loc.click(timeout=4000)
                time.sleep(3.0)
                return "ok"
        except Exception:
            continue
    return "failed"


def _tick_agreement_checkboxes(page) -> bool:
    """Safely check unchecked agreement checkboxes (handles TinyVue/Element hidden inputs, never clicks <a> links)."""
    ticked = False

    # 1. Click visible UI checkbox boxes directly (avoids clicking <a> protocol links inside labels)
    for box_sel in [
        ".tiny-checkbox__inner",
        ".tiny-checkbox__input",
        ".el-checkbox__inner",
        ".ti-checkbox",
    ]:
        try:
            boxes = page.locator(box_sel)
            for i in range(min(boxes.count(), 6)):
                box = boxes.nth(i)
                try:
                    if not box.is_visible():
                        continue
                    already = box.evaluate(
                        """(el) => {
                            const wrap = el.closest('label, .tiny-checkbox, .el-checkbox') || el.parentElement;
                            if (!wrap) return false;
                            if (wrap.classList.contains('is-checked')) return true;
                            const inp = wrap.querySelector("input[type='checkbox']");
                            return !!(inp && inp.checked);
                        }"""
                    )
                    if not already:
                        box.click(timeout=3000)
                        time.sleep(0.6)
                        ticked = True
                except Exception:
                    continue
        except Exception:
            continue

    # 2. Direct input[type='checkbox'] (including opacity:0 TinyVue .tiny-checkbox__original)
    if not ticked:
        try:
            cbs = page.locator("input.tiny-checkbox__original, input[type='checkbox']")
            for i in range(min(cbs.count(), 8)):
                cb = cbs.nth(i)
                try:
                    if cb.is_checked():
                        continue
                    if cb.is_visible():
                        cb.click(force=True, timeout=3000)
                        time.sleep(0.6)
                        ticked = True
                    else:
                        # Hidden input inside visible wrapper (e.g. TinyVue)
                        parent_vis = cb.evaluate(
                            """(el) => {
                                const w = el.closest('label, .tiny-checkbox, .el-checkbox') || el.parentElement;
                                return !!(w && w.offsetParent !== null);
                            }"""
                        )
                        if parent_vis:
                            cb.check(force=True, timeout=3000)
                            time.sleep(0.6)
                            ticked = True
                except Exception:
                    continue
        except Exception:
            pass

    # 3. Label fallback: click far-left edge (x=8, y=10) so we never hit embedded <a> declaration links
    if not ticked:
        for lbl_sel in [
            "label:has-text('我已经阅读并同意')",
            "label:has-text('我已阅读并同意')",
            "label:has-text('阅读并同意')",
            "label:has-text('同意协议')",
        ]:
            try:
                loc = page.locator(lbl_sel).first
                if loc.count() > 0 and loc.is_visible():
                    already = False
                    try:
                        inp = loc.locator("input[type='checkbox']").first
                        if inp.count() > 0 and inp.is_checked():
                            already = True
                    except Exception:
                        pass
                    if not already:
                        loc.click(position={"x": 8, "y": 10}, timeout=3000)
                        time.sleep(0.6)
                        ticked = True
                    break
            except Exception:
                continue
    return ticked


def _enter_free_trial_workspace(page) -> bool:
    """Strict ordered flow for DevSpace & Cloud Practice:
    1) Dismiss #ecoDevUserProtocol
    2) Select 免费体验版 / 体验版 / 免费试用 / 免费版 (never paid/持久化版 tiers)
    3) Tick agreement checkbox (TinyVue/Element safe, avoids clicking <a> links)
    4) Click 立即进入 / 同意并继续 / 立即体验 / 进入 / 立即开通(only when 0元/月 free text confirmed)
    5) Handle secondary AK/SK or protocol confirmation dialogs
    """
    _dismiss_eco_protocol(page)
    entered = False

    # Step 1: Select free trial tier (never select paid / 持久化版 tiers)
    for tier_sel in [
        "text=免费体验版",
        "button:has-text('免费体验版')",
        "div:has-text('免费体验版')",
        "text=免费试用",
        "text=体验版",
        "button:has-text('体验版')",
        "text=免费版",
    ]:
        try:
            loc = page.locator(tier_sel).first
            if loc.count() > 0 and loc.is_visible():
                txt = (loc.inner_text(timeout=2000) or "").strip()
                if len(txt) < 160 and not any(bad in txt for bad in ("付费", "按需", "包年", "包月", "持久化版", "核时计费")):
                    loc.click(timeout=4000)
                    time.sleep(1.5)
                    break
        except Exception:
            continue

    # Step 2: Tick agreement checkbox(es) BEFORE clicking Enter / Activate
    _tick_agreement_checkboxes(page)

    # Step 3: Click Enter / Launch button (only allow '立即开通' when free 0元/月 copy is verified)
    body_txt = _visible_body_text(page)
    free_activate_safe = (
        any(k in body_txt for k in ("0元/月", "此版本免费使用", "免费使用", "免费体验", "不消耗任何额度"))
        and not any(bad in body_txt for bad in ("立即支付", "确认付款", "待支付订单", "按需购买"))
    )
    enter_selectors = [
        "button:has-text('立即进入')",
        "button:has-text('同意并继续')",
        "button:has-text('立即体验')",
        "a:has-text('立即体验')",
        "button:has-text('进入工作台')",
        "button:has-text('进入开发环境')",
        "button:has-text('进入作业中心')",
        "button:has-text('进入')",
        "a:has-text('进入')",
        "button:has-text('确认进入')",
        "button:has-text('开始体验')",
    ]
    if free_activate_safe:
        enter_selectors.append("button:has-text('立即开通')")
    enter_selectors.append("button:has-text('确定')")

    for enter_sel in enter_selectors:
        try:
            loc = page.locator(enter_sel).first
            if loc.count() > 0 and loc.is_visible():
                disabled = loc.get_attribute("disabled")
                cls = (loc.get_attribute("class") or "").lower()
                if disabled is not None or "disabled" in cls:
                    _tick_agreement_checkboxes(page)
                    time.sleep(1.0)
                    disabled = loc.get_attribute("disabled")
                    cls = (loc.get_attribute("class") or "").lower()
                    if disabled is not None or "disabled" in cls:
                        continue
                loc.click(timeout=6000)
                time.sleep(4.0)
                entered = True
                break
        except Exception:
            continue

    # Step 4: Handle secondary AK/SK authorization / protocol modal if it pops up after entering
    _dismiss_eco_protocol(page)
    _tick_agreement_checkboxes(page)
    for ak_sel in [
        "button:has-text('同意并授权')",
        "button:has-text('同意并继续')",
        "button:has-text('同意')",
        "button:has-text('授权')",
        "button:has-text('我知道了')",
        "button:has-text('确定')",
    ]:
        try:
            loc = page.locator(ak_sel).first
            if loc.count() > 0 and loc.is_visible():
                loc.click(timeout=4000)
                time.sleep(2.5)
                entered = True
        except Exception:
            continue

    return entered


def _step_devspace(context, page, grow_url: str) -> str:
    if not _goto_grow(page, grow_url):
        return "needs_login"
    state, _ = _find_task_card_state(page, ["AI DevSpace", "DevSpace", "体验 AI"])
    if state == "done":
        return "skipped_already_finished"

    work_page = context.new_page()
    try:
        work_page.goto("https://devstation.developer.huaweicloud.com/aidevspace", wait_until="domcontentloaded", timeout=35000)
        try:
            work_page.wait_for_load_state("networkidle", timeout=15000)
        except Exception:
            pass
        time.sleep(3.0)
        if LOGIN_URL_RE.search(work_page.url or ""):
            return "needs_login"

        before_pages = len(context.pages)
        _enter_free_trial_workspace(work_page)
        active = context.pages[-1] if len(context.pages) > before_pages else work_page
        if active != work_page:
            time.sleep(3.0)
            _enter_free_trial_workspace(active)
        if LOGIN_URL_RE.search(active.url or ""):
            return "needs_login"

        # Stay > 60s in DevSpace workspace
        time.sleep(65.0)
        if active != work_page:
            try:
                active.close()
            except Exception:
                pass
        return "ok"
    except Exception:
        return "failed"
    finally:
        try:
            work_page.close()
        except Exception:
            pass


def _discover_harmony_cases(page, max_pages: int = 4) -> list[str]:
    cfg = load_config()
    cases_url = cfg.get("harmony_cases_url", "https://harmonybp.developer.huaweicloud.com/cases")
    page.goto(cases_url, wait_until="domcontentloaded", timeout=35000)
    try:
        page.wait_for_load_state("networkidle", timeout=15000)
    except Exception:
        pass
    time.sleep(3.0)

    collected: list[str] = []

    def _harvest() -> int:
        added = 0
        try:
            urls = page.evaluate(
                r"""() => Array.from(document.querySelectorAll('a[href]'))
                    .map(a => a.href)
                    .filter(h => /harmonybp\.developer\.huaweicloud\.com\/cases\/[^#?]+/.test(h))"""
            )
            for u in urls:
                if u not in collected:
                    collected.append(u)
                    added += 1
        except Exception:
            pass
        return added

    _harvest()
    for _ in range(max_pages - 1):
        # Scroll to bottom first to trigger lazy-load / reveal pagination controls
        try:
            page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
            time.sleep(1.5)
        except Exception:
            pass
        if _harvest() > 0:
            continue

        clicked_next = False
        for nxt_sel in [
            "button:has-text('加载更多'):not([disabled])",
            "a:has-text('加载更多')",
            "button:has-text('下一页'):not([disabled])",
            "a:has-text('下一页')",
            ".btn-next:not([disabled]):not(.is-disabled)",
            ".ti-pagination-next:not(.disabled)",
            "[aria-label='Next']:not([disabled])",
            "li.ant-pagination-next:not(.ant-pagination-disabled) button",
        ]:
            try:
                loc = page.locator(nxt_sel).locator("visible=true").first
                if loc.count() > 0:
                    loc.scroll_into_view_if_needed(timeout=3000)
                    loc.click(timeout=4000)
                    try:
                        page.wait_for_load_state("networkidle", timeout=10000)
                    except Exception:
                        pass
                    time.sleep(2.5)
                    clicked_next = True
                    break
            except Exception:
                continue
        if not clicked_next:
            break
        if _harvest() == 0:
            break

    return collected


def _step_harmony_browse(context, page, grow_url: str) -> str:
    if not _goto_grow(page, grow_url):
        return "needs_login"
    state, _ = _find_task_card_state(page, ["每日浏览一个鸿蒙案例", "浏览一个鸿蒙案例", "鸿蒙案例"])
    if state == "done":
        return "skipped_already_finished"

    work_page = context.new_page()
    try:
        cases = _discover_harmony_cases(work_page)
        if not cases:
            return "failed"
        work_page.goto(cases[0], wait_until="domcontentloaded", timeout=30000)
        time.sleep(2.0)
        if LOGIN_URL_RE.search(work_page.url or ""):
            return "needs_login"
        time.sleep(33.0)
        return "ok"
    except Exception:
        return "failed"
    finally:
        try:
            work_page.close()
        except Exception:
            pass


def _is_gitcode_login_wall(page) -> bool:
    """Detect AtomGit / GitCode login redirect or QR/modal login overlay (zh-CN & en-US)."""
    cur_url = (page.url or "").lower()
    if any(k in cur_url for k in ("/login", "/sign_in", "passport.", "oauth", "auth.atomgit", "auth.gitcode")):
        return True
    try:
        hit = page.evaluate(
            """() => {
                const re = /(扫码登录|微信扫码|华为账号登录|登录\\s*AtomGit|登录\\s*GitCode|密码登录|验证码登录|Sign\\s*in|Log\\s*in|Scan\\s*(QR|to\\s*log\\s*in|with)|AtomGit\\s*Account|Welcome\\s*back)/i;
                const dialogs = Array.from(document.querySelectorAll(
                    "[role='dialog'], .el-dialog, .devui-modal, .ant-modal, [class*='login-modal'], [class*='auth-modal'], [class*='login-dialog'], [class*='LoginModal'], [class*='qrcode']"
                ));
                for (const d of dialogs) {
                    const style = window.getComputedStyle(d);
                    if (style.display === 'none' || style.visibility === 'hidden' || d.offsetParent === null) continue;
                    const txt = (d.innerText || '').trim();
                    if (txt && re.test(txt)) return true;
                }
                const bodyTxt = (document.body && document.body.innerText) ? document.body.innerText : '';
                if (/(扫码登录|微信扫码登录|Scan\\s*QR\\s*code|Scan\\s*to\\s*sign\\s*in)/i.test(bodyTxt)) return true;
                if ((bodyTxt.includes('登录') && bodyTxt.includes('注册') && !bodyTxt.includes('Star') && !bodyTxt.includes('Issue'))
                    || (/Sign\\s*in/i.test(bodyTxt) && /Sign\\s*up/i.test(bodyTxt) && !bodyTxt.includes('Star') && !bodyTxt.includes('Issue'))) {
                    return true;
                }
                return false;
            }"""
        )
        return bool(hit)
    except Exception:
        return False


def _gitcode_star_repo(context, repo_url: str) -> str:
    """Open a GitCode repo and click Star ONLY if not already starred (never unstar!)."""
    gc = context.new_page()
    try:
        gc.goto(repo_url, wait_until="domcontentloaded", timeout=30000)
        try:
            gc.wait_for_load_state("networkidle", timeout=15000)
        except Exception:
            pass
        time.sleep(2.5)
        if _is_gitcode_login_wall(gc):
            return "needs_login"

        # Dismiss AtomGit onboarding spotlight guide (.spotlight-guide) if present
        for _ in range(3):
            guide = gc.locator(".spotlight-guide")
            if guide.count() == 0:
                break
            clicked_guide = False
            for gsel in [
                ".spotlight-guide button:has-text('跳过')",
                ".spotlight-guide button:has-text('我知道了')",
                ".spotlight-guide button:has-text('关闭')",
                ".spotlight-guide button:has-text('完成')",
                ".spotlight-guide .close",
                ".spotlight-guide button",
            ]:
                try:
                    gb = gc.locator(gsel).first
                    if gb.count() > 0 and gb.is_visible():
                        gb.click(timeout=2000)
                        time.sleep(0.8)
                        clicked_guide = True
                        break
                except Exception:
                    continue
            if not clicked_guide:
                try:
                    gc.keyboard.press("Escape")
                    time.sleep(0.8)
                except Exception:
                    pass
                break

        # AtomGit / GitCode Star button (note: index 0 is mobile hidden, use :visible!)
        star_group = gc.locator(".repo-action-group--star .status-btn >> visible=true").first
        try:
            star_group.wait_for(state="visible", timeout=12000)
            cls = (star_group.get_attribute("class") or "").lower()
            label = (star_group.inner_text(timeout=2000) or "").strip()
            is_starred = "active" in cls or "starred" in cls or "已" in label or "取消" in label
            if not is_starred:
                svg_use = star_group.locator("use").first
                if svg_use.count() > 0:
                    href = (svg_use.get_attribute("href") or svg_use.get_attribute("xlink:href") or "").lower()
                    if "filled" in href or "active" in href:
                        is_starred = True
            if is_starred:
                return "already_starred"
            star_group.click(timeout=5000)
            time.sleep(3.5)
            return "ok"
        except Exception:
            pass

        for starred_sel in [
            "button:has-text('已 Star')",
            "button:has-text('已Star')",
            "button:has-text('Starred')",
            "button:has-text('取消 Star')",
            "span:has-text('已Star')",
            "span:has-text('已 Star')",
            ".starred",
        ]:
            try:
                loc = gc.locator(starred_sel).first
                if loc.is_visible():
                    return "already_starred"
            except Exception:
                continue

        for star_sel in [
            "button:has-text('Star')",
            "a:has-text('Star')",
            "div[role='button']:has-text('Star')",
            "span.status-btn__text:has-text('Star')",
            "[data-testid='star-button']",
        ]:
            try:
                loc = gc.locator(star_sel).first
                if loc.is_visible():
                    label = (loc.inner_text(timeout=2000) or "").strip()
                    if "已" in label or "Starred" in label or "取消" in label:
                        return "already_starred"
                    loc.click(timeout=5000)
                    time.sleep(3.0)
                    return "ok"
            except Exception:
                continue
        return "failed"
    finally:
        try:
            gc.close()
        except Exception:
            pass


def _discover_gitcode_links(page) -> list[str]:
    try:
        hrefs = page.evaluate(
            """() => Array.from(document.querySelectorAll('a[href]'))
                .map(a => a.href)
                .filter(h => /gitcode\\.(com|net)\\/[^\\/]+\\/[^\\/#?]+/i.test(h))"""
        )
        seen: list[str] = []
        for h in hrefs:
            m = re.match(r"^(https?://gitcode\.(?:com|net)/[^/]+/[^/#?]+)", h, re.I)
            if not m:
                continue
            clean = re.sub(r"\.git$", "", m.group(1).rstrip("/"))
            if clean not in seen:
                seen.append(clean)
        return seen
    except Exception:
        return []


def _step_harmony_star(ctx: AccountContext, context, page, grow_url: str) -> tuple[str, list[str]]:
    ledger = read_json(ctx.star_ledger_path, {"harmony": [], "agent": []})
    starred_set = set(ledger.get("harmony", []))

    if not _goto_grow(page, grow_url):
        return "needs_login", ledger.get("harmony", [])[-5:]
    state, _ = _find_task_card_state(page, ["Star一个鸿蒙案例代码仓", "Star 一个鸿蒙案例代码仓", "鸿蒙案例代码仓"])
    if state == "done":
        return "skipped_already_finished", ledger.get("harmony", [])[-5:]

    work_page = context.new_page()
    candidates: list[str] = []
    try:
        cases = _discover_harmony_cases(work_page)
        for case_url in cases[:48]:
            try:
                work_page.goto(case_url, wait_until="domcontentloaded", timeout=25000)
                time.sleep(2.5)
                for link in _discover_gitcode_links(work_page):
                    if link not in candidates:
                        candidates.append(link)
                if any(c not in starred_set for c in candidates):
                    break
            except Exception:
                continue

        status = "failed"
        tried = 0
        for repo in candidates:
            if repo in starred_set:
                continue
            tried += 1
            if tried > 4:
                break
            res = _gitcode_star_repo(context, repo)
            if res == "ok":
                ledger.setdefault("harmony", []).append(repo)
                write_json(ctx.star_ledger_path, ledger)
                status = "ok"
                break
            if res == "already_starred":
                ledger.setdefault("harmony", []).append(repo)
                write_json(ctx.star_ledger_path, ledger)
                starred_set.add(repo)
                continue
            if res == "needs_login":
                status = "needs_login"
                break
    finally:
        try:
            work_page.close()
        except Exception:
            pass
    recent = [u.split("/")[-1] for u in ledger.get("harmony", [])[-5:]]
    return status, recent


def _step_agent_star(ctx: AccountContext, context, page, grow_url: str, agent_url: str) -> str:
    ledger = read_json(ctx.star_ledger_path, {"harmony": [], "agent": []})
    starred_set = set(ledger.get("agent", []))

    if not _goto_grow(page, grow_url):
        return "needs_login"
    state, card = _find_task_card_state(page, ["每周Star一个Agent开发实践中心代码仓", "Star 一个 Agent 实践中心代码仓", "Agent开发实践中心代码仓"])
    if state == "done":
        return "skipped_already_finished"

    work_page = context.new_page()
    try:
        work_page.goto(agent_url, wait_until="domcontentloaded", timeout=30000)
        time.sleep(4.0)
        candidates = _discover_gitcode_links(work_page)
        tried = 0
        for repo in candidates:
            if repo in starred_set:
                continue
            tried += 1
            if tried > 4:
                break
            res = _gitcode_star_repo(context, repo)
            if res == "ok":
                ledger.setdefault("agent", []).append(repo)
                write_json(ctx.star_ledger_path, ledger)
                return "ok"
            if res == "already_starred":
                ledger.setdefault("agent", []).append(repo)
                write_json(ctx.star_ledger_path, ledger)
                starred_set.add(repo)
                continue
            if res == "needs_login":
                return "needs_login"
        return "failed"
    finally:
        try:
            work_page.close()
        except Exception:
            pass


def _dismiss_atomgit_guide(gc) -> None:
    """Dismiss AtomGit onboarding spotlight guide (.spotlight-guide) if present."""
    for _ in range(3):
        guide = gc.locator(".spotlight-guide")
        if guide.count() == 0:
            break
        clicked_guide = False
        for gsel in [
            ".spotlight-guide button:has-text('跳过')",
            ".spotlight-guide button:has-text('我知道了')",
            ".spotlight-guide button:has-text('关闭')",
            ".spotlight-guide button:has-text('完成')",
            ".spotlight-guide .close",
            ".spotlight-guide button",
        ]:
            try:
                gb = gc.locator(gsel).first
                if gb.count() > 0 and gb.is_visible():
                    gb.click(timeout=2000)
                    time.sleep(0.8)
                    clicked_guide = True
                    break
            except Exception:
                continue
        if not clicked_guide:
            try:
                gc.keyboard.press("Escape")
                time.sleep(0.8)
            except Exception:
                pass
            break


def _save_failure_shot(ctx: AccountContext, page, step_tag: str) -> str:
    """Save diagnostic screenshot on step failure (no credentials on task pages)."""
    try:
        ts = now_bj().strftime("%Y%m%d-%H%M%S")
        shot = ctx.logs_dir / f"fail-{step_tag}-{ts}.png"
        page.screenshot(path=str(shot), full_page=False, timeout=5000)
        return shot.name
    except Exception:
        return ""


def _step_agent_issue(
    ctx: AccountContext,
    context,
    page,
    grow_url: str,
    agent_url: str,
    diag: dict[str, str] | None = None,
) -> str:
    if not _goto_grow(page, grow_url):
        return "needs_login"
    state, _ = _find_task_card_state(page, ["每周给Agent开发实践中心代码仓提 Issue", "提 Issue", "提交 Issue", "代码仓提 Issue"])
    if state == "done":
        return "skipped_already_finished"

    issue_ledger = read_json(ctx.issue_ledger_path, {"submitted": []})
    used_titles = {item.get("title") for item in issue_ledger.get("submitted", [])}
    template = next((t for t in ISSUE_TEMPLATES if t[0] not in used_titles), None)
    if template is None:
        idx = len(issue_ledger.get("submitted", []))
        base_t, base_b = ISSUE_TEMPLATES[idx % len(ISSUE_TEMPLATES)]
        template = (f"{base_t}（{today_bj()}）", base_b)

    work_page = context.new_page()
    errors: list[str] = []
    try:
        work_page.goto(agent_url, wait_until="domcontentloaded", timeout=30000)
        try:
            work_page.wait_for_load_state("networkidle", timeout=15000)
        except Exception:
            pass
        time.sleep(3.5)
        candidates = _discover_gitcode_links(work_page)
        if not candidates:
            shot = _save_failure_shot(ctx, work_page, "agent_issue")
            if diag is not None:
                diag["Agent代码仓提Issue"] = f"no_gitcode_candidates url={work_page.url} shot={shot}"
            return "failed"

        for repo in candidates[:6]:
            repo_short = repo.rstrip("/").split("/")[-1]
            try:
                new_issue_url = f"{repo}/issues/new"
                work_page.goto(new_issue_url, wait_until="domcontentloaded", timeout=25000)
                try:
                    work_page.wait_for_load_state("networkidle", timeout=12000)
                except Exception:
                    pass
                time.sleep(3.5)
                _dismiss_atomgit_guide(work_page)
                cur_url = work_page.url or ""
                text = _visible_body_text(work_page)
                if _is_gitcode_login_wall(work_page):
                    shot = _save_failure_shot(ctx, work_page, "agent_issue_login_wall")
                    if diag is not None:
                        diag["Agent代码仓提Issue"] = f"gitcode_login_wall repo={repo_short} url={cur_url} shot={shot}"
                    return "needs_login"
                if any(k in text for k in ("404", "页面不存在", "已关闭 Issue", "Issue 功能已关闭")):
                    errors.append(f"{repo_short}:closed_or_404")
                    continue

                # Handle GitCode / AtomGit template chooser (/issues/create/choose or '使用该模板')
                is_chooser = "/choose" in cur_url or any(
                    k in text for k in ("使用该模板", "使用模板", "空白issue模板", "请使用以下 Issue 模板")
                )
                if is_chooser:
                    picked = False
                    for tsel in [
                        "button:has-text('使用该模板')",
                        "a:has-text('使用该模板')",
                        "button:has-text('使用模板')",
                        "a:has-text('使用模板')",
                        "button:has-text('创建空白')",
                        "a:has-text('空白')",
                        "a[href*='template=']",
                        "button:has-text('开始')",
                    ]:
                        try:
                            # Prefer feature-suggestion / second template when multiple exist, else first visible
                            locs = work_page.locator(tsel)
                            cnt = locs.count()
                            if cnt > 0:
                                target_btn = locs.nth(1) if cnt > 1 else locs.first
                                if not target_btn.is_visible():
                                    target_btn = locs.first
                                if target_btn.is_visible():
                                    target_btn.click(timeout=5000)
                                    try:
                                        work_page.wait_for_load_state("networkidle", timeout=12000)
                                    except Exception:
                                        pass
                                    time.sleep(3.5)
                                    picked = True
                                    break
                        except Exception:
                            continue
                    if not picked:
                        errors.append(f"{repo_short}:template_btn_not_found")
                        continue
                    _dismiss_atomgit_guide(work_page)
                    if _is_gitcode_login_wall(work_page):
                        shot = _save_failure_shot(ctx, work_page, "agent_issue_login_wall")
                        if diag is not None:
                            diag["Agent代码仓提Issue"] = f"gitcode_login_wall_after_template repo={repo_short} url={work_page.url} shot={shot}"
                        return "needs_login"

                title_inp = work_page.locator(
                    "input[placeholder*='Issue 标题'], input[placeholder*='标题'], input[name='title'], input[placeholder*='Title']"
                ).first
                title_inp.wait_for(state="visible", timeout=12000)
                # Wait for AtomGit SSR hydration & lazy Markdown editor to replace skeleton fallback
                try:
                    work_page.locator(".markdown-editor-fallback").wait_for(state="hidden", timeout=12000)
                except Exception:
                    time.sleep(3.0)
                time.sleep(1.0)
                title_inp.click(timeout=5000)
                title_inp.fill(template[0])

                # Fill all visible empty Markdown editors (supports YAML issue templates with multiple required fields)
                eds = work_page.locator(".cm-content:visible, textarea:visible, [contenteditable='true']:visible, .ProseMirror:visible")
                try:
                    eds.first.wait_for(state="visible", timeout=10000)
                    ed_count = min(eds.count(), 6)
                    for idx_ed in range(ed_count):
                        ed = eds.nth(idx_ed)
                        try:
                            if not ed.is_visible():
                                continue
                            cur_txt = (ed.inner_text(timeout=2000) or "").strip()
                            if len(cur_txt) >= 3:
                                continue
                            ed.click(timeout=3000)
                            tag = ed.evaluate("e => e.tagName")
                            fill_text = template[1] if idx_ed == 0 else "按上述建议补充完善即可，暂无额外补充。"
                            if tag == "TEXTAREA":
                                ed.fill(fill_text)
                            else:
                                work_page.keyboard.insert_text(fill_text)
                            time.sleep(0.3)
                        except Exception:
                            continue
                except Exception:
                    pass

                # Click the form submit button by strict priority (never match top-nav '+' menu)
                submit_btn = None
                for btn_pat in [
                    re.compile(r"^\s*(新建|提交|创建)\s*Issue\s*$", re.I),
                    re.compile(r"^\s*提交\s*$"),
                    re.compile(r"^\s*创建\s*$"),
                ]:
                    cand = work_page.locator("button:not([disabled])").filter(has_text=btn_pat).locator("visible=true")
                    if cand.count() > 0:
                        submit_btn = cand.last
                        break
                if submit_btn is None:
                    errors.append(f"{repo_short}:submit_btn_not_found")
                    continue
                submit_btn.scroll_into_view_if_needed(timeout=4000)
                submit_btn.click(timeout=5000)

                # Wait up to 15s for async submit + navigation to /issues/<id>
                after_url = work_page.url or ""
                submitted_ok = False
                for _ in range(15):
                    time.sleep(1.0)
                    after_url = work_page.url or ""
                    if re.search(r"/issues/\d+", after_url) or not re.search(r"/issues/(new|create)\b", after_url):
                        submitted_ok = True
                        break
                if not submitted_ok:
                    errors.append(f"{repo_short}:stayed_on_form({after_url})")
                    continue

                issue_ledger.setdefault("submitted", []).append({
                    "date": today_bj(),
                    "repo": repo,
                    "title": template[0],
                    "url": after_url,
                })
                write_json(ctx.issue_ledger_path, issue_ledger)
                if diag is not None:
                    diag["Agent代码仓提Issue"] = f"ok repo={repo_short} url={after_url}"
                return "ok"
            except Exception as exc:
                errors.append(f"{repo_short}:{type(exc).__name__}:{str(exc).splitlines()[0][:60]}")
                continue

        shot = _save_failure_shot(ctx, work_page, "agent_issue")
        if diag is not None:
            diag["Agent代码仓提Issue"] = f"tried={len(errors)} [{'; '.join(errors[:3])}] shot={shot}"
        return "failed"
    except Exception as exc:
        shot = _save_failure_shot(ctx, work_page, "agent_issue")
        if diag is not None:
            diag["Agent代码仓提Issue"] = f"exc={type(exc).__name__}:{str(exc)[:80]} shot={shot}"
        return "failed"
    finally:
        try:
            work_page.close()
        except Exception:
            pass


def _step_weekly_cloud_practice(
    ctx: AccountContext,
    context,
    page,
    grow_url: str,
    diag: dict[str, str] | None = None,
) -> str:
    if not _goto_grow(page, grow_url):
        return "needs_login"
    state, _ = _find_task_card_state(page, ["每周实践一次鸿蒙案例", "实践一次鸿蒙案例"])
    if state == "done":
        return "skipped_already_finished"

    ledger = read_json(ctx.practice_ledger_path, {"records": []})
    cutoff = (now_bj() - dt.timedelta(days=30)).strftime("%Y-%m-%d")
    recent_urls = {r["url"] for r in ledger.get("records", []) if r.get("date", "") >= cutoff}

    work_page = context.new_page()
    active = work_page
    chosen_url = ""
    skipped_recent = 0
    skipped_paid = 0
    skipped_nobtn = 0
    try:
        cases = _discover_harmony_cases(work_page)
        if not cases:
            shot = _save_failure_shot(ctx, work_page, "cloud_practice")
            if diag is not None:
                diag["每周鸿蒙云端实践"] = f"no_cases_discovered url={work_page.url} shot={shot}"
            return "failed"

        cloud_btn = None
        cloud_btn_sel = (
            "button.cp-btn--primary:has-text('云端实践'), "
            "button:has-text('云端实践'), "
            "a:has-text('云端实践'), "
            "button:has-text('在线实践'), "
            "button:has-text('立即实践')"
        )
        for case_url in cases[:48]:
            if case_url in recent_urls:
                skipped_recent += 1
                continue
            work_page.goto(case_url, wait_until="domcontentloaded", timeout=30000)
            try:
                work_page.wait_for_load_state("networkidle", timeout=10000)
            except Exception:
                pass
            time.sleep(2.5)
            if LOGIN_URL_RE.search(work_page.url or ""):
                return "needs_login"
            body_text = _visible_body_text(work_page)
            # Zero-spend guard: NEVER select a case requiring paid cloud resources
            if any(k in body_text for k in ("需要付费", "付费开通", "费用预估", "按需购买")):
                skipped_paid += 1
                continue
            cand = work_page.locator(cloud_btn_sel).locator("visible=true").first
            if cand.count() == 0:
                skipped_nobtn += 1
                continue
            chosen_url = case_url
            cloud_btn = cand
            break

        if not chosen_url or cloud_btn is None:
            shot = _save_failure_shot(ctx, work_page, "cloud_practice")
            if diag is not None:
                diag["每周鸿蒙云端实践"] = (
                    f"no_eligible_case total={len(cases)} recent={skipped_recent} "
                    f"paid={skipped_paid} nobtn={skipped_nobtn} shot={shot}"
                )
            return "failed"

        before_pages = len(context.pages)
        cloud_btn.scroll_into_view_if_needed(timeout=4000)
        cloud_btn.click(timeout=5000)
        time.sleep(5.0)
        active = context.pages[-1] if len(context.pages) > before_pages else work_page
        try:
            active.wait_for_load_state("networkidle", timeout=15000)
        except Exception:
            pass

        if LOGIN_URL_RE.search(active.url or ""):
            return "needs_login"

        # Ordered free-trial flow:
        # 1) version-select (体验版 -> 立即进入)
        # 2) DevSpace first-open free modal (0元/月 -> TinyVue checkbox -> 立即开通)
        # 3) secondary AK/SK / protocol confirmation
        for _round in range(3):
            before_enter_pages = len(context.pages)
            _enter_free_trial_workspace(active)
            # Pick newest non-declaration tab if a new tab opened
            if len(context.pages) > before_enter_pages:
                for cand_pg in reversed(context.pages):
                    cand_u = (cand_pg.url or "").lower()
                    if "/declaration/" in cand_u:
                        try:
                            cand_pg.close()
                        except Exception:
                            pass
                        continue
                    active = cand_pg
                    break
            try:
                active.wait_for_load_state("networkidle", timeout=15000)
            except Exception:
                pass
            time.sleep(4.0)
            cur_u = (active.url or "").lower()
            cur_t = _visible_body_text(active)
            still_gate = (
                "/version-select" in cur_u
                or "请选择要进入的版本" in cur_t
                or (active.locator("button:has-text('立即开通')").locator("visible=true").count() > 0)
            )
            if not still_gate:
                break

        if LOGIN_URL_RE.search(active.url or ""):
            return "needs_login"

        # Verify zero-spend guard didn't land on a billing/checkout page
        active_text = _visible_body_text(active)
        if any(k in active_text for k in ("立即支付", "确认付款", "待支付订单")):
            shot = _save_failure_shot(ctx, active, "cloud_practice")
            if diag is not None:
                diag["每周鸿蒙云端实践"] = f"billing_guard_triggered url={active.url} shot={shot}"
            return "failed"

        # Exclude version-select / declaration / still-open activation modal from workspace detection
        active_url = active.url or ""
        active_url_l = active_url.lower()
        blocked_on_gate = (
            "/version-select" in active_url_l
            or "/declaration/" in active_url_l
            or "请选择要进入的版本" in active_text
            or (active.locator("button:has-text('立即开通')").locator("visible=true").count() > 0)
        )
        in_workspace = (not blocked_on_gate) and (
            any(k in active_url_l for k in ("devstation", "cloudide", "codearts", "workspace"))
            or any(k in active_text for k in ("作业中心", "创建项目", "开始实践", "开发环境", "编译", "构建", "工作台"))
        )
        if in_workspace:
            case_id = chosen_url.rsplit("/", 1)[-1]
            # Wait up to 45s for workspace.developer.huaweicloud.com iframe to mount
            wf = None
            wf_deadline = time.time() + 45.0
            while time.time() < wf_deadline:
                wf = next(
                    (f for f in active.frames if "workspace.developer.huaweicloud.com" in (f.url or "").lower()),
                    None,
                )
                if wf is not None:
                    break
                cur_txt = _visible_body_text(active)
                if "执行初始化步骤失败" in cur_txt or "环境未创建成功" in cur_txt:
                    shot = _save_failure_shot(ctx, active, "cloud_practice")
                    if diag is not None:
                        diag["每周鸿蒙云端实践"] = f"workspace_init_failed case={case_id} shot={shot}"
                    return "failed"
                time.sleep(2.0)

            clicked_create = False
            project_confirmed = False
            if wf is not None:
                # Poll up to 25s for the auto-opened '新建项目' modal's '创建' button
                create_deadline = time.time() + 25.0
                nudged_panel = False
                while time.time() < create_deadline:
                    try:
                        cbtn = (
                            wf.locator("button.btn-primary, button")
                            .filter(has_text=re.compile(r"^\s*创建\s*$"))
                            .locator("visible=true")
                            .last
                        )
                        if cbtn.count() > 0:
                            disabled = cbtn.get_attribute("disabled")
                            if disabled is None:
                                cbtn.click(timeout=6000)
                                clicked_create = True
                                break
                    except Exception:
                        pass
                    # If modal didn't auto-open after 10s, nudge 鸿蒙开发实践中心 / 新建项目 once
                    if not nudged_panel and (create_deadline - time.time()) < 15.0:
                        nudged_panel = True
                        for nudge_sel in ["text=鸿蒙开发实践中心", "button:has-text('新建项目')"]:
                            try:
                                nloc = wf.locator(nudge_sel).locator("visible=true").first
                                if nloc.count() > 0:
                                    nloc.click(timeout=4000)
                                    time.sleep(3.0)
                                    break
                            except Exception:
                                continue
                    time.sleep(2.0)

                if clicked_create:
                    # Wait up to 35s for project creation & git clone confirmation (活跃 / CodeArts CLI / 已连接 / 当前项目)
                    confirm_deadline = time.time() + 35.0
                    while time.time() < confirm_deadline:
                        try:
                            frames_to_check = [
                                f for f in active.frames
                                if "workspace.developer.huaweicloud.com" in (f.url or "").lower()
                            ]
                            combined = ""
                            for fr in frames_to_check:
                                try:
                                    combined += "\n" + (fr.evaluate("() => (document.body && document.body.innerText) || ''") or "")
                                except Exception:
                                    continue
                            if any(k in combined for k in ("进入开发环境", "CodeArts CLI", "已连接", "当前项目", "活跃")):
                                project_confirmed = True
                                break
                        except Exception:
                            pass
                        time.sleep(3.0)

                if clicked_create and project_confirmed:
                    ledger.setdefault("records", []).append({"date": today_bj(), "url": chosen_url})
                    write_json(ctx.practice_ledger_path, ledger)
                    if diag is not None:
                        diag["每周鸿蒙云端实践"] = f"ok case={case_id} created=true confirmed=true"
                    if active != work_page:
                        try:
                            active.close()
                        except Exception:
                            pass
                    return "ok"

                shot = _save_failure_shot(ctx, active, "cloud_practice")
                if diag is not None:
                    diag["每周鸿蒙云端实践"] = (
                        f"project_create_incomplete case={case_id} clicked_create={clicked_create} "
                        f"confirmed={project_confirmed} shot={shot}"
                    )
                return "failed"

            # Non-DevSpace fallback (legacy CloudIDE / 作业中心 without workspace iframe)
            shot = _save_failure_shot(ctx, active, "cloud_practice")
            if diag is not None:
                diag["每周鸿蒙云端实践"] = f"workspace_iframe_missing case={case_id} url={active_url[:100]} shot={shot}"
            return "failed"

        shot = _save_failure_shot(ctx, active, "cloud_practice")
        if diag is not None:
            diag["每周鸿蒙云端实践"] = f"not_in_workspace case={chosen_url.rsplit('/', 1)[-1]} url={active_url[:100]} shot={shot}"
        return "failed"
    except Exception as exc:
        shot = _save_failure_shot(ctx, active, "cloud_practice")
        if diag is not None:
            diag["每周鸿蒙云端实践"] = (
                f"exc={type(exc).__name__}:{str(exc).splitlines()[0][:80]} "
                f"url={(active.url or '')[:80]} shot={shot}"
            )
        return "failed"
    finally:
        if active != work_page:
            try:
                active.close()
            except Exception:
                pass
        try:
            work_page.close()
        except Exception:
            pass


def _with_retry(fn, max_attempts: int = 2):
    last = "failed"
    for _ in range(max_attempts):
        last = fn()
        if last in ("ok", "skipped_already_finished", "needs_login"):
            return last
        time.sleep(2.0)
    return last


def run_all_tasks(ctx: AccountContext) -> dict:
    cfg = load_config()
    grow_url = cfg.get("grow_url", "https://grow.developer.huaweicloud.com/")
    agent_url = cfg.get("agent_tasks_url", "https://hands-on-agent.developer.huaweicloud.com/#tasks")
    enable_issue = bool(cfg.get("enable_weekly_issue", True))
    enable_practice = bool(cfg.get("enable_weekly_cloud_practice", True))

    from playwright.sync_api import sync_playwright

    steps: dict[str, str] = {}
    step_details: dict[str, str] = {}
    points_before = 0
    points_after = 0
    today_delta = 0
    starred_recent: list[str] = []
    abort_reason: str | None = None
    needs_human = False

    def _checkpoint() -> dict:
        snap = {
            "account": ctx.account_id,
            "date": today_bj(),
            "at": now_bj().isoformat(),
            "points_before": points_before,
            "points_after": points_after,
            "delta": today_delta,
            "steps": dict(steps),
            "step_details": dict(step_details),
            "starred_harmony_recent": list(starred_recent),
            "abort": abort_reason,
            "needs_human": needs_human,
        }
        write_json(ctx.state_dir / "last-run.json", snap)
        return snap

    with sync_playwright() as p:
        browser = p.chromium.connect_over_cdp(ctx.cdp_url)
        context = browser.contexts[0] if browser.contexts else browser.new_context()
        page = context.pages[0] if context.pages else context.new_page()

        if not _goto_grow(page, grow_url):
            abort_reason = "not_logged_in"
            needs_human = True
        else:
            points_before, _ = _read_points_detail(page, grow_url)
            _checkpoint()

            steps["每日签到"] = _with_retry(lambda: _step_checkin(page, grow_url))
            _checkpoint()
            if steps["每日签到"] == "needs_login":
                abort_reason = "login_expired_at_checkin"
                needs_human = True
            else:
                steps["体验AI_DevSpace"] = _with_retry(lambda: _step_devspace(context, page, grow_url))
                _checkpoint()
                steps["每日浏览鸿蒙案例"] = _with_retry(lambda: _step_harmony_browse(context, page, grow_url))
                _checkpoint()

                st, starred_recent = _step_harmony_star(ctx, context, page, grow_url)
                if st == "failed":
                    st, starred_recent = _step_harmony_star(ctx, context, page, grow_url)
                steps["鸿蒙案例Star"] = st
                _checkpoint()

                steps["Agent代码仓Star"] = _with_retry(lambda: _step_agent_star(ctx, context, page, grow_url, agent_url))
                _checkpoint()
                if enable_issue:
                    steps["Agent代码仓提Issue"] = _with_retry(
                        lambda: _step_agent_issue(ctx, context, page, grow_url, agent_url, step_details)
                    )
                    _checkpoint()
                if enable_practice:
                    steps["每周鸿蒙云端实践"] = _with_retry(
                        lambda: _step_weekly_cloud_practice(ctx, context, page, grow_url, step_details)
                    )
                    _checkpoint()

                # Allow points ledger to settle before final read
                time.sleep(10.0)
                points_after, today_delta = _read_points_detail(page, grow_url)
                if today_delta == 0 and points_after > points_before:
                    today_delta = points_after - points_before

    if any(v == "needs_login" for v in steps.values()):
        needs_human = True
        abort_reason = abort_reason or "gitcode_or_grow_needs_login"

    return _checkpoint()


def _log_step(ctx: AccountContext, step: str, status: str, detail: str = "") -> None:
    log_file = ctx.logs_dir / f"tasks-{today_bj()}.jsonl"
    rec = {"at": now_bj().isoformat(), "step": step, "status": status}
    if detail:
        rec["detail"] = detail[:300]
    with log_file.open("a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")


def run_single_step(ctx: AccountContext, step_key: str) -> dict:
    """Run a single named task step for targeted debugging or MuseAI selective retries."""
    cfg = load_config()
    grow_url = cfg.get("grow_url", "https://grow.developer.huaweicloud.com/")
    agent_url = cfg.get("agent_tasks_url", "https://hands-on-agent.developer.huaweicloud.com/#tasks")
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        browser = p.chromium.connect_over_cdp(ctx.cdp_url)
        context = browser.contexts[0] if browser.contexts else browser.new_context()
        page = context.pages[0] if context.pages else context.new_page()

        if not _goto_grow(page, grow_url):
            _log_step(ctx, step_key, "needs_login", "not_logged_in")
            return {"step": step_key, "status": "needs_login"}

        diag: dict[str, str] = {}
        if step_key == "checkin":
            st = _with_retry(lambda: _step_checkin(page, grow_url))
        elif step_key == "devspace":
            st = _with_retry(lambda: _step_devspace(context, page, grow_url))
        elif step_key == "harmony_browse":
            st = _with_retry(lambda: _step_harmony_browse(context, page, grow_url))
        elif step_key == "harmony_star":
            st, _ = _step_harmony_star(ctx, context, page, grow_url)
        elif step_key == "agent_star":
            st = _with_retry(lambda: _step_agent_star(ctx, context, page, grow_url, agent_url))
        elif step_key == "agent_issue":
            st = _with_retry(lambda: _step_agent_issue(ctx, context, page, grow_url, agent_url, diag))
        elif step_key == "cloud_practice":
            st = _with_retry(lambda: _step_weekly_cloud_practice(ctx, context, page, grow_url, diag))
        else:
            return {"step": step_key, "status": "invalid_step"}

        detail_txt = next(iter(diag.values()), "")
        _log_step(ctx, step_key, st, detail_txt)
        pts, delta = _read_points_detail(page, grow_url)
        return {"step": step_key, "status": st, "detail": detail_txt, "points_after": pts, "today_delta": delta}


def main() -> int:
    parser = argparse.ArgumentParser(description="Run daily & weekly Grow tasks for one account")
    parser.add_argument("--account", default="1")
    parser.add_argument(
        "--step",
        choices=["checkin", "devspace", "harmony_browse", "harmony_star", "agent_star", "agent_issue", "cloud_practice"],
        help="Optional: run only one specific task step",
    )
    args = parser.parse_args()

    ctx = get_account_ctx(args.account)
    if args.step:
        res = run_single_step(ctx, args.step)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        if res.get("status") == "needs_login":
            return 2
        return 0 if res.get("status") in ("ok", "skipped_already_finished") else 3

    res = run_all_tasks(ctx)
    details = res.get("step_details", {}) or {}
    for k, v in res.get("steps", {}).items():
        _log_step(ctx, k, v, str(details.get(k, "")))
    print(json.dumps(res, ensure_ascii=False, indent=2))

    if res.get("needs_human"):
        return 2
    if any(v == "failed" for v in res.get("steps", {}).values()):
        return 3
    return 0


if __name__ == "__main__":
    sys.exit(main())
