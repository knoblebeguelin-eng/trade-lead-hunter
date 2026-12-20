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

MIGRATED_MARKER = ".migrated_to.json"
DEMO_MARKER = ".demo_campaign"

STATUS_ALIASES = {
    "新线索": "new", "新建": "new", "待处理": "new", "未联系": "new",
    "已补全": "enriched", "已抓取": "enriched",
    "已打分": "scored", "已评级": "scored",
    "已写信": "drafted", "已起草": "drafted", "草稿": "drafted",
    "已发送": "sent", "已发信": "sent", "已联系": "sent",
    "已回复": "replied", "已回信": "replied",
    "约谈中": "meeting", "沟通中": "meeting", "跟进中": "meeting", "洽谈中": "meeting",
    "已成交": "won", "成交": "won",
    "退信": "bounced", "已退信": "bounced", "弹回": "bounced", "bounce": "bounced", "hardbounce": "bounced",
    "已退订": "unsubscribed", "退订": "unsubscribed", "要求退订": "unsubscribed", "取消订阅": "unsubscribed",
    "拒收": "unsubscribed", "黑名单": "unsubscribed", "拉黑": "unsubscribed",
    "unsubscribe": "unsubscribed", "optout": "unsubscribed", "donotcontact": "unsubscribed", "dnc": "unsubscribed",
    "不合适": "skip", "跳过": "skip", "排除": "skip", "忽略": "skip", "skipped": "skip",
    "抓取失败": "error", "错误": "error", "失败": "error", "failed": "error",
}


class AmbiguousCampaignError(RuntimeError):
    """Raised when both CWD and unified data_root contain unmigrated campaigns of the same name."""


def normalize_status(val: str) -> tuple[str, bool]:
    s = (val or "").strip()
    if not s:
        return "", True
    low = s.lower()
    if low in STATUSES:
        return low, True
    if low in STATUS_ALIASES:
        return STATUS_ALIASES[low], True
    compact = re.sub(r"[\s_\-()（）]+", "", low)
    if compact in STATUSES:
        return compact, True
    if compact in STATUS_ALIASES:
        return STATUS_ALIASES[compact], True
    return s, False


def normalize_grade(val: str) -> tuple[str, bool]:
    s = (val or "").strip()
    if not s or s == "-":
        return "", True
    m = re.fullmatch(r"([A-Da-d])\s*(?:级|类|档)?", s)
    if m:
        return m.group(1).upper(), True
    return s, False


def normalize_score(val: str) -> tuple[str, bool]:
    s = (val or "").strip()
    if not s or s == "-":
        return "", True
    m = re.fullmatch(r"([+-]?\d+(?:\.\d+)?)\s*(?:分|pts?|points?|/\s*100)?", s, re.I)
    if not m:
        return s, False
    try:
        num = float(m.group(1))
    except ValueError:
        return s, False
    if num != num or not (0.0 <= num <= 100.0):
        return s, False
    return (str(int(num)) if num == int(num) else str(round(num, 2))), True


def safe_score_float(val: str, default: float = -1.0) -> float:
    canon, ok = normalize_score(val)
    if ok and canon:
        return float(canon)
    m = re.search(r"[+-]?\d+(?:\.\d+)?", str(val or ""))
    if m:
        try:
            return float(m.group(0))
        except ValueError:
            pass
    return default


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


def record_migration(src_dir: Path, dest_dir: Path) -> None:
    src_res = src_dir.resolve()
    dest_res = dest_dir.resolve()
    payload = {"source": str(src_res), "target": str(dest_res), "migrated_at": now()}
    try:
        (src_res / MIGRATED_MARKER).write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError:
        pass
    cfg = load_app_config()
    migs = dict(cfg.get("migrations") or {})
    migs[str(src_res).lower()] = str(dest_res)
    save_app_config({"migrations": migs})


def get_migration_target(camp_dir: Path) -> Path | None:
    res = camp_dir.resolve()
    marker = res / MIGRATED_MARKER
    if marker.exists():
        try:
            t = Path(json.loads(marker.read_text(encoding="utf-8")).get("target", "")).resolve()
            if t != res and (t / "leads.csv").exists():
                return t
        except Exception:
            pass
    cfg = load_app_config()
    migs = cfg.get("migrations") or {}
    t_raw = migs.get(str(res).lower())
    if t_raw:
        t = Path(t_raw).resolve()
        if t != res and (t / "leads.csv").exists():
            return t
    return None


