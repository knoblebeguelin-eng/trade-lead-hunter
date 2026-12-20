#!/usr/bin/env python3
"""In-Dashboard Mail Send Center Backend (Python 3.9+ stdlib only).

Reuses `send.py` and `inbox.py` so Dashboard and CLI share 100% identical draft checks,
while adding:
  - Mailbox presets (QQ, 163, Gmail, Outlook, Enterprise/Custom) + OS Credential Manager storage
  - Independent SMTP (send) & IMAP (receive) connection testing with actionable Chinese guidance
  - 3-tier real-time draft grouping ('pass' 检查通过 / 'risky' 存在风险 / 'blocked' 禁止发送)
  - Final email preview (including signature + opt-out footer) & owner-only `[TEST]` send
  - Version-locked confirmation modal (SHA-256 over recipient, subject, body, signature & sender account)
  - Per-email live re-validation (unsubscribe, bounce, pause hold, replied/declined, duplicate, daily quota)
  - Sequential background scheduler with local-timezone scheduled send, missed-schedule user prompt,
    pause, resume, cancel remaining, and idempotent `mail_ledger.json` (`服务器已接收` / `失败` / `待核实`)
"""
from __future__ import annotations

import datetime as _dt
import hashlib
import imaplib
import json
import os
import random
import re
import shutil
import smtplib
import socket
import ssl
import sys
import threading
import time
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _common import (DEMO_MARKER, Campaign, has_contact_hold, is_suppressed,  # noqa: E402
                     normalize_status, now, parse_email_tokens, today)
from _credentials import (campaign_cred_key, delete_secret, get_secret,  # noqa: E402
                          sanitize_secrets, set_secret)
import ai_workbench as wb_mod  # noqa: E402
import inbox as inbox_mod  # noqa: E402
import send as send_mod  # noqa: E402

MAIL_PRESETS = {
    "qq": {
        "id": "qq",
        "label": "QQ 邮箱 (qq.com)",
        "host": "smtp.qq.com",
        "port": 465,
        "ssl": True,
        "starttls": False,
        "imap_host": "imap.qq.com",
        "imap_port": 993,
        "imap_ssl": True,
        "guide": "请在 QQ 邮箱网页版【设置 → 账户 → POP3/IMAP/SMTP服务】开启 IMAP/SMTP 服务，并生成 16 位授权码填入下方密码栏（非 QQ 登录密码）。",
    },
    "163": {
        "id": "163",
        "label": "网易 163 邮箱 (163.com)",
        "host": "smtp.163.com",
        "port": 465,
        "ssl": True,
        "starttls": False,
        "imap_host": "imap.163.com",
        "imap_port": 993,
        "imap_ssl": True,
        "guide": "请在 163 邮箱网页版【设置 → POP3/SMTP/IMAP】开启 IMAP/SMTP 服务，并填写客户端授权密码。",
    },
    "gmail": {
        "id": "gmail",
        "label": "Google Gmail",
        "host": "smtp.gmail.com",
        "port": 465,
        "ssl": True,
        "starttls": False,
        "imap_host": "imap.gmail.com",
        "imap_port": 993,
        "imap_ssl": True,
        "guide": "请先在 Google 账号开启【两步验证】，再前往【应用专用密码 (App Passwords)】生成 16 位专用密码填入。",
    },
    "outlook": {
        "id": "outlook",
        "label": "Outlook / Microsoft 365",
        "host": "smtp.office365.com",
        "port": 587,
        "ssl": False,
        "starttls": True,
        "imap_host": "outlook.office365.com",
        "imap_port": 993,
        "imap_ssl": True,
        "guide": "Microsoft 365 企业邮箱需在管理员中心为该邮箱开启【已验证的 SMTP (SMTP AUTH)】与 IMAP，如启用双重验证请使用应用密码。",
    },
    "exmail_qq": {
        "id": "exmail_qq",
        "label": "腾讯企业邮箱",
        "host": "smtp.exmail.qq.com",
        "port": 465,
        "ssl": True,
        "starttls": False,
        "imap_host": "imap.exmail.qq.com",
        "imap_port": 993,
        "imap_ssl": True,
        "guide": "请在腾讯企业邮箱【设置 → 客户端设置】开启安全登录并生成客户端专用密码。",
    },
    "aliyun": {
        "id": "aliyun",
        "label": "阿里企业邮箱",
        "host": "smtp.qiye.aliyun.com",
        "port": 465,
        "ssl": True,
        "starttls": False,
        "imap_host": "imap.qiye.aliyun.com",
        "imap_port": 993,
        "imap_ssl": True,
        "guide": "请在阿里企业邮箱【账户与安全】开启三方客户端安全密码并确保管理员允许 SMTP/IMAP。",
    },
    "custom": {
        "id": "custom",
        "label": "自定义企业邮箱 / 其他服务器",
        "host": "",
        "port": 465,
        "ssl": True,
        "starttls": False,
        "imap_host": "",
        "imap_port": 993,
        "imap_ssl": True,
        "guide": "请填写企业邮箱服务商提供的 SMTP 与 IMAP 服务器域名及端口（465 通常开启 SSL，587 通常开启 STARTTLS）。",
    },
}

OUTCOME_LABELS = {
    "queued": "排队待发",
    "in_flight": "正在投递",
    "server_accepted": "服务器已接收",
    "failed": "失败",
    "uncertain": "待核实",
    "sent_external": "已在外部发送",
    "blocked_pre_send": "发送前拦截",
    "skipped_quota": "超出当日限额未发",
    "cancelled": "已取消",
    "test_sent": "测试邮件（仅本人）",
}

MISSED_SCHEDULE_GRACE_SEC = 90


def local_timezone_info() -> dict:
    now_local = _dt.datetime.now().astimezone()
    tz_name = now_local.tzname() or time.strftime("%Z") or "本地时区"
    offset = now_local.strftime("%z")
    if len(offset) == 5:
        offset_fmt = f"UTC{offset[:3]}:{offset[3:]}"
    else:
        offset_fmt = f"UTC{offset}" if offset else "本地时间"
    return {
        "name": tz_name,
        "offset": offset_fmt,
        "display": f"{offset_fmt} ({tz_name})" if tz_name and tz_name != offset_fmt else offset_fmt,
        "now_local": now_local.strftime("%Y-%m-%d %H:%M:%S"),
    }


def _status_file(c: Campaign) -> Path:
    return c.dir / "mail_status.json"


def _ledger_file(c: Campaign) -> Path:
    return c.dir / "mail_ledger.json"


def _load_status_file(c: Campaign) -> dict:
    p = _status_file(c)
    if not p.exists():
        return {}
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def _save_status_file(c: Campaign, data: dict) -> None:
    c.ensure()
    _status_file(c).write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def _load_ledger(c: Campaign) -> dict:
    p = _ledger_file(c)
    if not p.exists():
        return {"jobs": [], "items": []}
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
        if not isinstance(d, dict):
            return {"jobs": [], "items": []}
        d.setdefault("jobs", [])
        d.setdefault("items", [])
        return d
    except Exception:
        return {"jobs": [], "items": []}


def _save_ledger(c: Campaign, data: dict) -> None:
    c.ensure()
    tmp = c.dir / f".mail_ledger.{os.getpid()}.{threading.get_ident()}.tmp"
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, _ledger_file(c))


