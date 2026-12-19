"""Shared helpers: lead schema, CSV storage, ids, small utilities (stdlib only)."""
from __future__ import annotations

import csv
import datetime as _dt
import json
import os
import re
import sys
import tempfile
from pathlib import Path
from urllib.parse import urlparse

# Make Windows consoles print UTF-8 safely.
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
    except Exception:
        pass

SKILL_DIR = Path(__file__).resolve().parent.parent

FIELDS = [
    "id", "company", "website", "domain", "country", "city", "address", "category",
    "description", "emails", "email_check", "email_check_detail", "phones", "whatsapp",
    "linkedin", "facebook", "instagram", "twitter", "youtube", "tiktok", "contact_page",
    "contact_name", "contact_role", "rating", "reviews", "source", "source_url",
    "score", "grade", "score_reason", "hook", "status", "reply_intent", "reply_summary",
    "verified", "notes", "created_at", "updated_at",
]

EMAIL_CHECKS = ["", "valid", "risky", "invalid", "unknown"]

REPLY_INTENTS = [
    "", "interested", "question", "referral", "out_of_office",
    "not_interested", "unsubscribe", "bounce", "needs_review",
]

STATUSES = [
    "new", "enriched", "scored", "drafted", "sent", "replied", "meeting", "won",
    "bounced", "unsubscribed", "skip", "error",
]

# Fields holding ';'-separated lists that should be merged (union) rather than overwritten.
LIST_FIELDS = {"emails", "phones", "whatsapp"}


def now() -> str:
    return _dt.datetime.now().replace(microsecond=0).isoformat(sep=" ")


def int_range(lo: int, hi: int | None = None):
    """argparse type: integer within [lo, hi]."""
    import argparse

    def check(value: str) -> int:
        try:
            v = int(value)
        except ValueError:
            raise argparse.ArgumentTypeError(f"must be an integer, got {value!r}")
        if v < lo or (hi is not None and v > hi):
            raise argparse.ArgumentTypeError(
                f"must be >= {lo}" + (f" and <= {hi}" if hi is not None else "") + f", got {v}")
        return v
    return check


def float_range(lo: float, hi: float | None = None):
    import argparse

    def check(value: str) -> float:
        try:
            v = float(value)
        except ValueError:
            raise argparse.ArgumentTypeError(f"must be a number, got {value!r}")
        if v != v or v < lo or (hi is not None and v > hi):  # v != v -> NaN
            raise argparse.ArgumentTypeError(f"must be >= {lo}" + (f" and <= {hi}" if hi else "") + f", got {value}")
        return v
    return check


def today() -> str:
    return _dt.date.today().isoformat()


def normalize_url(url: str) -> str:
    url = (url or "").strip()
    if not url:
        return ""
    if not re.match(r"^https?://", url, re.I):
        url = "http://" + url
    return url


def domain_of(url: str) -> str:
    url = normalize_url(url)
    if not url:
        return ""
    host = (urlparse(url).hostname or "").lower()
    return host[4:] if host.startswith("www.") else host


def slug(text: str) -> str:
    text = re.sub(r"[^\w]+", "-", (text or "").lower(), flags=re.UNICODE).strip("-")
    return text[:60] or "lead"


# Domains that are platforms, not company websites -> don't use as identity.
PLATFORM_DOMAINS = {
    "facebook.com", "instagram.com", "linkedin.com", "twitter.com", "x.com", "youtube.com",
    "google.com", "goo.gl", "maps.google.com", "business.site", "wa.me", "linktr.ee",
    "tiktok.com", "yelp.com", "amazon.com", "ebay.com", "alibaba.com", "sites.google.com",
}


def is_platform(domain: str) -> bool:
    return any(domain == d or domain.endswith("." + d) for d in PLATFORM_DOMAINS)


def make_id(row: dict) -> str:
    dom = row.get("domain") or domain_of(row.get("website", ""))
    if dom and not is_platform(dom):
        return dom
    return slug(f"{row.get('company', '')}-{row.get('city', '') or row.get('country', '')}")


