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
    "description", "emails", "email_source", "email_check", "email_check_detail", "phones", "whatsapp",
    "linkedin", "facebook", "instagram", "twitter", "youtube", "tiktok", "contact_page",
    "contact_name", "contact_role", "rating", "reviews", "source", "source_url",
    "score", "grade", "score_reason", "hook", "status", "hold_reason", "reply_intent", "reply_summary",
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

STRICT_EMAIL_RE = re.compile(
    r"^[A-Za-z0-9._%+\-]+@[A-Za-z0-9](?:[A-Za-z0-9\-]*[A-Za-z0-9])?"
    r"(?:\.[A-Za-z0-9](?:[A-Za-z0-9\-]*[A-Za-z0-9])?)*\.[A-Za-z]{2,24}$"
)
STRICT_DOMAIN_RE = re.compile(
    r"^[A-Za-z0-9](?:[A-Za-z0-9\-]*[A-Za-z0-9])?"
    r"(?:\.[A-Za-z0-9](?:[A-Za-z0-9\-]*[A-Za-z0-9])?)*\.[A-Za-z]{2,24}$"
)
CONTACT_HOLD_RE = re.compile(r"\[暂停发信待核实:\s*([^\]]+)\]")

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
    return [v.strip() for v in re.split(r"[;,\n\r；，、]+", value or "") if v.strip()]


def join_list(values) -> str:
    seen, out = set(), []
    for v in values:
        key = v.lower()
        if v and key not in seen:
            seen.add(key)
            out.append(v)
    return ";".join(out)


def parse_email_tokens(raw: str, allow_domains: bool = False) -> tuple[list[str], list[str]]:
    """Shared parser for lead email cells and suppression entries.

    Handles ASCII/Chinese separators (; ； , ， 、 | newline), RFC display names (`Alice <a@b.de>`,
    `"Weber, Klaus" <k@b.de>`), `mailto:`, parenthesized addresses, and (when allow_domains=True)
    normalizes bare domains (`example.de`) and `@example.de` uniformly to `@example.de`.
    Returns `(deduped_valid_lowercase, invalid_tokens)`.
    """
    if not raw or not str(raw).strip():
        return [], []
    trans = str.maketrans({"；": ";", "，": ",", "、": ";", "｜": ";", "＜": "<", "＞": ">", "＠": "@"})
    s = str(raw).translate(trans)

    chunks: list[str] = []
    buf: list[str] = []
    in_quote = False
    angle_depth = 0
    for ch in s:
        if ch == '"':
            in_quote = not in_quote
            buf.append(ch)
        elif not in_quote and ch == "<":
            angle_depth += 1
            buf.append(ch)
        elif not in_quote and ch == ">" and angle_depth > 0:
            angle_depth -= 1
            buf.append(ch)
        elif not in_quote and angle_depth == 0 and ch in ";,\n\r\t|":
            tok = "".join(buf).strip()
            if tok:
                chunks.append(tok)
            buf = []
        else:
            buf.append(ch)
    tail = "".join(buf).strip()
    if tail:
        chunks.append(tail)

    valid: list[str] = []
    invalid: list[str] = []
    seen: set[str] = set()

    def _add_valid(v: str) -> None:
        vl = v.lower()
        if vl not in seen:
            seen.add(vl)
            valid.append(vl)

    def _clean_mailto(val: str) -> str:
        v = val.strip()
        if v.lower().startswith("mailto:"):
            v = v[7:].split("?", 1)[0].strip()
        return v

    def _check_atom(tok: str) -> None:
        t = _clean_mailto(tok).strip().strip("'\"")
        if not t:
            return
        if STRICT_EMAIL_RE.fullmatch(t):
            _add_valid(t)
            return
        if allow_domains:
            dom = t[1:] if t.startswith("@") else t
            if "/" not in dom and ":" not in dom and STRICT_DOMAIN_RE.fullmatch(dom):
                _add_valid("@" + dom)
                return
        invalid.append(tok.strip())

    for chunk in chunks:
        c_clean = _clean_mailto(chunk)
        m_ang = re.fullmatch(r"[^<>]*<\s*([^<>]+?)\s*>", c_clean)
        if m_ang:
            inner = _clean_mailto(m_ang.group(1)).strip()
            if STRICT_EMAIL_RE.fullmatch(inner):
                _add_valid(inner)
            else:
                invalid.append(chunk)
            continue
        m_par = re.fullmatch(r"[^()（）@]+[（(]\s*([^()（）\s]+@[^()（）\s]+)\s*[)）]", c_clean)
        if m_par:
            inner = _clean_mailto(m_par.group(1)).strip()
            if STRICT_EMAIL_RE.fullmatch(inner):
                _add_valid(inner)
            else:
                invalid.append(chunk)
            continue
        ws_parts = c_clean.split()
        if len(ws_parts) > 1 and all(("@" in p or (allow_domains and "." in p)) for p in ws_parts):
            for p in ws_parts:
                _check_atom(p)
        else:
            _check_atom(chunk)

    return valid, invalid


