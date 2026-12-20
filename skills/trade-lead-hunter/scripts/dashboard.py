#!/usr/bin/env python3
"""Local Chinese web CRM & outreach dashboard (stdlib only, localhost only).

  python dashboard.py                    # serves unified data_root on http://127.0.0.1:8765
  python dashboard.py --root D:/work/trade-leads --port 9000 --no-browser

Full visual CRM: unified data directory with AI assistant, create/switch/import campaigns,
removable onboarding demo campaign, add/import (Chinese headers + Excel TSV + 3-row preview +
column mapping + per-row error report)/batch-edit/delete leads, table + Sales Kanban pipeline,
independent email domain MX checks, inbox reply & intent recognition, separate manual inquiry-reply
drafts vs cold outreach drafts, Mail Send Center (3-tier check, preview, test-to-self, versioned
human confirmation, scheduled/paused/resumable delivery, OS Credential Manager), profile editor,
suppression list and exact filtered CSV export.
"""
from __future__ import annotations

import argparse
import base64
import csv
import email.message
import io
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, urlparse

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _common import (DEMO_MARKER, EMAIL_CHECKS, FIELDS, MIGRATED_MARKER,  # noqa: E402
                     REPLY_INTENTS, SKILL_DIR, STATUSES, Campaign,
                     audit_suppression_file, clear_contact_hold,
                     compare_backup_and_target, get_data_root,
                     get_migration_target, has_contact_hold, int_range,
                     is_suppressed, join_list, load_app_config,
                     merge_backup_to_target, normalize_grade, normalize_score,
                     normalize_status, now, parse_email_tokens,
                     record_migration, register_recent_root, safe_score_float,
                     set_data_root, slug, split_list, upsert)
from _credentials import sanitize_secrets  # noqa: E402
import ai_workbench as wb_mod  # noqa: E402
import inbox as inbox_mod  # noqa: E402
import leads as leads_mod  # noqa: E402
import mail_center as mail_mod  # noqa: E402
import send as send_mod  # noqa: E402
import verify_emails as verify_mod  # noqa: E402

HTML_FILE = Path(__file__).resolve().parent / "dashboard.html"
NAME_RE = re.compile(r"^[\w\-. ()（）]{1,80}$", re.UNICODE)
DRAFT_RE = re.compile(r"^[\w\-.@]{1,120}\.md$", re.UNICODE)
REPLY_ID_RE = re.compile(r"^[\w\-.@]{1,140}$", re.UNICODE)
EDITABLE = [f for f in FIELDS if f not in ("id", "domain", "hold_reason", "email_source", "created_at", "updated_at")]
DEMO_NAME = "示例项目-虚构海外买家（可一键清除）"
LOCK = threading.RLock()
TASK_MGR = wb_mod.WorkbenchTaskManager(write_lock=LOCK)
MAIL_MGR = mail_mod.MailSendCenterManager(write_lock=LOCK)


class ApiError(Exception):
    def __init__(self, status: int, msg: str):
        super().__init__(msg)
        self.status = status


def campaigns(root: Path) -> list[str]:
    if not root.exists():
        return []
    return sorted(p.name for p in root.iterdir() if p.is_dir() and (p / "leads.csv").exists())


def discover_other_roots(active_root: Path) -> list[dict]:
    """Find other local trade-leads directories (e.g. from older versions or other workspaces)."""
    active_resolved = active_root.resolve()
    cfg = load_app_config()
    candidates: list[Path] = []
    for raw in (cfg.get("recent_roots") or []):
        if isinstance(raw, str) and raw.strip():
            candidates.append(Path(raw))
    candidates.append(Path.cwd() / "trade-leads")
    repo_tl = SKILL_DIR.parent.parent / "trade-leads"
    candidates.append(repo_tl)

    seen = {str(active_resolved).lower()}
    out = []
    for cand in candidates:
        try:
            r = cand.resolve()
        except Exception:
            continue
        key = str(r).lower()
        if key in seen or not r.exists() or not r.is_dir():
            continue
        seen.add(key)
        cs = [n for n in campaigns(r) if get_migration_target(r / n) != (active_resolved / n)]
        if cs:
            out.append({"path": str(r), "campaigns": cs})
    return out


def discover_backups_with_unsynced_edits(active_root: Path) -> list[dict]:
    """Check known migrated source directories for accidental post-migration edits not yet in active_root."""
    cfg = load_app_config()
    migs = cfg.get("migrations") or {}
    active_res = active_root.resolve()
    out = []
    for src_raw, tgt_raw in migs.items():
        try:
            src_p = Path(src_raw).resolve()
            tgt_p = Path(tgt_raw).resolve()
        except Exception:
            continue
        if not (src_p / "leads.csv").exists() or not (tgt_p / "leads.csv").exists():
            continue
        if tgt_p.parent != active_res and src_p.parent != active_res:
            continue
        diff = compare_backup_and_target(src_p, tgt_p)
        if diff["has_unsynced_restrictions"] or diff["backup_only_leads"]:
            out.append(dict(diff, name=tgt_p.name))
    return out


def get_campaign(root: Path, name: str | None, writable: bool = False) -> Campaign:
    if not name or not NAME_RE.match(name) or name in (".", "..") or ".." in name or name not in campaigns(root):
        raise ApiError(404, f"项目不存在: {name}")
    c = Campaign(root / name)
    if writable and c.stale_backup_target:
        raise ApiError(
            409,
            f"项目“{name}”是已迁移的旧备份副本（只读保护），禁止直接修改。"
            f"请切换至正式项目目录操作：{c.stale_backup_target}",
        )
    return c