def split_list(value: str) -> list[str]:
    return [v.strip() for v in re.split(r"[;,\n]", value or "") if v.strip()]


def join_list(values) -> str:
    seen, out = set(), []
    for v in values:
        key = v.lower()
        if v and key not in seen:
            seen.add(key)
            out.append(v)
    return ";".join(out)


# ---- Unified user configuration & data directory ----
def config_home() -> Path:
    env = os.environ.get("TLH_HOME")
    return Path(env).resolve() if env else (Path.home() / ".trade-lead-hunter")


def load_app_config() -> dict:
    p = config_home() / "config.json"
    if not p.exists():
        return {}
    try:
        data = json.loads(p.read_text(encoding="utf-8-sig"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def save_app_config(updates: dict) -> dict:
    home = config_home()
    home.mkdir(parents=True, exist_ok=True)
    cfg = load_app_config()
    cfg.update(updates)
    p = home / "config.json"
    fd, tmp = tempfile.mkstemp(dir=home, suffix=".tmp")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)
    os.replace(tmp, p)
    return cfg


def _default_data_root() -> Path:
    if os.name == "nt" and Path("D:/Workspace").exists():
        return Path("D:/Workspace/trade-leads")
    return Path.home() / "trade-leads"


def get_data_root() -> Path:
    env = os.environ.get("TLH_DATA_ROOT")
    if env:
        return Path(env).resolve()
    cfg = load_app_config()
    raw = cfg.get("data_root")
    if raw:
        return Path(raw).resolve()
    root = _default_data_root().resolve()
    save_app_config({"data_root": str(root), "recent_roots": [str(root)]})
    return root


def register_recent_root(root: Path) -> None:
    try:
        r_str = str(root.resolve())
        temp_prefix = str(Path(tempfile.gettempdir()).resolve()).lower()
        if r_str.lower().startswith(temp_prefix) and not os.environ.get("TLH_HOME"):
            return
        cfg = load_app_config()
        recents = [x for x in (cfg.get("recent_roots") or []) if isinstance(x, str)]
        if r_str not in recents:
            recents.insert(0, r_str)
            save_app_config({"recent_roots": recents[:12]})
    except Exception:
        pass


def set_data_root(new_root: str | os.PathLike) -> Path:
    root = Path(new_root).expanduser().resolve()
    root.mkdir(parents=True, exist_ok=True)
    cfg = load_app_config()
    recents = [str(root)] + [x for x in (cfg.get("recent_roots") or []) if x != str(root)]
    save_app_config({"data_root": str(root), "recent_roots": recents[:12]})
    return root


def resolve_campaign_dir(path: str | os.PathLike) -> Path:
    p = Path(path).expanduser()
    if p.is_absolute():
        return p.resolve()
    cwd_target = (Path.cwd() / p).resolve()
    if (cwd_target / "leads.csv").exists():
        register_recent_root(cwd_target.parent)
        return cwd_target
    parts = p.parts
    if len(parts) == 1 and parts[0] not in (".", ".."):
        return (get_data_root() / parts[0]).resolve()
    if len(parts) == 2 and parts[0].lower() == "trade-leads":
        return (get_data_root() / parts[1]).resolve()
    return cwd_target


class Campaign:
    def __init__(self, path: str | os.PathLike):
        self.dir = resolve_campaign_dir(path)
        self.leads_csv = self.dir / "leads.csv"
        self.pages = self.dir / "pages"
        self.drafts = self.dir / "drafts"
        self.sent_dir = self.drafts / "sent"
        self.sent_log = self.dir / "sent_log.csv"
        self.suppression = self.dir / "suppression.txt"
        self.profile = self.dir / "profile.md"
        self.smtp = self.dir / "smtp.json"
        self.imap = self.dir / "imap.json"
        self.email_verify_json = self.dir / "email_verification.json"
        self.replies_csv = self.dir / "replies.csv"
        self.replies_dir = self.dir / "replies"

    def ensure(self) -> None:
        for d in (self.dir, self.pages, self.drafts, self.sent_dir):
            d.mkdir(parents=True, exist_ok=True)
        if not self.leads_csv.exists():
            self.save([])
        if not self.suppression.exists():
            self.suppression.write_text(
                "# One email or @domain per line. These are never contacted.\n", encoding="utf-8"
            )

    def require(self) -> None:
        if not self.leads_csv.exists():
            sys.exit(f"Campaign not initialised: {self.dir}\nRun: leads.py init \"{self.dir}\"")

    # ---- leads storage ----
    def load(self) -> list[dict]:
        if not self.leads_csv.exists():
            return []
        with open(self.leads_csv, newline="", encoding="utf-8-sig") as f:
            rows = list(csv.DictReader(f))
        for r in rows:
            for k in FIELDS:
                r.setdefault(k, "")
        return rows

    def save(self, rows: list[dict]) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        extra = sorted({k for r in rows for k in r if k not in FIELDS and k is not None})
        fd, tmp = tempfile.mkstemp(dir=self.dir, suffix=".tmp")
        with os.fdopen(fd, "w", newline="", encoding="utf-8-sig") as f:
            w = csv.DictWriter(f, fieldnames=FIELDS + extra, extrasaction="ignore")
            w.writeheader()
            for r in rows:
                w.writerow({k: r.get(k, "") for k in FIELDS + extra})
        os.replace(tmp, self.leads_csv)

    def suppressed(self) -> set[str]:
        if not self.suppression.exists():
            return set()
        out = set()
        for line in self.suppression.read_text(encoding="utf-8").splitlines():
            line = line.strip().lower()
            if line and not line.startswith("#"):
                out.add(line)
        return out

    def add_suppression(self, *addrs: str) -> list[str]:
        """Write email(s) or @domain(s) to suppression.txt immediately as an independent block."""
        self.ensure()
        existing = self.suppressed()
        added: list[str] = []
        with open(self.suppression, "a", encoding="utf-8") as f:
            for raw in addrs:
                for item in split_list(raw):
                    clean = item.strip().lower()
                    if clean and ("@" in clean) and clean not in existing:
                        f.write(clean + "\n")
                        existing.add(clean)
                        added.append(clean)
        return added


def is_suppressed(email: str, suppressed: set[str]) -> bool:
    email = email.lower().strip()
    dom = email.split("@")[-1]
    return email in suppressed or ("@" + dom) in suppressed or dom in suppressed


def merge_lead(existing: dict, new: dict, overwrite: bool = False) -> bool:
    """Merge `new` into `existing`. Returns True if anything changed."""
    changed = False
    for k, v in new.items():
        if k in ("id", "created_at") or v is None:
            continue
        v = str(v).strip()
        if not v:
            continue
        old = existing.get(k, "") or ""
        if k in LIST_FIELDS:
            merged = join_list(split_list(old) + split_list(v))
            if merged != old:
                existing[k] = merged
                changed = True
        elif overwrite or not old:
            if old != v:
                existing[k] = v
                changed = True
    if changed:
        existing["updated_at"] = now()
    return changed


def upsert(rows: list[dict], new: dict, overwrite: bool = False) -> tuple[str, str]:
    """Insert or merge a lead. Returns (id, 'added'|'merged'|'unchanged')."""
    new = {k: ("" if v is None else str(v).strip()) for k, v in new.items()}
    if new.get("website"):
        new["website"] = normalize_url(new["website"])
        new.setdefault("domain", "")
        if not new["domain"]:
            d = domain_of(new["website"])
            new["domain"] = "" if is_platform(d) else d
    lid = new.get("id") or make_id(new)
    for r in rows:
        if r["id"] == lid or (new.get("domain") and r.get("domain") == new["domain"]):
            return r["id"], ("merged" if merge_lead(r, new, overwrite) else "unchanged")
    row = {k: "" for k in FIELDS}
    row.update(new)
    row["id"] = lid
    row["status"] = row.get("status") or "new"
    row["verified"] = row.get("verified") or "no"
    row["created_at"] = row["updated_at"] = now()
    rows.append(row)
    return lid, "added"