def has_contact_hold(row: dict) -> str:
    dedicated = (row.get("hold_reason") or "").strip()
    legacy = CONTACT_HOLD_RE.findall(row.get("notes") or "")
    parts = ([dedicated] if dedicated else []) + [x for x in legacy if x and x not in dedicated]
    return "；".join(parts)


def add_contact_hold(row: dict, reason: str) -> bool:
    clean_reason = (reason or "").replace("]", ")").strip()
    if not clean_reason:
        return False
    cur = (row.get("hold_reason") or "").strip()
    existing_items = [x.strip() for x in cur.split("；") if x.strip()]
    if clean_reason in existing_items:
        return False
    existing_items.append(clean_reason)
    row["hold_reason"] = "；".join(existing_items)
    return True


def clear_contact_hold(row: dict) -> bool:
    changed = False
    if (row.get("hold_reason") or "").strip():
        row["hold_reason"] = ""
        changed = True
    cur = row.get("notes") or ""
    if CONTACT_HOLD_RE.search(cur):
        parts = [p.strip() for p in cur.split("|")]
        kept = [p for p in parts if p and not CONTACT_HOLD_RE.fullmatch(p)]
        cleaned = " | ".join(CONTACT_HOLD_RE.sub("", p).strip() for p in kept)
        cleaned = re.sub(r"\s*\|\s*\|\s*", " | ", cleaned).strip(" |")
        row["notes"] = cleaned
        changed = True
    return changed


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

    def check_writable(self) -> None:
        if self.stale_backup_target:
            sys.exit(
                f"当前路径是已迁移项目的旧备份副本：{self.dir}\n"
                f"禁止静默写入备份，请改用正式项目目录：{self.stale_backup_target}"
            )

    def ensure(self) -> None:
        self.check_writable()
        for d in (self.dir, self.pages, self.drafts, self.sent_dir):
            d.mkdir(parents=True, exist_ok=True)
        if not self.leads_csv.exists():
            self.save([])
        if not self.suppression.exists():
            self.suppression.write_text(
                "# One email or @domain per line. These are never contacted.\n", encoding="utf-8"
            )

    def require(self) -> None:
        self.check_writable()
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
        self.check_writable()
        self.dir.mkdir(parents=True, exist_ok=True)
        extra = sorted({
            k for r in rows for k in r
            if k not in FIELDS and k is not None and not str(k).startswith("_")
        })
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
            raw = line.strip()
            if not raw or raw.startswith("#"):
                continue
            valid, _ = parse_email_tokens(raw, allow_domains=True)
            if valid:
                out.update(valid)
            else:
                out.add(raw.lower())
        return out

    def add_suppression_detailed(self, *addrs: str) -> dict:
        """Parse, validate, normalize (@domain / pure email), and append to suppression.txt."""
        self.ensure()
        existing = self.suppressed()
        added: list[str] = []
        already: list[str] = []
        valid_all: list[str] = []
        invalid_all: list[str] = []
        for raw in addrs:
            v_list, inv_list = parse_email_tokens(raw, allow_domains=True)
            for inv in inv_list:
                if inv not in invalid_all:
                    invalid_all.append(inv)
            for v in v_list:
                if v not in valid_all:
                    valid_all.append(v)
        if valid_all:
            with open(self.suppression, "a", encoding="utf-8") as f:
                for clean in valid_all:
                    if clean not in existing:
                        f.write(clean + "\n")
                        existing.add(clean)
                        added.append(clean)
                    else:
                        already.append(clean)
        return {"added": added, "already_present": already, "valid": valid_all, "invalid": invalid_all}

    def add_suppression(self, *addrs: str) -> list[str]:
        """Write email(s) or @domain(s) to suppression.txt immediately as an independent block."""
        return self.add_suppression_detailed(*addrs)["added"]

    def remove_suppression(self, raw_item: str) -> dict:
        """Remove specific email/@domain while preserving any other addresses sharing a legacy multi-address line."""
        self.check_writable()
        item_s = (raw_item or "").strip()
        if not item_s:
            return {"removed": [], "still_protected_neighbors": []}
        valid, _ = parse_email_tokens(item_s, allow_domains=True)
        targets = {item_s.lower()} | set(valid)
        if item_s.startswith("@"):
            targets.add(item_s[1:].lower())
        elif "." in item_s and "@" not in item_s:
            targets.add("@" + item_s.lower())

        lines = self.suppression.read_text(encoding="utf-8").splitlines() if self.suppression.exists() else []
        kept: list[str] = []
        removed: list[str] = []
        neighbors_preserved: list[str] = []
        stamp = today()

        for l in lines:
            s = l.strip()
            if not s or s.startswith("#"):
                kept.append(l)
                continue
            lv, _ = parse_email_tokens(s, allow_domains=True)
            if not lv:
                if s.lower() in targets:
                    removed.append(s.lower())
                    continue
                kept.append(l)
                continue
            hit = [v for v in lv if v in targets or (v.startswith("@") and v[1:] in targets)]
            if not hit and s.lower() not in targets:
                kept.append(l)
                continue
            removed.extend(hit or [s.lower()])
            remain = [v for v in lv if v not in hit]
            if remain:
                kept.append(f"# [部分解除原记录留存 {stamp}] {s}")
                for r_addr in remain:
                    kept.append(r_addr)
                    if r_addr not in neighbors_preserved:
                        neighbors_preserved.append(r_addr)

        if self.suppression.exists() or removed:
            self.ensure()
            self.suppression.write_text("\n".join(kept) + "\n", encoding="utf-8")
        after_supp = self.suppressed()
        for nb in neighbors_preserved:
            if nb not in after_supp:
                self.add_suppression(nb)
        return {"removed": sorted(set(removed)), "still_protected_neighbors": neighbors_preserved}


