#!/usr/bin/env python3
"""Independent email validity verifier (stdlib only, Fake-IP proxy safe).

Checks:
  1. RFC 5321/5322 syntax, IDNA/punycode domain labels, image/artifact noise
  2. Common domain typos (gmial.com -> gmail.com, hotmial.com, outlok.com ...)
  3. Disposable / temporary mailbox domains (mailinator, yopmail, guerrillamail ...)
  4. Cold-outreach role policy (blocks noreply@/privacy@/abuse@/jobs@; tags info@/sales@ as role;
     distinguishes corporate vs free_mail domains)
  5. Domain DNS MX records, RFC 7505 Null MX ("0 ."), NXDOMAIN, and RFC 5321 implicit-MX A fallback
     (immune to 198.18.0.0/15 Fake-IP proxy forgery common in local TUN proxies)
  6. Optional --smtp-probe (port 25 RCPT TO + catch-all detection; off by default)

Usage:
  python verify_emails.py trade-leads/<campaign> [--workers 8] [--prune-invalid] [--unverified]
  python verify_emails.py --email buyer@acme.de test@mailinator.com [--offline] [--json]
"""
from __future__ import annotations

import argparse
import ipaddress
import json
import random
import re
import smtplib
import socket
import string
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from urllib.parse import quote
from urllib.request import Request, urlopen

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _common import Campaign, float_range, int_range, join_list, now, split_list  # noqa: E402

LOCAL_RE = re.compile(r"^[A-Za-z0-9.!#$%&'*+/=?^_`{|}~\-]{1,64}$")
LABEL_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9\-]{0,61}[A-Za-z0-9])?$")

BLOCKED_LOCAL = (
    "noreply", "no-reply", "donotreply", "do-not-reply", "mailer-daemon", "postmaster",
    "abuse", "privacy", "datenschutz", "gdpr", "dpo", "security", "hostmaster",
    "jobs", "career", "careers", "hr", "recruiting", "bewerbung", "unsubscribe",
)
B2B_ROLE_LOCAL = {
    "info", "sales", "contact", "kontakt", "contacto", "contato", "contatti", "office",
    "purchasing", "purchase", "procurement", "buying", "einkauf", "import", "export",
    "verkauf", "vertrieb", "compras", "achats", "commercial", "hello", "enquiry", "inquiry",
    "support", "service", "pro", "b2b", "wholesale", "order", "orders", "mail", "admin",
}
TYPO_DOMAINS = {
    "gmial.com": "gmail.com", "gamil.com": "gmail.com", "gnail.com": "gmail.com",
    "gmai.com": "gmail.com", "gmail.co": "gmail.com", "gmail.con": "gmail.com",
    "hotmial.com": "hotmail.com", "hotmal.com": "hotmail.com", "hotmail.con": "hotmail.com",
    "outlok.com": "outlook.com", "outllok.com": "outlook.com", "outlook.con": "outlook.com",
    "yaho.com": "yahoo.com", "yahooo.com": "yahoo.com", "yahoo.con": "yahoo.com",
}
DISPOSABLE_DOMAINS = {
    "10minutemail.com", "10minutemail.net", "20minutemail.com", "33mail.com", "anonbox.net",
    "bccto.me", "burnermail.io", "chacuo.net", "cock.li", "crazymailing.com", "deadaddress.com",
    "discard.email", "discardmail.com", "dispostable.com", " dodgeit.com", "dropmail.me",
    "emailondeck.com", "emailsensei.com", "emltmp.com", "fakeinbox.com", "fakemail.net",
    "fakemailgenerator.com", "getairmail.com", "getnada.com", "grr.la", "guerrillamail.biz",
    "guerrillamail.com", "guerrillamail.de", "guerrillamail.info", "guerrillamail.net",
    "guerrillamail.org", "guerrillamailblock.com", "harakirimail.com", "incognitomail.org",
    "inboxbear.com", "jetable.org", "kasmail.com", "linshi-email.com", "mailcatch.com",
    "maildrop.cc", "mailexpire.com", "mailforspam.com", "mailinator.com", "mailinator.net",
    "mailnesia.com", "mailnull.com", "mailsac.com", "mailtemp.info", "meltmail.com",
    "mintemail.com", "mohmal.com", "moakt.com", "mt2015.com", "mytemp.email", "mytrashmail.com",
    "nada.email", "nowmymail.com", "pokemail.net", "sharklasers.com", "shitmail.me",
    "sneakemail.com", "soodonims.com", "spam4.me", "spambox.us", "spamgourmet.com",
    "spammotel.com", "temp-mail.io", "temp-mail.org", "tempail.com", "tempemail.net",
    "tempinbox.com", "tempmail.com", "tempmail.de", "tempmail.net", "tempmailaddress.com",
    "tempmailo.com", "tempr.email", "throwaway.email", "throwawaymail.com", "tmail.ws",
    "trash-mail.com", "trashmail.com", "trashmail.de", "trashmail.me", "trashmail.net",
    "wegwerfmail.de", "wegwerfmail.net", "yopmail.com", "yopmail.fr", "yopmail.net",
}
DISPOSABLE_DOMAINS = {d.strip() for d in DISPOSABLE_DOMAINS}

