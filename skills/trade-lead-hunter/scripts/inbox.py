#!/usr/bin/env python3
"""Inbox fetcher & B2B reply intent recognizer (stdlib only, no LLM API key required).

Connects via IMAP (reusing smtp.json credentials by default, or imap.json / IMAP_* env vars),
matches incoming emails and bounce notices to campaign leads, strips quoted original text so our
own cold-email words don't pollute classification, classifies buyer intent (multilingual),
auto-suppresses bounces & unsubscribes, and queues human replies for deep review by the host AI.

Commands:
  fetch      <campaign> [--days 30] [--max 200] [--folder INBOX]
  import-eml <campaign> <file.eml> [<file2.eml> ...]
  list       <campaign> [--intent interested,question] [--pending-ai] [--json]
  show       <campaign> <reply_id>
  set-intent <campaign> <reply_id> --intent <intent> [--summary ".."] [--status ..]
"""
from __future__ import annotations

import argparse
import csv
import datetime as _dt
import email
import email.policy
import hashlib
import html
import imaplib
import json
import os
import re
import ssl
import sys
from email.header import decode_header
from email.utils import getaddresses, parsedate_to_datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _common import (DEMO_MARKER, Campaign, REPLY_INTENTS, STATUSES,  # noqa: E402
                     add_contact_hold, domain_of, int_range, is_suppressed,
                     join_list, now, parse_email_tokens, split_list)
from _credentials import campaign_cred_key, get_secret, sanitize_secrets  # noqa: E402
from verify_emails import FREE_MAIL_DOMAINS  # noqa: E402

REPLY_FIELDS = [
    "reply_id", "received_at", "lead_id", "company", "from_email", "from_name",
    "subject", "intent", "confidence", "ai_reviewed", "summary", "extracted_contacts",
    "snippet", "message_id", "in_reply_to", "reply_state", "replied_at",
]

INTENT_CN = {
    "interested": "高意向询盘",
    "question": "询问细节",
    "referral": "转交采购/同事",
    "out_of_office": "自动回复/休假",
    "not_interested": "无意向/婉拒",
    "unsubscribe": "退订/要求停发",
    "bounce": "系统退信",
    "needs_review": "待人工/AI确认",
}

SMTP_TO_IMAP = {
    "smtp.gmail.com": "imap.gmail.com",
    "smtp.office365.com": "outlook.office365.com",
    "smtp-mail.outlook.com": "outlook.office365.com",
    "smtp.zoho.com": "imap.zoho.com",
    "smtp.zoho.eu": "imap.zoho.eu",
    "smtp.exmail.qq.com": "imap.exmail.qq.com",
    "smtp.qq.com": "imap.qq.com",
    "smtp.qiye.aliyun.com": "imap.qiye.aliyun.com",
    "smtphz.qiye.163.com": "imaphz.qiye.163.com",
    "smtp.qiye.163.com": "imap.qiye.163.com",
    "smtp.163.com": "imap.163.com",
    "smtp.126.com": "imap.126.com",
}

EMAIL_FIND_RE = re.compile(r"[A-Za-z0-9._%+\-]{1,64}@[A-Za-z0-9.\-]{1,190}\.[A-Za-z]{2,24}")

QUOTE_HEADERS_RE = re.compile(
    r"^(?:"
    r"On .+ wrote:$|"
    r"Am .+ schrieb .+:$|"
    r"Le .+ a écrit\s?:$|"
    r"El .+ escribió:$|"
    r"-{2,}\s*Original Message\s*-{2,}|"
    r"_{4,}|"
    r"From:\s+.+|"
    r"发件人[:：]\s*.+"
    r")",
    re.I,
)

