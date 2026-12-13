"""Fetch Huawei Cloud 6-digit email verification code via QQ Mail IMAP SSL."""

from __future__ import annotations

import email
import imaplib
import os
import re
import time
from email.header import decode_header

from account_ctx import load_dotenv


def _decode_str(val: str | None) -> str:
    if not val:
        return ""
    parts = decode_header(val)
    out = []
    for data, enc in parts:
        if isinstance(data, bytes):
            out.append(data.decode(enc or "utf-8", errors="replace"))
        else:
            out.append(str(data))
    return "".join(out)


def _extract_body(msg: email.message.Message) -> str:
    texts = []
    if msg.is_multipart():
        for part in msg.walk():
            ctype = part.get_content_type()
            if ctype in ("text/plain", "text/html"):
                payload = part.get_payload(decode=True)
                if payload:
                    charset = part.get_content_charset() or "utf-8"
                    texts.append(payload.decode(charset, errors="replace"))
    else:
        payload = msg.get_payload(decode=True)
        if payload:
            charset = msg.get_content_charset() or "utf-8"
            texts.append(payload.decode(charset, errors="replace"))
    return "\n".join(texts)


def is_configured() -> bool:
    load_dotenv()
    return bool(os.environ.get("QQ_IMAP_USER", "").strip() and os.environ.get("QQ_IMAP_AUTH_CODE", "").strip())


def fetch_huawei_otp(since_ts: float, timeout_sec: int = 75) -> str | None:
    """Poll imap.qq.com:993 for a fresh Huawei Cloud 6-digit verification code sent after since_ts."""
    load_dotenv()
    user = os.environ.get("QQ_IMAP_USER", "").strip()
    auth_code = os.environ.get("QQ_IMAP_AUTH_CODE", "").strip()
    host = os.environ.get("QQ_IMAP_HOST", "imap.qq.com").strip()
    if not user or not auth_code:
        return None

    deadline = time.time() + timeout_sec
    while time.time() < deadline:
        try:
            with imaplib.IMAP4_SSL(host, 993) as imap:
                imap.login(user, auth_code)
                imap.select("INBOX")
                status, data = imap.search(None, "ALL")
                if status == "OK" and data and data[0]:
                    ids = data[0].split()
                    # Inspect latest 8 messages newest-first
                    for msg_id in reversed(ids[-8:]):
                        st, msg_data = imap.fetch(msg_id, "(INTERNALDATE RFC822)")
                        if st != "OK" or not msg_data:
                            continue
                        raw_meta = msg_data[0][0]
                        raw_email = msg_data[0][1]
                        # Check arrival time if parseable
                        try:
                            tt = imaplib.Internaldate2tuple(raw_meta)
                            if tt:
                                msg_ts = time.mktime(tt)
                                if msg_ts < since_ts - 60:
                                    continue
                        except Exception:
                            pass
                        msg = email.message_from_bytes(raw_email)
                        subj = _decode_str(msg.get("Subject"))
                        frm = _decode_str(msg.get("From"))
                        if not any(k in (subj + frm).lower() for k in ("huawei", "华为", "验证码", "verification")):
                            continue
                        raw_body = _extract_body(msg)
                        # Strip style/script/HTML tags so CSS hex colors (#123456) never false-match 6-digit OTP
                        body = re.sub(r"<(style|script)[^>]*>.*?</\1>", " ", raw_body, flags=re.I | re.S)
                        body = re.sub(r"<[^>]+>", " ", body)
                        m = re.search(r"(?:验证码|校验码|verification\s*code|code)[^\d]{0,20}(\d{6})", body, re.I)
                        if not m:
                            m = re.search(r"(?<!\d)(\d{6})(?!\d)", body)
                        if m:
                            return m.group(1)
        except Exception:
            pass
        time.sleep(5)
    return None