def audit_suppression_file(c: Campaign, apply: bool = False) -> dict:
    """Inspect suppression.txt for malformed/combined/bare-domain entries; optionally repair while archiving originals."""
    if not c.suppression.exists():
        return {"abnormal": [], "repaired": False, "added_entries": [], "archived_originals": 0}
    raw_lines = c.suppression.read_text(encoding="utf-8").splitlines()
    abnormal: list[dict] = []
    comments: list[str] = []
    canonical_entries: list[str] = []
    seen: set[str] = set()

    def _keep(entry: str) -> None:
        el = entry.lower()
        if el not in seen:
            seen.add(el)
            canonical_entries.append(el)

    for idx, line in enumerate(raw_lines, start=1):
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.startswith("#"):
            comments.append(line)
            continue
        valid, invalid = parse_email_tokens(stripped, allow_domains=True)
        is_canonical = (not invalid and len(valid) == 1 and stripped.lower() == valid[0])
        if is_canonical:
            _keep(valid[0])
        else:
            abnormal.append({
                "line": idx,
                "original": stripped,
                "proposed": valid,
                "invalid": invalid,
            })
            for v in valid:
                _keep(v)

    if not apply or not abnormal:
        return {
            "abnormal": abnormal,
            "repaired": False,
            "total_effective": len(canonical_entries),
        }

    stamp = today()
    archive_comments = [
        f"# [原记录留存 {stamp} 第{item['line']}行] {item['original']}"
        for item in abnormal
    ]
    if not comments:
        comments = ["# One email or @domain per line. These are never contacted."]
    new_lines = comments + archive_comments + canonical_entries
    c.suppression.write_text("\n".join(new_lines) + "\n", encoding="utf-8")
    return {
        "abnormal": abnormal,
        "repaired": True,
        "archived_originals": len(archive_comments),
        "total_effective": len(canonical_entries),
    }