def _migrate_legacy_mail_passwords(c: Campaign) -> None:
    """Move any legacy plaintext password out of smtp.json / imap.json into OS Credential Manager."""
    ckey = campaign_cred_key(c.dir)
    if c.smtp.exists():
        try:
            raw = json.loads(c.smtp.read_text(encoding="utf-8-sig"))
            changed = False
            pw = str(raw.get("password") or "").strip()
            if pw and "YOUR_" not in pw:
                if not get_secret(ckey):
                    set_secret(ckey, pw, username=str(raw.get("user") or "TradeLeadHunter"))
                raw.pop("password", None)
                changed = True
            elif "password" in raw:
                raw.pop("password", None)
                changed = True
            ipw = str(raw.get("imap_password") or "").strip()
            if ipw and "YOUR_" not in ipw:
                set_secret(f"{ckey}:imap", ipw, username=str(raw.get("imap_user") or raw.get("user") or "TradeLeadHunter"))
                raw.pop("imap_password", None)
                changed = True
            elif "imap_password" in raw:
                raw.pop("imap_password", None)
                changed = True
            if changed and not c.stale_backup_target:
                c.smtp.write_text(json.dumps(raw, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception:
            pass
    if c.imap.exists():
        try:
            im = json.loads(c.imap.read_text(encoding="utf-8-sig"))
            ipw = str(im.get("password") or "").strip()
            if ipw and "YOUR_" not in ipw:
                if not get_secret(f"{ckey}:imap"):
                    set_secret(f"{ckey}:imap", ipw, username=str(im.get("user") or "TradeLeadHunter"))
                im.pop("password", None)
                if not c.stale_backup_target:
                    c.imap.write_text(json.dumps(im, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception:
            pass


def _smtp_sig(cfg: dict) -> str:
    pw_h = hashlib.sha256(str(cfg.get("password") or "").encode("utf-8")).hexdigest()[:16]
    raw = f"{cfg.get('host','')}|{cfg.get('port','')}|{bool(cfg.get('ssl'))}|{bool(cfg.get('starttls'))}|{cfg.get('user','')}|{cfg.get('from_email','')}|{pw_h}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:20]


def _imap_sig(icfg: dict) -> str:
    pw_h = hashlib.sha256(str(icfg.get("password") or "").encode("utf-8")).hexdigest()[:16]
    raw = f"{icfg.get('host','')}|{icfg.get('port','')}|{bool(icfg.get('ssl', True))}|{icfg.get('user','')}|{pw_h}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:20]


def compute_sender_fingerprint(c: Campaign, cfg: dict | None = None) -> str:
    cfg = cfg or send_mod.load_config(c, allow_invalid=True)
    pw_h = hashlib.sha256(str(cfg.get("password") or "").encode("utf-8")).hexdigest()[:16]
    parts = [
        str(cfg.get("host") or "").strip().lower(),
        str(cfg.get("port") or ""),
        str(bool(cfg.get("ssl"))),
        str(bool(cfg.get("starttls"))),
        str(cfg.get("user") or "").strip().lower(),
        str(cfg.get("from_email") or "").strip().lower(),
        str(cfg.get("from_name") or "").strip(),
        str(cfg.get("reply_to") or "").strip().lower(),
        str(cfg.get("optout_text") or "").strip(),
        str(cfg.get("signature") or "").strip(),
        pw_h,
    ]
    return hashlib.sha256("\x1f".join(parts).encode("utf-8")).hexdigest()[:24]


def compute_draft_version_hash(sender_fp: str, meta: dict, body: str) -> str:
    payload = [
        sender_fp,
        str(meta.get("kind") or "cold").strip().lower(),
        str(meta.get("to") or "").strip(),
        str(meta.get("lead_id") or "").strip(),
        str(meta.get("followup") or "0").strip(),
        str(meta.get("reply_to_id") or "").strip(),
        str(meta.get("subject") or "").strip(),
        str(meta.get("signature") or "").replace("\\n", "\n").strip(),
        body.replace("\r\n", "\n").strip(),
    ]
    return hashlib.sha256(json.dumps(payload, ensure_ascii=False).encode("utf-8")).hexdigest()[:28]


def _infer_preset(host: str) -> str:
    h = (host or "").strip().lower()
    if not h:
        return "qq"
    for pid, spec in MAIL_PRESETS.items():
        if pid != "custom" and spec["host"] == h:
            return pid
    return "custom"


def get_mail_account_view(c: Campaign) -> dict:
    """Return mailbox configuration & independent SMTP / IMAP / AI statuses (never exposing passwords)."""
    _migrate_legacy_mail_passwords(c)
    raw_file = json.loads(c.smtp.read_text(encoding="utf-8-sig")) if c.smtp.exists() else {}
    cfg = send_mod.load_config(c, allow_invalid=True)
    icfg = inbox_mod.load_imap_config(c)
    st_saved = _load_status_file(c)

    smtp_configured = bool(
        cfg.get("host") and cfg.get("user") and cfg.get("password")
        and "YOUR_" not in str(cfg.get("user")) and "YOUR_" not in str(cfg.get("password"))
    )
    imap_configured = bool(
        icfg.get("host") and icfg.get("user") and icfg.get("password")
        and "YOUR_" not in str(icfg.get("user")) and "YOUR_" not in str(icfg.get("password"))
    )

    cur_smtp_sig = _smtp_sig(cfg) if smtp_configured else ""
    cur_imap_sig = _imap_sig(icfg) if imap_configured else ""

    # SMTP independent status
    s_rec = st_saved.get("smtp") if isinstance(st_saved.get("smtp"), dict) else {}
    if not smtp_configured:
        smtp_status = {
            "configured": False, "state": "unconfigured", "status_label": "未配置",
            "host": cfg.get("host", ""), "user": cfg.get("user", ""), "from_email": cfg.get("from_email", ""),
            "last_tested_at": "", "error": "", "next_step": "请先绑定发件邮箱并填写客户端授权码",
        }
    elif s_rec.get("sig") == cur_smtp_sig and s_rec.get("state") in ("ready", "error"):
        smtp_status = {
            "configured": True,
            "state": s_rec["state"],
            "status_label": "发件正常" if s_rec["state"] == "ready" else "发件失败",
            "host": cfg.get("host", ""),
            "user": cfg.get("user", ""),
            "from_email": cfg.get("from_email", ""),
            "last_tested_at": s_rec.get("tested_at", ""),
            "error": s_rec.get("error", ""),
            "next_step": s_rec.get("next_step", ""),
        }
    else:
        smtp_status = {
            "configured": True, "state": "untested", "status_label": "待测试",
            "host": cfg.get("host", ""), "user": cfg.get("user", ""), "from_email": cfg.get("from_email", ""),
            "last_tested_at": "", "error": "", "next_step": "已保存发件配置，请点击“测试发件 (SMTP)”验证连接",
        }

    # IMAP independent status
    i_rec = st_saved.get("imap") if isinstance(st_saved.get("imap"), dict) else {}
    if not imap_configured:
        imap_status = {
            "configured": False, "state": "unconfigured", "status_label": "未配置",
            "host": icfg.get("host", ""), "user": icfg.get("user", ""),
            "last_tested_at": "", "error": "", "next_step": "请配置 IMAP 收件服务器以同步买家回信与退信",
        }
    elif i_rec.get("sig") == cur_imap_sig and i_rec.get("state") in ("ready", "error"):
        imap_status = {
            "configured": True,
            "state": i_rec["state"],
            "status_label": "收件正常" if i_rec["state"] == "ready" else "收件失败",
            "host": icfg.get("host", ""),
            "user": icfg.get("user", ""),
            "last_tested_at": i_rec.get("tested_at", ""),
            "error": i_rec.get("error", ""),
            "next_step": i_rec.get("next_step", ""),
        }
    else:
        imap_status = {
            "configured": True, "state": "untested", "status_label": "待测试",
            "host": icfg.get("host", ""), "user": icfg.get("user", ""),
            "last_tested_at": "", "error": "", "next_step": "已保存收件配置，请点击“测试收件 (IMAP)”验证连接",
        }

    preset_id = raw_file.get("preset") or _infer_preset(cfg.get("host", ""))
    ckey = campaign_cred_key(c.dir)
    has_pw = bool(get_secret(ckey) or (cfg.get("password") and "YOUR_" not in str(cfg.get("password"))))
    has_separate_imap_pw = bool(get_secret(f"{ckey}:imap"))

    ai_active = wb_mod.get_engine_status()["active"]

    return {
        "presets": MAIL_PRESETS,
        "account": {
            "preset": preset_id if preset_id in MAIL_PRESETS else "custom",
            "host": cfg.get("host", ""),
            "port": int(cfg.get("port") or 465),
            "ssl": bool(cfg.get("ssl", True)),
            "starttls": bool(raw_file.get("starttls", not bool(cfg.get("ssl", True)) and int(cfg.get("port") or 465) == 587)),
            "imap_host": icfg.get("host", ""),
            "imap_port": int(icfg.get("port") or 993),
            "imap_ssl": bool(icfg.get("ssl", True)),
            "user": cfg.get("user", ""),
            "imap_user": raw_file.get("imap_user") or icfg.get("user", ""),
            "from_email": cfg.get("from_email", ""),
            "from_name": cfg.get("from_name", ""),
            "reply_to": cfg.get("reply_to", ""),
            "signature": cfg.get("signature", ""),
            "optout_text": cfg.get("optout_text", send_mod.DEFAULTS["optout_text"]),
            "daily_cap": int(cfg.get("daily_cap") or 30),
            "min_delay": float(cfg.get("min_delay") if cfg.get("min_delay") is not None else 45),
            "max_delay": float(cfg.get("max_delay") if cfg.get("max_delay") is not None else 120),
            "has_password": has_pw,
            "has_separate_imap_password": has_separate_imap_pw,
            "credential_store": "本机凭据管理器",
        },
        "statuses": {
            "smtp": smtp_status,
            "imap": imap_status,
            "ai": {
                "configured": bool(ai_active.get("configured")),
                "state": ai_active.get("state", "unconfigured"),
                "status_label": ai_active.get("status_label", "未配置"),
                "label": ai_active.get("label", ""),
                "error": ai_active.get("error_detail", ""),
            },
        },
        "timezone": local_timezone_info(),
    }


def save_mail_account(c: Campaign, updates: dict) -> dict:
    """Save mailbox settings to smtp.json and secrets strictly to OS Credential Manager."""
    c.check_writable()
    if (c.dir / DEMO_MARKER).exists():
        raise ValueError("示例项目仅供本地预览体验，禁止绑定真实邮箱账号。请先新建正式项目。")
    _migrate_legacy_mail_passwords(c)

    existing = json.loads(c.smtp.read_text(encoding="utf-8-sig")) if c.smtp.exists() else {}
    preset_id = str(updates.get("preset") or existing.get("preset") or "custom").strip()
    if preset_id not in MAIL_PRESETS:
        preset_id = "custom"
    preset = MAIL_PRESETS[preset_id]

    host = str(updates.get("host") if updates.get("host") is not None else (preset["host"] or existing.get("host", ""))).strip()
    port = updates.get("port") if updates.get("port") not in (None, "") else (preset["port"] if preset_id != "custom" else existing.get("port", 465))
    ssl_flag = updates.get("ssl") if updates.get("ssl") is not None else (preset["ssl"] if preset_id != "custom" else existing.get("ssl", True))
    starttls_flag = updates.get("starttls") if updates.get("starttls") is not None else (
        preset["starttls"] if preset_id != "custom" else existing.get("starttls", False)
    )
    imap_host = str(
        updates.get("imap_host") if updates.get("imap_host") is not None else (preset["imap_host"] or existing.get("imap_host", ""))
    ).strip()
    imap_port = updates.get("imap_port") if updates.get("imap_port") not in (None, "") else (
        preset["imap_port"] if preset_id != "custom" else existing.get("imap_port", 993)
    )
    imap_ssl = updates.get("imap_ssl") if updates.get("imap_ssl") is not None else (
        preset["imap_ssl"] if preset_id != "custom" else existing.get("imap_ssl", True)
    )

    user = str(updates.get("user") if updates.get("user") is not None else existing.get("user", "")).strip()
    imap_user = str(updates.get("imap_user") if updates.get("imap_user") is not None else existing.get("imap_user", "")).strip()
    from_email = str(updates.get("from_email") if updates.get("from_email") is not None else (existing.get("from_email") or user)).strip() or user
    from_name = str(updates.get("from_name") if updates.get("from_name") is not None else existing.get("from_name", "")).strip()
    reply_to = str(updates.get("reply_to") if updates.get("reply_to") is not None else existing.get("reply_to", "")).strip()
    signature = str(updates.get("signature") if updates.get("signature") is not None else existing.get("signature", "")).strip()
    optout_text = str(
        updates.get("optout_text") if updates.get("optout_text") is not None else existing.get("optout_text", send_mod.DEFAULTS["optout_text"])
    ).strip()

    candidate = {
        "preset": preset_id,
        "host": host,
        "port": port,
        "ssl": bool(ssl_flag) if not isinstance(ssl_flag, str) else ssl_flag.lower() in ("1", "true", "yes"),
        "starttls": bool(starttls_flag) if not isinstance(starttls_flag, str) else starttls_flag.lower() in ("1", "true", "yes"),
        "imap_host": imap_host,
        "imap_port": int(imap_port or 993),
        "imap_ssl": bool(imap_ssl) if not isinstance(imap_ssl, str) else imap_ssl.lower() in ("1", "true", "yes"),
        "user": user,
        "imap_user": imap_user,
        "from_email": from_email,
        "from_name": from_name,
        "reply_to": reply_to,
        "signature": signature,
        "optout_text": optout_text,
        "daily_cap": updates.get("daily_cap", existing.get("daily_cap", 30)),
        "min_delay": updates.get("min_delay", existing.get("min_delay", 45)),
        "max_delay": updates.get("max_delay", existing.get("max_delay", 120)),
        "bcc_self": bool(updates.get("bcc_self", existing.get("bcc_self", False))),
    }
    if candidate["imap_port"] < 1 or candidate["imap_port"] > 65535:
        raise ValueError(f"IMAP 端口无效: {candidate['imap_port']}（须为 1–65535）")
    if from_email and not send_mod.EMAIL_RE.match(from_email):
        raise ValueError(f"发件邮箱格式无效: {from_email}")
    if reply_to and not send_mod.EMAIL_RE.match(reply_to):
        raise ValueError(f"回复邮箱 (Reply-To) 格式无效: {reply_to}")

    normalized, problems = send_mod.validate_config_dict(candidate)
    if problems:
        raise ValueError("发件参数校验未通过：" + "；".join(problems))

    # Never store password in smtp.json — save strictly in OS Credential Manager
    normalized.pop("password", None)
    normalized.pop("imap_password", None)
    ckey = campaign_cred_key(c.dir)
    if updates.get("clear_password"):
        delete_secret(ckey)
        delete_secret(f"{ckey}:imap")
    else:
        pw = str(updates.get("password") or "").strip()
        if pw and "****" not in pw:
            set_secret(ckey, pw, username=user or "TradeLeadHunter")
        if "imap_password" in updates and updates["imap_password"] is not None:
            ipw = str(updates["imap_password"]).strip()
            if ipw and "****" not in ipw:
                set_secret(f"{ckey}:imap", ipw, username=imap_user or user or "TradeLeadHunter")
            elif ipw == "" and updates.get("clear_imap_password"):
                delete_secret(f"{ckey}:imap")

    c.ensure()
    c.smtp.write_text(json.dumps(normalized, ensure_ascii=False, indent=2), encoding="utf-8")
    return get_mail_account_view(c)


def _diagnose_smtp_error(exc: Exception, cfg: dict) -> tuple[str, str]:
    pw = str(cfg.get("password") or "")
    raw = sanitize_secrets(str(exc), pw)
    low = raw.lower()
    if isinstance(exc, smtplib.SMTPAuthenticationError) or "535" in low or "authentication" in low or "auth" in low:
        return (
            f"发件服务器拒绝登录（认证失败）：{raw}",
            "请确认：① 填写的是邮箱后台生成的【客户端授权码/应用专用密码】而非网页登录密码；② 邮箱账号完整无误；③ 已开启 SMTP 服务。",
        )
    if isinstance(exc, ssl.SSLError) or "wrong_version_number" in low or "ssl" in low or "tls" in low:
        return (
            f"SSL/TLS 加密握手失败：{raw}",
            "请检查端口与加密方式是否匹配：端口 465 通常勾选 SSL；端口 587（如 Outlook）通常关闭直接 SSL 并勾选 STARTTLS。",
        )
    if isinstance(exc, (TimeoutError, socket.timeout)) or "timed out" in low:
        return (
            f"连接发件服务器超时 ({cfg.get('host')}:{cfg.get('port')})：{raw}",
            "请检查本机网络、防火墙或代理设置（如使用 Gmail/Outlook 请确认当前网络可访问对应海外服务器）。",
        )
    return (
        f"无法连接发件服务器 ({cfg.get('host')}:{cfg.get('port')})：{raw}",
        "请核对 SMTP 服务器域名、端口号及网络连接后重新测试。",
    )


def _diagnose_imap_error(exc: Exception, icfg: dict) -> tuple[str, str]:
    pw = str(icfg.get("password") or "")
    raw = sanitize_secrets(str(exc), pw)
    low = raw.lower()
    if "unsafe login" in low or "select" in low and "163" in str(icfg.get("host", "")):
        return (
            f"网易邮箱安全策略拦截：{raw}",
            "请登录 163 网页版确认已开启 IMAP/SMTP 服务并完成客户端授权码二次验证。",
        )
    if isinstance(exc, imaplib.IMAP4.error) or "login" in low or "auth" in low or "credentials" in low:
        return (
            f"收件服务器登录或授权失败：{raw}",
            "请检查：① 授权码是否正确；② 邮箱网页版【设置】中是否已单独开启 IMAP 收信开关（部分企业邮箱 SMTP 与 IMAP 需分别开启）。",
        )
    if isinstance(exc, (TimeoutError, socket.timeout)) or "timed out" in low:
        return (
            f"连接收件服务器超时 ({icfg.get('host')}:{icfg.get('port')})：{raw}",
            "请检查网络连通性及 IMAP 端口（默认 SSL 端口为 993）。",
        )
    return (
        f"无法连接收件服务器 ({icfg.get('host')}:{icfg.get('port')})：{raw}",
        "请核对 IMAP 服务器地址、端口（993）及 SSL 开关后重试。",
    )


def open_smtp_client(cfg: dict, timeout: int = 20) -> smtplib.SMTP:
    """Connect and authenticate to SMTP without calling sys.exit; raises standard exceptions."""
    for k, label in (("host", "SMTP 服务器"), ("user", "发件账号"), ("password", "授权码/密码")):
        if not cfg.get(k) or "YOUR_" in str(cfg.get(k)):
            raise ValueError(f"尚未配置{label}，请先在“绑定邮箱”中保存配置")
    ctx = ssl.create_default_context()
    if cfg.get("ssl"):
        s: smtplib.SMTP = smtplib.SMTP_SSL(cfg["host"], int(cfg["port"]), context=ctx, timeout=timeout)
    else:
        s = smtplib.SMTP(cfg["host"], int(cfg["port"]), timeout=timeout)
        s.ehlo()
        if cfg.get("starttls", False):
            s.starttls(context=ctx)
            s.ehlo()
    s.login(cfg["user"], cfg["password"])
    return s


def test_smtp_connection(c: Campaign) -> dict:
    """Test SMTP send login independently without touching IMAP or AI status."""
    c.check_writable()
    if (c.dir / DEMO_MARKER).exists():
        raise ValueError("示例项目仅供预览，禁止连接邮箱服务器")
    _migrate_legacy_mail_passwords(c)
    raw_file = json.loads(c.smtp.read_text(encoding="utf-8-sig")) if c.smtp.exists() else {}
    cfg = send_mod.load_config(c, allow_invalid=True)
    cfg["starttls"] = bool(raw_file.get("starttls", not bool(cfg.get("ssl", True)) and int(cfg.get("port") or 465) == 587))
    for k, label in (("host", "SMTP 服务器地址"), ("user", "发件邮箱账号"), ("password", "授权码/密码")):
        if not cfg.get(k) or "YOUR_" in str(cfg.get(k)):
            raise ValueError(f"缺少{label}，请先填写并保存邮箱配置")

    sig = _smtp_sig(cfg)
    st_saved = _load_status_file(c)
    t0 = time.time()
    try:
        s = open_smtp_client(cfg, timeout=15)
        try:
            s.noop()
        finally:
            try:
                s.quit()
            except Exception:
                pass
        st_saved["smtp"] = {
            "sig": sig, "state": "ready", "tested_at": now(),
            "error": "", "next_step": "发件通道正常，可发送测试邮件给自己或进入正式确认发送",
        }
        _save_status_file(c, st_saved)
        view = get_mail_account_view(c)
        return {
            "ok": True,
            "elapsed_sec": round(time.time() - t0, 2),
            "message": f"SMTP 发件连接与登录测试成功 ({cfg['host']}:{cfg['port']})",
            "statuses": view["statuses"],
        }
    except Exception as e:
        err_msg, next_step = _diagnose_smtp_error(e, cfg)
        st_saved["smtp"] = {
            "sig": sig, "state": "error", "tested_at": now(),
            "error": err_msg, "next_step": next_step,
        }
        _save_status_file(c, st_saved)
        view = get_mail_account_view(c)
        return {
            "ok": False,
            "error": err_msg,
            "next_step": next_step,
            "statuses": view["statuses"],
        }


def test_imap_connection(c: Campaign) -> dict:
    """Test IMAP receive login independently without touching SMTP or AI status."""
    c.check_writable()
    if (c.dir / DEMO_MARKER).exists():
        raise ValueError("示例项目仅供预览，禁止连接邮箱服务器")
    _migrate_legacy_mail_passwords(c)
    icfg = inbox_mod.load_imap_config(c)
    for k, label in (("host", "IMAP 服务器地址"), ("user", "收件邮箱账号"), ("password", "授权码/密码")):
        if not icfg.get(k) or "YOUR_" in str(icfg.get(k)):
            raise ValueError(f"缺少{label}，请先填写并保存邮箱配置")

    sig = _imap_sig(icfg)
    st_saved = _load_status_file(c)
    t0 = time.time()
    conn = None
    try:
        old_to = socket.getdefaulttimeout()
        socket.setdefaulttimeout(15)
        try:
            if icfg.get("ssl", True):
                ctx = ssl.create_default_context()
                conn = imaplib.IMAP4_SSL(icfg["host"], int(icfg["port"]), ssl_context=ctx)
            else:
                conn = imaplib.IMAP4(icfg["host"], int(icfg["port"]))
            conn.login(icfg["user"], icfg["password"])
            try:
                imaplib.Commands.setdefault("ID", ("AUTH", "SELECTED"))
                conn._simple_command("ID", '("name" "TradeLeadHunter" "version" "2.1")')
            except Exception:
                pass
            typ, _ = conn.select("INBOX", readonly=True)
            if typ != "OK":
                raise imaplib.IMAP4.error("无法打开 INBOX 收件箱文件夹")
        finally:
            socket.setdefaulttimeout(old_to)
            if conn is not None:
                try:
                    conn.logout()
                except Exception:
                    pass
        st_saved["imap"] = {
            "sig": sig, "state": "ready", "tested_at": now(),
            "error": "", "next_step": "收件通道正常，可同步买家回信与退信通知",
        }
        _save_status_file(c, st_saved)
        view = get_mail_account_view(c)
        return {
            "ok": True,
            "elapsed_sec": round(time.time() - t0, 2),
            "message": f"IMAP 收件连接与收件箱读取测试成功 ({icfg['host']}:{icfg['port']})",
            "statuses": view["statuses"],
        }
    except Exception as e:
        err_msg, next_step = _diagnose_imap_error(e, icfg)
        st_saved["imap"] = {
            "sig": sig, "state": "error", "tested_at": now(),
            "error": err_msg, "next_step": next_step,
        }
        _save_status_file(c, st_saved)
        view = get_mail_account_view(c)
        return {
            "ok": False,
            "error": err_msg,
            "next_step": next_step,
            "statuses": view["statuses"],
        }


# ---------------- Draft Queue, Editing, Final Preview & Owner Test Send ----------------
def get_mail_queue(c: Campaign, kind: str = "cold") -> dict:
    if kind not in ("cold", "reply"):
        raise ValueError("队列类型必须为 cold（批量开发信）或 reply（人工询盘回复）")
    items = send_mod.classify_campaign_drafts(c, kind_filter=kind)
    pass_items = [x for x in items if x["group"] == "pass"]
    risky_items = [x for x in items if x["group"] == "risky"]
    blocked_items = [x for x in items if x["group"] == "blocked"]

    cfg = send_mod.load_config(c, allow_invalid=True)
    log = send_mod.read_log(c)
    sent_today = sum(1 for r in log if r.get("date") == today())
    daily_cap = int(cfg.get("daily_cap") or 30)

    return {
        "kind": kind,
        "counts": {
            "total": len(items),
            "pass": len(pass_items),
            "risky": len(risky_items),
            "blocked": len(blocked_items),
        },
        "default_selected": [],  # 首次进入时不勾选
        "select_all_pass_names": [x["name"] for x in pass_items],
        "disclaimer": "检查通过不代表对方一定能收到；正式发送结果记录为“服务器已接收”，不代表已送达收件箱。",
        "quota": {
            "daily_cap": daily_cap,
            "sent_today": sent_today,
            "remaining": max(0, daily_cap - sent_today),
            "min_delay": float(cfg.get("min_delay") if cfg.get("min_delay") is not None else 45),
            "max_delay": float(cfg.get("max_delay") if cfg.get("max_delay") is not None else 120),
        },
        "items": items,
    }


def serialize_draft_file(meta: dict, body: str) -> str:
    ordered_keys = ["kind", "to", "lead_id", "subject", "followup", "reply_to_id", "in_reply_to", "confirmed_referral", "signature"]
    headers = []
    seen = set()
    for k in ordered_keys:
        if k in meta and str(meta[k]) != "":
            val = re.sub(r"[\r\n]+", "\\\\n" if k == "signature" else " ", str(meta[k]).strip())
            headers.append(f"{k}: {val}")
            seen.add(k)
    for k, v in meta.items():
        if k not in seen and str(v) != "":
            val = re.sub(r"[\r\n]+", " ", str(v).strip())
            headers.append(f"{k}: {val}")
    clean_body = body.replace("\r\n", "\n").strip() + "\n"
    return "---\n" + "\n".join(headers) + "\n---\n" + clean_body


def update_draft_fields(
    c: Campaign, draft_name: str, to: str | None = None, subject: str | None = None,
    body: str | None = None, signature: str | None = None,
) -> dict:
    c.check_writable()
    p = c.drafts / draft_name
    if not p.exists():
        raise FileNotFoundError(f"草稿不存在: {draft_name}")
    meta, cur_body = send_mod.parse_draft(p)
    if to is not None:
        meta["to"] = re.sub(r"[\r\n]+", " ", str(to).strip())
    if subject is not None:
        meta["subject"] = re.sub(r"[\r\n]+", " ", str(subject).strip())
    if signature is not None:
        sig_clean = str(signature).replace("\r\n", "\n").strip()
        if sig_clean:
            meta["signature"] = sig_clean.replace("\n", "\\n")
        else:
            meta.pop("signature", None)
    new_body = (str(body) if body is not None else cur_body)
    p.write_text(serialize_draft_file(meta, new_body), encoding="utf-8")
    return preview_draft_email(c, draft_name)


def preview_draft_email(c: Campaign, draft_name: str) -> dict:
    """Render exact final email (including signature & opt-out footer) and check status; sends 0 emails."""
    p = c.drafts / draft_name
    if not p.exists():
        raise FileNotFoundError(f"草稿不存在: {draft_name}")
    meta, body = send_mod.parse_draft(p)
    cfg = send_mod.load_config(c, allow_invalid=True)
    preview_cfg = dict(cfg)
    if not preview_cfg.get("from_email") or "YOUR_" in str(preview_cfg.get("from_email")):
        preview_cfg["from_email"] = "sales@your-company.example"
    msg = send_mod.build_message(preview_cfg, meta, body)

    kind = "reply" if send_mod.is_reply_draft(meta) else "cold"
    classified_all = send_mod.classify_campaign_drafts(c, kind_filter=kind)
    check_item = next((x for x in classified_all if x["name"] == draft_name), None)

    orig_reply = None
    if kind == "reply" and meta.get("reply_to_id"):
        rp = c.replies_dir / f"{meta['reply_to_id']}.json"
        if rp.exists():
            try:
                orig_reply = json.loads(rp.read_text(encoding="utf-8"))
            except Exception:
                pass

    effective_sig = (meta.get("signature") or cfg.get("signature") or "").replace("\\n", "\n").strip()
    return {
        "name": draft_name,
        "kind": kind,
        "to": meta.get("to", ""),
        "subject": meta.get("subject", ""),
        "body": body.rstrip("\n"),
        "signature": effective_sig,
        "draft_signature": (meta.get("signature") or "").replace("\\n", "\n").strip(),
        "account_signature": (cfg.get("signature") or "").strip(),
        "rendered_headers": {
            "From": msg["From"] or "",
            "To": msg["To"] or "",
            "Subject": msg["Subject"] or "",
            "Reply-To": msg["Reply-To"] or "",
            "List-Unsubscribe": msg["List-Unsubscribe"] or "",
        },
        "rendered_body": msg.get_content().rstrip("\n"),
        "optout_text": "" if kind == "reply" else (cfg.get("optout_text") or ""),
        "owner_test_recipient": (cfg.get("from_email") or cfg.get("user") or "").strip(),
        "check": check_item,
        "original_reply": orig_reply,
    }


def send_test_email_to_self(c: Campaign, draft_name: str, write_lock: threading.Lock) -> dict:
    """Send `[TEST]` preview ONLY to the confirmed owner mailbox; never alters lead status or archives draft."""
    c.check_writable()
    if (c.dir / DEMO_MARKER).exists():
        raise ValueError("示例项目仅供本地预览体验，禁止发送测试邮件")
    p = c.drafts / draft_name
    if not p.exists():
        raise FileNotFoundError(f"草稿不存在: {draft_name}")

    _migrate_legacy_mail_passwords(c)
    raw_file = json.loads(c.smtp.read_text(encoding="utf-8-sig")) if c.smtp.exists() else {}
    cfg = send_mod.load_config(c, allow_invalid=False)
    cfg["starttls"] = bool(raw_file.get("starttls", not bool(cfg.get("ssl", True)) and int(cfg.get("port") or 465) == 587))
    owner_email = (cfg.get("from_email") or cfg.get("user") or "").strip()
    if not owner_email or "YOUR_" in owner_email or not send_mod.EMAIL_RE.match(owner_email):
        raise ValueError("尚未配置有效的本人发件邮箱地址，请先在“绑定邮箱”中保存并测试发件账号")

    meta, body = send_mod.parse_draft(p)
    if not (meta.get("subject") or "").strip():
        raise ValueError("草稿缺少邮件主题 (subject)")
    msg = send_mod.build_message(cfg, meta, body, to_override=owner_email)

    try:
        s = open_smtp_client(cfg, timeout=20)
        try:
            s.send_message(msg)
        finally:
            try:
                s.quit()
            except Exception:
                pass
    except Exception as e:
        err_msg, next_step = _diagnose_smtp_error(e, cfg)
        raise RuntimeError(f"{err_msg}（{next_step}）")

    with write_lock:
        ledger = _load_ledger(c)
        ledger["items"].append({
            "item_id": f"test_{uuid.uuid4().hex[:12]}",
            "job_id": "test_self",
            "draft": draft_name,
            "kind": "reply" if send_mod.is_reply_draft(meta) else "cold",
            "lead_id": meta.get("lead_id", ""),
            "to": owner_email,
            "intended_customer_to": meta.get("to", ""),
            "subject": msg["Subject"],
            "followup": "test",
            "reply_to_id": meta.get("reply_to_id", ""),
            "delivery_key": f"test:{uuid.uuid4().hex[:10]}",
            "outcome": "test_sent",
            "outcome_label": OUTCOME_LABELS["test_sent"],
            "message_id": msg["Message-ID"],
            "timestamp": now(),
            "error": "",
            "resolved_at": "",
        })
        _save_ledger(c, ledger)

    return {
        "ok": True,
        "sent_to": owner_email,
        "subject": msg["Subject"],
        "draft": draft_name,
        "note": f"测试邮件已仅寄往您的本人邮箱 {owner_email}，客户状态与待发草稿均保持不变。",
    }


def mark_draft_sent_externally(c: Campaign, draft_name: str, write_lock: threading.Lock) -> dict:
    """Mark a draft as manually sent in external mail client so it exits the pending queue & updates todo."""
    c.check_writable()
    if (c.dir / DEMO_MARKER).exists():
        raise ValueError("示例项目仅供预览，无需标记正式发送记录")
    with write_lock:
        p = c.drafts / draft_name
        if not p.exists():
            raise FileNotFoundError(f"草稿不存在或已移出待发队列: {draft_name}")
        meta, _ = send_mod.parse_draft(p)
        is_rep = send_mod.is_reply_draft(meta)
        kind = "reply" if is_rep else "cold"
        ts = now()
        d_str = today()

        # Archive draft out of pending queue
        c.sent_dir.mkdir(parents=True, exist_ok=True)
        dest = c.sent_dir / f"{d_str}_external_{p.name}"
        idx = 2
        while dest.exists():
            dest = c.sent_dir / f"{d_str}_external_{idx}_{p.name}"
            idx += 1
        shutil.move(str(p), dest)

        # Log to sent_log.csv
        send_mod.append_log(c, {
            "sent_at": ts,
            "date": d_str,
            "lead_id": meta.get("lead_id", ""),
            "to": meta.get("to", ""),
            "subject": meta.get("subject", ""),
            "followup": "reply" if is_rep else str(meta.get("followup", "0")),
            "message_id": f"<external-{uuid.uuid4().hex[:12]}@local>",
            "draft": draft_name,
            "reply_to_id": meta.get("reply_to_id", ""),
            "outcome": "sent_external",
        })

        # Update lead status or mark original reply_id handled
        rows = c.load()
        leads_map = {r["id"]: r for r in rows}
        lead, _ = send_mod.find_related_leads(meta, meta.get("to", ""), leads_map)
        if not is_rep and lead and lead.get("status") not in ("unsubscribed", "bounced", "replied", "meeting", "won"):
            lead["status"] = "sent"
            lead["updated_at"] = ts
            c.save(rows)
        if is_rep and meta.get("reply_to_id"):
            inbox_mod.mark_reply_handled(c, meta["reply_to_id"], state="sent_external", handled_at=ts)

        # Append to mail_ledger.json
        to_low = (meta.get("to") or "").strip().lower()
        sub_key = meta.get("reply_to_id", "") if is_rep else str(meta.get("followup", "0"))
        ledger = _load_ledger(c)
        ledger["items"].append({
            "item_id": f"ext_{uuid.uuid4().hex[:12]}",
            "job_id": "external_manual",
            "draft": draft_name,
            "kind": kind,
            "lead_id": meta.get("lead_id") or (lead["id"] if lead else ""),
            "to": meta.get("to", ""),
            "subject": meta.get("subject", ""),
            "followup": "reply" if is_rep else str(meta.get("followup", "0")),
            "reply_to_id": meta.get("reply_to_id", ""),
            "delivery_key": f"{kind}:{to_low}:{sub_key}",
            "outcome": "sent_external",
            "outcome_label": OUTCOME_LABELS["sent_external"],
            "message_id": "",
            "timestamp": ts,
            "error": "",
            "resolved_at": "",
        })
        _save_ledger(c, ledger)

    return {"ok": True, "draft": draft_name, "kind": kind, "archived_as": dest.name}


def resolve_uncertain_delivery(
    c: Campaign, item_id: str, resolution: str, write_lock: threading.Lock,
) -> dict:
    """Manually resolve an 'uncertain' (待核实) item after checking Outbox/Sent folder."""
    c.check_writable()
    if resolution not in ("confirmed_sent", "confirmed_not_sent"):
        raise ValueError("核实结果只能是 confirmed_sent（确认已发出）或 confirmed_not_sent（确认未发出，允许重发）")

    with write_lock:
        ledger = _load_ledger(c)
        target = next((it for it in ledger["items"] if it.get("item_id") == item_id), None)
        if not target:
            raise LookupError(f"未找到发送记录: {item_id}")
        if target.get("outcome") != "uncertain":
            raise ValueError(f"该记录当前状态为“{target.get('outcome_label')}”，无需重复人工核实")

        ts = now()
        d_str = today()
        target["resolved_at"] = ts
        if resolution == "confirmed_sent":
            target["outcome"] = "server_accepted"
            target["outcome_label"] = "服务器已接收（人工核实确认）"
            target["error"] = ""
            is_rep = (target.get("kind") == "reply")
            send_mod.append_log(c, {
                "sent_at": ts,
                "date": d_str,
                "lead_id": target.get("lead_id", ""),
                "to": target.get("to", ""),
                "subject": target.get("subject", ""),
                "followup": "reply" if is_rep else str(target.get("followup", "0")),
                "message_id": target.get("message_id") or f"<verified-{item_id}@local>",
                "draft": target.get("draft", ""),
                "reply_to_id": target.get("reply_to_id", ""),
                "outcome": "server_accepted",
            })
            p = c.drafts / str(target.get("draft") or "")
            if p.exists():
                c.sent_dir.mkdir(parents=True, exist_ok=True)
                shutil.move(str(p), c.sent_dir / f"{d_str}_{p.name}")
            rows = c.load()
            leads_map = {r["id"]: r for r in rows}
            lead, _ = send_mod.find_related_leads({"lead_id": target.get("lead_id", "")}, target.get("to", ""), leads_map)
            if not is_rep and lead and lead.get("status") not in ("unsubscribed", "bounced", "replied", "meeting", "won"):
                lead["status"] = "sent"
                lead["updated_at"] = ts
                c.save(rows)
            if is_rep and target.get("reply_to_id"):
                inbox_mod.mark_reply_handled(c, target["reply_to_id"], state="sent", handled_at=ts)
        else:
            target["outcome"] = "failed"
            target["outcome_label"] = "失败（人工核实未发出，已解锁）"
            target["error"] = "人工核实未发出，已解除防重发锁定，可重新预览确认发送"

        _save_ledger(c, ledger)
        return {"ok": True, "item": target}


# ---------------- Versioned Confirmation, Scheduler & Idempotent Job Manager ----------------
def _parse_local_schedule(raw: str) -> _dt.datetime | None:
    s = (raw or "").strip()
    if not s:
        return None
    s_norm = s.replace("T", " ")
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
        try:
            return _dt.datetime.strptime(s_norm, fmt)
        except ValueError:
            continue
    try:
        dt = _dt.datetime.fromisoformat(s)
        if dt.tzinfo is not None:
            dt = dt.astimezone().replace(tzinfo=None)
        return dt
    except ValueError:
        raise ValueError(f"定时发送时间格式无效: {raw}（请使用本地时间 YYYY-MM-DD HH:MM）")


class MailSendCenterManager:
    """Thread-safe manager for confirmation snapshots, scheduled/sequential jobs, pause/resume/cancel & recovery."""

    def __init__(self, write_lock: threading.Lock):
        self.write_lock = write_lock
        self._lock = threading.Lock()
        self._pending_tokens: dict[str, dict] = {}
        self._recovered_dirs: set[str] = set()
        self._active_workers: dict[str, dict] = {}  # job_id -> {"pause": bool, "cancel": bool, "confirm_missed": bool}

    def ensure_recovered(self, c: Campaign) -> None:
        """Recover interrupted jobs on first access after server startup/restart; NEVER auto-start old drafts!"""
        key = str(c.dir.resolve())
        with self._lock:
            if key in self._recovered_dirs:
                return
            self._recovered_dirs.add(key)
        if c.stale_backup_target or not _ledger_file(c).exists():
            return
        with self.write_lock:
            self._recover_ledger_locked(c)

    def simulate_server_restart_for_campaign(self, c: Campaign) -> None:
        """Used on startup or in tests simulating a panel service restart: halts workers without auto-resending."""
        camp_key = str(c.dir.resolve())
        with self._lock:
            for jid, ctrl in list(self._active_workers.items()):
                if ctrl.get("campaign_dir") == camp_key:
                    ctrl["abort_on_restart"] = True
            self._recovered_dirs.discard(camp_key)
        # Wait briefly for any live worker thread to exit before running startup recovery
        deadline = time.time() + 2.0
        while time.time() < deadline:
            with self._lock:
                still = any(ctrl.get("campaign_dir") == camp_key for ctrl in self._active_workers.values())
            if not still:
                break
            time.sleep(0.05)
        self.ensure_recovered(c)

    def _recover_ledger_locked(self, c: Campaign) -> None:
        ledger = _load_ledger(c)
        changed = False
        now_dt = _dt.datetime.now()
        ts = now()

        for it in ledger["items"]:
            if it.get("outcome") == "in_flight":
                it["outcome"] = "uncertain"
                it["outcome_label"] = OUTCOME_LABELS["uncertain"]
                it["error"] = "面板服务在投递过程中中断或重启，结果不明，已转入待核实（禁止自动重发）"
                it["timestamp"] = ts
                changed = True

        for job in ledger["jobs"]:
            st = job.get("status")
            if st == "running":
                job["status"] = "paused"
                job["status_note"] = "面板服务重启后已自动暂停余下任务（已接收邮件不会重发），请核实后手动点击继续或取消。"
                job["updated_at"] = ts
                changed = True
            elif st == "scheduled":
                sched_dt = _parse_local_schedule(job.get("scheduled_at", ""))
                if sched_dt and now_dt > sched_dt:
                    job["status"] = "missed_schedule"
                    job["status_note"] = (
                        f"已错过原定发送时间（{job.get('scheduled_at')}），面板离线期间未自动补发；"
                        "请确认是否立即发送余下邮件或取消任务。"
                    )
                    job["updated_at"] = ts
                    changed = True
                else:
                    # Future scheduled job after restart: pause & ask user to confirm resuming timer
                    job["status"] = "paused"
                    job["status_note"] = f"面板重启后未自动启动旧定时任务（原定 {job.get('scheduled_at')}），请手动点击继续或取消。"
                    job["updated_at"] = ts
                    changed = True

        if changed:
            _save_ledger(c, ledger)

    def prepare_confirmation(
        self, c: Campaign, kind: str, selected_names: list[str],
        risk_ack_names: list[str] | None = None, scheduled_at: str = "",
    ) -> dict:
        """Validate selection, snapshot exact draft versions + sender fingerprint, return modal preview (sends 0)."""
        self.ensure_recovered(c)
        c.check_writable()
        if (c.dir / DEMO_MARKER).exists():
            raise ValueError("示例项目仅供本地预览体验，禁止进入正式发送")
        if kind not in ("cold", "reply"):
            raise ValueError("发送队列类型无效")
        if not selected_names:
            raise ValueError("请先勾选至少 1 封要发送的邮件")

        _migrate_legacy_mail_passwords(c)
        cfg = send_mod.load_config(c, allow_invalid=False)
        for k, label in (("host", "SMTP 服务器"), ("user", "发件账号"), ("password", "授权码/密码"), ("from_email", "发件邮箱")):
            if not cfg.get(k) or "YOUR_" in str(cfg.get(k)):
                raise ValueError(f"尚未配置{label}，请先点击“绑定邮箱”完成配置并测试发件连接")

        sched_dt = _parse_local_schedule(scheduled_at) if scheduled_at else None
        if sched_dt and sched_dt < _dt.datetime.now() - _dt.timedelta(seconds=30):
            raise ValueError(f"定时发送时间（{scheduled_at}）早于当前本地时间，请重新选择未来时间或改为立即发送")

        all_items = send_mod.classify_campaign_drafts(c, kind_filter=kind)
        by_name = {x["name"]: x for x in all_items}
        risk_ack_set = set(risk_ack_names or [])

        chosen_items: list[dict] = []
        seen_sel: set[str] = set()
        for nm in selected_names:
            if nm in seen_sel:
                continue
            seen_sel.add(nm)
            if nm not in by_name:
                raise ValueError(f"所选草稿不存在或不属于当前队列: {nm}")
            it = by_name[nm]
            if it["group"] == "blocked":
                reason = "；".join(it["errors"]) or "禁止发送"
                raise ValueError(f"草稿 {nm} ({it['to']}) 属于“禁止发送”（{reason}），不能加入发送任务")
            if it["group"] == "risky" and nm not in risk_ack_set:
                reason = "；".join(it["warnings"]) or "存在退信风险"
                raise ValueError(f"草稿 {nm} ({it['to']}) 属于“存在风险”（{reason}），需先单独勾选核实风险后才能发送")
            if kind == "reply" and len(selected_names) > 1:
                raise ValueError("人工询盘回复每次仅确认并回复当前选中的 1 封来信，请逐封核对后发送")
            chosen_items.append(it)

        # Summarize excluded drafts and reasons for confirmation modal transparency
        excluded_items = [x for x in all_items if x["name"] not in seen_sel]
        excluded_blocked = [x for x in excluded_items if x["group"] == "blocked"]
        excluded_risky = [x for x in excluded_items if x["group"] == "risky"]
        excluded_unselected_pass = [x for x in excluded_items if x["group"] == "pass"]
        excluded_reasons = []
        if excluded_blocked:
            sample_e = excluded_blocked[0]["errors"][0] if excluded_blocked[0]["errors"] else "校验未通过"
            excluded_reasons.append(f"禁止发送 {len(excluded_blocked)} 封（例：{sample_e}）")
        if excluded_risky:
            sample_w = excluded_risky[0]["warnings"][0] if excluded_risky[0]["warnings"] else "未查到 MX 记录"
            excluded_reasons.append(f"存在风险未选 {len(excluded_risky)} 封（例：{sample_w}）")
        if excluded_unselected_pass:
            excluded_reasons.append(f"检查通过但本次未勾选 {len(excluded_unselected_pass)} 封")

        sender_fp = compute_sender_fingerprint(c, cfg)
        snapshots: dict[str, dict] = {}
        for it in chosen_items:
            p = c.drafts / it["name"]
            meta, body = send_mod.parse_draft(p)
            vhash = compute_draft_version_hash(sender_fp, meta, body)
            to_low = (meta.get("to") or "").strip().lower()
            sub_key = meta.get("reply_to_id", "") if kind == "reply" else str(meta.get("followup", "0"))
            snapshots[it["name"]] = {
                "name": it["name"],
                "to": meta.get("to", ""),
                "subject": meta.get("subject", ""),
                "lead_id": meta.get("lead_id") or it.get("matched_lead_id", ""),
                "followup": "reply" if kind == "reply" else str(meta.get("followup", "0")),
                "reply_to_id": meta.get("reply_to_id", ""),
                "delivery_key": f"{kind}:{to_low}:{sub_key}",
                "version_hash": vhash,
            }

        log = send_mod.read_log(c)
        sent_today = sum(1 for r in log if r.get("date") == today())
        daily_cap = int(cfg.get("daily_cap") or 30)
        quota_remaining = max(0, daily_cap - sent_today)
        will_send_count = min(len(chosen_items), quota_remaining)
        over_quota = max(0, len(chosen_items) - quota_remaining)
        avg_delay = (float(cfg.get("min_delay", 45)) + float(cfg.get("max_delay", 120))) / 2.0
        est_sec = int(round(max(0, will_send_count - 1) * avg_delay + will_send_count * 2))

        token = f"cfm_{uuid.uuid4().hex}"
        tz = local_timezone_info()
        with self._lock:
            # Prune expired confirmation tokens (> 30 min)
            cutoff = time.time() - 1800
            for k_old in [k for k, v in self._pending_tokens.items() if v["created_ts"] < cutoff]:
                self._pending_tokens.pop(k_old, None)
            self._pending_tokens[token] = {
                "token": token,
                "created_ts": time.time(),
                "campaign_dir": str(c.dir.resolve()),
                "kind": kind,
                "sender_fp": sender_fp,
                "selected_order": [it["name"] for it in chosen_items],
                "snapshots": snapshots,
                "scheduled_at": sched_dt.strftime("%Y-%m-%d %H:%M:%S") if sched_dt else "",
            }

        return {
            "confirm_token": token,
            "kind": kind,
            "sender_account": f"{cfg.get('from_name', '')} <{cfg['from_email']}>".strip(),
            "from_email": cfg["from_email"],
            "smtp_host": f"{cfg['host']}:{cfg['port']}",
            "selected_count": len(chosen_items),
            "selected_items": [
                {"name": it["name"], "to": it["to"], "subject": it["subject"], "group": it["group"]}
                for it in chosen_items
            ],
            "excluded_count": len(excluded_items),
            "excluded_reasons": excluded_reasons,
            "daily_cap": daily_cap,
            "sent_today": sent_today,
            "quota_remaining": quota_remaining,
            "will_deliver_within_quota": will_send_count,
            "over_quota_count": over_quota,
            "quota_warning": (
                f"注意：今日剩余发信额度仅剩 {quota_remaining} 封（已选 {len(chosen_items)} 封），本次最多投递前 {will_send_count} 封，余下 {over_quota} 封将自动拦截提示。"
                if over_quota > 0 else ""
            ),
            "min_delay": cfg["min_delay"],
            "max_delay": cfg["max_delay"],
            "estimated_seconds": est_sec,
            "scheduled_at": sched_dt.strftime("%Y-%m-%d %H:%M:%S") if sched_dt else "",
            "timezone": tz,
            "schedule_notice": f"本地时区：{tz['display']}。定时等待与投递期间面板服务需保持运行；如服务离线错过定时时间，恢复后将先提示您确认，绝不静默补发。",
            "button_text": f"确认发送 {len(chosen_items)} 封",
        }

    def cancel_confirmation(self, confirm_token: str) -> dict:
        with self._lock:
            self._pending_tokens.pop(confirm_token or "", None)
        return {"ok": True, "sent": 0}

    def confirm_and_start_send(
        self, c: Campaign, confirm_token: str, scheduled_at_override: str | None = None,
    ) -> dict:
        """Consume single-use confirmation token, verify snapshots unchanged, persist ledger job & launch worker."""
        self.ensure_recovered(c)
        c.check_writable()
        if (c.dir / DEMO_MARKER).exists():
            raise ValueError("示例项目仅供预览，禁止发送邮件")

        with self._lock:
            tok = self._pending_tokens.pop((confirm_token or "").strip(), None)
        if not tok:
            raise ValueError("该发送确认令牌已提交或已失效（防止双击或重复提交），请刷新队列后重新确认")
        if tok["campaign_dir"] != str(c.dir.resolve()):
            raise ValueError("发送确认令牌所属项目不匹配，原确认已失效")

        _migrate_legacy_mail_passwords(c)
        cfg = send_mod.load_config(c, allow_invalid=False)
        cur_sender_fp = compute_sender_fingerprint(c, cfg)
        if cur_sender_fp != tok["sender_fp"]:
            raise ValueError("发件账号、签名或授权配置在确认后发生了变更，原确认已失效，请重新预览并确认")

        sched_str = tok["scheduled_at"]
        if scheduled_at_override is not None:
            sched_dt = _parse_local_schedule(scheduled_at_override) if scheduled_at_override.strip() else None
            sched_str = sched_dt.strftime("%Y-%m-%d %H:%M:%S") if sched_dt else ""
        else:
            sched_dt = _parse_local_schedule(sched_str) if sched_str else None

        with self.write_lock:
            # 1) Verify every selected draft still exists & exact content/recipient/subject/signature hash matches
            for nm in tok["selected_order"]:
                snap = tok["snapshots"][nm]
                p = c.drafts / nm
                if not p.exists():
                    raise ValueError(f"草稿 {nm} 已不存在或已移出队列，原确认已失效")
                meta, body = send_mod.parse_draft(p)
                cur_hash = compute_draft_version_hash(cur_sender_fp, meta, body)
                if cur_hash != snap["version_hash"]:
                    raise ValueError(f"草稿 {nm} 的收件人、主题、正文或签名已修改，原确认已失效，请重新预览确认")

            # 2) Check persistent mail_ledger.json against active jobs or duplicate delivery_key
            ledger = _load_ledger(c)
            active_job = next(
                (j for j in ledger["jobs"] if j.get("status") in ("running", "scheduled", "paused", "missed_schedule")),
                None,
            )
            if active_job:
                raise ValueError(
                    f"当前项目已有未结束的发送任务（{active_job['job_id']}，状态：{active_job['status']}），"
                    "请先在发送进度中等待完成、继续或取消余下任务"
                )

            locked_dkeys = {
                it.get("delivery_key")
                for it in ledger["items"]
                if it.get("outcome") in ("queued", "in_flight", "server_accepted", "sent_external")
                or (it.get("outcome") == "uncertain" and not it.get("resolved_at"))
            }
            for nm in tok["selected_order"]:
                snap = tok["snapshots"][nm]
                if snap["delivery_key"] in locked_dkeys:
                    raise ValueError(
                        f"收件人 {snap['to']} 存在已接收或待核实的发送记录（防止并行窗口或重复投递），请刷新列表核实"
                    )

            # 3) Create job & per-recipient unique task items in mail_ledger.json
            job_id = f"job_{_dt.datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}"
            now_dt = _dt.datetime.now()
            initial_status = "running"
            status_note = "正在按收件人逐封安全投递..."
            if sched_dt:
                if (now_dt - sched_dt).total_seconds() > MISSED_SCHEDULE_GRACE_SEC:
                    initial_status = "missed_schedule"
                    status_note = f"原定定时时间（{sched_str}）已过，请确认是否立即发送或取消任务。"
                elif sched_dt > now_dt:
                    initial_status = "scheduled"
                    status_note = f"已设定本地定时发送：{sched_str}（期间请保持面板服务运行）"

            item_ids: list[str] = []
            for nm in tok["selected_order"]:
                snap = tok["snapshots"][nm]
                iid = f"itm_{uuid.uuid4().hex[:14]}"
                item_ids.append(iid)
                ledger["items"].append({
                    "item_id": iid,
                    "job_id": job_id,
                    "draft": nm,
                    "kind": tok["kind"],
                    "lead_id": snap["lead_id"],
                    "to": snap["to"],
                    "subject": snap["subject"],
                    "followup": snap["followup"],
                    "reply_to_id": snap["reply_to_id"],
                    "delivery_key": snap["delivery_key"],
                    "version_hash": snap["version_hash"],
                    "sender_fp": cur_sender_fp,
                    "outcome": "queued",
                    "outcome_label": OUTCOME_LABELS["queued"],
                    "message_id": "",
                    "timestamp": now(),
                    "error": "",
                    "resolved_at": "",
                })

            tz = local_timezone_info()
            job_rec = {
                "job_id": job_id,
                "kind": tok["kind"],
                "from_email": cfg["from_email"],
                "sender_fp": cur_sender_fp,
                "status": initial_status,
                "status_note": status_note,
                "scheduled_at": sched_str,
                "timezone": tz["display"],
                "total": len(item_ids),
                "sent_count": 0,
                "failed_count": 0,
                "uncertain_count": 0,
                "skipped_count": 0,
                "item_ids": item_ids,
                "created_at": now(),
                "updated_at": now(),
                "finished_at": "",
            }
            ledger["jobs"].append(job_rec)
            _save_ledger(c, ledger)

        if initial_status in ("running", "scheduled"):
            self._spawn_worker(c, job_id)
        return {"ok": True, "job": job_rec}

    def _spawn_worker(self, c: Campaign, job_id: str) -> None:
        camp_key = str(c.dir.resolve())
        with self._lock:
            if job_id in self._active_workers:
                return
            ctrl = {
                "campaign_dir": camp_key,
                "pause": False,
                "cancel": False,
                "abort_on_restart": False,
            }
            self._active_workers[job_id] = ctrl

        t = threading.Thread(
            target=self._run_job_worker, args=(c, job_id, ctrl),
            name=f"tlh-mail-{job_id}", daemon=True,
        )
        t.start()

    def control_job(self, c: Campaign, job_id: str, action: str) -> dict:
        """Pause, resume, confirm missed schedule, or cancel remaining items of a send job."""
        self.ensure_recovered(c)
        c.check_writable()
        if action not in ("pause", "resume", "confirm_missed", "cancel"):
            raise ValueError(f"不支持的任务控制动作: {action}")

        spawn_needed = False
        with self.write_lock:
            ledger = _load_ledger(c)
            job = next((j for j in ledger["jobs"] if j["job_id"] == job_id), None)
            if not job:
                raise LookupError(f"发送任务不存在: {job_id}")
            cur_st = job["status"]

            if action == "pause":
                if cur_st not in ("running", "scheduled"):
                    raise ValueError(f"当前状态（{cur_st}）无需暂停")
                job["status"] = "paused"
                job["status_note"] = "任务已暂停：当前邮件处理完毕后不会启动下一封，可随时点击“继续”或“取消余下任务”。"
                job["updated_at"] = now()
                with self._lock:
                    if job_id in self._active_workers:
                        self._active_workers[job_id]["pause"] = True
                _save_ledger(c, ledger)

            elif action in ("resume", "confirm_missed"):
                if cur_st not in ("paused", "missed_schedule"):
                    raise ValueError(f"当前状态（{cur_st}）不能执行继续操作")
                sched_dt = _parse_local_schedule(job.get("scheduled_at", ""))
                now_dt = _dt.datetime.now()
                if action == "resume" and sched_dt and now_dt < sched_dt:
                    job["status"] = "scheduled"
                    job["status_note"] = f"已恢复定时等待：{job['scheduled_at']}"
                elif action == "resume" and cur_st == "missed_schedule":
                    raise ValueError("该定时任务已错过原定时间，请点击“确认立即补发”或“取消余下任务”")
                else:
                    job["status"] = "running"
                    job["status_note"] = "已恢复发送，正在逐封核对并投递余下队列..."
                job["updated_at"] = now()
                _save_ledger(c, ledger)
                with self._lock:
                    if job_id in self._active_workers:
                        self._active_workers[job_id]["pause"] = False
                    else:
                        spawn_needed = True

            elif action == "cancel":
                if cur_st in ("done", "cancelled"):
                    return {"ok": True, "job": job}
                ts = now()
                cancelled_n = 0
                for it in ledger["items"]:
                    if it.get("job_id") == job_id and it.get("outcome") == "queued":
                        it["outcome"] = "cancelled"
                        it["outcome_label"] = OUTCOME_LABELS["cancelled"]
                        it["error"] = "用户已取消余下未发任务（已发记录不受影响）"
                        it["timestamp"] = ts
                        cancelled_n += 1
                job["status"] = "cancelled"
                job["skipped_count"] = int(job.get("skipped_count") or 0) + cancelled_n
                job["status_note"] = f"已取消余下 {cancelled_n} 封未发邮件；此前已发送的记录完整保留。"
                job["updated_at"] = ts
                job["finished_at"] = ts
                with self._lock:
                    if job_id in self._active_workers:
                        self._active_workers[job_id]["cancel"] = True
                _save_ledger(c, ledger)

        if spawn_needed:
            self._spawn_worker(c, job_id)
        return {"ok": True, "job": job}

    def _recompute_job_counters_locked(self, ledger: dict, job: dict) -> None:
        j_items = [it for it in ledger["items"] if it.get("job_id") == job["job_id"]]
        job["sent_count"] = sum(1 for it in j_items if it.get("outcome") == "server_accepted")
        job["failed_count"] = sum(1 for it in j_items if it.get("outcome") == "failed")
        job["uncertain_count"] = sum(1 for it in j_items if it.get("outcome") == "uncertain")
        job["skipped_count"] = sum(
            1 for it in j_items if it.get("outcome") in ("blocked_pre_send", "skipped_quota", "cancelled")
        )
        job["updated_at"] = now()

    def _run_job_worker(self, c: Campaign, job_id: str, ctrl: dict) -> None:
        smtp_conn: smtplib.SMTP | None = None
        try:
            # Phase 1: Optional scheduled countdown in local timezone
            while True:
                if ctrl.get("abort_on_restart") or ctrl.get("cancel"):
                    return
                with self.write_lock:
                    ledger = _load_ledger(c)
                    job = next((j for j in ledger["jobs"] if j["job_id"] == job_id), None)
                    if not job or job["status"] in ("cancelled", "done", "paused", "missed_schedule"):
                        return
                    st = job["status"]
                    sched_str = job.get("scheduled_at", "")
                if st != "scheduled" or not sched_str:
                    break
                sched_dt = _parse_local_schedule(sched_str)
                now_dt = _dt.datetime.now()
                if not sched_dt or now_dt >= sched_dt:
                    lateness = (now_dt - sched_dt).total_seconds() if sched_dt else 0
                    with self.write_lock:
                        ledger = _load_ledger(c)
                        job = next((j for j in ledger["jobs"] if j["job_id"] == job_id), None)
                        if not job or job["status"] != "scheduled":
                            return
                        if lateness > MISSED_SCHEDULE_GRACE_SEC:
                            job["status"] = "missed_schedule"
                            job["status_note"] = (
                                f"系统休眠或阻塞导致错过原定发送时间（{sched_str}），已暂停自动投递；请确认是否立即补发或取消。"
                            )
                            job["updated_at"] = now()
                            _save_ledger(c, ledger)
                            return
                        job["status"] = "running"
                        job["status_note"] = "定时时间已到，正在逐封核对并投递..."
                        job["updated_at"] = now()
                        _save_ledger(c, ledger)
                    break
                time.sleep(0.2)

            # Phase 2: Sequential per-recipient delivery
            while True:
                if ctrl.get("abort_on_restart") or ctrl.get("cancel") or ctrl.get("pause"):
                    return

                # Step A: Under write_lock, pick next 'queued' item & run full pre-send re-verification!
                next_work = None
                with self.write_lock:
                    ledger = _load_ledger(c)
                    job = next((j for j in ledger["jobs"] if j["job_id"] == job_id), None)
                    if not job or job["status"] != "running":
                        return
                    queued_items = [it for it in ledger["items"] if it.get("job_id") == job_id and it.get("outcome") == "queued"]
                    if not queued_items:
                        self._recompute_job_counters_locked(ledger, job)
                        job["status"] = "done"
                        job["finished_at"] = now()
                        job["status_note"] = (
                            f"发送任务已完成：服务器已接收 {job['sent_count']} 封"
                            + (f"，失败 {job['failed_count']} 封" if job["failed_count"] else "")
                            + (f"，待核实 {job['uncertain_count']} 封" if job["uncertain_count"] else "")
                            + (f"，拦截/未发 {job['skipped_count']} 封" if job["skipped_count"] else "")
                        )
                        _save_ledger(c, ledger)
                        return

                    item = queued_items[0]
                    raw_file = json.loads(c.smtp.read_text(encoding="utf-8-sig")) if c.smtp.exists() else {}
                    cfg = send_mod.load_config(c, allow_invalid=True)
                    cfg["starttls"] = bool(
                        raw_file.get("starttls", not bool(cfg.get("ssl", True)) and int(cfg.get("port") or 465) == 587)
                    )
                    cur_fp = compute_sender_fingerprint(c, cfg)

                    # Re-check 1: Sender account unchanged
                    if cur_fp != item.get("sender_fp"):
                        item["outcome"] = "blocked_pre_send"
                        item["outcome_label"] = OUTCOME_LABELS["blocked_pre_send"]
                        item["error"] = "发件账号或签名配置在排队期间发生变动，原确认已失效，已自动拦截"
                        item["timestamp"] = now()
                        self._recompute_job_counters_locked(ledger, job)
                        _save_ledger(c, ledger)
                        continue

                    # Re-check 2: Draft file exists & exact version hash matches confirmed snapshot
                    dpath = c.drafts / item["draft"]
                    if not dpath.exists():
                        item["outcome"] = "blocked_pre_send"
                        item["outcome_label"] = OUTCOME_LABELS["blocked_pre_send"]
                        item["error"] = "草稿文件已被移动或已发送，防止重复投递已拦截"
                        item["timestamp"] = now()
                        self._recompute_job_counters_locked(ledger, job)
                        _save_ledger(c, ledger)
                        continue

                    meta, body = send_mod.parse_draft(dpath)
                    if compute_draft_version_hash(cur_fp, meta, body) != item.get("version_hash"):
                        item["outcome"] = "blocked_pre_send"
                        item["outcome_label"] = OUTCOME_LABELS["blocked_pre_send"]
                        item["error"] = "草稿内容（收件人/主题/正文/签名）在确认后被改动，原确认已失效，已拦截"
                        item["timestamp"] = now()
                        self._recompute_job_counters_locked(ledger, job)
                        _save_ledger(c, ledger)
                        continue

                    # Re-check 3: Fresh unsubscribe, bounce, pause hold, replied/declined, duplicate send & uncertain lock
                    leads_rows = c.load()
                    leads_map = {r["id"]: r for r in leads_rows}
                    log_rows = send_mod.read_log(c)
                    supp_now = c.suppressed()
                    ver_map = send_mod.load_verified_map(c)
                    rep_map = send_mod.load_replies_map(c)
                    uncertain_now = send_mod.load_uncertain_keys(c)
                    errs, _ = send_mod.validate(
                        dpath, meta, body, leads_map, log_rows, supp_now, ver_map, rep_map,
                        is_demo=(c.dir / DEMO_MARKER).exists(), uncertain_keys=uncertain_now,
                    )
                    if errs:
                        item["outcome"] = "blocked_pre_send"
                        item["outcome_label"] = OUTCOME_LABELS["blocked_pre_send"]
                        item["error"] = "投递前实时复查拦截：" + "；".join(errs)
                        item["timestamp"] = now()
                        self._recompute_job_counters_locked(ledger, job)
                        _save_ledger(c, ledger)
                        continue

                    # Re-check 4: Live daily quota enforcement
                    sent_today = sum(1 for r in log_rows if r.get("date") == today())
                    daily_cap = int(cfg.get("daily_cap") or 30)
                    if sent_today >= daily_cap:
                        ts_q = now()
                        rem_count = len(queued_items)
                        for q_it in queued_items:
                            q_it["outcome"] = "skipped_quota"
                            q_it["outcome_label"] = OUTCOME_LABELS["skipped_quota"]
                            q_it["error"] = f"当日发送额度已满（{sent_today}/{daily_cap}），本封及余下共 {rem_count} 封未发送，请明日或调高每日上限后重新确认"
                            q_it["timestamp"] = ts_q
                        self._recompute_job_counters_locked(ledger, job)
                        job["status"] = "done"
                        job["finished_at"] = ts_q
                        job["status_note"] = (
                            f"已达今日发信上限（{sent_today}/{daily_cap}）：本次服务器已接收 {job['sent_count']} 封，"
                            f"余下 {rem_count} 封因额度限制已停止发送。"
                        )
                        _save_ledger(c, ledger)
                        return

                    # Mark item 'in_flight' on disk BEFORE network transmission (crash-safe idempotency!)
                    item["outcome"] = "in_flight"
                    item["outcome_label"] = OUTCOME_LABELS["in_flight"]
                    item["timestamp"] = now()
                    job["status_note"] = f"正在投递：{meta.get('to')} ({item['draft']})"
                    job["updated_at"] = now()
                    _save_ledger(c, ledger)
                    next_work = (item["item_id"], dpath, meta, body, cfg, len(queued_items) > 1)

                # Step B: Deliver single email via SMTP (outside write_lock)
                item_id, dpath, meta, body, cfg, has_more_after = next_work
                msg = send_mod.build_message(cfg, meta, body)
                delivery_outcome = "server_accepted"
                err_detail = ""
                bounced_refused = False

                try:
                    if smtp_conn is None:
                        smtp_conn = open_smtp_client(cfg, timeout=25)
                    else:
                        try:
                            smtp_conn.noop()
                        except (smtplib.SMTPException, OSError):
                            try:
                                smtp_conn.close()
                            except Exception:
                                pass
                            smtp_conn = open_smtp_client(cfg, timeout=25)
                except Exception as conn_exc:
                    # Failed BEFORE send_message even started -> deterministic failure (0 bytes of message sent)
                    smtp_conn = None
                    delivery_outcome = "failed"
                    diag_err, diag_step = _diagnose_smtp_error(conn_exc, cfg)
                    err_detail = f"{diag_err}（{diag_step}）"

                if delivery_outcome == "server_accepted" and smtp_conn is not None:
                    try:
                        smtp_conn.send_message(msg)
                    except smtplib.SMTPRecipientsRefused as e:
                        delivery_outcome = "failed"
                        bounced_refused = True
                        err_detail = sanitize_secrets(f"收件人被服务器拒收: {e.recipients}", str(cfg.get("password", "")))
                    except (smtplib.SMTPSenderRefused, smtplib.SMTPDataError, smtplib.SMTPAuthenticationError) as e:
                        delivery_outcome = "failed"
                        err_detail = sanitize_secrets(f"发件服务器拒绝投递: {e}", str(cfg.get("password", "")))
                    except (smtplib.SMTPServerDisconnected, TimeoutError, socket.timeout, ConnectionError, OSError) as e:
                        # Connection dropped MID-SEND -> unknown whether remote queued after DATA '.'!
                        # Mark 'uncertain' (待核实) and NEVER auto-resend!
                        try:
                            smtp_conn.close()
                        except Exception:
                            pass
                        smtp_conn = None
                        delivery_outcome = "uncertain"
                        safe_e = sanitize_secrets(str(e), str(cfg.get("password", "")))
                        err_detail = f"投递途中连接中断且结果不明（{safe_e}），已转入“待核实”，禁止自动重发，请先人工核实发件箱记录"
                    except Exception as e:
                        delivery_outcome = "failed"
                        err_detail = sanitize_secrets(f"发送异常: {e}", str(cfg.get("password", "")))

                # Step C: Persist final outcome, update lead/reply status & archive draft ONLY on 'server_accepted'
                with self.write_lock:
                    ledger = _load_ledger(c)
                    job = next((j for j in ledger["jobs"] if j["job_id"] == job_id), None)
                    it_rec = next((x for x in ledger["items"] if x.get("item_id") == item_id), None)
                    ts_done = now()
                    d_str = today()

                    if it_rec:
                        it_rec["outcome"] = delivery_outcome
                        it_rec["outcome_label"] = OUTCOME_LABELS[delivery_outcome]
                        it_rec["timestamp"] = ts_done
                        it_rec["message_id"] = msg["Message-ID"] if delivery_outcome == "server_accepted" else ""
                        it_rec["error"] = err_detail[:280]

                    is_rep = send_mod.is_reply_draft(meta)
                    rows = c.load()
                    leads_map = {r["id"]: r for r in rows}
                    lead, _ = send_mod.find_related_leads(meta, meta.get("to", ""), leads_map)

                    if delivery_outcome == "server_accepted":
                        send_mod.append_log(c, {
                            "sent_at": ts_done,
                            "date": d_str,
                            "lead_id": meta.get("lead_id") or (lead["id"] if lead else ""),
                            "to": meta.get("to", ""),
                            "subject": meta.get("subject", ""),
                            "followup": "reply" if is_rep else str(meta.get("followup", "0")),
                            "message_id": msg["Message-ID"],
                            "draft": dpath.name,
                            "reply_to_id": meta.get("reply_to_id", ""),
                            "outcome": "server_accepted",
                        })
                        if dpath.exists():
                            c.sent_dir.mkdir(parents=True, exist_ok=True)
                            dest = c.sent_dir / f"{d_str}_{dpath.name}"
                            idx = 2
                            while dest.exists():
                                dest = c.sent_dir / f"{d_str}_{idx}_{dpath.name}"
                                idx += 1
                            shutil.move(str(dpath), dest)
                        if not is_rep and lead and lead.get("status") not in ("unsubscribed", "bounced", "replied", "meeting", "won"):
                            lead["status"] = "sent"
                            lead["updated_at"] = ts_done
                            c.save(rows)
                        if is_rep and meta.get("reply_to_id"):
                            inbox_mod.mark_reply_handled(c, meta["reply_to_id"], state="sent", handled_at=ts_done)
                    elif bounced_refused and lead and not is_rep:
                        lead["status"] = "bounced"
                        lead["updated_at"] = ts_done
                        c.save(rows)

                    if job:
                        self._recompute_job_counters_locked(ledger, job)
                    _save_ledger(c, ledger)

                # Step D: Interruptible random delay before next recipient
                if has_more_after and not (ctrl.get("pause") or ctrl.get("cancel") or ctrl.get("abort_on_restart")):
                    lo = float(cfg.get("min_delay") or 0)
                    hi = max(lo, float(cfg.get("max_delay") or lo))
                    wait_sec = random.uniform(lo, hi) if hi > 0 else 0.0
                    end_wait = time.time() + wait_sec
                    while time.time() < end_wait:
                        if ctrl.get("pause") or ctrl.get("cancel") or ctrl.get("abort_on_restart"):
                            return
                        time.sleep(min(0.15, max(0.01, end_wait - time.time())))
        finally:
            if smtp_conn is not None:
                try:
                    smtp_conn.quit()
                except Exception:
                    pass
            with self._lock:
                if self._active_workers.get(job_id) is ctrl:
                    self._active_workers.pop(job_id, None)

    def get_overview_and_history(self, c: Campaign) -> dict:
        self.ensure_recovered(c)
        acct = get_mail_account_view(c)
        cold_q = get_mail_queue(c, "cold")
        reply_q = get_mail_queue(c, "reply")
        ledger = _load_ledger(c)
        jobs = list(reversed(ledger.get("jobs") or []))[:20]
        items = list(reversed(ledger.get("items") or []))[:200]
        active_job = next(
            (j for j in jobs if j.get("status") in ("running", "scheduled", "paused", "missed_schedule")),
            None,
        )
        uncertain_items = [it for it in items if it.get("outcome") == "uncertain" and not it.get("resolved_at")]
        return {
            "account": acct["account"],
            "presets": acct["presets"],
            "statuses": acct["statuses"],
            "timezone": acct["timezone"],
            "cold_queue": cold_q,
            "reply_queue": reply_q,
            "active_job": active_job,
            "jobs": jobs,
            "history": items,
            "uncertain_count": len(uncertain_items),
        }