OOO_PATTERNS = [
    r"\bout of (?:the )?office\b", r"\bautomatic reply\b", r"\bauto[- ]?reply\b",
    r"\bon vacation\b", r"\bannual leave\b", r"\baway from (?:my )?(?:desk|office)\b",
    r"\babwesenheitsnotiz\b", r"\baußer haus\b", r"\bausser haus\b",
    r"\babsence du bureau\b", r"\bréponse automatique\b",
    r"\bfuera de la oficina\b", r"\brespuesta automática\b", r"自动回复", r"休假中",
]
UNSUB_PATTERNS = [
    r"\bunsubscribe\b", r"\bremove me\b", r"\bremove my (?:email|address)\b",
    r"\btake me off\b", r"\bstop emailing\b", r"\bstop sending\b",
    r"\bdo not (?:contact|email)\b", r"\bdon'?t (?:contact|email)\b", r"\bnever email\b",
    r"\babmelden\b", r"\baus (?:dem|ihrem) verteiler\b", r"\bkeine weiteren e-?mails\b",
    r"\bdésabonner\b", r"\bdarse de baja\b", r"退订", r"不要再发",
]
OPT_OUT_PHRASES = [
    r"^\s*no[,. ]+thanks\.?\s*$", r"^\s*no thank you\.?\s*$",
]
NOT_INTERESTED_PATTERNS = [
    r"\bno[,. ]+thanks\b", r"\bno thank you\b", r"\bnot interested\b",
    r"\bwe (?:do not|don'?t) need\b", r"\bno need\b", r"\bno demand\b",
    r"\balready have (?:a |our )?supplier", r"\bhappy with our current\b",
    r"\bnot looking for\b", r"\bkein(?:en)? bedarf\b", r"\bkein interesse\b",
    r"\bpas intéressé\b", r"\bno estamos interesados\b", r"暂不需要", r"不考虑",
]
REFERRAL_PATTERNS = [
    r"\bforward(?:ed|ing)? (?:this |your email )?to\b", r"\bcontact my colleague\b",
    r"\bplease contact\b", r"\bin charge of (?:purchasing|buying|procurement)\b",
    r"\bresponsible for (?:purchasing|buying|procurement)\b", r"\breach out to\b",
    r"\bzuständig ist\b", r"\bwenden sie sich (?:bitte )?an\b",
]
INTERESTED_KEYWORDS = [
    ("price list", "报价单"), ("pricelist", "报价单"), ("unit price", "单价"),
    ("quotation", "报价"), ("quote", "报价"), ("how much", "价格"),
    ("catalog", "产品目录"), ("catalogue", "产品目录"), ("brochure", "手册"),
    ("moq", "起订量"), ("minimum order", "起订量"), ("lead time", "交期"),
    ("sample", "样品"), ("datasheet", "规格书"), ("specification", "规格"),
    ("schedule a call", "约电话会议"), ("book a meeting", "约会议"), ("let's talk", "进一步沟通"),
    ("send more info", "索取资料"), ("send details", "索取详情"), ("interested in", "表示感兴趣"),
    ("fob", "FOB报价"), ("cif", "CIF报价"), ("private label", "贴牌定制"), ("oem", "OEM合作"),
    ("preisliste", "报价单(德)"), ("angebot", "报价(德)"), ("katalog", "目录(德)"), ("muster", "样品(德)"),
    ("devis", "报价(法)"), ("tarif", "价格表(法)"), ("catálogo", "目录(西)"), ("cotización", "报价(西)"),
]


def load_imap_config(c: Campaign) -> dict:
    cfg: dict = {}
    if c.smtp.exists():
        s = json.loads(c.smtp.read_text(encoding="utf-8-sig"))
        smtp_host = (s.get("host") or "").strip().lower()
        inferred = s.get("imap_host") or SMTP_TO_IMAP.get(smtp_host, "")
        if not inferred and smtp_host.startswith("smtp."):
            inferred = "imap." + smtp_host[5:]
        cfg = {
            "host": inferred,
            "port": int(s.get("imap_port") or 993),
            "ssl": bool(s.get("imap_ssl", True)),
            "user": s.get("imap_user") or s.get("user", ""),
            "password": s.get("imap_password") or s.get("password", ""),
            "self_email": (s.get("from_email") or s.get("user") or "").lower(),
        }
    if c.imap.exists():
        im = json.loads(c.imap.read_text(encoding="utf-8-sig"))
        for k in ("host", "port", "ssl", "user", "password", "self_email"):
            if k in im and im[k] not in (None, ""):
                cfg[k] = im[k]
    env = {"host": "IMAP_HOST", "port": "IMAP_PORT", "ssl": "IMAP_SSL",
           "user": "IMAP_USER", "password": "IMAP_PASSWORD"}
    for k, var in env.items():
        if os.environ.get(var):
            cfg[k] = os.environ[var]
    if not cfg.get("password") or "YOUR_" in str(cfg.get("password", "")):
        ckey = campaign_cred_key(c.dir)
        sec = get_secret(f"{ckey}:imap") or get_secret(ckey) or os.environ.get("SMTP_PASSWORD", "")
        if sec:
            cfg["password"] = sec
    cfg["port"] = int(cfg.get("port") or 993)
    if isinstance(cfg.get("ssl"), str):
        cfg["ssl"] = cfg["ssl"].lower() in ("1", "true", "yes")
    cfg["self_email"] = (cfg.get("self_email") or cfg.get("user") or "").lower()
    return cfg


def _decode_hdr(val: str | None) -> str:
    if not val:
        return ""
    parts = []
    for chunk, enc in decode_header(val):
        if isinstance(chunk, bytes):
            try:
                parts.append(chunk.decode(enc or "utf-8", errors="replace"))
            except LookupError:
                parts.append(chunk.decode("utf-8", errors="replace"))
        else:
            parts.append(str(chunk))
    return "".join(parts).strip()


def _html_to_text(raw_html: str) -> str:
    t = re.sub(r"(?is)<(script|style).*?>.*?</\1>", " ", raw_html)
    t = re.sub(r"(?i)<br\s*/?>|</p>|</div>|</li>|</tr>", "\n", t)
    t = re.sub(r"<[^>]+>", " ", t)
    return html.unescape(t)