def is_suppressed(email: str, suppressed: set[str]) -> bool:
    valid, _ = parse_email_tokens(email, allow_domains=False)
    addr = valid[0] if valid else email.lower().strip()
    dom = addr.split("@")[-1]
    return addr in suppressed or ("@" + dom) in suppressed or dom in suppressed


def merge_lead(
    existing: dict, new: dict, overwrite: bool = False, suppressed: set[str] | None = None,
) -> bool:
    """Merge `new` into `existing`. Sticky unsubscribe/bounce & contact holds win over ordinary imports."""
    changed = False
    old_st = existing.get("status", "") or ""
    new_st = (new.get("status") or "").strip()
    force_pause = (new.get("_force_pause_reason") or "").strip()
    supp = suppressed or set()
    old_emails = parse_email_tokens(existing.get("emails", ""), allow_domains=False)[0]
    was_email_only_restrict = bool(old_emails) and all(is_suppressed(e, supp) for e in old_emails)

    for k, v in new.items():
        if k in ("id", "created_at", "status", "hold_reason") or str(k).startswith("_") or v is None:
            continue
        v = str(v).strip()
        if not v:
            continue
        old = existing.get(k, "") or ""
        if k == "emails":
            old_e = parse_email_tokens(old, allow_domains=False)[0]
            new_e = parse_email_tokens(v, allow_domains=False)[0]
            merged = join_list(old_e + new_e)
            if merged != old:
                existing[k] = merged
                changed = True
        elif k in LIST_FIELDS:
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

    # Status merge with strict unsubscribe/bounce priority, multi-contact awareness & conflict holds
    all_emails = parse_email_tokens(existing.get("emails", ""), allow_domains=False)[0]
    blocked_emails = [e for e in all_emails if is_suppressed(e, supp)]
    active_emails = [e for e in all_emails if not is_suppressed(e, supp)]
    if blocked_emails and active_emails:
        reordered = join_list(active_emails + blocked_emails)
        if reordered != existing.get("emails", ""):
            existing["emails"] = reordered
            changed = True

    if force_pause:
        if add_contact_hold(existing, force_pause):
            changed = True
        if old_st in ("", "new", "enriched", "scored", "drafted"):
            if old_st != "skip":
                existing["status"] = "skip"
                changed = True
        existing["_merge_status_note"] = (
            f"未知状态已触发暂停联系保护（当前客户状态为“{existing.get('status') or 'skip'}”，已标记待人工核实）"
        )
    elif old_st in ("unsubscribed", "bounced"):
        # Ordinary re-import of the same restricted email or company-wide restriction NEVER clears restriction.
        # Only if previous restriction was solely for specific suppressed email(s) and a DIFFERENT
        # non-suppressed colleague email is now added to the same company, keep blocked email tagged
        # and allow remaining active colleague(s) to stay contactable (100% order-independent import).
        if was_email_only_restrict and active_emails and new_st not in ("unsubscribed", "bounced"):
            target_st = new_st or "new"
            existing["status"] = target_st
            label = "退信失效邮箱" if old_st == "bounced" else "受退订限制邮箱"
            tag = f"{label}: {', '.join(blocked_emails)}"
            if tag not in (existing.get("notes") or ""):
                existing["notes"] = (existing["notes"] + " | " + tag) if existing.get("notes") else tag
            changed = True
    elif new_st == "unsubscribed":
        if not active_emails:
            if old_st != "unsubscribed":
                existing["status"] = "unsubscribed"
                changed = True
        else:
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
    elif new_st in ("skip", "error", "replied", "meeting", "won", "sent"):
        if overwrite or old_st in ("", "new"):
            if old_st != new_st:
                prev_label = old_st or "new"
                existing["status"] = new_st
                if prev_label != new_st and new_st in ("skip", "error", "replied", "meeting", "won"):
                    existing["_merge_status_note"] = (
                        f"已有客户原状态为“{prev_label}”，已按导入记录更新为“{new_st}”并暂停批量开发信，请核对"
                    )
                changed = True
        elif old_st != new_st:
            # Preserve existing follow-up progress (e.g. scored/drafted/sent/meeting), but pause outreach until verified!
            reason = f"原状态“{old_st}”与导入状态“{new_st}”不一致"
            if add_contact_hold(existing, reason):
                changed = True
            existing["_merge_status_note"] = (
                f"已有客户原状态为“{old_st}”，导入状态为“{new_st}”：已保留原跟进资料并暂停开发信，请核对确认"
            )
    elif new_st:
        if overwrite or not old_st:
            if old_st != new_st:
                existing["status"] = new_st
                changed = True

    if new.get("hold_reason"):
        if add_contact_hold(existing, str(new["hold_reason"])):
            changed = True

    if changed:
        existing["updated_at"] = now()
    return changed


