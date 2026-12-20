#!/usr/bin/env python3
"""Enrich leads from their websites: emails, phones, WhatsApp, social links, page snapshot.

Visits the homepage plus likely contact/about/imprint pages (multi-language), extracts contacts
(including mailto:, obfuscated "name [at] domain [dot] com" and Cloudflare-protected emails),
and saves readable text to <campaign>/pages/<id>.txt for the AI to score.

Stdlib only. Example:
  python enrich.py trade-leads/led-poland --workers 8
  python enrich.py trade-leads/led-poland --id acme.pl --max-pages 8
"""
from __future__ import annotations

import argparse
import gzip
import html
import re
import ssl
import sys
import threading
import time
import zlib
from concurrent.futures import ThreadPoolExecutor, as_completed
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urljoin, urlparse
from urllib.request import Request, urlopen

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _common import (Campaign, domain_of, float_range, int_range, is_platform, join_list,  # noqa: E402
                     normalize_url, now, split_list)

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0 Safari/537.36")

CONTACT_WORDS = [
    "contact", "kontakt", "contacto", "contato", "contatti", "contactez", "impressum", "imprint",
    "legal", "about", "about-us", "uber-uns", "ueber-uns", "chi-siamo", "quienes-somos", "nosotros",
    "sobre", "qui-sommes", "team", "company", "unternehmen", "empresa", "azienda", "location",
    "iletisim", "kontakty", "o-nas", "over-ons", "お問い合わせ", "会社概要", "문의", "اتصل",
]

EMAIL_RE = re.compile(r"[A-Za-z0-9._%+\-]{1,64}@[A-Za-z0-9.\-]{1,190}\.[A-Za-z]{2,24}")
OBFUSCATED_RE = re.compile(
    r"([A-Za-z0-9._%+\-]{1,64})\s*(?:\[\s*at\s*\]|\(\s*at\s*\)|\{\s*at\s*\}|\s+at\s+|\[@\]|\(@\))\s*"
    r"([A-Za-z0-9\-]{1,63}(?:\s*(?:\[\s*dot\s*\]|\(\s*dot\s*\)|\s+dot\s+|\.)\s*[A-Za-z0-9\-]{1,63})+)",
    re.I,
)
PHONE_TEXT_RE = re.compile(r"(?:(?:\+|00)\d{1,3}[\s.\-/]?)?(?:\(?\d{1,5}\)?[\s.\-/]?){2,5}\d{2,5}")
BAD_EMAIL_PARTS = (
    "example.", "domain.com", "yourdomain", "email.com", "sentry", "wixpress", "@2x", ".png", ".jpg",
    ".jpeg", ".gif", ".svg", ".webp", ".css", ".js", "u003e", "noreply", "no-reply", "donotreply",
    "@sentry", "godaddy", "placeholder", "test@", "user@", "name@", "john.doe", "jane.doe",
)
LOW_VALUE_LOCALPARTS = ("privacy", "datenschutz", "gdpr", "dpo", "abuse", "postmaster", "webmaster",
                        "jobs", "career", "careers", "hr", "bewerbung", "recruiting")
SOCIAL_PATTERNS = {
    "linkedin": re.compile(r"https?://(?:[a-z]{2,3}\.)?linkedin\.com/(?:company|in|school)/[^\s\"'<>?#]+", re.I),
    "facebook": re.compile(r"https?://(?:www\.|m\.)?facebook\.com/(?!sharer|share|dialog|plugins|tr\b)[^\s\"'<>?#]+", re.I),
    "instagram": re.compile(r"https?://(?:www\.)?instagram\.com/(?!p/|explore|accounts)[^\s\"'<>?#]+", re.I),
    "twitter": re.compile(r"https?://(?:www\.)?(?:twitter|x)\.com/(?!intent|share|home)[A-Za-z0-9_]{2,30}", re.I),
    "youtube": re.compile(r"https?://(?:www\.)?youtube\.com/(?:channel|c|user|@)[^\s\"'<>?#]+", re.I),
    "tiktok": re.compile(r"https?://(?:www\.)?tiktok\.com/@[^\s\"'<>?#]+", re.I),
}
WHATSAPP_RE = re.compile(r"https?://(?:wa\.me|api\.whatsapp\.com/send\?phone=|wa\.link)/?\+?([0-9]{6,15})", re.I)

_insecure_ctx = ssl.create_default_context()
_insecure_ctx.check_hostname = False
_insecure_ctx.verify_mode = ssl.CERT_NONE