def extract_body(msg: email.message.Message) -> tuple[str, list[str]]:
    """Return (body_text, dsn_failed_recipients)."""
    plain_parts, html_parts, dsn_rcpts = [], [], []
    for part in msg.walk():
        ctype = part.get_content_type()
        disp = str(part.get("Content-Disposition") or "")
        if "attachment" in disp.lower() and ctype not in ("message/delivery-status", "text/plain"):
            continue
        if ctype == "message/delivery-status":
            raw = part.as_bytes().decode("utf-8", errors="replace")
            for m in re.finditer(r"(?:Final|Original)-Recipient\s*:[^;]*;\s*([^\s\r\n]+)", raw, re.I):
                dsn_rcpts.append(m.group(1).strip().lower())
        elif ctype == "text/plain":
            payload = part.get_payload(decode=True)
            if payload is not None:
                cs = part.get_content_charset() or "utf-8"
                try:
                    plain_parts.append(payload.decode(cs, errors="replace"))
                except LookupError:
                    plain_parts.append(payload.decode("utf-8", errors="replace"))
        elif ctype == "text/html":
            payload = part.get_payload(decode=True)
            if payload is not None:
                cs = part.get_content_charset() or "utf-8"
                try:
                    html_parts.append(_html_to_text(payload.decode(cs, errors="replace")))
                except LookupError:
                    html_parts.append(_html_to_text(payload.decode("utf-8", errors="replace")))
    for hdr in ("X-Failed-Recipients", "Final-Recipient"):
        if msg.get(hdr):
            dsn_rcpts += [e.lower() for e in EMAIL_FIND_RE.findall(str(msg.get(hdr)))]
    body = "\n".join(plain_parts) if plain_parts else "\n".join(html_parts)
    body = body.replace("\r\n", "\n").replace("\r", "\n")
    return body.strip(), sorted(set(dsn_rcpts))


def strip_quoted_reply(body: str) -> str:
    """Remove quoted previous messages & our own opt-out footer so only the customer's words remain."""
    out = []
    for line in body.split("\n"):
        s = line.strip()
        if QUOTE_HEADERS_RE.match(s):
            break
        if s == "--":
            break
        if s.startswith(">"):
            continue
        if "just reply \"no thanks\" and i won't email you again" in s.lower():
            continue
        out.append(line)
    cleaned = "\n".join(out).strip()
    return cleaned if cleaned else body[:600].strip()


def is_bounce_message(from_email: str, subject: str, msg: email.message.Message, dsn_rcpts: list[str]) -> bool:
    if dsn_rcpts or msg.get_content_type() == "multipart/report":
        return True
    fl = from_email.lower()
    if any(fl.startswith(p) for p in ("mailer-daemon@", "postmaster@", "mail delivery")):
        return True
    sl = subject.lower()
    return any(k in sl for k in (
        "undeliverable", "delivery status notification", "mail delivery failed",
        "returned mail", "delivery failure", "undelivered mail", "系统退信", "退信通知",
    ))


def classify_reply(
    from_email: str, subject: str, clean_text: str, msg: email.message.Message,
    is_bounce: bool = False, self_email: str = "", known_lead_emails: set[str] | None = None,
) -> dict:
    """Rule-based multilingual B2B intent classifier. Returns {intent, confidence, summary, extracted_contacts}."""
    if is_bounce:
        return {"intent": "bounce", "confidence": "high",
                "summary": "系统退信：目标邮箱不存在或拒收，已自动标记退信并加入黑名单", "extracted_contacts": ""}

    auto_submitted = (msg.get("Auto-Submitted") or "").lower()
    precedence = (msg.get("Precedence") or "").lower()
    hay = f"{subject}\n{clean_text}"
    hay_low = hay.lower()

    # Extract any new third-party emails mentioned in the reply (e.g. colleague referral)
    known = set(known_lead_emails or set()) | {from_email.lower(), self_email.lower()}
    mentioned = sorted({e.lower() for e in EMAIL_FIND_RE.findall(clean_text)} - known)
    contacts_str = ";".join(mentioned[:3])

    if (auto_submitted and auto_submitted != "no") or msg.get("X-Autoreply") or precedence == "auto_reply" \
            or any(re.search(p, hay_low) for p in OOO_PATTERNS):
        return {"intent": "out_of_office", "confidence": "high",
                "summary": "自动回复/休假不在岗，可延后再跟进", "extracted_contacts": contacts_str}

    if any(re.search(p, hay_low) for p in UNSUB_PATTERNS) or any(re.search(p, clean_text.lower()) for p in OPT_OUT_PHRASES):
        return {"intent": "unsubscribe", "confidence": "high",
                "summary": "客户要求退订/停止发信，已自动加入退订黑名单", "extracted_contacts": ""}

    # Check referral BEFORE negative/interested in case they say "I'm not responsible, contact purchasing@..."
    if any(re.search(p, hay_low) for p in REFERRAL_PATTERNS) or (mentioned and len(clean_text) < 400):
        who = f"（推荐联系人：{contacts_str}）" if contacts_str else ""
        return {"intent": "referral", "confidence": "medium",
                "summary": f"转交同事/采购负责人{who}", "extracted_contacts": contacts_str}

    if any(re.search(p, hay_low) for p in NOT_INTERESTED_PATTERNS):
        return {"intent": "not_interested", "confidence": "high",
                "summary": "客户明确表示暂无需求或已有稳定供应商", "extracted_contacts": ""}

    matched_topics = []
    seen_cn = set()
    for kw, cn in INTERESTED_KEYWORDS:
        if re.search(r"\b" + re.escape(kw) + r"\b" if kw.isascii() else re.escape(kw), hay_low):
            if cn not in seen_cn:
                seen_cn.add(cn)
                matched_topics.append(cn)
    if matched_topics:
        return {"intent": "interested", "confidence": "high",
                "summary": "高意向询盘：客户提及 " + "、".join(matched_topics[:4]),
                "extracted_contacts": contacts_str}

    if "?" in clean_text or "？" in clean_text or re.search(r"\b(can you|could you|do you|what is|which)\b", hay_low):
        return {"intent": "question", "confidence": "medium",
                "summary": "客户提出问题或询问产品细节，建议尽快人工/AI回复",
                "extracted_contacts": contacts_str}

    return {"intent": "needs_review", "confidence": "low",
            "summary": "收到客户回信，待阅读确认具体意向", "extracted_contacts": contacts_str}