def upsert(
    rows: list[dict], new: dict, overwrite: bool = False, campaign: Campaign | None = None,
) -> tuple[str, str]:
    """Insert or merge a lead. Writes suppression FIRST if the incoming record is unsubscribed/bounced."""
    force_pause = str(new.get("_force_pause_reason") or "").strip()
    new = {k: ("" if v is None else str(v).strip()) for k, v in new.items() if not str(k).startswith("_")}
    if force_pause:
        new["_force_pause_reason"] = force_pause

    if new.get("emails"):
        valid_e, _ = parse_email_tokens(new["emails"], allow_domains=False)
        new["emails"] = join_list(valid_e)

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
            # If the incoming unsubscribed row had no email column, suppress existing lead's single email
            if campaign is not None and (incoming_unsub or incoming_bounce) and not new.get("emails") and r.get("emails"):
                r_addrs = parse_email_tokens(r["emails"], allow_domains=False)[0]
                if len(r_addrs) == 1:
                    campaign.add_suppression(r_addrs[0])
                    supp = campaign.suppressed()
                elif len(r_addrs) > 1:
                    add_contact_hold(r, "导入无邮箱列的退订/退信记录，但该客户含多个联系人，请确认限制范围")
            return r["id"], ("merged" if merge_lead(r, new, overwrite, suppressed=supp) else "unchanged")

    row = {k: "" for k in FIELDS}
    row.update({k: v for k, v in new.items() if not str(k).startswith("_")})
    row["id"] = lid
    row["status"] = row.get("status") or "new"
    if force_pause:
        row["status"] = "skip"
        add_contact_hold(row, force_pause)
    row_emails = parse_email_tokens(row.get("emails", ""), allow_domains=False)[0]
    if row_emails and supp and all(is_suppressed(e, supp) for e in row_emails):
        if row["status"] in ("new", "enriched", "scored", "drafted"):
            row["status"] = "unsubscribed" if not incoming_bounce else "bounced"
    row["verified"] = row.get("verified") or "no"
    row["created_at"] = row["updated_at"] = now()
    rows.append(row)
    return lid, "added"