FREE_MAIL_DOMAINS = {
    "gmail.com", "googlemail.com", "yahoo.com", "yahoo.co.uk", "yahoo.de", "yahoo.fr",
    "yahoo.es", "yahoo.it", "yahoo.co.jp", "hotmail.com", "hotmail.co.uk", "hotmail.de",
    "hotmail.fr", "outlook.com", "outlook.de", "live.com", "msn.com", "icloud.com", "me.com",
    "aol.com", "gmx.de", "gmx.net", "gmx.at", "gmx.ch", "web.de", "t-online.de", "freenet.de",
    "orange.fr", "wanadoo.fr", "free.fr", "laposte.net", "libero.it", "virgilio.it", "alice.it",
    "wp.pl", "onet.pl", "interia.pl", "o2.pl", "seznam.cz", "mail.ru", "bk.ru", "inbox.ru",
    "list.ru", "yandex.ru", "yandex.com", "qq.com", "163.com", "126.com", "foxmail.com",
    "sina.com", "sohu.com", "proton.me", "protonmail.com", "tutanota.com", "zoho.com",
}
ARTIFACT_EXTS = (".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp", ".css", ".js", ".woff", ".ttf")
PLACEHOLDER_DOMAINS = {"example.com", "example.org", "example.net", "domain.com", "yourdomain.com", "email.com"}

_DOMAIN_CACHE: dict[str, dict] = {}
_CACHE_LOCK = threading.Lock()


def check_syntax_and_policy(raw_email: str) -> dict:
    """Fast offline verification of syntax, typos, disposable domains and B2B role rules."""
    email = (raw_email or "").strip().lower()
    base = {
        "email": email, "local": "", "domain": "", "ascii_domain": "",
        "syntax_ok": False, "status": "invalid", "reason": "",
        "mailbox_type": "personal", "domain_type": "corporate", "suggestion": "",
    }
    if not email or email.count("@") != 1 or len(email) > 254 or any(c.isspace() for c in email):
        base["reason"] = "bad_syntax"
        return base
    if email.endswith(ARTIFACT_EXTS) or "@2x" in email or "@3x" in email:
        base["reason"] = "asset_filename"
        return base

    local, dom = email.split("@", 1)
    base["local"], base["domain"] = local, dom
    if not LOCAL_RE.match(local) or local.startswith(".") or local.endswith(".") or ".." in local:
        base["reason"] = "bad_localpart"
        return base
    try:
        ascii_dom = dom.encode("idna").decode("ascii").lower().rstrip(".")
    except UnicodeError:
        base["reason"] = "bad_domain_encoding"
        return base
    base["ascii_domain"] = ascii_dom
    labels = ascii_dom.split(".")
    if len(labels) < 2 or len(ascii_dom) > 253 or any(not LABEL_RE.match(lb) for lb in labels):
        base["reason"] = "bad_domain"
        return base
    tld = labels[-1]
    if len(tld) < 2 or tld.isdigit() or tld in ("invalid", "localhost"):
        base["reason"] = "invalid_tld"
        return base

    base["syntax_ok"] = True
    if dom in PLACEHOLDER_DOMAINS or ascii_dom.endswith(".example"):
        base["reason"] = "placeholder_domain"
        return base
    if dom in TYPO_DOMAINS:
        base["reason"] = "typo_domain"
        base["suggestion"] = f"{local}@{TYPO_DOMAINS[dom]}"
        return base
    if any(ascii_dom == d or ascii_dom.endswith("." + d) for d in DISPOSABLE_DOMAINS):
        base["reason"] = "disposable"
        return base
    if any(s in ascii_dom for s in ("sentry.io", "wixpress.com")):
        base["reason"] = "tracker_address"
        return base

    local_head = local.split("+")[0].split(".")[0]
    if any(local == b or local.startswith(b + "-") or local.startswith(b + "_") or local_head == b
           for b in BLOCKED_LOCAL):
        base["mailbox_type"] = "blocked_role"
        base["reason"] = "blocked_role"
        return base

    if local in B2B_ROLE_LOCAL or local_head in B2B_ROLE_LOCAL:
        base["mailbox_type"] = "role"
    if ascii_dom in FREE_MAIL_DOMAINS:
        base["domain_type"] = "free_mail"

    base["status"] = "valid"
    base["reason"] = "syntax_ok"
    return base