def load_replies(c: Campaign) -> list[dict]:
    if not c.replies_csv.exists():
        return []
    with open(c.replies_csv, newline="", encoding="utf-8-sig") as f:
        rows = list(csv.DictReader(f))
    for r in rows:
        for k in REPLY_FIELDS:
            r.setdefault(k, "")
    return rows


def save_replies(c: Campaign, rows: list[dict]) -> None:
    c.dir.mkdir(parents=True, exist_ok=True)
    with open(c.replies_csv, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=REPLY_FIELDS, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)


COMPANY_UNSUB_RE = re.compile(
    r"\b(our company|our team|our organization|our organisation|our firm|our domain|entire company|"
    r"anyone at|stop emailing us|unsubscribe us|remove us)\b|我们公司|整家公司|不要再发给我们",
    re.I,
)
PERSONAL_UNSUB_RE = re.compile(
    r"\b(unsubscribe me|remove me|remove my email|remove my address|my email address|my e-mail|"
    r"take me off|delete my email)\b|移除我的邮箱|删除我的邮箱|把我的邮箱|我个人",
    re.I,
)


def detect_unsubscribe_scope(text: str) -> str:
    """Distinguish explicit single-address opt-out ('personal') vs 'company' vs 'ambiguous'."""
    t = (text or "").strip()
    if COMPANY_UNSUB_RE.search(t):
        return "company"
    if PERSONAL_UNSUB_RE.search(t):
        return "personal"
    return "ambiguous"


def _add_suppression(c: Campaign, addr: str) -> None:
    c.add_suppression(addr)