class _Extractor(HTMLParser):
    """Collect visible text, links, title and meta description while preserving tag text boundaries."""

    SKIP = {"script", "style", "noscript", "svg", "template", "iframe"}
    BLOCK = {
        "p", "div", "br", "hr", "li", "ul", "ol", "h1", "h2", "h3", "h4", "h5", "h6",
        "tr", "td", "th", "table", "section", "article", "footer", "header", "nav",
        "aside", "main", "address", "blockquote", "dd", "dt", "dl", "figcaption", "pre",
    }
    INLINE_SEP = {"a", "span", "label", "strong", "b", "em", "i", "u", "small", "code", "cite", "q"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.text: list[str] = []
        self.links: list[tuple[str, str]] = []
        self.title = ""
        self.meta_desc = ""
        self.cf_emails: list[str] = []
        self._skip = 0
        self._in_title = False
        self._in_a: str | None = None
        self._a_text: list[str] = []

    def handle_starttag(self, tag, attrs):
        d = dict(attrs)
        if tag in self.SKIP:
            self._skip += 1
        elif tag == "title":
            self._in_title = True
        elif tag == "meta" and (d.get("name", "") or d.get("property", "")).lower() in ("description", "og:description"):
            self.meta_desc = self.meta_desc or (d.get("content") or "")
        elif tag == "a":
            self._in_a = d.get("href") or ""
            self._a_text = []
        if tag in self.BLOCK:
            self.text.append("\n")
        elif tag in self.INLINE_SEP:
            self.text.append(" ")
        cf = d.get("data-cfemail")
        if cf:
            self.cf_emails.append(cf)
        href = d.get("href") or ""
        if "/cdn-cgi/l/email-protection#" in href:
            self.cf_emails.append(href.split("#", 1)[1])

    def handle_endtag(self, tag):
        if tag in self.SKIP and self._skip:
            self._skip -= 1
        elif tag == "title":
            self._in_title = False
        elif tag == "a" and self._in_a is not None:
            self.links.append((self._in_a, " ".join(self._a_text).strip()))
            self._in_a = None
        if tag in self.BLOCK:
            self.text.append("\n")
        elif tag in self.INLINE_SEP:
            self.text.append(" ")

    def handle_data(self, data):
        if self._skip:
            return
        if self._in_title:
            self.title += data
            return
        self.text.append(data)
        if self._in_a is not None:
            self._a_text.append(data)


def decode_cfemail(enc: str) -> str:
    try:
        key = int(enc[:2], 16)
        return "".join(chr(int(enc[i:i + 2], 16) ^ key) for i in range(2, len(enc), 2))
    except Exception:
        return ""


def fetch(url: str, timeout: float) -> tuple[str, str]:
    """Return (final_url, html). Raises on failure."""
    req = Request(url, headers={
        "User-Agent": UA,
        "Accept": "text/html,application/xhtml+xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
        "Accept-Encoding": "gzip, deflate",
    })
    try:
        resp = urlopen(req, timeout=timeout)
    except Exception as e:  # retry once without cert verification (many small-business sites have bad certs)
        if "CERTIFICATE" in str(e).upper() or "SSL" in str(e).upper():
            resp = urlopen(req, timeout=timeout, context=_insecure_ctx)
        else:
            raise
    with resp:
        ctype = resp.headers.get("Content-Type", "")
        if ctype and "html" not in ctype and "text" not in ctype:
            return resp.geturl(), ""
        raw = resp.read(3_000_000)
        enc = (resp.headers.get("Content-Encoding") or "").lower()
        if enc == "gzip":
            raw = gzip.decompress(raw)
        elif enc == "deflate":
            try:
                raw = zlib.decompress(raw)
            except zlib.error:
                raw = zlib.decompress(raw, -zlib.MAX_WBITS)
        charset = resp.headers.get_content_charset()
        if not charset:
            m = re.search(rb"charset=[\"']?([A-Za-z0-9_\-]+)", raw[:4000])
            charset = m.group(1).decode() if m else "utf-8"
        try:
            text = raw.decode(charset, errors="replace")
        except LookupError:
            text = raw.decode("utf-8", errors="replace")
        return resp.geturl(), text


def clean_email(e: str) -> str:
    e = html.unescape(e).strip().strip(".,;:()[]<>\"'").lower()
    e = re.sub(r"^(mailto:|%20)+", "", e)
    e = e.split("?", 1)[0].strip()
    if not EMAIL_RE.fullmatch(e) or any(b in e for b in BAD_EMAIL_PARTS):
        return ""
    if re.search(r"\d{6,}", e.split("@")[0]):  # hash-like localparts
        return ""
    return e


def extract_emails_with_sources(
    raw_html: str, text: str, cf_list: list[str], page_url: str = "",
) -> list[tuple[str, str, str]]:
    """Extract (email, method, page_url) prioritizing explicit published addresses (mailto / cfemail)."""
    explicit: list[tuple[str, str]] = []
    for m in re.finditer(r"mailto:([^\"'?>\s]+)", raw_html, re.I):
        ce = clean_email(m.group(1))
        if ce:
            explicit.append((ce, "mailto"))
    for c in cf_list:
        ce = clean_email(decode_cfemail(c))
        if ce:
            explicit.append((ce, "cfemail"))

    explicit_addrs = {e for e, _ in explicit}

    secondary: list[tuple[str, str]] = []
    for user, dom in OBFUSCATED_RE.findall(text):
        dom_clean = re.sub(r"\s*(?:\[\s*dot\s*\]|\(\s*dot\s*\)|\s+dot\s+)\s*", ".", dom, flags=re.I).replace(" ", "")
        ce = clean_email(f"{user}@{dom_clean}")
        if ce:
            secondary.append((ce, "obfuscated"))

    # Replace HTML tags with whitespace before scanning raw HTML so adjacent tags never fuse words into emails
    stripped_html = html.unescape(re.sub(r"<[^>]+>", " ", raw_html))
    for cand in EMAIL_RE.findall(text) + EMAIL_RE.findall(stripped_html):
        ce = clean_email(cand)
        if not ce:
            continue
        # Guard against adjacent text prefix glued onto an explicitly published address (e.g. 'munichinfo@x.de' vs 'info@x.de')
        if ce not in explicit_addrs and any(
            ce.endswith(exp) and len(ce) > len(exp) and ce[: -len(exp)].isalpha()
            for exp in explicit_addrs
        ):
            continue
        secondary.append((ce, "page_text"))

    out: list[tuple[str, str, str]] = []
    seen: set[str] = set()
    for addr, method in explicit + secondary:
        if addr not in seen:
            seen.add(addr)
            out.append((addr, method, page_url))
    return out


def extract_emails(raw_html: str, text: str, cf_list: list[str]) -> list[str]:
    return [addr for addr, _, _ in extract_emails_with_sources(raw_html, text, cf_list)]


def extract_phones(raw_html: str) -> list[str]:
    phones = []
    for m in re.finditer(r"tel:([^\"'<>]{6,40})", raw_html, re.I):
        v = html.unescape(m.group(1))
        v = re.sub(r"%20", " ", v, flags=re.I)
        v = re.sub(r"%2B", "+", v, flags=re.I).replace("%", "")  # malformed escapes: keep the digits
        p = re.sub(r"[^0-9+()\s.\-/]", " ", v).strip()
        p = re.sub(r"\s+", " ", p)
        if len(re.sub(r"\D", "", p)) >= 7:
            phones.append(p)
    return phones


def dedupe_phones(phones: list[str]) -> list[str]:
    """Drop duplicates and fragments (same digits, or digits contained in a longer number)."""
    out: list[tuple[str, str]] = []
    for p in phones:
        d = re.sub(r"\D", "", p)
        d_cmp = d.lstrip("0")
        if not d_cmp or any(d_cmp in od.lstrip("0") for _, od in out):
            continue
        out = [(op, od) for op, od in out if od.lstrip("0") not in d_cmp]
        out.append((p, d))
    return [p for p, _ in out]


def rank_emails(emails: list[str], site_domain: str, explicit_set: set[str] | None = None) -> list[str]:
    exp = explicit_set or set()

    def score(e):
        local, dom = e.split("@", 1)
        s = 0
        if site_domain and (dom == site_domain or dom.endswith("." + site_domain) or site_domain.endswith(dom)):
            s -= 10
        if e in exp:
            s -= 8  # website's explicitly published mailto / cfemail wins over incidental plain-text addresses
        if local in LOW_VALUE_LOCALPARTS or local.split(".")[0] in LOW_VALUE_LOCALPARTS:
            s += 20
        if local in ("sales", "export", "import", "purchase", "purchasing", "buying", "einkauf", "compras", "achats", "procurement"):
            s -= 5
        return s
    return sorted(dict.fromkeys(emails), key=score)


def candidate_links(base: str, links: list[tuple[str, str]], site_domain: str, limit: int) -> list[str]:
    scored = []
    for href, label in links:
        if not href or href.startswith(("mailto:", "tel:", "javascript:", "#")):
            continue
        url = urljoin(base, href).split("#")[0]
        if domain_of(url) != site_domain:
            continue
        hay = (urlparse(url).path + " " + label).lower()
        hits = [w for w in CONTACT_WORDS if w in hay]
        if hits:
            pri = 0 if any(w in hay for w in ("contact", "kontakt", "contact", "impressum", "imprint", "contato", "contacto", "contatti")) else 1
            scored.append((pri, len(url), url))
    out, seen = [], set()
    for _, _, url in sorted(scored):
        if url not in seen:
            seen.add(url)
            out.append(url)
    return out[:limit]


def tidy_text(parts: list[str]) -> str:
    text = html.unescape("".join(parts))
    text = re.sub(r"[ \t\r\f\v\u00a0]+", " ", text)
    lines = [l.strip() for l in text.split("\n")]
    out, prev = [], None
    for l in lines:
        if l and l != prev:
            out.append(l)
        prev = l
    return "\n".join(out)


def enrich_one(lead: dict, max_pages: int, timeout: float, max_chars: int) -> tuple[dict, str, str]:
    """Returns (updates, snapshot_text, error)."""
    start = normalize_url(lead["website"])
    site_domain = domain_of(start)
    visited, queue = [], [start]
    emails, phones, socials, wa = [], [], {k: [] for k in SOCIAL_PATTERNS}, []
    email_provenance: dict[str, tuple[str, str]] = {}
    explicit_emails: set[str] = set()
    snapshot, contact_page, title, desc, error = [], "", "", "", ""
    https_tried = start.startswith("https://")
    home_done = False

    while queue and len(visited) < max_pages:
        url = queue.pop(0)
        if url in visited:
            continue
        visited.append(url)
        try:
            final, raw = fetch(url, timeout)
        except Exception as e:
            if not home_done and not https_tried and url.startswith("http://"):
                https_tried = True
                queue.insert(0, "https://" + url[len("http://"):])
                continue
            if not home_done:
                hdrs = getattr(e, "headers", None)
                if hdrs is not None and (hdrs.get("cf-mitigated") or "captcha" in str(hdrs).lower()):
                    error = ("blocked by bot protection (CAPTCHA/challenge) - not bypassed; "
                             "check this site manually in a browser")
                else:
                    error = f"{type(e).__name__}: {str(e)[:120]}"
            continue
        if not raw:
            continue
        is_home = not home_done
        home_done = True
        if is_home:
            error = ""
            site_domain = domain_of(final) or site_domain
        p = _Extractor()
        try:
            p.feed(raw)
        except Exception:
            pass
        text = tidy_text(p.text)
        sourced = extract_emails_with_sources(raw, text, p.cf_emails, page_url=final)
        page_emails = [addr for addr, _, _ in sourced]
        for addr, method, src_u in sourced:
            if method in ("mailto", "cfemail"):
                explicit_emails.add(addr)
                email_provenance[addr] = (method, src_u)
            elif addr not in email_provenance:
                email_provenance[addr] = (method, src_u)
        emails += page_emails
        phones += extract_phones(raw)
        for k, rx in SOCIAL_PATTERNS.items():
            socials[k] += [m.rstrip("/").rstrip("\\") for m in rx.findall(raw)]
        wa += ["+" + n for n in WHATSAPP_RE.findall(raw)]
        if not title:
            title, desc = p.title.strip(), p.meta_desc.strip()
        if page_emails and not contact_page and not is_home:
            contact_page = final
        snapshot.append(f"\n===== {final} =====\n{text[: max_chars // max(1, max_pages // 2)]}")
        if is_home:
            queue += candidate_links(final, p.links, site_domain, max_pages * 2)

    if not snapshot:
        return {}, "", error or "no HTML content"

    # Remove any cross-page text-only concatenation artifacts against explicit mailto/cfemail addresses
    emails = [
        e for e in emails
        if e in explicit_emails or not any(
            e.endswith(exp) and len(e) > len(exp) and e[: -len(exp)].isalpha()
            for exp in explicit_emails
        )
    ]
    emails = rank_emails(emails, site_domain, explicit_set=explicit_emails)
    if not phones:  # fall back to phone-like strings only near contact words in snapshot
        joined = "\n".join(snapshot)
        for m in re.finditer(r"(?:tel|phone|telefon|tél|teléfono|telefone|fon|mobile|whatsapp)[^\n\d+]{0,12}(" + PHONE_TEXT_RE.pattern + ")", joined, re.I):
            digits = re.sub(r"\D", "", m.group(1))
            if 8 <= len(digits) <= 15:
                phones.append(m.group(1).strip())
    phones = dedupe_phones(phones)
    first_src_page = email_provenance[emails[0]][1] if (emails and emails[0] in email_provenance) else ""
    source_summary = "; ".join(
        f"{e} ({email_provenance[e][0]} @ {email_provenance[e][1]})"
        for e in emails[:4] if e in email_provenance
    )
    updates = {
        "emails": join_list(emails + split_list(lead.get("emails", ""))),
        "email_source": source_summary or lead.get("email_source", ""),
        "phones": join_list(dedupe_phones(phones[:5] + split_list(lead.get("phones", "")))),
        "whatsapp": join_list(split_list(lead.get("whatsapp", "")) + wa[:3]),
        "contact_page": lead.get("contact_page") or contact_page or first_src_page,
    }
    for k, vals in socials.items():
        if vals and not lead.get(k):
            updates[k] = vals[0]
    if desc and not lead.get("description"):
        updates["description"] = desc[:300]
    if emails:
        updates["verified"] = "site"  # found on their own website (not guessed)
    header = (f"# {lead.get('company') or site_domain}\n# website: {start}\n# title: {title}\n"
              f"# description: {desc}\n# emails: {updates['emails']}\n"
              f"# email_sources: {updates['email_source']}\n# phones: {updates['phones']}\n"
              f"# fetched: {now()} pages={len(visited)}\n")
    return updates, (header + "".join(snapshot))[: max_chars + 2000], ""


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("campaign")
    ap.add_argument("--status", default="new", help="comma list of statuses to process (default: new)")
    ap.add_argument("--all", action="store_true", help="process every lead with a website")
    ap.add_argument("--id", action="append", help="only these lead ids (repeatable)")
    ap.add_argument("--workers", type=int_range(1, 32), default=6)
    ap.add_argument("--max-pages", type=int_range(1, 30), default=6, help="pages per site (homepage + contact/about)")
    ap.add_argument("--timeout", type=float_range(1, 120), default=15)
    ap.add_argument("--max-chars", type=int_range(500, 200000), default=12000, help="snapshot size per lead")
    ap.add_argument("--limit", type=int_range(1), help="max leads this run")
    a = ap.parse_args()

    c = Campaign(a.campaign)
    c.require()
    c.pages.mkdir(parents=True, exist_ok=True)
    rows = c.load()
    statuses = set(a.status.split(","))
    todo = [r for r in rows if r["website"] and not is_platform(domain_of(r["website"])) and (
        (a.id and (r["id"] in a.id or r["domain"] in a.id)) or
        (not a.id and (a.all or r["status"] in statuses)))]
    if a.limit:
        todo = todo[: a.limit]
    if not todo:
        print("Nothing to enrich (check --status / --all / --id). Leads without website are skipped.")
        return
    print(f"Enriching {len(todo)} leads with {a.workers} workers ...")
    lock = threading.Lock()
    done = ok = 0
    t0 = time.time()
    with ThreadPoolExecutor(max_workers=a.workers) as ex:
        futs = {ex.submit(enrich_one, r, a.max_pages, a.timeout, a.max_chars): r for r in todo}
        for fut in as_completed(futs):
            r = futs[fut]
            try:
                upd, snap, err = fut.result()
            except Exception as e:  # never let one site kill the run
                upd, snap, err = {}, "", f"{type(e).__name__}: {e}"
            with lock:
                done += 1
                if err:
                    r["status"] = "error" if r["status"] == "new" else r["status"]
                    r["notes"] = (r["notes"] + " | " if r["notes"] else "") + f"enrich failed: {err}"
                    print(f"[{done}/{len(todo)}] FAIL {r['id']}: {err}")
                else:
                    ok += 1
                    for k, v in upd.items():
                        if v:
                            r[k] = v
                    if r["status"] in ("new", "error"):
                        r["status"] = "enriched"
                    (c.pages / f"{r['id']}.txt").write_text(snap, encoding="utf-8")
                    print(f"[{done}/{len(todo)}] ok   {r['id']}: emails={r['emails'] or '-'} phones={len(split_list(r['phones']))}")
                r["updated_at"] = now()
                if done % 10 == 0:
                    c.save(rows)
    c.save(rows)
    with_email = sum(1 for r in todo if r["emails"])
    print(f"Done in {time.time() - t0:.0f}s: {ok}/{len(todo)} fetched, {with_email} with email. "
          f"Snapshots in {c.pages}")


if __name__ == "__main__":
    main()