def resolve_campaign_dir(path: str | os.PathLike) -> Path:
    p = Path(path).expanduser()
    if p.is_absolute():
        return p.resolve()
    parts = p.parts
    is_standard_rel = (
        (len(parts) == 1 and parts[0] not in (".", ".."))
        or (len(parts) == 2 and parts[0].lower() == "trade-leads")
    )
    if not is_standard_rel:
        cwd_target = (Path.cwd() / p).resolve()
        mig = get_migration_target(cwd_target)
        return mig if mig else cwd_target

    camp_name = parts[0] if len(parts) == 1 else parts[1]
    unified_target = (get_data_root() / camp_name).resolve()
    # Check both ./<camp_name> and ./trade-leads/<camp_name> in CWD
    cwd_candidates = []
    for cand in ((Path.cwd() / p).resolve(), (Path.cwd() / "trade-leads" / camp_name).resolve()):
        if cand != unified_target and cand not in cwd_candidates and (cand / "leads.csv").exists():
            cwd_candidates.append(cand)

    for cwd_cand in cwd_candidates:
        mig = get_migration_target(cwd_cand)
        if mig:
            return mig  # seamlessly redirect old workspace relative path to migrated target!
        if (unified_target / "leads.csv").exists():
            raise AmbiguousCampaignError(
                f"检测到同名项目“{camp_name}”同时存在于两处未合并目录，已停止操作以防读错名单：\n"
                f"  1. 统一数据目录: {unified_target}\n"
                f"  2. 当前工作区目录: {cwd_cand}\n"
                f"请传入明确的完整绝对路径，或在客户面板“📁 数据目录”中完成迁移选择。"
            )
        register_recent_root(cwd_cand.parent)
        return cwd_cand

    return unified_target


class Campaign:
    def __init__(self, path: str | os.PathLike):
        try:
            self.dir = resolve_campaign_dir(path)
        except AmbiguousCampaignError as e:
            sys.exit(str(e))
        self.stale_backup_target = get_migration_target(self.dir)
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
        if self.stale_backup_target:
            sys.exit(
                f"当前路径是已迁移项目的旧备份副本：{self.dir}\n"
                f"请改用迁移后的正式项目目录：{self.stale_backup_target}"
            )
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


def merge_lead(
    existing: dict, new: dict, overwrite: bool = False, suppressed: set[str] | None = None,
) -> bool:
    """Merge `new` into `existing`. Sticky unsubscribe always wins over ordinary statuses."""
    changed = False
    old_st = existing.get("status", "") or ""
    new_st = (new.get("status") or "").strip()
    supp = suppressed or set()
    old_emails = split_list(existing.get("emails", ""))
    was_email_only_unsub = bool(old_emails) and all(is_suppressed(e, supp) for e in old_emails)

    for k, v in new.items():
        if k in ("id", "created_at", "status") or v is None:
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
        elif k == "reply_intent" and old_st == "unsubscribed" and v != "unsubscribe":
            continue  # ordinary import cannot clear unsubscribe intent
        elif overwrite or not old:
            if old != v:
                existing[k] = v
                changed = True

    # Status merge with strict unsubscribe priority & multi-contact awareness
    all_emails = split_list(existing.get("emails", ""))
    blocked_emails = [e for e in all_emails if is_suppressed(e, supp)]
    active_emails = [e for e in all_emails if not is_suppressed(e, supp)]
    if blocked_emails and active_emails:
        # Put active contacts first so multi-contact companies see non-suppressed first
        reordered = join_list(active_emails + blocked_emails)
        if reordered != existing.get("emails", ""):
            existing["emails"] = reordered
            changed = True

    if old_st == "unsubscribed":
        # Ordinary re-import of the same email or a company-wide unsubscribe NEVER clears unsubscribed.
        # Only if previous unsubscribe was solely for specific suppressed email(s) and a DIFFERENT
        # non-suppressed colleague email is now added to the same company, keep blocked email tagged
        # and allow remaining active colleague(s) to stay contactable (order-independent import).
        if was_email_only_unsub and active_emails and new_st != "unsubscribed":
            existing["status"] = new_st or "new"
            tag = f"受退订限制邮箱: {', '.join(blocked_emails)}"
            if tag not in (existing.get("notes") or ""):
                existing["notes"] = (existing["notes"] + " | " + tag) if existing.get("notes") else tag
            changed = True
    elif new_st == "unsubscribed":
        if not active_emails:
            if old_st != "unsubscribed":
                existing["status"] = "unsubscribed"
                changed = True
        else:
            # Multi-contact company: specific unsubscribed email is in suppression.txt, active contacts remain
            tag = f"受退订限制邮箱: {', '.join(blocked_emails)}"
            if tag not in (existing.get("notes") or ""):
                existing["notes"] = (existing["notes"] + " | " + tag) if existing.get("notes") else tag
                changed = True
    elif new_st == "bounced":
        if not active_emails and old_st not in ("won", "meeting", "replied"):
            if old_st != "bounced":
                existing["status"] = "bounced"
                changed = True
        elif blocked_emails and active_emails:
            tag = f"退信失效邮箱: {', '.join(blocked_emails)}"
            if tag not in (existing.get("notes") or ""):
                existing["notes"] = (existing["notes"] + " | " + tag) if existing.get("notes") else tag
                changed = True
    elif new_st:
        if overwrite or not old_st:
            if old_st != new_st:
                existing["status"] = new_st
                changed = True

    if changed:
        existing["updated_at"] = now()
    return changed