def _is_fake_or_unusable_ip(ip_str: str) -> bool:
    """Detect RFC 2544 Fake-IP range (198.18.0.0/15 used by Clash/Sing-box TUN), loopback, unspecified."""
    try:
        ip = ipaddress.ip_address(ip_str)
    except ValueError:
        return True
    if ip.is_unspecified or ip.is_loopback or ip.is_link_local:
        return True
    if isinstance(ip, ipaddress.IPv4Address) and ip in ipaddress.IPv4Network("198.18.0.0/15"):
        return True
    return False


def _doh_query(domain: str, qtype: str, timeout: float) -> tuple[int | None, list[str]]:
    """DNS-over-HTTPS JSON query. Returns (rcode, data_strings) or (None, []) if unreachable."""
    endpoints = [
        f"https://cloudflare-dns.com/dns-query?name={quote(domain)}&type={qtype}",
        f"https://dns.google/resolve?name={quote(domain)}&type={qtype}",
    ]
    type_num = {"A": 1, "MX": 15, "AAAA": 28}.get(qtype, 15)
    for url in endpoints:
        try:
            req = Request(url, headers={"Accept": "application/dns-json", "User-Agent": "TradeLeadHunter/1.0"})
            with urlopen(req, timeout=timeout) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            status = int(data.get("Status", 0))
            answers = [str(a.get("data", "")).strip() for a in (data.get("Answer") or [])
                       if int(a.get("type", 0)) == type_num]
            return status, answers
        except Exception:
            continue
    return None, []


def _nslookup_mx(domain: str, timeout: float) -> tuple[str, list[tuple[int, str]]]:
    """Run system nslookup -type=MX. Returns ('ok'|'nxdomain'|'unavailable', [(pref, host)])."""
    try:
        proc = subprocess.run(
            ["nslookup", "-type=MX", domain],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout,
        )
        out = (proc.stdout or "") + "\n" + (proc.stderr or "")
    except (FileNotFoundError, subprocess.TimeoutExpired, OSError):
        return "unavailable", []

    low = out.lower()
    if "non-existent domain" in low or "nxdomain" in low:
        return "nxdomain", []

    mxs: list[tuple[int, str]] = []
    # Windows & POSIX format: "MX preference = 10, mail exchanger = mail.acme.de"
    for m in re.finditer(r"MX preference\s*=\s*(\d+)\s*,\s*mail exchanger\s*=\s*(\S+)", out, re.I):
        mxs.append((int(m.group(1)), m.group(2).strip().rstrip(".")))
    # BIND Linux/macOS format: "domain.com mail exchanger = 10 mail.domain.com."
    if not mxs:
        for m in re.finditer(r"mail exchanger\s*=\s*(\d+)\s+(\S+)", out, re.I):
            mxs.append((int(m.group(1)), m.group(2).strip().rstrip(".")))
    return "ok", sorted(mxs)


