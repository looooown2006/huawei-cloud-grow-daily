"""PushPlus notification & alert pipeline (never silently swallows failures)."""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.request
from pathlib import Path

from account_ctx import ROOT_DIR, load_dotenv, now_bj, read_json

PUSHPLUS_API = "https://www.pushplus.plus/send"
ALERT_FAIL_LOG = ROOT_DIR / "logs" / "alert-fail.jsonl"


def _log_alert_failure(title: str, reason: str) -> None:
    ALERT_FAIL_LOG.parent.mkdir(parents=True, exist_ok=True)
    entry = {
        "at": now_bj().isoformat(),
        "title": title,
        "reason": reason,
    }
    with ALERT_FAIL_LOG.open("a", encoding="utf-8") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")


def send_pushplus(title: str, content: str, template: str = "txt") -> tuple[bool, str]:
    load_dotenv()
    token = os.environ.get("PUSHPLUS_TOKEN", "").strip()
    if not token:
        msg = "PUSHPLUS_TOKEN missing"
        _log_alert_failure(title, msg)
        return False, msg

    payload = json.dumps({
        "token": token,
        "title": title,
        "content": content,
        "template": template,
    }, ensure_ascii=False).encode("utf-8")

    # Direct connection by default so proxy outage never breaks alerting; retry transient TLS/network blips
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    last_reason = "unknown"
    for attempt in range(3):
        req = urllib.request.Request(
            PUSHPLUS_API,
            data=payload,
            headers={"Content-Type": "application/json; charset=utf-8"},
            method="POST",
        )
        try:
            with opener.open(req, timeout=20) as resp:
                body = resp.read().decode("utf-8", "replace")
                data = json.loads(body)
                if data.get("code") == 200:
                    return True, data.get("msg", "ok")
                last_reason = f"pushplus code={data.get('code')} msg={data.get('msg')}"
        except Exception as exc:
            last_reason = f"http error: {exc}"
        if attempt < 2:
            import time
            time.sleep(2.0)

    _log_alert_failure(title, last_reason)
    return False, last_reason


def format_daily_report(summary: dict) -> tuple[str, str]:
    now = now_bj()
    date_label = f"{now.month}月{now.day}日"
    result = summary.get("result", "UNKNOWN")
    title = f"华为云成长中心 · {date_label}"
    if result != "OK":
        title += f" [{result}]"

    lines: list[str] = [f"华为云成长中心 · {date_label}"]
    accounts: dict = summary.get("accounts", {})
    for acct_id, info in accounts.items():
        if len(accounts) > 1:
            lines.append(f"\n【账号 {acct_id}】")
        delta = info.get("delta", 0)
        pts_after = info.get("points_after", 0)
        steps: dict = info.get("steps", {})
        done_parts = [f"{k}({v})" for k, v in steps.items() if v == "ok"]
        detail = f"（{'、'.join(done_parts)}）" if done_parts else ""
        lines.append(f"今日获得：+{delta} 分{detail}")
        lines.append(f"总积分：{pts_after} 分")

        details: dict = info.get("step_details", {}) or {}
        failed = []
        for k, v in steps.items():
            if v not in ("ok", "skipped_already_finished", "skipped_weekly_done"):
                d_txt = str(details.get(k, "")).strip()
                if d_txt:
                    failed.append(f"{k}({v}: {d_txt[:80]})")
                else:
                    failed.append(f"{k}({v})")
        if info.get("abort"):
            failed.append(f"中止原因: {info['abort']}")
        if failed:
            lines.append(f"未完成：{'、'.join(failed)}")

        starred = info.get("starred_harmony_recent", [])
        if starred:
            lines.append(f"已 Star 的鸿蒙项目：{'、'.join(starred)}（明天换一个）")

    if summary.get("needs_human"):
        lines.append(f"\n需要人工处理：{summary['needs_human']}")

    if now.month == 12:
        lines.append("\n提醒：积分当年有效，次年 1 月 1 日 0 点清零，请尽快兑换代金券。")

    return title, "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description="PushPlus notifier for huawei-cloud-grow-daily")
    parser.add_argument("--alert-test", action="store_true", help="Send a test notification via PushPlus")
    parser.add_argument("--summary", type=str, help="Path to daily-summary.json")
    parser.add_argument("--title", type=str, help="Custom notification title")
    parser.add_argument("--content", type=str, help="Custom notification content")
    args = parser.parse_args()

    if args.alert_test:
        title = "华为云成长中心 · 告警链路自测"
        content = f"PushPlus 通知链路正常。\n时间：{now_bj().strftime('%Y-%m-%d %H:%M:%S %z')}"
        ok, msg = send_pushplus(title, content)
        print(json.dumps({"ok": ok, "msg": msg}, ensure_ascii=False))
        return 0 if ok else 1

    if args.summary:
        summary = read_json(Path(args.summary), {})
        title, content = format_daily_report(summary)
        ok, msg = send_pushplus(title, content)
        print(json.dumps({"ok": ok, "msg": msg, "title": title}, ensure_ascii=False))
        return 0 if ok else 1

    if args.title and args.content:
        ok, msg = send_pushplus(args.title, args.content)
        print(json.dumps({"ok": ok, "msg": msg}, ensure_ascii=False))
        return 0 if ok else 1

    parser.print_help()
    return 2


if __name__ == "__main__":
    sys.exit(main())