def _recompute_lead_from_replies(
    lead: dict, all_replies: list[dict], forced_status: str | None = None,
    suppressed: set[str] | None = None,
) -> None:
    """Update lead summary/intent/status chronologically; respect personal vs company opt-out on multi-contact leads."""
    supp = suppressed or set()
    all_emails = parse_email_tokens(lead.get("emails", ""), allow_domains=False)[0]
    blocked_emails = [e for e in all_emails if is_suppressed(e, supp)]
    active_emails = [e for e in all_emails if not is_suppressed(e, supp)]
    if blocked_emails and active_emails:
        lead["emails"] = join_list(active_emails + blocked_emails)

    lead_replies = sorted(
        (r for r in all_replies if r.get("lead_id") == lead["id"]),
        key=lambda r: (r.get("received_at", ""), r.get("reply_id", "")),
    )
    unsub_replies = [r for r in lead_replies if r.get("intent") == "unsubscribe"]
    is_unsub = (
        bool(unsub_replies)
        or lead.get("status") == "unsubscribed"
        or lead.get("reply_intent") == "unsubscribe"
        or forced_status == "unsubscribed"
    )
    if is_unsub:
        src = unsub_replies[-1] if unsub_replies else (lead_replies[-1] if lead_replies else None)
        if not active_emails or forced_status == "unsubscribed":
            lead["status"] = "unsubscribed"
            lead["reply_intent"] = "unsubscribe"
            if src:
                lead["reply_summary"] = f"[{src['received_at'][:10]}] {src['summary']}"
            lead["updated_at"] = now()
            return

        # Multi-contact company still has non-suppressed active colleague(s): distinguish personal vs company scope!
        tag = f"受退订限制邮箱: {', '.join(blocked_emails)}"
        if tag not in (lead.get("notes") or ""):
            lead["notes"] = (lead["notes"] + " | " + tag) if lead.get("notes") else tag
        scopes = [detect_unsubscribe_scope(r.get("snippet", "")) for r in unsub_replies] if unsub_replies else ["ambiguous"]
        who_unsub = src["from_email"] if src else ", ".join(blocked_emails)
        if unsub_replies and all(sc == "personal" for sc in scopes):
            # Explicit personal email opt-out: keep colleague(s) contactable, do NOT mark whole company unsubscribed!
            other_replies = [r for r in lead_replies if r.get("intent") != "unsubscribe"]
            if other_replies:
                non_ooo = [r for r in other_replies if r.get("intent") != "out_of_office"]
                chosen = non_ooo[-1] if non_ooo else other_replies[-1]
                lead["reply_intent"] = chosen["intent"]
                lead["reply_summary"] = (
                    f"[{chosen['received_at'][:10]}] {chosen['summary']}（个人邮箱退订已隔离: {who_unsub}）"
                )
            else:
                if lead.get("reply_intent") == "unsubscribe":
                    lead["reply_intent"] = ""
                if lead.get("status") == "unsubscribed":
                    lead["status"] = "new"
                if src:
                    lead["reply_summary"] = f"[{src['received_at'][:10]}] [个人邮箱退订: {who_unsub}] {src['summary']}"
            lead["updated_at"] = now()
            return

        # Scope is ambiguous or mentions 'us'/'company' while other colleagues exist: pause & ask user to confirm!
        add_contact_hold(
            lead,
            f"联系人 {who_unsub} 要求退订，同公司仍有 {', '.join(active_emails)}，请确认仅限制该邮箱还是整家公司",
        )
        if lead.get("reply_intent") == "unsubscribe":
            lead["reply_intent"] = "needs_review"
        if lead.get("status") in ("", "new", "enriched", "scored", "drafted", "unsubscribed"):
            lead["status"] = "skip"
        if src:
            lead["reply_summary"] = f"[{src['received_at'][:10]}] [待确认退订范围: {who_unsub}] {src['summary']}"
        lead["updated_at"] = now()
        return

    if not lead_replies:
        if forced_status:
            lead["status"] = forced_status
            lead["updated_at"] = now()
        return

    non_ooo = [r for r in lead_replies if r.get("intent") != "out_of_office"]
    chosen = non_ooo[-1] if non_ooo else lead_replies[-1]

    if chosen["intent"] == "bounce" and active_emails:
        tag = f"退信失效邮箱: {', '.join(blocked_emails)}"
        if tag not in (lead.get("notes") or ""):
            lead["notes"] = (lead["notes"] + " | " + tag) if lead.get("notes") else tag
        other = [r for r in non_ooo if r.get("intent") != "bounce"]
        if other:
            chosen = other[-1]
        else:
            lead["reply_summary"] = f"[{chosen['received_at'][:10]}] [单个邮箱退信: {chosen['from_email']}] {chosen['summary']}"
            if forced_status:
                lead["status"] = forced_status
            lead["updated_at"] = now()
            return

    lead["reply_intent"] = chosen["intent"]
    lead["reply_summary"] = f"[{chosen['received_at'][:10]}] {chosen['summary']}"

    if forced_status:
        lead["status"] = forced_status
    else:
        cur_st = lead.get("status", "")
        if chosen["intent"] == "bounce":
            if cur_st not in ("won", "meeting", "replied"):
                lead["status"] = "bounced"
        elif chosen["intent"] == "out_of_office":
            pass  # keep 'sent' so follow-up remains possible
        else:
            if cur_st not in ("won", "meeting"):
                lead["status"] = "replied"
    lead["updated_at"] = now()