def check_domain_dns(ascii_domain: str, timeout: float = 6.0) -> dict:
    """Verify domain MX / Null-MX / NXDOMAIN / A-fallback (cached per domain)."""
    with _CACHE_LOCK:
        if ascii_domain in _DOMAIN_CACHE:
            return dict(_DOMAIN_CACHE[ascii_domain])

    state, mxs = _nslookup_mx(ascii_domain, timeout)
    result: dict | None = None

    if state == "nxdomain":
        result = {"dns_status": "invalid", "reason": "nxdomain", "mx": []}
    elif state == "ok" and mxs:
        if all(h in ("", "(root)", ".") for _, h in mxs):
            result = {"dns_status": "invalid", "reason": "null_mx", "mx": []}
        else:
            hosts = [h for _, h in mxs if h not in ("", "(root)", ".")]
            result = {"dns_status": "valid", "reason": "has_mx", "mx": hosts[:5]}

    if result is None:
        # Cross-check via DoH (immune to Fake-IP and handles missing nslookup or implicit-MX A fallback)
        rcode, mx_ans = _doh_query(ascii_domain, "MX", timeout)
        if rcode == 3:
            result = {"dns_status": "invalid", "reason": "nxdomain", "mx": []}
        elif rcode == 0 and mx_ans:
            parsed = []
            for item in mx_ans:
                parts = item.split(None, 1)
                if len(parts) == 2 and parts[0].isdigit():
                    parsed.append((int(parts[0]), parts[1].strip().rstrip(".")))
            parsed.sort()
            if parsed and all(h in ("", ".") for _, h in parsed):
                result = {"dns_status": "invalid", "reason": "null_mx", "mx": []}
            elif parsed:
                result = {"dns_status": "valid", "reason": "has_mx", "mx": [h for _, h in parsed if h][:5]}

        if result is None:
            # RFC 5321 implicit MX: check real A / AAAA record
            rcode_a, a_ans = _doh_query(ascii_domain, "A", timeout)
            real_ips = [ip for ip in a_ans if not _is_fake_or_unusable_ip(ip)]
            if not real_ips and rcode_a != 3:
                _, aaaa_ans = _doh_query(ascii_domain, "AAAA", timeout)
                real_ips = [ip for ip in aaaa_ans if not _is_fake_or_unusable_ip(ip)]
            if rcode_a == 3:
                result = {"dns_status": "invalid", "reason": "nxdomain", "mx": []}
            elif real_ips:
                result = {"dns_status": "risky", "reason": "implicit_mx_a_only", "mx": [ascii_domain]}
            elif rcode is None and rcode_a is None and state == "unavailable":
                # Completely offline / blocked DoH & no nslookup: try socket.getaddrinfo ignoring Fake-IP
                try:
                    infos = socket.getaddrinfo(ascii_domain, 25)
                    ips = [i[4][0] for i in infos if not _is_fake_or_unusable_ip(i[4][0])]
                    if ips:
                        result = {"dns_status": "risky", "reason": "implicit_mx_a_only", "mx": [ascii_domain]}
                    else:
                        result = {"dns_status": "unknown", "reason": "dns_unreachable", "mx": []}
                except socket.gaierror:
                    result = {"dns_status": "invalid", "reason": "no_mail_server", "mx": []}
            elif rcode is None and rcode_a is None:
                result = {"dns_status": "invalid", "reason": "no_mail_server", "mx": []}
            else:
                result = {"dns_status": "invalid", "reason": "no_mail_server", "mx": []}

    with _CACHE_LOCK:
        _DOMAIN_CACHE[ascii_domain] = dict(result)
    return result


