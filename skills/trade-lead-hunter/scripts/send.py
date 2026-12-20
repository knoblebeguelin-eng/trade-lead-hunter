#!/usr/bin/env python3
"""Validate outreach drafts and send them via SMTP — safely.

Default is a DRY RUN (validates every draft and shows what would be sent). Real sending only with
--send. Enforces suppression list, no duplicate sends, daily cap, random delays, opt-out footer.

  python send.py trade-leads/<c>                      # dry run
  python send.py trade-leads/<c> --test-to me@x.com   # send the first draft to yourself only
  python send.py trade-leads/<c> --send --limit 20    # real send

SMTP settings: <campaign>/smtp.json (see templates/smtp.example.json) or env vars
SMTP_HOST, SMTP_PORT, SMTP_USER, SMTP_PASSWORD, SMTP_SSL, SMTP_FROM_EMAIL, SMTP_FROM_NAME.
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import random
import re
import shutil
import smtplib
import ssl
import sys
import time
from email.message import EmailMessage
from email.utils import formataddr, formatdate, make_msgid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _common import (DEMO_MARKER, Campaign, domain_of, has_contact_hold,  # noqa: E402
                     int_range, is_suppressed, normalize_status, now,
                     parse_email_tokens, split_list, today)
from _credentials import campaign_cred_key, get_secret, sanitize_secrets  # noqa: E402
from verify_emails import FREE_MAIL_DOMAINS, check_syntax_and_policy  # noqa: E402

EMAIL_RE = re.compile(r"^[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,24}$")
BLOCKED_LOCAL = ("noreply", "no-reply", "donotreply", "privacy", "datenschutz", "abuse", "postmaster",
                 "jobs", "career", "careers", "bewerbung", "gdpr", "dpo")
SPAMMY = re.compile(
    r"(?<!-)\bfree\b(?!-)|\b(guarantee|100%|act now|best price|cheapest|risk[- ]free|click here|winner)\b|!!|\$\$",
    re.I,
)
LOG_FIELDS = ["sent_at", "date", "lead_id", "to", "subject", "followup", "message_id", "draft", "reply_to_id", "outcome"]
DEFAULTS = {"port": 465, "ssl": True, "daily_cap": 30, "min_delay": 45, "max_delay": 120,
            "optout_text": "If this isn't relevant, just reply \"no thanks\" and I won't email you again.",
            "reply_to": "", "bcc_self": False, "signature": ""}
GROUP_LABELS = {"pass": "检查通过", "risky": "存在风险", "blocked": "禁止发送"}


def load_config(c: Campaign, allow_invalid: bool = False) -> dict:
    cfg = dict(DEFAULTS)
    if c.smtp.exists():
        cfg.update(json.loads(c.smtp.read_text(encoding="utf-8-sig")))
    env = {"host": "SMTP_HOST", "port": "SMTP_PORT", "user": "SMTP_USER", "password": "SMTP_PASSWORD",
           "ssl": "SMTP_SSL", "from_email": "SMTP_FROM_EMAIL", "from_name": "SMTP_FROM_NAME"}
    for k, var in env.items():
        if os.environ.get(var):
            cfg[k] = os.environ[var]
    if not cfg.get("password") or "YOUR_" in str(cfg.get("password", "")):
        sec = get_secret(campaign_cred_key(c.dir))
        if sec:
            cfg["password"] = sec
    if isinstance(cfg.get("starttls"), str):
        cfg["starttls"] = cfg["starttls"].lower() in ("1", "true", "yes")
    if cfg.get("port") in (None, ""):
        cfg["port"] = 465
    if isinstance(cfg.get("ssl"), str):
        cfg["ssl"] = cfg["ssl"].lower() in ("1", "true", "yes")
    cfg["from_email"] = cfg.get("from_email") or cfg.get("user", "")
    if allow_invalid:
        validated, _ = validate_config_dict(cfg)
        return validated
    return validate_config(cfg)


def validate_config_dict(cfg: dict) -> tuple[dict, list[str]]:
    """Validate numeric limits and return (normalized_cfg, problems) without calling sys.exit."""
    out = dict(cfg)
    problems: list[str] = []

    def num(key, kind, lo, hi=None):
        raw = out.get(key)
        try:
            if isinstance(raw, bool):
                raise ValueError
            v = kind(raw)
            if v != v:  # NaN
                raise ValueError
        except (TypeError, ValueError):
            problems.append(f"'{key}' must be a number, got {raw!r}")
            return
        if kind is int and isinstance(raw, float) and raw != int(raw):
            problems.append(f"'{key}' must be a whole number, got {raw!r}")
            return
        if v < lo or (hi is not None and v > hi):
            problems.append(f"'{key}' must be between {lo} and {hi}, got {raw!r}")
            return
        out[key] = v

    num("port", int, 1, 65535)
    num("daily_cap", int, 1, 2000)
    num("min_delay", float, 0, 3600)
    num("max_delay", float, 0, 3600)
    if not problems and out["max_delay"] < out["min_delay"]:
        problems.append(f"'max_delay' ({out['max_delay']}) must be >= 'min_delay' ({out['min_delay']})")
    return out, problems


def validate_config(cfg: dict) -> dict:
    """Reject zero/negative/non-numeric limits instead of silently misbehaving."""
    out, problems = validate_config_dict(cfg)
    if problems:
        sys.exit("Invalid smtp.json settings:\n  - " + "\n  - ".join(problems))
    return out


def parse_draft(path: Path) -> tuple[dict, str]:
    text = path.read_text(encoding="utf-8-sig").replace("\r\n", "\n")
    meta: dict = {}
    if text.startswith("---\n"):
        end = text.find("\n---", 4)
        if end != -1:
            for line in text[4:end].splitlines():
                if ":" in line:
                    k, v = line.split(":", 1)
                    meta[k.strip().lower()] = v.strip().strip('"').strip("'")
            text = text[end + 4:].lstrip("\n")
    return meta, text.strip() + "\n"


def read_log(c: Campaign) -> list[dict]:
    if not c.sent_log.exists():
        return []
    with open(c.sent_log, newline="", encoding="utf-8-sig") as f:
        return list(csv.DictReader(f))


def append_log(c: Campaign, row: dict) -> None:
    new = not c.sent_log.exists()
    full_row = {k: row.get(k, "") for k in LOG_FIELDS}
    if not full_row["outcome"]:
        full_row["outcome"] = "server_accepted"
    with open(c.sent_log, "a", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=LOG_FIELDS, extrasaction="ignore")
        if new:
            w.writeheader()
        w.writerow(full_row)


def load_uncertain_keys(c: Campaign) -> set[str]:
    """Return recipient addresses and draft names currently locked in 'uncertain' (待核实) state."""
    p = c.dir / "mail_ledger.json"
    if not p.exists():
        return set()
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        items = data.get("items") if isinstance(data, dict) else []
        keys: set[str] = set()
        for it in (items or []):
            if isinstance(it, dict) and it.get("outcome") == "uncertain" and not it.get("resolved_at"):
                if it.get("to"):
                    keys.add(str(it["to"]).strip().lower())
                if it.get("draft"):
                    keys.add(f"draft:{it['draft']}")
                if it.get("delivery_key"):
                    keys.add(f"dkey:{it['delivery_key']}")
        return keys
    except Exception:
        return set()


def _record_cli_uncertain(c: Campaign, draft_name: str, meta: dict, err_text: str) -> None:
    p = c.dir / "mail_ledger.json"
    try:
        data = json.loads(p.read_text(encoding="utf-8")) if p.exists() else {"items": [], "jobs": []}
    except Exception:
        data = {"items": [], "jobs": []}
    kind = "reply" if is_reply_draft(meta) else "cold"
    to_low = (meta.get("to") or "").strip().lower()
    sub_key = meta.get("reply_to_id", "") if kind == "reply" else str(meta.get("followup", "0"))
    data.setdefault("items", []).append({
        "item_id": f"cli_uncertain_{int(time.time() * 1000)}",
        "job_id": "cli",
        "draft": draft_name,
        "kind": kind,
        "lead_id": meta.get("lead_id", ""),
        "to": meta.get("to", ""),
        "subject": meta.get("subject", ""),
        "followup": "reply" if kind == "reply" else str(meta.get("followup", "0")),
        "reply_to_id": meta.get("reply_to_id", ""),
        "delivery_key": f"{kind}:{to_low}:{sub_key}",
        "outcome": "uncertain",
        "outcome_label": "待核实",
        "timestamp": now(),
        "error": sanitize_secrets(err_text)[:240],
        "resolved_at": "",
    })
    p.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def find_related_leads(meta: dict, to: str, leads: dict[str, dict]) -> tuple[dict | None, list[dict]]:
    """Match lead by lead_id, exact recipient email, AND corporate domain so unbound drafts cannot bypass holds."""
    lid = (meta.get("lead_id") or "").strip()
    primary = leads.get(lid) if lid else None
    to_low = (to or "").strip().lower()
    to_dom = to_low.split("@")[-1] if "@" in to_low else ""
    corp_dom = to_dom if (to_dom and to_dom not in FREE_MAIL_DOMAINS) else ""

    related: list[dict] = []
    seen_ids: set[str] = set()
    if primary:
        related.append(primary)
        seen_ids.add(primary["id"])

    exact_email_match = None
    domain_match = None
    for r in leads.values():
        rid = r.get("id", "")
        addrs = [e.lower() for e in parse_email_tokens(r.get("emails", ""), allow_domains=False)[0]]
        r_dom = (r.get("domain") or domain_of(r.get("website", ""))).lower()
        is_exact = bool(to_low and to_low in addrs)
        is_dom = bool(corp_dom and r_dom and r_dom == corp_dom)
        if is_exact and exact_email_match is None:
            exact_email_match = r
        if is_dom and domain_match is None:
            domain_match = r
        if (is_exact or is_dom) and rid not in seen_ids:
            related.append(r)
            seen_ids.add(rid)

    best = primary or exact_email_match or domain_match
    return best, related


def load_verified_map(c: Campaign) -> dict:
    if not c.email_verify_json.exists():
        return {}
    try:
        return json.loads(c.email_verify_json.read_text(encoding="utf-8"))
    except Exception:
        return {}


def load_replies_map(c: Campaign) -> dict[str, dict]:
    if not c.replies_csv.exists():
        return {}
    try:
        with open(c.replies_csv, newline="", encoding="utf-8-sig") as f:
            return {r["reply_id"]: r for r in csv.DictReader(f) if r.get("reply_id")}
    except Exception:
        return {}


def is_reply_draft(meta: dict) -> bool:
    return (meta.get("kind") or "cold").strip().lower() == "reply"


def validate(
    path: Path, meta: dict, body: str, leads: dict, log: list[dict], suppressed: set,
    verified_map: dict | None = None, replies_map: dict[str, dict] | None = None,
    is_demo: bool = False, uncertain_keys: set[str] | None = None,
) -> tuple[list, list]:
    errors, warnings = [], []
    if is_demo:
        errors.append("demo project is preview-only (sending is disabled)")
    kind = (meta.get("kind") or "cold").strip().lower()
    if kind not in ("cold", "reply"):
        errors.append(f"invalid draft kind '{kind}' (allowed: cold, reply)")
    is_reply = (kind == "reply")

    to = meta.get("to", "")
    lead, related_leads = find_related_leads(meta, to, leads)
    if meta.get("lead_id") and not leads.get(meta["lead_id"]):
        warnings.append(f"lead_id '{meta['lead_id']}' not found in leads.csv")

    if uncertain_keys is None and path.parent.parent.exists():
        uncertain_keys = load_uncertain_keys(Campaign(path.parent.parent))
    uncertain_keys = uncertain_keys or set()

    if not to:
        errors.append("missing 'to'")
    elif not EMAIL_RE.match(to) or "," in to or ";" in to:
        errors.append(f"invalid single address in 'to': {to}")
    else:
        to_low = to.lower()
        local = to_low.split("@")[0]
        pol = check_syntax_and_policy(to)
        if any(local.startswith(b) for b in BLOCKED_LOCAL) or pol["reason"] == "blocked_role":
            errors.append(f"address type should not be cold-emailed: {to}")
        elif pol["status"] == "invalid":
            if is_demo and pol["reason"] == "placeholder_domain":
                warnings.append(f"demo placeholder domain (.example): {to}")
            else:
                sug = f" (did you mean {pol['suggestion']}?)" if pol.get("suggestion") else ""
                errors.append(f"email verification failed ({pol['reason']}): {to}{sug}")
        elif verified_map and to_low in verified_map:
            vr = verified_map[to_low]
            if vr.get("status") == "invalid":
                errors.append(f"email domain cannot receive mail ({vr.get('reason', 'invalid')}): {to}")
            elif vr.get("status") == "risky":
                warnings.append(f"email domain has no MX record ({vr.get('reason', 'risky')}); bounce risk")
        elif lead and lead.get("email_check") in ("invalid", "risky"):
            if lead.get("email_check") == "invalid":
                errors.append(f"email domain cannot receive mail (invalid): {to}")
            else:
                warnings.append(f"email domain has no MX record (risky); bounce risk")
        if is_suppressed(to, suppressed):
            errors.append(f"suppressed: {to}")
        if to_low in uncertain_keys or f"draft:{path.name}" in uncertain_keys:
            errors.append(f"previous delivery to {to} is pending manual verification (待核实); automatic resend is disabled")
    if not meta.get("subject"):
        errors.append("missing 'subject'")

    # Enforce pause holds, unrecognized statuses, and company restrictions across ALL related leads
    # (so omitting lead_id in a draft can NEVER bypass a company pause hold or unsubscribed status!)
    hold_hit = ""
    unknown_st_hit = ""
    blocked_st_hit = ""
    for rel in related_leads:
        rel_st, rel_known = normalize_status(rel.get("status", "")) if rel.get("status") else ("", True)
        rel_hold = has_contact_hold(rel)
        if not rel_known and not unknown_st_hit:
            unknown_st_hit = f"lead '{rel.get('id')}' has unrecognized status '{rel['status']}' (paused until reviewed)"
        if rel_hold and not hold_hit:
            hold_hit = f"lead is paused pending review ({rel_hold})"
        rel_addrs = [e.lower() for e in parse_email_tokens(rel.get("emails", ""), allow_domains=False)[0]]
        is_direct_lead = (rel is lead) or (to.lower() in rel_addrs if to else False)
        if rel_st == "unsubscribed" and not blocked_st_hit:
            blocked_st_hit = "lead status is 'unsubscribed'"
        elif is_direct_lead and rel_st in ("bounced", "skip") and not blocked_st_hit:
            blocked_st_hit = f"lead status is '{rel_st}'"

    lead_st = normalize_status(lead.get("status", ""))[0] if (lead and lead.get("status")) else ""
    if replies_map is None and path.parent.parent.exists():
        replies_map = load_replies_map(Campaign(path.parent.parent))
    replies_map = replies_map or {}

    if unknown_st_hit:
        errors.append(unknown_st_hit)
    elif hold_hit:
        errors.append(hold_hit)
    elif blocked_st_hit:
        errors.append(blocked_st_hit)
    elif is_reply:
        rid = (meta.get("reply_to_id") or "").strip()
        if not rid:
            errors.append("manual reply draft missing 'reply_to_id' linking to an inbox reply")
        elif rid not in replies_map:
            errors.append(f"reply_to_id '{rid}' not found in campaign inbox")
        else:
            orig = replies_map[rid]
            if orig.get("lead_id") and meta.get("lead_id") and orig["lead_id"] != meta["lead_id"]:
                errors.append(f"reply_to_id '{rid}' belongs to '{orig['lead_id']}', not '{meta['lead_id']}'")
            orig_sender = (orig.get("from_email") or "").strip().lower()
            referred = parse_email_tokens(orig.get("extracted_contacts", ""), allow_domains=False)[0]
            to_low = to.lower()
            if to_low:
                if to_low == orig_sender:
                    pass
                elif to_low in referred:
                    confirmed = (meta.get("confirmed_referral") or "").strip().lower() in ("1", "true", "yes")
                    if not confirmed:
                        errors.append(
                            f"recipient {to} is a referred new contact (original sender: {orig_sender}); "
                            f"confirm referral first (set confirmed_referral: yes)"
                        )
                else:
                    errors.append(f"recipient {to} does not match original inquiry sender ({orig_sender})")
    else:
        declined = False
        if lead and (lead.get("reply_intent") or "").strip().lower() == "not_interested":
            declined = True
        if not declined and to:
            to_low = to.lower()
            for rep in replies_map.values():
                if rep.get("intent") == "not_interested":
                    if (rep.get("from_email") or "").strip().lower() == to_low or (
                        lead and rep.get("lead_id") == lead.get("id")
                    ):
                        declined = True
                        break
        if declined:
            errors.append(f"contact explicitly declined further outreach (not_interested): {to}")
        elif lead and lead_st in ("replied", "meeting", "won"):
            errors.append(f"lead status is '{lead_st}'")
        followup = int(meta.get("followup") or 0)
        prev = [r for r in log if r["to"].lower() == to.lower() and r.get("followup") != "reply"]
        if prev and followup == 0:
            errors.append(f"already emailed {to} on {prev[-1]['date']} (set followup: 1 for a follow-up)")
        elif not prev and followup == 0 and lead and lead_st == "sent":
            errors.append(f"lead '{lead['id']}' is marked 'sent' without local send log (needs review before cold send)")
        if followup and not prev:
            warnings.append("follow-up draft but no previous email logged to this address")
        if followup and prev and prev[-1]["date"] == today():
            errors.append("follow-up on the same day as previous email")

    words = len(re.findall(r"\w+", body))
    if not is_reply and words > 180:
        warnings.append(f"long body ({words} words; aim for 60-120)")
    if words < (8 if is_reply else 25):
        warnings.append(f"very short body ({words} word{'' if words == 1 else 's'})")
    if SPAMMY.search(meta.get("subject", "") + " " + body):
        warnings.append("spam-trigger wording found")
    if re.search(r"\{[A-Za-z_ ]+\}|\[(?:name|company|your name)\]", body + meta.get("subject", ""), re.I):
        errors.append("unfilled template placeholder in subject/body")
    if len(re.findall(r"https?://", body)) > 2:
        warnings.append("more than 2 links")
    paras = [p for p in body.split("\n\n") if p.strip()]
    wrapped = [p for p in paras[:-1] if any(len(l) > 40 and not re.search(r"[.!?:,;)]$", l.strip())
                                            for l in p.strip().split("\n")[:-1])]
    if wrapped:
        warnings.append("paragraph looks hard-wrapped (put each paragraph on ONE line, or it breaks mid-sentence in mail apps)")
    return errors, warnings


def classify_campaign_drafts(c: Campaign, kind_filter: str | None = None) -> list[dict]:
    """Shared 3-tier draft classifier ('pass' / 'risky' / 'blocked') used by Dashboard & CLI send.py."""
    if not c.drafts.exists():
        return []
    leads = {r["id"]: r for r in c.load()}
    log = read_log(c)
    suppressed = c.suppressed()
    verified_map = load_verified_map(c)
    replies_map = load_replies_map(c)
    uncertain_keys = load_uncertain_keys(c)
    is_demo = (c.dir / DEMO_MARKER).exists()

    out: list[dict] = []
    seen_by_kind: dict[str, set[str]] = {"cold": set(), "reply": set()}
    for p in sorted(c.drafts.glob("*.md")):
        meta, body = parse_draft(p)
        kind = "reply" if is_reply_draft(meta) else "cold"
        if kind_filter and kind != kind_filter:
            continue
        errs, warns = validate(
            p, meta, body, leads, log, suppressed, verified_map, replies_map,
            is_demo=is_demo, uncertain_keys=uncertain_keys,
        )
        to_low = (meta.get("to") or "").strip().lower()
        if to_low and to_low in seen_by_kind[kind]:
            errs.append(f"another draft in this batch is already addressed to {meta['to']}")
        if to_low and not errs:
            seen_by_kind[kind].add(to_low)

        group = "blocked" if errs else ("risky" if warns else "pass")
        lead, _ = find_related_leads(meta, meta.get("to", ""), leads)
        orig_rep = replies_map.get(meta.get("reply_to_id", "")) if kind == "reply" else None
        out.append({
            "name": p.name,
            "kind": kind,
            "group": group,
            "group_label": GROUP_LABELS[group],
            "selectable": (group != "blocked"),
            "requires_risk_ack": (group == "risky"),
            "to": meta.get("to", ""),
            "subject": meta.get("subject", ""),
            "signature": meta.get("signature", ""),
            "lead_id": meta.get("lead_id", ""),
            "matched_lead_id": lead["id"] if lead else "",
            "company": (lead.get("company", "") if lead else (orig_rep.get("company", "") if orig_rep else "")),
            "raw_site_emails": lead.get("emails", "") if lead else "",
            "email_source": lead.get("email_source", "") if lead else "",
            "contact_page": (lead.get("contact_page") or lead.get("website") or "") if lead else "",
            "followup": meta.get("followup", "0"),
            "reply_to_id": meta.get("reply_to_id", ""),
            "reply_summary": orig_rep.get("summary", "") if orig_rep else "",
            "in_reply_to": meta.get("in_reply_to", ""),
            "is_demo": is_demo,
            "errors": errs,
            "warnings": warns,
            "words": len(re.findall(r"\w+", body)),
        })
    return out


def build_message(
    cfg: dict, meta: dict, body: str, to_override: str | None = None, signature_override: str | None = None,
) -> EmailMessage:
    msg = EmailMessage()
    msg["From"] = formataddr((cfg.get("from_name") or "", cfg["from_email"]))
    msg["To"] = to_override or meta["to"]
    msg["Subject"] = ("[TEST] " if to_override else "") + meta["subject"]
    msg["Date"] = formatdate(localtime=True)
    msg["Message-ID"] = make_msgid(domain=cfg["from_email"].split("@")[-1])
    if cfg.get("reply_to"):
        msg["Reply-To"] = cfg["reply_to"]
    if meta.get("in_reply_to"):
        msg["In-Reply-To"] = meta["in_reply_to"]
        msg["References"] = meta["in_reply_to"]
    if cfg.get("bcc_self") and not to_override:
        msg["Bcc"] = cfg["from_email"]
    sig = (
        signature_override
        if signature_override is not None
        else (meta.get("signature") or cfg.get("signature") or "")
    ).replace("\\n", "\n").strip()
    full_body = body.rstrip()
    if sig and sig.lower() not in full_body.lower():
        full_body = full_body + "\n\n" + sig
    full_body += "\n"
    if not is_reply_draft(meta):
        msg["List-Unsubscribe"] = f"<mailto:{cfg.get('reply_to') or cfg['from_email']}?subject=unsubscribe>"
        optout = (cfg.get("optout_text") or "").strip()
        if optout and optout.lower()[:30] not in full_body.lower():
            full_body = full_body.rstrip() + "\n\n--\n" + optout + "\n"
    msg.set_content(full_body)
    return msg


def connect(cfg: dict) -> smtplib.SMTP:
    for k in ("host", "user", "password"):
        if not cfg.get(k) or "YOUR_" in str(cfg.get(k)):
            sys.exit(f"SMTP '{k}' not configured. Fill smtp.json in the campaign folder (see templates/smtp.example.json).")
    ctx = ssl.create_default_context()
    try:
        if cfg["ssl"]:
            s = smtplib.SMTP_SSL(cfg["host"], cfg["port"], context=ctx, timeout=30)
        else:
            s = smtplib.SMTP(cfg["host"], cfg["port"], timeout=30)
            s.ehlo()
            if cfg.get("starttls", True):
                s.starttls(context=ctx)
                s.ehlo()
        s.login(cfg["user"], cfg["password"])
    except smtplib.SMTPAuthenticationError as e:
        sys.exit(f"SMTP login failed ({e.smtp_code}). Check user / app password (授权码) in smtp.json.")
    except (OSError, smtplib.SMTPException) as e:
        safe_e = sanitize_secrets(str(e), str(cfg.get("password", "")))
        sys.exit(f"Cannot connect to SMTP server {cfg['host']}:{cfg['port']} (ssl={cfg['ssl']}): {safe_e}\n"
                 f"Check host/port/ssl in smtp.json (465 -> ssl true, 587 -> ssl false).")
    return s


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("campaign")
    ap.add_argument("--send", action="store_true", help="actually send (otherwise dry run)")
    ap.add_argument("--replies", action="store_true",
                    help="process manual inquiry-reply drafts (kind: reply) instead of batch cold drafts")
    ap.add_argument("--test-to", help="send the first valid draft to this address only (subject prefixed [TEST])")
    ap.add_argument("--limit", type=int_range(1), help="max emails this run (>= 1)")
    ap.add_argument("--only", action="append", help="only these draft file names or lead ids")
    ap.add_argument("--show", type=int_range(0, 50), default=2, help="number of full previews in dry run")
    a = ap.parse_args()

    c = Campaign(a.campaign)
    c.require()
    is_demo = (c.dir / DEMO_MARKER).exists()
    print(f"Active campaign directory: {c.dir}")
    if is_demo and (a.send or a.test_to):
        sys.exit("示例项目（.demo_campaign）仅供预览体验，禁止连接邮箱发送邮件。请新建正式获客项目后再发信。")
    cfg = load_config(c)
    leads_rows = c.load()
    leads = {r["id"]: r for r in leads_rows}
    log = read_log(c)
    suppressed = c.suppressed()
    verified_map = load_verified_map(c)
    replies_map = load_replies_map(c)
    drafts = sorted(p for p in c.drafts.glob("*.md"))
    if a.only:
        drafts = [p for p in drafts if p.stem in a.only or p.name in a.only]
    if not drafts:
        print(f"No drafts in {c.drafts}")
        return

    valid = []
    demo_previews = []
    seen_to: set[str] = set()
    considered = 0
    for p in drafts:
        meta, body = parse_draft(p)
        reply_flag = is_reply_draft(meta)
        if reply_flag != a.replies:
            if reply_flag:
                print(f"[SKIP ] {p.name:40} -> manual inquiry reply (excluded from batch cold queue; use --replies)")
            continue
        considered += 1
        errs, warns = validate(p, meta, body, leads, log, suppressed, verified_map, replies_map, is_demo=is_demo)
        to_key = meta.get("to", "").lower()
        if to_key and to_key in seen_to:
            errs.append(f"another draft in this batch is already addressed to {meta['to']}")
        if not errs:
            seen_to.add(to_key)
        tag = "DEMO " if (is_demo and len(errs) == 1 and "demo project is preview-only" in errs[0]) else (
            "ERROR" if errs else ("WARN " if warns else "OK   ")
        )
        print(f"[{tag}] {p.name:40} -> {meta.get('to', '?'):35} | {meta.get('subject', '')[:60]}")
        for e in errs:
            print(f"         x {e}")
        for w in warns:
            print(f"         ! {w}")
        if not errs:
            valid.append((p, meta, body))
        elif is_demo:
            demo_previews.append((p, meta, body))

    sent_today = sum(1 for r in log if r["date"] == today())
    cap_left = max(0, int(cfg["daily_cap"]) - sent_today)
    n = min(len(valid), cap_left)
    if a.limit is not None:
        n = min(n, a.limit)
    print(f"\n{len(valid)}/{considered} drafts valid | sent today {sent_today}/{cfg['daily_cap']} | "
          f"this run would send {n}")

    if a.test_to:
        if not valid:
            sys.exit("No valid draft to test with.")
        p, meta, body = valid[0]
        s = connect(cfg)
        s.send_message(build_message(cfg, meta, body, to_override=a.test_to))
        s.quit()
        print(f"Test email ({p.name}) sent to {a.test_to}. Check inbox vs spam folder.")
        return

    if not a.send:
        preview_cfg = cfg if cfg.get("from_email") else dict(cfg, from_email="you@example.com")
        for p, meta, body in (valid or demo_previews)[: a.show]:
            msg = build_message(preview_cfg, meta, body)
            print("\n" + "=" * 70)
            for h in ("From", "To", "Subject", "Reply-To", "List-Unsubscribe"):
                if msg[h]:
                    print(f"{h}: {msg[h]}")
            print()
            print(msg.get_content().rstrip())
        print("\nDRY RUN — nothing sent. Re-run with --send after the user approves.")
        return

    if n == 0:
        print("Nothing to send (no valid drafts or daily cap reached).")
        return
    s = connect(cfg)
    sent = 0
    try:
        for i, (p, meta, body) in enumerate(valid[:n]):
            msg = build_message(cfg, meta, body)
            try:
                s.noop()
            except smtplib.SMTPServerDisconnected:
                s = connect(cfg)
            try:
                s.send_message(msg)
            except smtplib.SMTPRecipientsRefused as e:
                print(f"REFUSED {meta['to']}: {e.recipients}")
                lid = meta.get("lead_id")
                if lid in leads:
                    leads[lid]["status"] = "bounced"
                    leads[lid]["updated_at"] = now()
                continue
            except (smtplib.SMTPServerDisconnected, TimeoutError, ConnectionError, OSError) as e:
                _record_cli_uncertain(c, p.name, meta, str(e))
                print(f"UNCERTAIN {meta['to']}: connection interrupted mid-send ({sanitize_secrets(str(e), str(cfg.get('password', '')))}); "
                      f"marked 待核实 (automatic resend disabled)")
                continue
            sent += 1
            append_log(c, {"sent_at": now(), "date": today(), "lead_id": meta.get("lead_id", ""),
                           "to": meta["to"], "subject": meta["subject"],
                           "followup": "reply" if is_reply_draft(meta) else meta.get("followup", "0"),
                           "message_id": msg["Message-ID"], "draft": p.name,
                           "reply_to_id": meta.get("reply_to_id", ""), "outcome": "server_accepted"})
            if is_reply_draft(meta) and meta.get("reply_to_id"):
                import inbox as inbox_mod
                inbox_mod.mark_reply_handled(c, meta["reply_to_id"], "sent")
            lid = meta.get("lead_id")
            if lid in leads and not is_reply_draft(meta):
                leads[lid]["status"] = "sent"
                leads[lid]["updated_at"] = now()
            c.sent_dir.mkdir(parents=True, exist_ok=True)
            dest = c.sent_dir / (f"{today()}_{p.name}")
            shutil.move(str(p), dest)
            c.save(leads_rows)
            print(f"[{sent}/{n}] sent -> {meta['to']}")
            if i < n - 1:
                delay = random.uniform(float(cfg["min_delay"]), float(cfg["max_delay"]))
                print(f"         waiting {delay:.0f}s ...")
                time.sleep(delay)
    except KeyboardInterrupt:
        print("Interrupted by user.")
    finally:
        try:
            s.quit()
        except Exception:
            pass
        c.save(leads_rows)
    print(f"Done: {sent} sent. Log: {c.sent_log}")


if __name__ == "__main__":
    main()