def compare_backup_and_target(backup_dir: Path, target_dir: Path) -> dict:
    """Compare suppression lists and restricted leads between a migrated backup and its formal target."""
    b_camp = Campaign(backup_dir.resolve())
    t_camp = Campaign(target_dir.resolve())
    b_supp = b_camp.suppressed()
    t_supp = t_camp.suppressed()
    b_rows = {r["id"]: r for r in b_camp.load()}
    t_rows = {r["id"]: r for r in t_camp.load()}

    backup_only_restricted = []
    for lid, br in b_rows.items():
        b_st = normalize_status(br.get("status", ""))[0]
        if b_st in ("unsubscribed", "bounced"):
            tr = t_rows.get(lid)
            t_st = normalize_status(tr.get("status", ""))[0] if tr else ""
            if t_st != b_st:
                backup_only_restricted.append({
                    "id": lid,
                    "company": br.get("company", ""),
                    "emails": br.get("emails", ""),
                    "backup_status": b_st,
                    "target_status": t_st or "(不存在)",
                })

    backup_only_leads = [
        {"id": lid, "company": br.get("company", ""), "emails": br.get("emails", ""), "status": br.get("status", "")}
        for lid, br in b_rows.items() if lid not in t_rows
    ]
    return {
        "backup_dir": str(b_camp.dir),
        "target_dir": str(t_camp.dir),
        "backup_only_suppressions": sorted(b_supp - t_supp),
        "target_only_suppressions": sorted(t_supp - b_supp),
        "backup_only_restricted_leads": backup_only_restricted,
        "backup_only_leads": backup_only_leads,
        "has_unsynced_restrictions": bool((b_supp - t_supp) or backup_only_restricted),
    }


def merge_backup_to_target(
    backup_dir: Path, target_dir: Path, sync_suppressions: bool = True, sync_leads: bool = False,
) -> dict:
    """Safely merge unsynced unsubscribes/restrictions (and optional new leads) from backup to formal target, preserving backup."""
    diff = compare_backup_and_target(backup_dir, target_dir)
    b_camp = Campaign(backup_dir.resolve())
    t_camp = Campaign(target_dir.resolve())
    t_camp.ensure()
    added_supp: list[str] = []
    updated_leads = 0
    added_leads = 0

    t_rows = t_camp.load()
    b_rows = {r["id"]: r for r in b_camp.load()}

    if sync_suppressions:
        if diff["backup_only_suppressions"]:
            added_supp.extend(t_camp.add_suppression(*diff["backup_only_suppressions"]))
        supp_now = t_camp.suppressed()
        for item in diff["backup_only_restricted_leads"]:
            br = b_rows.get(item["id"])
            if not br:
                continue
            b_st = normalize_status(br.get("status", ""))[0]
            b_addrs = parse_email_tokens(br.get("emails", ""), allow_domains=False)[0]
            if len(b_addrs) == 1:
                added_supp.extend(t_camp.add_suppression(b_addrs[0]))
                supp_now = t_camp.suppressed()
            tr = next((r for r in t_rows if r["id"] == item["id"]), None)
            if tr:
                t_addrs = parse_email_tokens(tr.get("emails", ""), allow_domains=False)[0]
                active = [e for e in t_addrs if not is_suppressed(e, supp_now)]
                if not active:
                    tr["status"] = b_st
                    tr["updated_at"] = now()
                    updated_leads += 1
                else:
                    add_contact_hold(tr, f"从旧备份同步到“{b_st}”记录，但同公司存在其他邮箱，请核对限制范围")
                    tr["updated_at"] = now()
                    updated_leads += 1

    if sync_leads:
        for item in diff["backup_only_leads"]:
            br = b_rows.get(item["id"])
            if br:
                _, res = upsert(t_rows, br, overwrite=False, campaign=t_camp)
                if res == "added":
                    added_leads += 1

    t_camp.save(t_rows)
    return {
        "ok": True,
        "added_suppressions": sorted(set(added_supp)),
        "updated_leads": updated_leads,
        "added_leads": added_leads,
        "backup_preserved": str(b_camp.dir),
        "target_dir": str(t_camp.dir),
    }