def smtp_rcpt_probe(email: str, mx_hosts: list[str], timeout: float = 8.0) -> dict:
    """Optional port-25 RCPT TO probe with catch-all check. Degrades gracefully if port 25 is blocked."""
    if not mx_hosts:
        return {"smtp_probe": "skipped"}
    dom = email.split("@", 1)[1]
    fake_local = "tlh-check-" + "".join(random.choices(string.ascii_lowercase + string.digits, k=12))
    for host in mx_hosts[:2]:
        try:
            with smtplib.SMTP(host, 25, timeout=timeout) as s:
                s.ehlo("verify.local")
                code_m, _ = s.mail("")
                if code_m >= 400:
                    return {"smtp_probe": f"mail_from_{code_m}"}
                code_fake, _ = s.rcpt(f"{fake_local}@{dom}")
                if 200 <= code_fake < 300:
                    return {"smtp_probe": "catch_all", "catch_all": True}
                code_real, _ = s.rcpt(email)
                if 200 <= code_real < 300:
                    return {"smtp_probe": "accepted", "catch_all": False}
                if 550 <= code_real < 560:
                    return {"smtp_probe": f"rejected_{code_real}", "rejected": True}
                return {"smtp_probe": f"code_{code_real}"}
        except (OSError, smtplib.SMTPException):
            continue
    return {"smtp_probe": "port25_unreachable"}


def verify_one(email: str, offline: bool = False, do_smtp_probe: bool = False, timeout: float = 6.0) -> dict:
    res = check_syntax_and_policy(email)
    res["mx"] = []
    res["checked_at"] = now()
    if res["status"] == "invalid" or offline:
        return res
    dns = check_domain_dns(res["ascii_domain"], timeout=timeout)
    res["status"] = dns["dns_status"]
    res["reason"] = dns["reason"]
    res["mx"] = dns["mx"]
    if do_smtp_probe and res["status"] == "valid" and res["mx"]:
        probe = smtp_rcpt_probe(res["email"], res["mx"], timeout=max(5.0, timeout))
        res.update(probe)
        if probe.get("rejected"):
            res["status"] = "invalid"
            res["reason"] = probe["smtp_probe"]
        elif probe.get("catch_all"):
            res["reason"] = "has_mx_catch_all"
    return res


def _rank_verified(item: dict, site_domain: str = "") -> tuple:
    status_order = {"valid": 0, "risky": 1, "unknown": 2, "invalid": 3}
    dom = item.get("domain", "")
    same_site = 0 if (site_domain and (dom == site_domain or dom.endswith("." + site_domain))) else 1
    corp_order = 0 if item.get("domain_type") == "corporate" else 1
    mbox_order = 0 if item.get("mailbox_type") == "personal" else (1 if item.get("mailbox_type") == "role" else 2)
    return (status_order.get(item["status"], 3), same_site, corp_order, mbox_order, item["email"])


def _format_detail(item: dict) -> str:
    st = item["status"]
    if st == "valid":
        mx = item["mx"][0] if item.get("mx") else "syntax"
        tag = "免费邮箱" if item.get("domain_type") == "free_mail" else ("角色邮箱" if item.get("mailbox_type") == "role" else "企业邮箱")
        return f"{item['email']}:valid({tag},mx={mx})"
    if item.get("suggestion"):
        return f"{item['email']}:{st}({item['reason']}->建议:{item['suggestion']})"
    return f"{item['email']}:{st}({item['reason']})"