def stats(c: Campaign) -> dict:
    rows = c.load()
    count = lambda key: {v: sum(1 for r in rows if (r.get(key) or "-") == v)
                         for v in sorted({r.get(key) or "-" for r in rows})}
    log = send_mod.read_log(c)
    replies = inbox_mod.load_replies(c)
    pos_intents = {"interested", "question", "referral"}
    mig_target = str(c.stale_backup_target) if c.stale_backup_target else ""
    b_diff = compare_backup_and_target(c.dir, c.stale_backup_target) if c.stale_backup_target else None
    abnormal_supp = audit_suppression_file(c, apply=False)["abnormal"]
    supp = c.suppressed()
    unscored = sum(
        1 for r in rows
        if not (r.get("grade") or "").strip()
        and r.get("status") not in ("unsubscribed", "bounced")
        and not has_contact_hold(r)
    )
    drafted_lids = set()
    if c.drafts.exists():
        for p in c.drafts.glob("*.md"):
            m, _ = send_mod.parse_draft(p)
            if not send_mod.is_reply_draft(m) and m.get("lead_id"):
                drafted_lids.add(m["lead_id"])
    ab_undrafted = sum(
        1 for r in rows
        if (r.get("grade") or "").upper() in ("A", "B")
        and r["id"] not in drafted_lids
        and r.get("status") not in ("unsubscribed", "bounced", "skip", "replied", "meeting", "won", "sent")
        and not has_contact_hold(r)
        and any(not is_suppressed(e, supp) for e in parse_email_tokens(r.get("emails", ""), allow_domains=False)[0])
    )
    pending_replies = sum(
        1 for r in replies
        if r.get("intent") not in ("bounce", "unsubscribe") and r.get("ai_reviewed") != "yes"
    )
    prof_defaults = wb_mod.parse_profile_defaults(
        c.profile.read_text(encoding="utf-8") if c.profile.exists() else ""
    )
    mail_view = mail_mod.get_mail_account_view(c)
    return {
        "total": len(rows),
        "with_email": sum(1 for r in rows if r["emails"]),
        "domain_mx_ready": sum(1 for r in rows if r.get("email_check") == "valid"),
        "verified_valid": sum(1 for r in rows if r.get("email_check") == "valid"),
        "paused_hold": sum(1 for r in rows if has_contact_hold(r)),
        "unscored_count": unscored,
        "ab_undrafted_count": ab_undrafted,
        "pending_replies_count": pending_replies,
        "profile_defaults": prof_defaults,
        "daily_plan": wb_mod.load_saved_daily_plan(c),
        "mail_statuses": mail_view["statuses"],
        "by_status": count("status"),
        "by_grade": count("grade"),
        "by_country": count("country"),
        "by_email_check": count("email_check"),
        "by_intent": count("reply_intent"),
        "drafts": len(list(c.drafts.glob("*.md"))) if c.drafts.exists() else 0,
        "sent_total": len(log),
        "sent_today": sum(1 for r in log if r["date"] == send_mod.today()),
        "replies_total": len(replies),
        "positive_replies": sum(1 for r in replies if r.get("intent") in pos_intents),
        "is_demo": (c.dir / DEMO_MARKER).exists(),
        "is_migrated_backup": bool(mig_target),
        "migrated_target": mig_target,
        "backup_diff": b_diff,
        "abnormal_suppression_count": len(abnormal_supp),
        "campaign_dir": str(c.dir),
    }


def drafts_info(c: Campaign) -> list[dict]:
    return send_mod.classify_campaign_drafts(c)


def _validate_field(k: str, v: str) -> str:
    if k not in EDITABLE:
        raise ApiError(400, f"字段不可编辑: {k}")
    v = str(v).strip()
    if k == "emails" and v:
        valid_e, invalid_e = parse_email_tokens(v, allow_domains=False)
        if invalid_e:
            raise ApiError(400, f"邮箱格式无效: {', '.join(invalid_e)}")
        return join_list(valid_e)
    if k == "status":
        st_c, st_ok = normalize_status(v)
        if not st_ok or not st_c:
            raise ApiError(400, f"状态无效: {v}")
        return st_c
    if k == "email_check" and v not in EMAIL_CHECKS:
        raise ApiError(400, f"邮箱验证状态无效: {v}")
    if k == "reply_intent" and v not in REPLY_INTENTS:
        raise ApiError(400, f"回信意向无效: {v}")
    if k == "grade":
        gr_c, gr_ok = normalize_grade(v)
        if not gr_ok:
            raise ApiError(400, "分级只能是 A/B/C/D 或留空")
        return gr_c
    if k == "score" and v:
        sc_c, sc_ok = normalize_score(v)
        if not sc_ok:
            raise ApiError(400, "分数必须是 0-100 的数字")
        return sc_c
    return v


def filter_leads_for_query(rows: list[dict], q: dict) -> list[dict]:
    """Exact same filter & sort semantics as the frontend table view."""
    kw = (q.get("kw") or "").strip().lower()
    g = (q.get("grade") or "").strip()
    s = (q.get("status") or "").strip()
    ec = (q.get("email_check") or "").strip()
    it = (q.get("reply_intent") or "").strip()
    country = (q.get("country") or "").strip()
    has_email = (q.get("has_email") or "").lower() in ("1", "true", "yes")

    out = []
    for r in rows:
        if kw:
            blob = " ".join(r.get(k, "") for k in ("company", "emails", "website", "notes", "city", "description", "reply_summary")).lower()
            if kw not in blob:
                continue
        if g:
            if g == "-":
                if r.get("grade"):
                    continue
            else:
                allowed_g = set(g.upper().split(","))
                if r.get("grade", "").upper() not in allowed_g:
                    continue
        if s and r.get("status") not in set(s.split(",")):
            continue
        if ec:
            if ec == "-":
                if r.get("email_check"):
                    continue
            elif r.get("email_check") not in set(ec.split(",")):
                continue
        if it and r.get("reply_intent") not in set(it.split(",")):
            continue
        if country and r.get("country") != country:
            continue
        if has_email and not r.get("emails"):
            continue
        out.append(r)

    sort_k = q.get("sort_k") or ""
    if sort_k in FIELDS:
        rev = (q.get("sort_d") or "-1") == "-1"
        if sort_k == "score":
            out.sort(key=lambda r: safe_score_float(r.get("score", ""), -1.0), reverse=rev)
        else:
            out.sort(key=lambda r: r.get(sort_k) or "", reverse=rev)
    return out