def process_messages(c: Campaign, raw_messages: list[bytes], self_email: str = "") -> dict:
    """Parse raw RFC822 messages, match to leads/sent_log, classify intent, update leads & replies.csv."""
    c.require()
    c.replies_dir.mkdir(parents=True, exist_ok=True)
    leads = c.load()
    leads_by_id = {r["id"]: r for r in leads}
    lead_by_email: dict[str, dict] = {}
    lead_by_domain: dict[str, dict] = {}
    self_dom = self_email.split("@")[-1] if "@" in self_email else ""

    for r in leads:
        for e in parse_email_tokens(r.get("emails", ""), allow_domains=False)[0]:
            lead_by_email[e.lower()] = r
        dom = (r.get("domain") or domain_of(r.get("website", ""))).lower()
        if dom and dom not in FREE_MAIL_DOMAINS and dom != self_dom:
            lead_by_domain.setdefault(dom, r)

    sent_by_msgid: dict[str, tuple[str, str]] = {}
    if c.sent_log.exists():
        with open(c.sent_log, newline="", encoding="utf-8-sig") as f:
            for row in csv.DictReader(f):
                mid = (row.get("message_id") or "").strip()
                to_e = (row.get("to") or "").strip().lower()
                lid = (row.get("lead_id") or "").strip()
                if mid:
                    sent_by_msgid[mid] = (lid, to_e)
                if to_e and lid and lid in leads_by_id:
                    lead_by_email.setdefault(to_e, leads_by_id[lid])

    existing_replies = load_replies(c)
    seen_msgids = {re.sub(r"\s+", "", r["message_id"]) for r in existing_replies if r.get("message_id")}
    seen_ids = {r["reply_id"] for r in existing_replies}

    stats = {"scanned": len(raw_messages), "matched": 0, "skipped_duplicate": 0,
             "unmatched": 0, "by_intent": {}}

    # Stage 1: parse all messages first, then sort chronologically (oldest -> newest)
    parsed_items = []
    for idx, raw in enumerate(raw_messages):
        msg = email.message_from_bytes(raw, policy=email.policy.default)
        msgid = re.sub(r"\s+", "", str(msg.get("Message-ID") or "")).strip()
        if msgid and msgid in seen_msgids:
            stats["skipped_duplicate"] += 1
            continue

        addrs = getaddresses([str(msg.get("From") or "")])
        from_name, from_email = (_decode_hdr(addrs[0][0]), addrs[0][1].strip().lower()) if addrs else ("", "")
        if self_email and from_email == self_email:
            continue

        raw_date_hdr = str(msg.get("Date") or "").strip()
        try:
            dt = parsedate_to_datetime(raw_date_hdr)
            if dt.tzinfo is not None:
                dt = dt.astimezone().replace(tzinfo=None)
            recv_at = dt.replace(microsecond=0).isoformat(sep=" ")
        except Exception:
            recv_at = now()
        parsed_items.append((recv_at, idx, msg, msgid, from_name, from_email, raw_date_hdr))

    parsed_items.sort(key=lambda x: (x[0], x[1]))
    touched_leads: dict[str, dict] = {}

    for recv_at, _, msg, msgid, from_name, from_email, raw_date_hdr in parsed_items:
        if msgid and msgid in seen_msgids:
            stats["skipped_duplicate"] += 1
            continue

        subject = _decode_hdr(str(msg.get("Subject") or ""))
        in_reply_to = (str(msg.get("In-Reply-To") or "")).strip()
        refs = [x.strip() for x in str(msg.get("References") or "").split() if x.strip()]
        body, dsn_rcpts = extract_body(msg)
        bounce = is_bounce_message(from_email, subject, msg, dsn_rcpts)

        matched_lead: dict | None = None
        bounced_addr = ""

        # 1) Match by In-Reply-To / References -> sent_log Message-ID
        for ref in ([in_reply_to] if in_reply_to else []) + refs:
            if ref in sent_by_msgid:
                lid, to_e = sent_by_msgid[ref]
                matched_lead = leads_by_id.get(lid) or lead_by_email.get(to_e)
                if bounce:
                    bounced_addr = to_e
                break

        # 2) Bounce matching by DSN recipients or body scan against known lead emails
        if bounce and not matched_lead:
            candidates = list(dsn_rcpts) + [e.lower() for e in EMAIL_FIND_RE.findall(body)]
            for cand in candidates:
                if cand in lead_by_email:
                    matched_lead = lead_by_email[cand]
                    bounced_addr = cand
                    break

        # 3) Match by sender email or corporate sender domain
        if not matched_lead and not bounce and from_email:
            matched_lead = lead_by_email.get(from_email)
            if not matched_lead:
                fdom = from_email.split("@")[-1]
                if fdom not in FREE_MAIL_DOMAINS and fdom != self_dom:
                    matched_lead = lead_by_domain.get(fdom)

        if not matched_lead:
            stats["unmatched"] += 1
            continue

        clean_text = body if bounce else strip_quoted_reply(body)
        norm_clean = re.sub(r"\s+", " ", clean_text).strip()[:500]
        dedupe_basis = msgid or f"{from_email}|{subject}|{raw_date_hdr}|{norm_clean}"
        digest = hashlib.sha1(dedupe_basis.encode("utf-8", "replace")).hexdigest()[:10]
        reply_id = f"{matched_lead['id']}_{digest}"
        if reply_id in seen_ids:
            stats["skipped_duplicate"] += 1
            continue

        known_emails = set(e.lower() for e in split_list(matched_lead.get("emails", "")))
        cls = classify_reply(from_email, subject, clean_text, msg, is_bounce=bounce,
                             self_email=self_email, known_lead_emails=known_emails)
        intent = cls["intent"]
        if intent == "not_interested" and re.search(r"\bno[,. ]+thanks\b|\bno thank you\b", clean_text.lower()):
            intent = "unsubscribe"
            cls["summary"] = "客户回复 no thanks 退订，已自动加入退订黑名单"

        # Step A: ALWAYS write suppression list FIRST as an independent contact block
        if intent == "unsubscribe":
            _add_suppression(c, from_email)
        elif intent == "bounce" and bounced_addr:
            _add_suppression(c, bounced_addr)

        record = {
            "reply_id": reply_id,
            "received_at": recv_at,
            "lead_id": matched_lead["id"],
            "company": matched_lead.get("company", ""),
            "from_email": bounced_addr if (bounce and bounced_addr) else from_email,
            "from_name": from_name,
            "subject": subject[:200],
            "intent": intent,
            "confidence": cls["confidence"],
            "ai_reviewed": "yes" if intent in ("bounce", "out_of_office", "unsubscribe") else "no",
            "summary": cls["summary"],
            "extracted_contacts": cls["extracted_contacts"],
            "snippet": re.sub(r"\s+", " ", clean_text)[:240],
            "message_id": msgid,
            "in_reply_to": in_reply_to,
            "reply_state": "",
            "replied_at": "",
        }
        (c.replies_dir / f"{reply_id}.json").write_text(
            json.dumps(dict(record, body=body, clean_body=clean_text), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        existing_replies.append(record)
        if msgid:
            seen_msgids.add(msgid)
        seen_ids.add(reply_id)

        if cls["extracted_contacts"] and intent != "unsubscribe":
            existing_e = split_list(matched_lead.get("emails", ""))
            for ne in split_list(cls["extracted_contacts"]):
                if ne.lower() not in {x.lower() for x in existing_e}:
                    existing_e.insert(0, ne)
            matched_lead["emails"] = ";".join(existing_e)

        touched_leads[matched_lead["id"]] = matched_lead
        stats["matched"] += 1
        stats["by_intent"][intent] = stats["by_intent"].get(intent, 0) + 1

    # Step B: Recompute each touched lead's state chronologically with sticky unsubscribe protection
    supp_set = c.suppressed()
    for lead in touched_leads.values():
        _recompute_lead_from_replies(lead, existing_replies, suppressed=supp_set)

    existing_replies.sort(key=lambda r: r.get("received_at", ""), reverse=True)
    save_replies(c, existing_replies)
    c.save(leads)
    return stats


def fetch_imap_raw(cfg: dict, days: int = 30, max_msgs: int = 200, folder: str = "INBOX") -> list[bytes]:
    for k in ("host", "user", "password"):
        if not cfg.get(k) or "YOUR_" in str(cfg.get(k)):
            sys.exit(f"IMAP '{k}' 未配置。请先填写 smtp.json（会自动推导 IMAP 服务器）或 imap.json。")
    try:
        if cfg.get("ssl", True):
            ctx = ssl.create_default_context()
            conn: imaplib.IMAP4 = imaplib.IMAP4_SSL(cfg["host"], int(cfg["port"]), ssl_context=ctx)
        else:
            conn = imaplib.IMAP4(cfg["host"], int(cfg["port"]))
        conn.login(cfg["user"], cfg["password"])
    except imaplib.IMAP4.error as e:
        safe_e = sanitize_secrets(str(e), str(cfg.get("password", "")))
        sys.exit(f"IMAP 登录失败：{safe_e}\n请检查邮箱账号、授权码以及是否已在邮箱后台开启 IMAP 服务。")
    except OSError as e:
        safe_e = sanitize_secrets(str(e), str(cfg.get("password", "")))
        sys.exit(f"无法连接 IMAP 服务器 {cfg['host']}:{cfg['port']}：{safe_e}")

    try:
        # NetEase 163 / qiye.163 requires RFC 2971 IMAP ID before SELECT
        try:
            imaplib.Commands.setdefault("ID", ("AUTH", "SELECTED"))
            conn._simple_command("ID", '("name" "TradeLeadHunter" "version" "1.0")')
        except Exception:
            pass
        typ, _ = conn.select(folder, readonly=True)
        if typ != "OK":
            sys.exit(f"无法打开收件箱文件夹 {folder}")
        since = (_dt.date.today() - _dt.timedelta(days=days)).strftime("%d-%b-%Y")
        typ, data = conn.search(None, f"(SINCE {since})")
        if typ != "OK" or not data or not data[0]:
            return []
        nums = data[0].split()[-max_msgs:]
        out: list[bytes] = []
        for num in reversed(nums):
            typ, msg_data = conn.fetch(num, "(BODY.PEEK[])")
            if typ == "OK" and msg_data:
                for item in msg_data:
                    if isinstance(item, tuple) and isinstance(item[1], (bytes, bytearray)):
                        out.append(bytes(item[1]))
                        break
        return out
    finally:
        try:
            conn.logout()
        except Exception:
            pass


def cmd_fetch(a):
    c = Campaign(a.campaign)
    c.require()
    if (c.dir / DEMO_MARKER).exists():
        sys.exit("示例项目（.demo_campaign）仅供预览体验，禁止连接真实 IMAP 邮箱。")
    cfg = load_imap_config(c)
    raw = fetch_imap_raw(cfg, days=a.days, max_msgs=a.max, folder=a.folder)
    stats = process_messages(c, raw, self_email=cfg.get("self_email", ""))
    print(json.dumps(stats, ensure_ascii=False))


def cmd_import_eml(a):
    c = Campaign(a.campaign)
    c.require()
    cfg = load_imap_config(c)
    raws = [Path(p).read_bytes() for p in a.files]
    stats = process_messages(c, raws, self_email=cfg.get("self_email", ""))
    print(json.dumps(stats, ensure_ascii=False))


def cmd_list(a):
    c = Campaign(a.campaign)
    c.require()
    rows = load_replies(c)
    if a.intent:
        allowed = set(a.intent.split(","))
        rows = [r for r in rows if r["intent"] in allowed]
    if a.pending_ai:
        rows = [r for r in rows if r.get("ai_reviewed") != "yes"]
    if a.json:
        print(json.dumps(rows, ensure_ascii=False, indent=2))
        return
    for r in rows:
        label = INTENT_CN.get(r["intent"], r["intent"])
        print(f"[{label:8}] {r['received_at']} | {r['reply_id']:28} | {r['from_email']:28} | {r['summary']}")
    print(f"({len(rows)} replies)")


def cmd_show(a):
    c = Campaign(a.campaign)
    c.require()
    p = c.replies_dir / f"{a.reply_id}.json"
    if not p.exists():
        sys.exit(f"Reply not found: {a.reply_id}")
    d = json.loads(p.read_text(encoding="utf-8"))
    for k in ("reply_id", "received_at", "lead_id", "company", "from_name", "from_email",
              "subject", "intent", "confidence", "ai_reviewed", "summary", "extracted_contacts"):
        if d.get(k):
            print(f"{k:18}: {d[k]}")
    print("\n--- Clean Reply Body ---\n" + (d.get("clean_body") or d.get("body") or ""))


def mark_reply_handled(c: Campaign, reply_id: str, state: str = "sent", handled_at: str = "") -> dict | None:
    """Record reply completion against the original reply_id so it exits '今日必回' without muting future emails."""
    rid = (reply_id or "").strip()
    if not rid:
        return None
    ts = handled_at or now()
    rows = load_replies(c)
    rec = next((r for r in rows if r.get("reply_id") == rid), None)
    if not rec:
        return None
    rec["reply_state"] = state
    rec["replied_at"] = ts
    save_replies(c, rows)
    detail_path = c.replies_dir / f"{rid}.json"
    if detail_path.exists():
        try:
            d = json.loads(detail_path.read_text(encoding="utf-8"))
            d["reply_state"] = state
            d["replied_at"] = ts
            detail_path.write_text(json.dumps(d, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception:
            pass
    return rec


def set_reply_intent(
    c: Campaign, reply_id: str, intent: str, summary: str | None = None, status: str | None = None,
) -> dict:
    if intent not in REPLY_INTENTS or not intent:
        raise ValueError(f"Invalid intent: {intent}. Allowed: {', '.join(x for x in REPLY_INTENTS if x)}")
    if status and status not in STATUSES:
        raise ValueError(f"Invalid status: {status}")
    rows = load_replies(c)
    rec = next((r for r in rows if r["reply_id"] == reply_id), None)
    if not rec:
        raise LookupError(f"Reply not found: {reply_id}")
    rec["intent"] = intent
    rec["ai_reviewed"] = "yes"
    if summary is not None:
        rec["summary"] = summary.strip()
    save_replies(c, rows)

    detail_path = c.replies_dir / f"{reply_id}.json"
    if detail_path.exists():
        d = json.loads(detail_path.read_text(encoding="utf-8"))
        d["intent"] = intent
        d["ai_reviewed"] = "yes"
        if summary is not None:
            d["summary"] = summary.strip()
        detail_path.write_text(json.dumps(d, ensure_ascii=False, indent=2), encoding="utf-8")

    leads = c.load()
    lead = next((l for l in leads if l["id"] == rec["lead_id"]), None)
    # Write suppression FIRST, respecting single-sender vs explicit company-wide status
    if intent == "unsubscribe" or status == "unsubscribed":
        _add_suppression(c, rec["from_email"])
        if lead and lead.get("emails"):
            lead_addrs = parse_email_tokens(lead["emails"], allow_domains=False)[0]
            if status == "unsubscribed" or len(lead_addrs) <= 1:
                c.add_suppression(*lead_addrs)
    elif intent == "bounce" or status == "bounced":
        _add_suppression(c, rec["from_email"])
        if lead and lead.get("emails"):
            lead_addrs = parse_email_tokens(lead["emails"], allow_domains=False)[0]
            if len(lead_addrs) == 1:
                c.add_suppression(lead_addrs[0])

    if lead:
        forced = "unsubscribed" if status == "unsubscribed" else status
        _recompute_lead_from_replies(lead, rows, forced_status=forced, suppressed=c.suppressed())
        c.save(leads)
    return rec


def cmd_set_intent(a):
    c = Campaign(a.campaign)
    c.require()
    try:
        rec = set_reply_intent(c, a.reply_id, a.intent, summary=a.summary, status=a.status)
    except (ValueError, LookupError) as e:
        sys.exit(str(e))
    print(f"updated {rec['reply_id']} -> intent={rec['intent']} summary={rec['summary']}")


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("fetch"); s.add_argument("campaign")
    s.add_argument("--days", type=int_range(1, 365), default=30)
    s.add_argument("--max", type=int_range(1, 2000), default=200)
    s.add_argument("--folder", default="INBOX")
    s.set_defaults(fn=cmd_fetch)

    s = sub.add_parser("import-eml"); s.add_argument("campaign"); s.add_argument("files", nargs="+")
    s.set_defaults(fn=cmd_import_eml)

    s = sub.add_parser("list"); s.add_argument("campaign")
    s.add_argument("--intent"); s.add_argument("--pending-ai", action="store_true")
    s.add_argument("--json", action="store_true")
    s.set_defaults(fn=cmd_list)

    s = sub.add_parser("show"); s.add_argument("campaign"); s.add_argument("reply_id")
    s.set_defaults(fn=cmd_show)

    s = sub.add_parser("set-intent"); s.add_argument("campaign"); s.add_argument("reply_id")
    s.add_argument("--intent", required=True)
    s.add_argument("--summary"); s.add_argument("--status")
    s.set_defaults(fn=cmd_set_intent)

    a = p.parse_args()
    a.fn(a)


if __name__ == "__main__":
    main()