def verify_campaign(
    c: Campaign,
    workers: int = 8,
    offline: bool = False,
    do_smtp_probe: bool = False,
    prune_invalid: bool = False,
    only_unverified: bool = False,
    only_ids: list[str] | None = None,
    timeout: float = 6.0,
) -> dict:
    c.require()
    rows = c.load()
    target_rows = [
        r for r in rows
        if r.get("emails")
        and (not only_ids or r["id"] in only_ids or r.get("domain") in only_ids)
        and (not only_unverified or not r.get("email_check"))
    ]
    all_emails = sorted({e.lower() for r in target_rows for e in split_list(r["emails"])})
    report_map: dict[str, dict] = {}
    if c.email_verify_json.exists():
        try:
            report_map = json.loads(c.email_verify_json.read_text(encoding="utf-8"))
        except Exception:
            report_map = {}

    if all_emails:
        with ThreadPoolExecutor(max_workers=workers) as ex:
            futs = {ex.submit(verify_one, e, offline, do_smtp_probe, timeout): e for e in all_emails}
            for fut in as_completed(futs):
                e = futs[fut]
                try:
                    report_map[e] = fut.result()
                except Exception as exc:
                    report_map[e] = {"email": e, "status": "unknown", "reason": str(exc), "mx": [], "checked_at": now()}

    counts = {"valid": 0, "risky": 0, "invalid": 0, "unknown": 0, "leads_checked": len(target_rows), "pruned": 0}
    best_rank = {"valid": 0, "risky": 1, "unknown": 2, "invalid": 3}

    for r in target_rows:
        emails = split_list(r["emails"])
        items = [report_map[e.lower()] for e in emails if e.lower() in report_map]
        if not items:
            continue
        items.sort(key=lambda it: _rank_verified(it, r.get("domain", "")))
        best = min(items, key=lambda it: best_rank.get(it["status"], 3))["status"]
        counts[best] = counts.get(best, 0) + 1
        r["email_check"] = best
        r["email_check_detail"] = "; ".join(_format_detail(it) for it in items)
        if prune_invalid:
            kept = [it["email"] for it in items if it["status"] != "invalid"]
            removed = [f"{it['email']}({it['reason']})" for it in items if it["status"] == "invalid"]
            if removed:
                counts["pruned"] += len(removed)
                note = "已剔除无效邮箱: " + ", ".join(removed)
                r["notes"] = (r["notes"] + " | " + note) if r.get("notes") else note
            r["emails"] = join_list(kept)
        else:
            r["emails"] = join_list([it["email"] for it in items])
        if best == "valid" and r.get("verified") in ("", "no"):
            r["verified"] = "mx"
        r["updated_at"] = now()

    c.save(rows)
    c.email_verify_json.write_text(json.dumps(report_map, ensure_ascii=False, indent=2), encoding="utf-8")
    return counts


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("campaign", nargs="?", help="campaign folder (omit when using --email)")
    ap.add_argument("--email", nargs="+", help="verify one or more individual email addresses")
    ap.add_argument("--workers", type=int_range(1, 32), default=8)
    ap.add_argument("--timeout", type=float_range(1, 30), default=6.0)
    ap.add_argument("--offline", action="store_true", help="syntax/typo/disposable/role check only (no DNS)")
    ap.add_argument("--smtp-probe", action="store_true", help="also probe port 25 RCPT TO (often blocked by ISPs)")
    ap.add_argument("--prune-invalid", action="store_true", help="remove invalid emails from leads.csv (logged in notes)")
    ap.add_argument("--unverified", action="store_true", help="only check leads without email_check")
    ap.add_argument("--id", action="append", help="only check specific lead id(s)")
    ap.add_argument("--json", action="store_true", help="output JSON")
    a = ap.parse_args()

    if a.email:
        results = [verify_one(e, offline=a.offline, do_smtp_probe=a.smtp_probe, timeout=a.timeout) for e in a.email]
        if a.json:
            print(json.dumps(results, ensure_ascii=False, indent=2))
        else:
            for r in results:
                mx = ",".join(r["mx"][:2]) if r["mx"] else "-"
                sug = f" (did you mean {r['suggestion']}?)" if r.get("suggestion") else ""
                print(f"[{r['status'].upper():7}] {r['email']:35} reason={r['reason']:18} "
                      f"type={r['mailbox_type']}/{r['domain_type']} mx={mx}{sug}")
        return

    if not a.campaign:
        ap.error("provide a <campaign> folder or --email <addr>")

    t0 = time.time()
    c = Campaign(a.campaign)
    counts = verify_campaign(
        c, workers=a.workers, offline=a.offline, do_smtp_probe=a.smtp_probe,
        prune_invalid=a.prune_invalid, only_unverified=a.unverified, only_ids=a.id, timeout=a.timeout,
    )
    if a.json:
        print(json.dumps(counts, ensure_ascii=False))
    else:
        print(f"Verified {counts['leads_checked']} leads in {time.time() - t0:.1f}s: "
              f"valid={counts['valid']} risky={counts['risky']} invalid={counts['invalid']} "
              f"unknown={counts['unknown']}"
              + (f" pruned={counts['pruned']}" if a.prune_invalid else ""))
        print(f"Report: {c.email_verify_json}")


if __name__ == "__main__":
    main()