def _write_demo_contents(c: Campaign) -> None:
    """Populate a demo campaign folder using RFC 2606 .example domains (preview-only)."""
    c.ensure()
    (c.dir / DEMO_MARKER).write_text("fictional demo campaign - safe to delete\n", encoding="utf-8")
    c.profile.write_text(
        "# [虚构演示项目] 商用 LED 面板灯 · 欧洲批发商开发\n\n"
        "> 说明：本项目所有公司、.example 域名与来信均为虚构示例数据，仅允许本地预览体验，禁止实际发信，可随时一键清除或重置。\n\n"
        "## 产品\n- 品类：UGR<19 防眩光商用 LED 面板灯（600x600 / 620x620mm）\n"
        "- 认证：CE / ENEC / RoHS，起订量 300 片，交期 25 天\n",
        encoding="utf-8",
    )
    ts = now()
    demo_rows = [
        {"id": "northwind-light.example", "company": "[示例] Northwind Lighting Demo GmbH",
         "website": "https://northwind-light.example", "domain": "northwind-light.example",
         "country": "Germany", "city": "Munich", "category": "importer / wholesaler",
         "emails": "purchasing@northwind-light.example", "email_check": "valid",
         "email_check_detail": "purchasing@northwind-light.example:demo(.example 演示地址)",
         "phones": "+49 89 0000100", "source": "web_search", "verified": "site",
         "score": "86", "grade": "A", "status": "replied",
         "score_reason": "[示例] 德国商用照明批发商，采购亚洲 OEM 面板灯",
         "hook": "刚发布 2026 办公照明改造目录"},
        {"id": "contoso-led.example", "company": "[示例] Contoso LED Hurtownia Sp. z o.o.",
         "website": "https://contoso-led.example", "domain": "contoso-led.example",
         "country": "Poland", "city": "Warsaw", "category": "distributor",
         "emails": "info@contoso-led.example", "email_check": "valid",
         "phones": "+48 22 0000200", "source": "google_maps", "verified": "site",
         "score": "78", "grade": "B", "status": "drafted",
         "score_reason": "[示例] 波兰区域分销商，有 2 家线下展厅",
         "hook": "展厅主推 600x600 商业工程灯具"},
        {"id": "fabrikam-oem.example", "company": "[示例] Fabrikam Leuchtenwerk (同行工厂排除演示)",
         "website": "https://fabrikam-oem.example", "domain": "fabrikam-oem.example",
         "country": "Germany", "city": "Cologne", "category": "manufacturer",
         "emails": "info@fabrikam-oem.example", "source": "web_search", "verified": "site",
         "score": "28", "grade": "D", "status": "skip",
         "score_reason": "[示例] 自有灯具生产工厂（同行竞争对手，自动排除）"},
    ]
    rows = []
    for item in demo_rows:
        r = {k: "" for k in FIELDS}
        r.update(item)
        r["created_at"] = r["updated_at"] = ts
        rows.append(r)
    c.save(rows)
    for p in c.drafts.glob("*.md"):
        p.unlink()
    (c.drafts / "contoso-led.example.md").write_text(
        "---\nto: info@contoso-led.example\nlead_id: contoso-led.example\n"
        "subject: [Demo] UGR<19 600x600 LED panels for Contoso LED showroom\nfollowup: 0\n---\n"
        "Hi Contoso LED team,\n\n"
        "I noticed your Warsaw showroom focuses on 600x600 commercial ceiling fixtures for office contractors.\n\n"
        "We manufacture ENEC & CE certified UGR<19 flicker-free LED panels with private-label boxes at a 300-piece MOQ and 25-day lead time.\n\n"
        "Would our 2026 distributor price list be useful for your purchasing review?\n\n"
        "Best regards,\nDemo Exporter\n",
        encoding="utf-8",
    )
    if c.replies_csv.exists():
        c.replies_csv.unlink()
    if c.replies_dir.exists():
        shutil.rmtree(c.replies_dir)
    m = email.message.EmailMessage()
    m["From"] = "Markus Demo <purchasing@northwind-light.example>"
    m["To"] = "sales@demo-exporter.example"
    m["Subject"] = "Re: [Demo] 620x620 LED panels"
    m["Date"] = "Sat, 19 Dec 2026 11:00:00 +0100"
    m["Message-ID"] = "<demo-reply-1@northwind-light.example>"
    m.set_content("Hello,\n[虚构询盘演示] Please send your FOB price list and MOQ for 620x620mm UGR<19 panels.\nThanks, Markus")
    inbox_mod.process_messages(c, [m.as_bytes()], self_email="sales@demo-exporter.example")


def ensure_or_open_demo_campaign(root: Path) -> tuple[str, bool]:
    """Open existing demo campaign without overwriting; if same-named real project exists, pick a new folder."""
    root.mkdir(parents=True, exist_ok=True)
    for existing in campaigns(root):
        if (root / existing / DEMO_MARKER).exists():
            return existing, True  # Already exists: just open it, NEVER overwrite user edits!

    target_name = DEMO_NAME
    idx = 2
    while (root / target_name).exists():
        # A non-demo folder with this name exists! Never overwrite or mark it as demo.
        target_name = f"{DEMO_NAME}-{idx}"
        idx += 1
    _write_demo_contents(Campaign(root / target_name))
    return target_name, False