def upsert(
    rows: list[dict], new: dict, overwrite: bool = False, campaign: Campaign | None = None,
) -> tuple[str, str]:
    """Insert or merge a lead. Writes suppression FIRST if the incoming record is unsubscribed/bounced."""
    new = {k: ("" if v is None else str(v).strip()) for k, v in new.items()}
    if new.get("status"):
        st_canon, st_ok = normalize_status(new["status"])
        if st_ok:
            new["status"] = st_canon
    if new.get("grade"):
        gr_canon, gr_ok = normalize_grade(new["grade"])
        if gr_ok:
            new["grade"] = gr_canon
    if new.get("score"):
        sc_canon, sc_ok = normalize_score(new["score"])
        if sc_ok:
            new["score"] = sc_canon

    if new.get("website"):
        new["website"] = normalize_url(new["website"])
        new.setdefault("domain", "")
        if not new["domain"]:
            d = domain_of(new["website"])
            new["domain"] = "" if is_platform(d) else d

    # Step 1: Write specific unsubscribed / bounced email(s) to suppression.txt FIRST!
    incoming_unsub = (new.get("status") == "unsubscribed" or new.get("reply_intent") == "unsubscribe")
    incoming_bounce = (new.get("status") == "bounced" or new.get("reply_intent") == "bounce")
    if campaign is not None and (incoming_unsub or incoming_bounce) and new.get("emails"):
        campaign.add_suppression(new["emails"])

    supp = campaign.suppressed() if campaign is not None else set()
    lid = new.get("id") or make_id(new)
    for r in rows:
        if r["id"] == lid or (new.get("domain") and r.get("domain") == new["domain"]):
            # If the incoming unsubscribed row had no email column, suppress existing lead's emails
            if campaign is not None and (incoming_unsub or incoming_bounce) and not new.get("emails") and r.get("emails"):
                campaign.add_suppression(r["emails"])
                supp = campaign.suppressed()
            return r["id"], ("merged" if merge_lead(r, new, overwrite, suppressed=supp) else "unchanged")

    row = {k: "" for k in FIELDS}
    row.update(new)
    row["id"] = lid
    row["status"] = row.get("status") or "new"
    # If all emails on a brand-new row are already in suppression.txt, enforce unsubscribed status
    row_emails = split_list(row.get("emails", ""))
    if row_emails and supp and all(is_suppressed(e, supp) for e in row_emails):
        if row["status"] in ("new", "enriched", "scored", "drafted"):
            row["status"] = "unsubscribed"
    row["verified"] = row.get("verified") or "no"
    row["created_at"] = row["updated_at"] = now()
    rows.append(row)
    return lid, "added"