class Handler(BaseHTTPRequestHandler):
    root: Path = Path("trade-leads")
    server_version = "TradeLeadHunter"

    def log_message(self, fmt, *args):  # quiet
        pass

    # ---------- helpers ----------
    def send_json(self, data, status=200):
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def send_bytes(self, body: bytes, ctype: str, filename: str | None = None):
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        if filename:
            self.send_header("Content-Disposition", f"attachment; filename*=UTF-8''{quote(filename)}")
        self.end_headers()
        self.wfile.write(body)

    def host_ok(self) -> bool:
        host = (self.headers.get("Host") or "").split(":")[0]
        return host in ("127.0.0.1", "localhost")  # blocks DNS-rebinding

    def body_json(self) -> dict:
        n = int(self.headers.get("Content-Length") or 0)
        if n > 5_000_000:
            raise ApiError(413, "请求过大")
        try:
            return json.loads(self.rfile.read(n) or b"{}")
        except json.JSONDecodeError:
            raise ApiError(400, "JSON 格式错误")

    # ---------- routing ----------
    def do_GET(self):
        self._dispatch("GET")

    def do_POST(self):
        self._dispatch("POST")

    def _dispatch(self, method):
        if not self.host_ok():
            return self.send_json({"error": "forbidden host"}, 403)
        if method == "POST" and self.headers.get("X-TLH") != "1":  # custom header => CSRF-safe
            return self.send_json({"error": "missing X-TLH header"}, 403)
        url = urlparse(self.path)
        q = {k: v[0] for k, v in parse_qs(url.query).items()}
        try:
            if method == "GET" and url.path in ("/", "/index.html"):
                return self.send_bytes(HTML_FILE.read_bytes(), "text/html; charset=utf-8")
            route = getattr(self, f"{method.lower()}_{url.path.strip('/').replace('/', '_')}", None)
            if not route or not url.path.startswith("/api/"):
                raise ApiError(404, "not found")
            if url.path in ("/api/ai/test", "/api/mail/test_smtp", "/api/mail/test_imap", "/api/mail/test_send"):
                result = route(q)
            else:
                with LOCK:
                    result = route(q)
            if result is not None:
                self.send_json(result)
        except ApiError as e:
            self.send_json({"error": sanitize_secrets(str(e))}, e.status)
        except SystemExit as e:
            self.send_json({"error": sanitize_secrets(str(e.code))}, 400)
        except Exception as e:
            self.send_json({"error": sanitize_secrets(f"{type(e).__name__}: {e}")}, 500)

    # ---------- GET api ----------
    def get_api_meta(self, q):
        cs = campaigns(self.root)
        demos = [n for n in cs if (self.root / n / DEMO_MARKER).exists()]
        backups = {}
        for n in cs:
            t = get_migration_target(self.root / n)
            if t:
                backups[n] = str(t)
        return {
            "root": str(self.root.resolve()), "campaigns": cs, "demo_campaigns": demos,
            "migrated_backups": backups,
            "unsynced_backups": discover_backups_with_unsynced_edits(self.root),
            "other_roots": discover_other_roots(self.root),
            "ai_engine": wb_mod.get_engine_status(),
            "fields": FIELDS, "editable": EDITABLE, "statuses": STATUSES,
            "email_checks": [x for x in EMAIL_CHECKS if x],
            "reply_intents": [x for x in REPLY_INTENTS if x],
        }

    def get_api_ai_settings(self, q):
        return wb_mod.get_engine_status()

    def get_api_workbench_tasks(self, q):
        camp_name = (q.get("c") or "").strip()
        c = get_campaign(self.root, camp_name) if (camp_name and camp_name in campaigns(self.root)) else None
        return {
            "tasks": TASK_MGR.list_tasks(c),
            "daily_plan": wb_mod.load_saved_daily_plan(c) if c else None,
        }

    def get_api_workbench_task(self, q):
        tid = (q.get("id") or "").strip()
        try:
            return TASK_MGR.get_task(tid)
        except KeyError as e:
            raise ApiError(404, str(e))

    def get_api_workbench_daily_plan(self, q):
        c = get_campaign(self.root, q.get("c"))
        return {"plan": wb_mod.load_saved_daily_plan(c) or wb_mod.build_daily_plan_data(c)}

    def get_api_stats(self, q):
        return stats(get_campaign(self.root, q.get("c")))

    def get_api_leads(self, q):
        c = get_campaign(self.root, q.get("c"))
        supp = c.suppressed()
        rows = c.load()
        for r in rows:
            addrs = parse_email_tokens(r.get("emails", ""), allow_domains=False)[0]
            r["_blocked_emails"] = ";".join(e for e in addrs if is_suppressed(e, supp))
            r["_contact_hold"] = has_contact_hold(r)
        return rows

    def get_api_page(self, q):
        c = get_campaign(self.root, q.get("c"))
        lid = q.get("id", "")
        p = c.pages / f"{lid}.txt"
        if not NAME_RE.match(lid) or ".." in lid or not p.exists():
            return {"text": ""}
        return {"text": p.read_text(encoding="utf-8", errors="replace")[:60000]}

    def get_api_drafts(self, q):
        return drafts_info(get_campaign(self.root, q.get("c")))

    def get_api_draft(self, q):
        c = get_campaign(self.root, q.get("c"))
        name = q.get("name", "")
        if not DRAFT_RE.match(name) or ".." in name or not (c.drafts / name).exists():
            raise ApiError(404, "草稿不存在")
        return {"name": name, "content": (c.drafts / name).read_text(encoding="utf-8-sig")}

    def get_api_replies(self, q):
        return inbox_mod.load_replies(get_campaign(self.root, q.get("c")))

    def get_api_reply(self, q):
        c = get_campaign(self.root, q.get("c"))
        rid = q.get("id", "")
        if not REPLY_ID_RE.match(rid) or ".." in rid or not (c.replies_dir / f"{rid}.json").exists():
            raise ApiError(404, "回信记录不存在")
        return json.loads((c.replies_dir / f"{rid}.json").read_text(encoding="utf-8"))

    def get_api_log(self, q):
        return list(reversed(send_mod.read_log(get_campaign(self.root, q.get("c")))))

    def get_api_suppression(self, q):
        return sorted(get_campaign(self.root, q.get("c")).suppressed())

    def get_api_suppression_repair_preview(self, q):
        c = get_campaign(self.root, q.get("c"))
        return audit_suppression_file(c, apply=False)

    def get_api_root_compare_backup(self, q):
        b_raw = (q.get("backup") or "").strip()
        b_dir = Path(b_raw).expanduser().resolve() if b_raw else get_campaign(self.root, q.get("c")).dir
        if not (b_dir / "leads.csv").exists():
            raise ApiError(404, f"未找到旧备份项目: {b_dir}")
        t_raw = (q.get("target") or "").strip()
        t_dir = Path(t_raw).expanduser().resolve() if t_raw else get_migration_target(b_dir)
        if not t_dir or not (t_dir / "leads.csv").exists():
            raise ApiError(400, f"该项目未关联已迁移的正式目录: {b_dir}")
        return compare_backup_and_target(b_dir, t_dir)

    def get_api_profile(self, q):
        c = get_campaign(self.root, q.get("c"))
        return {"text": c.profile.read_text(encoding="utf-8") if c.profile.exists() else ""}

    # ---------- Mail Send Center GET api ----------
    def get_api_mail_overview(self, q):
        c = get_campaign(self.root, q.get("c"))
        return MAIL_MGR.get_overview_and_history(c)

    def get_api_mail_account(self, q):
        c = get_campaign(self.root, q.get("c"))
        return mail_mod.get_mail_account_view(c)

    def get_api_mail_queue(self, q):
        c = get_campaign(self.root, q.get("c"))
        kind = (q.get("kind") or "cold").strip().lower()
        try:
            return mail_mod.get_mail_queue(c, kind=kind)
        except ValueError as e:
            raise ApiError(400, str(e))

    def get_api_mail_preview(self, q):
        c = get_campaign(self.root, q.get("c"))
        name = (q.get("name") or "").strip()
        if not DRAFT_RE.match(name) or ".." in name:
            raise ApiError(400, "草稿文件名无效")
        try:
            return mail_mod.preview_draft_email(c, name)
        except FileNotFoundError as e:
            raise ApiError(404, str(e))

    def get_api_export(self, q):
        c = get_campaign(self.root, q.get("c"))
        rows = c.load() if q.get("all") == "1" else filter_leads_for_query(c.load(), q)
        buf = io.StringIO()
        w = csv.DictWriter(buf, fieldnames=FIELDS, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)
        suffix = "all" if q.get("all") == "1" else "filtered"
        self.send_bytes(("\ufeff" + buf.getvalue()).encode("utf-8"), "text/csv; charset=utf-8",
                        f"{c.dir.name}_{suffix}_leads.csv")
        return None

    # ---------- POST api ----------
    def post_api_root_switch(self, q):
        body = self.body_json()
        raw = str(body.get("path", "")).strip()
        readonly_backup = bool(body.get("readonly_backup", False))
        if not raw:
            raise ApiError(400, "请输入数据目录路径")
        p = Path(raw).expanduser().resolve()
        selected_camp = ""
        redirected_from = ""
        formal_target = ""
        # If user selected an individual campaign folder (containing leads.csv):
        # default to opening the formal migrated project if it was already migrated!
        if (p / "leads.csv").exists():
            mig = get_migration_target(p)
            if mig and not readonly_backup:
                redirected_from = str(p)
                formal_target = str(mig)
                selected_camp = mig.name
                p = mig.parent
            else:
                selected_camp = p.name
                p = p.parent
        p.mkdir(parents=True, exist_ok=True)
        Handler.root = set_data_root(p)
        return {
            "ok": True, "root": str(Handler.root), "campaigns": campaigns(Handler.root),
            "selected": selected_camp,
            "redirected_from_backup": redirected_from, "formal_target": formal_target,
        }

    def post_api_root_merge_backup(self, q):
        body = self.body_json()
        b_raw = str(body.get("backup_dir") or "").strip()
        if not b_raw:
            raise ApiError(400, "缺少旧备份目录路径")
        b_dir = Path(b_raw).expanduser().resolve()
        if not (b_dir / "leads.csv").exists():
            raise ApiError(404, f"旧备份项目不存在: {b_dir}")
        t_raw = str(body.get("target_dir") or "").strip()
        t_dir = Path(t_raw).expanduser().resolve() if t_raw else get_migration_target(b_dir)
        if not t_dir or not (t_dir / "leads.csv").exists():
            raise ApiError(400, f"未找到对应的正式项目目录: {b_dir}")
        return merge_backup_to_target(
            b_dir, t_dir,
            sync_suppressions=bool(body.get("sync_suppressions", True)),
            sync_leads=bool(body.get("sync_leads", False)),
        )

    def post_api_root_import_legacy(self, q):
        src_raw = str(self.body_json().get("source_root", "")).strip()
        if not src_raw:
            raise ApiError(400, "缺少旧数据目录路径")
        src = Path(src_raw).resolve()
        if not src.exists() or not src.is_dir():
            raise ApiError(404, f"目录不存在: {src}")
        self.root.mkdir(parents=True, exist_ok=True)
        imported, skipped = [], []
        for name in campaigns(src):
            src_camp = src / name
            dest = self.root / name
            if dest.exists():
                if get_migration_target(src_camp) == dest.resolve():
                    continue  # already migrated earlier
                skipped.append({
                    "name": name, "source": str(src_camp), "target": str(dest.resolve()),
                    "reason": "当前统一数据目录下已存在同名项目，为防覆盖已跳过（保留两处原文件）",
                })
            else:
                shutil.copytree(src_camp, dest)
                record_migration(src_camp, dest)
                imported.append(name)
        return {"ok": True, "imported": imported, "skipped": skipped, "campaigns": campaigns(self.root)}

    def post_api_root_open(self, q):
        camp = str(self.body_json().get("campaign") or "").strip()
        target = (self.root / camp) if (camp and NAME_RE.match(camp) and (self.root / camp).exists()) else self.root
        target.mkdir(parents=True, exist_ok=True)
        try:
            if os.name == "nt":
                os.startfile(str(target))  # type: ignore[attr-defined]
            elif sys.platform == "darwin":
                subprocess.Popen(["open", str(target)])
            else:
                subprocess.Popen(["xdg-open", str(target)])
        except Exception as e:
            raise ApiError(500, f"无法打开资源管理器：{e}")
        return {"ok": True, "opened": str(target)}

    def post_api_demo_create(self, q):
        name, already_existed = ensure_or_open_demo_campaign(self.root)
        return {"ok": True, "name": name, "already_existed": already_existed,
                "campaigns": campaigns(self.root)}

    def post_api_demo_reset(self, q):
        body = self.body_json()
        name = str(body.get("name") or DEMO_NAME).strip()
        c = get_campaign(self.root, name, writable=True)
        if not (c.dir / DEMO_MARKER).exists():
            raise ApiError(400, "仅允许重置带有示例标记的演示项目")
        counts = {
            "leads": len(c.load()),
            "drafts": len(list(c.drafts.glob("*.md"))) if c.drafts.exists() else 0,
            "replies": len(inbox_mod.load_replies(c)),
        }
        if not body.get("confirm"):
            return {"ok": False, "needs_confirm": True, "counts": counts}
        _write_demo_contents(c)
        return {"ok": True, "name": name, "overwritten": counts}

    def post_api_demo_delete(self, q):
        name = str(self.body_json().get("name") or DEMO_NAME).strip()
        c = get_campaign(self.root, name, writable=True)
        if not (c.dir / DEMO_MARKER).exists():
            raise ApiError(400, "仅允许通过此接口清除带有示例标记的演示项目")
        shutil.rmtree(c.dir)
        return {"ok": True, "campaigns": campaigns(self.root)}

    def post_api_campaign_create(self, q):
        name = str(self.body_json().get("name", "")).strip()
        if not name or not NAME_RE.match(name) or name in (".", "..") or ".." in name:
            raise ApiError(400, "项目名称无效（请使用中英文、数字、短横线或下划线）")
        mig = get_migration_target(self.root / name)
        if mig:
            raise ApiError(409, f"该目录下存在已迁移备份“{name}”（只读保护），正式项目位于：{mig}")
        c = Campaign(self.root / name)
        c.ensure()
        wb_mod.init_profile_if_missing(c)
        return {"ok": True, "name": name, "campaigns": campaigns(self.root)}

    def post_api_lead(self, q):
        c = get_campaign(self.root, q.get("c"), writable=True)
        data = self.body_json()
        lid, changes = data.get("id"), data.get("changes") or {}
        resolve_hold = bool(data.get("resolve_hold"))
        rows = c.load()
        row = next((r for r in rows if r["id"] == lid), None)
        if not row:
            raise ApiError(404, f"客户不存在: {lid}")
        validated = {k: _validate_field(k, v) for k, v in changes.items()}
        if validated.get("status") == "unsubscribed" or validated.get("reply_intent") == "unsubscribe":
            validated.setdefault("status", "unsubscribed")
        row.update(validated)
        if resolve_hold or ("status" in validated and "notes" not in validated):
            clear_contact_hold(row)
        leads_mod.apply_manual_restriction(c, row)
        row["updated_at"] = now()
        c.save(rows)
        row["_contact_hold"] = has_contact_hold(row)
        return row

    def post_api_lead_add(self, q):
        c = get_campaign(self.root, q.get("c"), writable=True)
        data = self.body_json()
        rec: dict = {}
        for k, v in data.items():
            if k in EDITABLE and v not in (None, ""):
                rec[k] = _validate_field(k, v)
        if not rec.get("company") and not rec.get("website"):
            raise ApiError(400, "请至少填写公司名称或官网网址")
        rec.setdefault("source", "manual")
        rows = c.load()
        lid, res = upsert(rows, rec, overwrite=True, campaign=c)
        c.save(rows)
        row = next(r for r in rows if r["id"] == lid)
        return {"ok": True, "id": lid, "result": res, "lead": row}

    def post_api_lead_import_preview(self, q):
        get_campaign(self.root, q.get("c"))
        data = self.body_json()
        text = str(data.get("content", ""))
        fmt = str(data.get("format", "auto")).lower()
        col_map = data.get("column_map") if isinstance(data.get("column_map"), dict) else None
        try:
            parsed = leads_mod.parse_import_text(text, fmt=fmt, column_map=col_map)
        except Exception as e:
            raise ApiError(400, f"解析失败：{e}")
        return {
            "format": parsed["format"],
            "delimiter_name": parsed["delimiter_name"],
            "headers": parsed["headers"],
            "mapping": parsed["mapping"],
            "has_identity_col": parsed["has_identity_col"],
            "preview_rows": parsed["preview_rows"],
            "total_rows": len(parsed["records"]),
        }

    def post_api_lead_import(self, q):
        c = get_campaign(self.root, q.get("c"), writable=True)
        data = self.body_json()
        text = str(data.get("content", ""))
        fmt = str(data.get("format", "auto")).lower()
        col_map = data.get("column_map") if isinstance(data.get("column_map"), dict) else None
        default_source = str(data.get("source") or "manual_import").strip()
        default_country = str(data.get("country") or "").strip()
        if not text.strip():
            raise ApiError(400, "导入内容为空")
        try:
            parsed = leads_mod.parse_import_text(text, fmt=fmt, column_map=col_map)
        except Exception as e:
            raise ApiError(400, f"文件格式解析失败：{e}")
        if not parsed["headers"]:
            raise ApiError(400, "未检测到有效表头或数据行")
        if not parsed["has_identity_col"]:
            raise ApiError(
                400,
                f"未能识别“公司名称”或“官网”列（当前首行表头：{', '.join(parsed['headers'][:8])}）。"
                f"请先点击“解析预览”匹配列，或将首行表头改为“公司名称,官网,国家,邮箱”。",
            )
        if not parsed["records"]:
            raise ApiError(400, "除表头外没有可导入的数据行")

        rows = c.load()
        st = leads_mod.import_parsed_records(
            rows, parsed, default_source=default_source, default_country=default_country, campaign=c,
        )
        c.save(rows)
        st["total"] = len(rows)
        return st

    def post_api_lead_batch(self, q):
        c = get_campaign(self.root, q.get("c"), writable=True)
        data = self.body_json()
        ids = set(data.get("ids") or [])
        action = data.get("action")
        if not ids:
            raise ApiError(400, "未选择客户")
        rows = c.load()
        if action == "delete":
            kept = [r for r in rows if r["id"] not in ids]
            removed = len(rows) - len(kept)
            c.save(kept)
            return {"ok": True, "affected": removed}
        if action == "update":
            changes = {k: _validate_field(k, v) for k, v in (data.get("changes") or {}).items()}
            if not changes:
                raise ApiError(400, "未指定修改内容")
            mark_unsub = (changes.get("status") == "unsubscribed" or changes.get("reply_intent") == "unsubscribe")
            affected = 0
            for r in rows:
                if r["id"] in ids:
                    r.update(changes)
                    if "status" in changes and "notes" not in changes:
                        clear_contact_hold(r)
                    if mark_unsub:
                        r["status"] = "unsubscribed"
                    leads_mod.apply_manual_restriction(c, r)
                    r["updated_at"] = now()
                    affected += 1
            c.save(rows)
            return {"ok": True, "affected": affected}
        raise ApiError(400, f"未知批量操作: {action}")

    def post_api_verify(self, q):
        c = get_campaign(self.root, q.get("c"), writable=True)
        data = self.body_json()
        ids = data.get("ids") or None
        prune = bool(data.get("prune_invalid", False))
        unverified = bool(data.get("only_unverified", False))
        offline = bool(data.get("offline", False))
        return verify_mod.verify_campaign(
            c, workers=8, offline=offline, prune_invalid=prune,
            only_unverified=unverified, only_ids=ids, timeout=5.0,
        )

    def post_api_draft_create(self, q):
        c = get_campaign(self.root, q.get("c"), writable=True)
        data = self.body_json()
        kind = str(data.get("kind") or "cold").strip().lower()
        if kind not in ("cold", "reply"):
            raise ApiError(400, "草稿类型无效（仅支持 cold 或 reply）")
        lead_id = str(data.get("lead_id") or "").strip()
        raw_to = str(data.get("to") or "").strip()
        to = ""
        if raw_to:
            valid_to, invalid_to = parse_email_tokens(raw_to, allow_domains=False)
            if invalid_to or len(valid_to) != 1:
                raise ApiError(400, f"收件邮箱格式无效（须为单个有效邮箱）：{raw_to}")
            to = valid_to[0]
        subject = str(data.get("subject") or "").strip()
        body = str(data.get("body") or "").strip()
        followup = int(data.get("followup") or 0)
        reply_to_id = str(data.get("reply_to_id") or "").strip()
        in_reply_to = str(data.get("in_reply_to") or "").strip()

        rows = c.load()
        leads_map = {r["id"]: r for r in rows}
        lead, related_leads = send_mod.find_related_leads({"lead_id": lead_id}, to, leads_map)
        for rel in related_leads:
            rel_st = normalize_status(rel.get("status", ""))[0]
            rel_hold = has_contact_hold(rel)
            if rel_st == "unsubscribed":
                raise ApiError(400, f"关联客户 ({rel['id']}) 状态为“已退订”，受退订保护，不能创建发信草稿")
            if rel_hold:
                raise ApiError(400, f"关联客户 ({rel['id']}) 处于暂停联系待核实状态（{rel_hold}），请先在详情中核实后再建稿")
        lead_st = normalize_status(lead.get("status", ""))[0] if lead else ""
        hold = has_contact_hold(lead) if lead else ""
        if lead and lead_st in ("unsubscribed", "bounced"):
            raise ApiError(400, f"该客户状态为“{lead_st}”，受退订/退信保护，不能创建发信草稿")
        if lead and hold:
            raise ApiError(400, f"该客户处于暂停联系待核实状态（{hold}），请先在详情中确认状态后再建稿")
        if not to and lead and lead.get("emails"):
            supp_set = c.suppressed()
            lead_addrs = parse_email_tokens(lead["emails"], allow_domains=False)[0]
            active = [e for e in lead_addrs if not is_suppressed(e, supp_set)]
            to = active[0] if active else (lead_addrs[0] if lead_addrs else "")
        if to:
            _, rel_after_to = send_mod.find_related_leads({"lead_id": lead_id}, to, leads_map)
            for rel in rel_after_to:
                if has_contact_hold(rel):
                    raise ApiError(400, f"关联客户 ({rel['id']}) 处于暂停联系待核实状态（{has_contact_hold(rel)}），不能创建草稿")
                if normalize_status(rel.get("status", ""))[0] == "unsubscribed":
                    raise ApiError(400, f"关联客户 ({rel['id']}) 已退订，不能创建发信草稿")
        if to and send_mod.is_suppressed(to, c.suppressed()):
            raise ApiError(400, f"收件邮箱 {to} 已在退订/黑名单中，不能创建发信草稿")

        confirmed_referral = bool(data.get("confirmed_referral"))
        if kind == "reply":
            replies_map = send_mod.load_replies_map(c)
            if not reply_to_id or reply_to_id not in replies_map:
                raise ApiError(400, f"无法创建人工回复草稿：收件箱中不存在原信记录 ({reply_to_id or '未指定'})")
            orig = replies_map[reply_to_id]
            if not lead_id and orig.get("lead_id"):
                lead_id = orig["lead_id"]
            if orig.get("lead_id") and lead_id and orig["lead_id"] != lead_id:
                raise ApiError(400, f"原信记录属于客户 {orig['lead_id']}，与 {lead_id} 不一致")
            orig_sender = (orig.get("from_email") or "").strip().lower()
            referred = parse_email_tokens(orig.get("extracted_contacts", ""), allow_domains=False)[0]
            if not to:
                to = orig_sender
            if send_mod.is_suppressed(to, c.suppressed()):
                raise ApiError(400, f"收件邮箱 {to} 已在退订/黑名单中，不能创建发信草稿")
            if to.lower() == orig_sender:
                pass
            elif to.lower() in referred:
                if not confirmed_referral:
                    raise ApiError(
                        400,
                        f"收件人 {to} 是原发件人 ({orig_sender}) 转交的新联系人，请先确认转交关系 (confirmed_referral)",
                    )
            else:
                raise ApiError(400, f"收件人 {to} 与原询盘发件人 ({orig_sender}) 不一致")
            if not in_reply_to and orig.get("message_id"):
                in_reply_to = orig["message_id"]

        prefix = "reply_" if kind == "reply" else ""
        default_stem = prefix + (lead_id or slug(to.split("@")[0] if to else "draft"))
        base_name = str(data.get("name") or default_stem).strip()
        if not base_name.endswith(".md"):
            base_name += ".md"
        if not DRAFT_RE.match(base_name) or ".." in base_name:
            base_name = slug(base_name[:-3]) + ".md"
        c.ensure()
        target = c.drafts / base_name
        if target.exists() and not data.get("overwrite"):
            stem = base_name[:-3]
            idx = 2
            while (c.drafts / f"{stem}_{idx}.md").exists():
                idx += 1
            base_name = f"{stem}_{idx}.md"
            target = c.drafts / base_name

        headers = [f"to: {to}", f"lead_id: {lead_id}", f"subject: {subject or 'Inquiry'}"]
        if kind == "reply":
            headers.insert(0, "kind: reply")
            if reply_to_id:
                headers.append(f"reply_to_id: {reply_to_id}")
            if in_reply_to:
                headers.append(f"in_reply_to: {in_reply_to}")
            if confirmed_referral:
                headers.append("confirmed_referral: yes")
        else:
            headers.append(f"followup: {followup}")

        content = "---\n" + "\n".join(headers) + "\n---\n" + (body or "Hi team,\n\n\n\nBest regards,\n") + "\n"
        target.write_text(content, encoding="utf-8")
        if lead and kind == "cold" and lead["status"] in ("new", "enriched", "scored"):
            lead["status"] = "drafted"
            lead["updated_at"] = now()
            c.save(rows)
        return {"ok": True, "name": base_name, "kind": kind}

    def post_api_draft(self, q):
        c = get_campaign(self.root, q.get("c"), writable=True)
        data = self.body_json()
        name, content = data.get("name", ""), data.get("content", "")
        if not DRAFT_RE.match(name) or ".." in name or not (c.drafts / name).exists():
            raise ApiError(404, "草稿不存在")
        if not content.startswith("---"):
            raise ApiError(400, "草稿必须以 --- 开头的头信息（to / subject）开始")
        (c.drafts / name).write_text(content.replace("\r\n", "\n"), encoding="utf-8")
        return {"ok": True}

    def post_api_draft_delete(self, q):
        c = get_campaign(self.root, q.get("c"), writable=True)
        name = self.body_json().get("name", "")
        if not DRAFT_RE.match(name) or ".." in name or not (c.drafts / name).exists():
            raise ApiError(404, "草稿不存在")
        trash = c.drafts / "deleted"
        trash.mkdir(exist_ok=True)
        (c.drafts / name).replace(trash / f"{send_mod.today()}_{name}")  # soft delete
        return {"ok": True}

    def post_api_profile(self, q):
        c = get_campaign(self.root, q.get("c"), writable=True)
        text = str(self.body_json().get("text", ""))
        c.profile.write_text(text.replace("\r\n", "\n"), encoding="utf-8")
        return {"ok": True}

    def post_api_inbox_fetch(self, q):
        c = get_campaign(self.root, q.get("c"), writable=True)
        if (c.dir / DEMO_MARKER).exists():
            raise ApiError(400, "示例项目仅供本地预览体验，禁止连接真实 IMAP 邮箱")
        data = self.body_json()
        days = max(1, min(365, int(data.get("days") or 30)))
        max_msgs = max(1, min(1000, int(data.get("max") or 150)))
        cfg = inbox_mod.load_imap_config(c)
        raw = inbox_mod.fetch_imap_raw(cfg, days=days, max_msgs=max_msgs)
        return inbox_mod.process_messages(c, raw, self_email=cfg.get("self_email", ""))

    def post_api_inbox_import(self, q):
        c = get_campaign(self.root, q.get("c"), writable=True)
        items = self.body_json().get("files") or []
        if not items:
            raise ApiError(400, "未选择 .eml 邮件文件")
        raws = [base64.b64decode(it["b64"]) for it in items if it.get("b64")]
        cfg = inbox_mod.load_imap_config(c)
        return inbox_mod.process_messages(c, raws, self_email=cfg.get("self_email", ""))

    def post_api_reply_intent(self, q):
        c = get_campaign(self.root, q.get("c"), writable=True)
        data = self.body_json()
        try:
            rec = inbox_mod.set_reply_intent(
                c, str(data.get("reply_id") or ""), str(data.get("intent") or ""),
                summary=data.get("summary"), status=data.get("status") or None,
            )
        except LookupError as e:
            raise ApiError(404, str(e))
        except ValueError as e:
            raise ApiError(400, str(e))
        return rec

    def post_api_suppress(self, q):
        c = get_campaign(self.root, q.get("c"), writable=True)
        raw_item = str(self.body_json().get("item", "")).strip()
        valid, invalid = parse_email_tokens(raw_item, allow_domains=True)
        if invalid or not valid:
            bad = ", ".join(invalid) if invalid else "(空输入)"
            raise ApiError(400, f"无法解析退订邮箱或域名：{bad}（请输入有效邮箱或 @域名，如 buyer@example.de 或 @example.de）")
        detail = c.add_suppression_detailed(raw_item)
        leads_mod.backfill_suppression(c)
        return {
            "ok": True,
            "added": detail["added"],
            "already_present": detail["already_present"],
            "normalized": detail["valid"],
        }

    def post_api_suppression_sync(self, q):
        c = get_campaign(self.root, q.get("c"), writable=True)
        return leads_mod.backfill_suppression(c)

    def post_api_suppression_repair(self, q):
        body = self.body_json()
        apply_flag = bool(body.get("apply", False))
        c = get_campaign(self.root, q.get("c"), writable=apply_flag)
        res = audit_suppression_file(c, apply=apply_flag)
        if apply_flag and res.get("repaired"):
            leads_mod.backfill_suppression(c)
        return res

    def post_api_unsuppress(self, q):
        c = get_campaign(self.root, q.get("c"), writable=True)
        raw_item = str(self.body_json().get("item", "")).strip()
        if not raw_item:
            raise ApiError(400, "缺少要移除的邮箱或域名")
        res = c.remove_suppression(raw_item)
        return {"ok": True, **res}

    # ---------- Mail Send Center POST api ----------
    def post_api_mail_account(self, q):
        c = get_campaign(self.root, q.get("c"), writable=True)
        try:
            return mail_mod.save_mail_account(c, self.body_json())
        except ValueError as e:
            raise ApiError(400, str(e))

    def post_api_mail_test_smtp(self, q):
        c = get_campaign(self.root, q.get("c"), writable=True)
        try:
            return mail_mod.test_smtp_connection(c)
        except ValueError as e:
            raise ApiError(400, str(e))

    def post_api_mail_test_imap(self, q):
        c = get_campaign(self.root, q.get("c"), writable=True)
        try:
            return mail_mod.test_imap_connection(c)
        except ValueError as e:
            raise ApiError(400, str(e))

    def post_api_mail_draft_update(self, q):
        c = get_campaign(self.root, q.get("c"), writable=True)
        data = self.body_json()
        name = str(data.get("name") or "").strip()
        if not DRAFT_RE.match(name) or ".." in name:
            raise ApiError(400, "草稿文件名无效")
        try:
            return mail_mod.update_draft_fields(
                c, name,
                to=data.get("to") if "to" in data else None,
                subject=data.get("subject") if "subject" in data else None,
                body=data.get("body") if "body" in data else None,
                signature=data.get("signature") if "signature" in data else None,
            )
        except FileNotFoundError as e:
            raise ApiError(404, str(e))

    def post_api_mail_test_send(self, q):
        c = get_campaign(self.root, q.get("c"), writable=True)
        name = str(self.body_json().get("name") or "").strip()
        if not DRAFT_RE.match(name) or ".." in name:
            raise ApiError(400, "草稿文件名无效")
        try:
            return mail_mod.send_test_email_to_self(c, name, write_lock=LOCK)
        except FileNotFoundError as e:
            raise ApiError(404, str(e))
        except (ValueError, RuntimeError) as e:
            raise ApiError(400, str(e))

    def post_api_mail_prepare_confirm(self, q):
        c = get_campaign(self.root, q.get("c"), writable=True)
        data = self.body_json()
        try:
            return MAIL_MGR.prepare_confirmation(
                c,
                kind=str(data.get("kind") or "cold").strip().lower(),
                selected_names=list(data.get("selected_names") or []),
                risk_ack_names=list(data.get("risk_ack_names") or []),
                scheduled_at=str(data.get("scheduled_at") or "").strip(),
            )
        except ValueError as e:
            raise ApiError(400, str(e))

    def post_api_mail_cancel_confirm(self, q):
        get_campaign(self.root, q.get("c"))
        tok = str(self.body_json().get("confirm_token") or "").strip()
        return MAIL_MGR.cancel_confirmation(tok)

    def post_api_mail_confirm_send(self, q):
        c = get_campaign(self.root, q.get("c"), writable=True)
        data = self.body_json()
        tok = str(data.get("confirm_token") or "").strip()
        sched = data.get("scheduled_at") if "scheduled_at" in data else None
        try:
            return MAIL_MGR.confirm_and_start_send(c, tok, scheduled_at_override=sched)
        except ValueError as e:
            raise ApiError(400, str(e))

    def post_api_mail_job_control(self, q):
        c = get_campaign(self.root, q.get("c"), writable=True)
        data = self.body_json()
        jid = str(data.get("job_id") or "").strip()
        action = str(data.get("action") or "").strip()
        try:
            return MAIL_MGR.control_job(c, jid, action)
        except LookupError as e:
            raise ApiError(404, str(e))
        except ValueError as e:
            raise ApiError(400, str(e))

    def post_api_mail_mark_external(self, q):
        c = get_campaign(self.root, q.get("c"), writable=True)
        name = str(self.body_json().get("name") or "").strip()
        if not DRAFT_RE.match(name) or ".." in name:
            raise ApiError(400, "草稿文件名无效")
        try:
            return mail_mod.mark_draft_sent_externally(c, name, write_lock=LOCK)
        except FileNotFoundError as e:
            raise ApiError(404, str(e))
        except ValueError as e:
            raise ApiError(400, str(e))

    def post_api_mail_resolve_uncertain(self, q):
        c = get_campaign(self.root, q.get("c"), writable=True)
        data = self.body_json()
        iid = str(data.get("item_id") or "").strip()
        res = str(data.get("resolution") or "").strip()
        try:
            return mail_mod.resolve_uncertain_delivery(c, iid, res, write_lock=LOCK)
        except LookupError as e:
            raise ApiError(404, str(e))
        except ValueError as e:
            raise ApiError(400, str(e))

    def post_api_ai_settings(self, q):
        wb_mod.save_ai_settings(self.body_json())
        return wb_mod.get_engine_status()

    def post_api_ai_test(self, q):
        try:
            return wb_mod.test_ai_engine()
        except Exception as e:
            raise ApiError(400, str(e))

    def post_api_workbench_start(self, q):
        c = get_campaign(self.root, q.get("c"), writable=True)
        body = self.body_json()
        action = str(body.get("action") or "").strip()
        params = body.get("params") if isinstance(body.get("params"), dict) else body
        try:
            task = TASK_MGR.start_task(c, action, params)
        except (ValueError, RuntimeError) as e:
            raise ApiError(400, str(e))
        return {"ok": True, "task": task}

    def post_api_workbench_quick_start(self, q):
        """One-click onboarding: create project from Product + Country and immediately launch find_leads."""
        body = self.body_json()
        product = str(body.get("product") or "").strip()
        country = str(body.get("country") or "").strip()
        if not product or not country:
            raise ApiError(400, "请填写“产品名称”和“目标国家”")
        clean_prod = re.sub(r"[^\w\-]+", "", product[:18], flags=re.UNICODE) or "外贸获客"
        clean_ctry = re.sub(r"[^\w\-]+", "", country[:16], flags=re.UNICODE) or "海外"
        base_name = f"{clean_prod}-{clean_ctry}"
        name = base_name
        idx = 2
        self.root.mkdir(parents=True, exist_ok=True)
        while (self.root / name).exists():
            name = f"{base_name}-{idx}"
            idx += 1
        c = Campaign(self.root / name)
        c.ensure()
        wb_mod.init_profile_if_missing(c, body)
        try:
            task = TASK_MGR.start_task(c, "find_leads", body)
        except (ValueError, RuntimeError) as e:
            raise ApiError(400, str(e))
        return {"ok": True, "campaign": name, "campaigns": campaigns(self.root), "task": task}

    def post_api_workbench_cancel(self, q):
        tid = str(self.body_json().get("task_id") or "").strip()
        try:
            return {"ok": True, "task": TASK_MGR.cancel_task(tid)}
        except KeyError as e:
            raise ApiError(404, str(e))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--root", default="", help="campaign data root (default: unified ~/.trade-lead-hunter config)")
    ap.add_argument("--port", type=int_range(1024, 65535), default=8765)
    ap.add_argument("--no-browser", action="store_true")
    a = ap.parse_args()

    if a.root:
        Handler.root = Path(a.root).expanduser().resolve()
        Handler.root.mkdir(parents=True, exist_ok=True)
        register_recent_root(Handler.root)
    else:
        Handler.root = get_data_root()
        Handler.root.mkdir(parents=True, exist_ok=True)

    try:
        srv = ThreadingHTTPServer(("127.0.0.1", a.port), Handler)
    except OSError as e:
        sys.exit(f"端口 {a.port} 无法使用（可能已被占用）：{e}\n换一个端口：--port 8766")
    url = f"http://127.0.0.1:{a.port}/"
    print(f"外贸猎客面板已启动: {url}")
    print(f"统一数据目录: {Handler.root}  ({len(campaigns(Handler.root))} 个项目)")
    print("按 Ctrl+C 停止。")
    if not a.no_browser:
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("已停止。")
    finally:
        srv.server_close()


if __name__ == "__main__":
    main()
