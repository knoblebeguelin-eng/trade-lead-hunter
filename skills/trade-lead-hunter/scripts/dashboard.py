#!/usr/bin/env python3
"""Local Chinese web CRM & outreach dashboard (stdlib only, localhost only).

  python dashboard.py                    # serves ./trade-leads on http://127.0.0.1:8765
  python dashboard.py --root D:/work/trade-leads --port 9000 --no-browser

Full visual CRM: create campaigns, add/import/batch-edit/delete leads, switch between table and
sales Kanban pipeline, run independent email DNS/MX verification, fetch/import inbox replies with
buyer intent recognition, create/review/edit outreach drafts, edit campaign profile, manage
suppression list and export CSV. Sending email is deliberately NOT possible from the dashboard.
"""
from __future__ import annotations

import argparse
import base64
import csv
import io
import json
import re
import shutil
import sys
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, urlparse

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _common import (EMAIL_CHECKS, FIELDS, REPLY_INTENTS, SKILL_DIR, STATUSES,  # noqa: E402
                     Campaign, int_range, now, slug, split_list, upsert)
import inbox as inbox_mod  # noqa: E402
import leads as leads_mod  # noqa: E402
import send as send_mod  # noqa: E402
import verify_emails as verify_mod  # noqa: E402

HTML_FILE = Path(__file__).resolve().parent / "dashboard.html"
NAME_RE = re.compile(r"^[\w\-. ]{1,80}$", re.UNICODE)
DRAFT_RE = re.compile(r"^[\w\-.@]{1,120}\.md$", re.UNICODE)
REPLY_ID_RE = re.compile(r"^[\w\-.@]{1,140}$", re.UNICODE)
EDITABLE = [f for f in FIELDS if f not in ("id", "domain", "created_at", "updated_at")]
LOCK = threading.Lock()


class ApiError(Exception):
    def __init__(self, status: int, msg: str):
        super().__init__(msg)
        self.status = status


def campaigns(root: Path) -> list[str]:
    if not root.exists():
        return []
    return sorted(p.name for p in root.iterdir() if p.is_dir() and (p / "leads.csv").exists())


def get_campaign(root: Path, name: str | None) -> Campaign:
    if not name or not NAME_RE.match(name) or name in (".", "..") or name not in campaigns(root):
        raise ApiError(404, f"项目不存在: {name}")
    return Campaign(root / name)


def stats(c: Campaign) -> dict:
    rows = c.load()
    count = lambda key: {v: sum(1 for r in rows if (r.get(key) or "-") == v)
                         for v in sorted({r.get(key) or "-" for r in rows})}
    log = send_mod.read_log(c)
    replies = inbox_mod.load_replies(c)
    pos_intents = {"interested", "question", "referral"}
    return {
        "total": len(rows),
        "with_email": sum(1 for r in rows if r["emails"]),
        "verified_valid": sum(1 for r in rows if r.get("email_check") == "valid"),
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
    }


def drafts_info(c: Campaign) -> list[dict]:
    leads = {r["id"]: r for r in c.load()}
    log = send_mod.read_log(c)
    suppressed = c.suppressed()
    verified_map = send_mod.load_verified_map(c)
    out, seen_to = [], set()
    for p in sorted(c.drafts.glob("*.md")):
        meta, body = send_mod.parse_draft(p)
        errs, warns = send_mod.validate(p, meta, body, leads, log, suppressed, verified_map)
        to = meta.get("to", "").lower()
        if to and to in seen_to:
            errs.append(f"本批次中已有另一封草稿发给 {meta['to']}")
        seen_to.add(to)
        out.append({"name": p.name, "to": meta.get("to", ""), "subject": meta.get("subject", ""),
                    "lead_id": meta.get("lead_id", ""), "followup": meta.get("followup", "0"),
                    "errors": errs, "warnings": warns, "words": len(re.findall(r"\w+", body))})
    return out


def _validate_field(k: str, v: str) -> str:
    if k not in EDITABLE:
        raise ApiError(400, f"字段不可编辑: {k}")
    v = str(v).strip()
    if k == "status" and v not in STATUSES:
        raise ApiError(400, f"状态无效: {v}")
    if k == "email_check" and v not in EMAIL_CHECKS:
        raise ApiError(400, f"邮箱验证状态无效: {v}")
    if k == "reply_intent" and v not in REPLY_INTENTS:
        raise ApiError(400, f"回信意向无效: {v}")
    if k == "grade":
        v = v.upper()
        if v not in ("", "A", "B", "C", "D"):
            raise ApiError(400, "分级只能是 A/B/C/D 或留空")
    if k == "score" and v:
        try:
            if not 0 <= float(v) <= 100:
                raise ValueError
        except ValueError:
            raise ApiError(400, "分数必须是 0-100 的数字")
    return v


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
            with LOCK:
                result = route(q)
            if result is not None:
                self.send_json(result)
        except ApiError as e:
            self.send_json({"error": str(e)}, e.status)
        except SystemExit as e:
            self.send_json({"error": str(e.code)}, 400)
        except Exception as e:
            self.send_json({"error": f"{type(e).__name__}: {e}"}, 500)

    # ---------- GET api ----------
    def get_api_meta(self, q):
        return {
            "root": str(self.root.resolve()), "campaigns": campaigns(self.root),
            "fields": FIELDS, "editable": EDITABLE, "statuses": STATUSES,
            "email_checks": [x for x in EMAIL_CHECKS if x],
            "reply_intents": [x for x in REPLY_INTENTS if x],
        }

    def get_api_stats(self, q):
        return stats(get_campaign(self.root, q.get("c")))

    def get_api_leads(self, q):
        return get_campaign(self.root, q.get("c")).load()

    def get_api_page(self, q):
        c = get_campaign(self.root, q.get("c"))
        lid = q.get("id", "")
        p = c.pages / f"{lid}.txt"
        if not NAME_RE.match(lid) or not p.exists():
            return {"text": ""}
        return {"text": p.read_text(encoding="utf-8", errors="replace")[:60000]}

    def get_api_drafts(self, q):
        return drafts_info(get_campaign(self.root, q.get("c")))

    def get_api_draft(self, q):
        c = get_campaign(self.root, q.get("c"))
        name = q.get("name", "")
        if not DRAFT_RE.match(name) or not (c.drafts / name).exists():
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

    def get_api_profile(self, q):
        c = get_campaign(self.root, q.get("c"))
        return {"text": c.profile.read_text(encoding="utf-8") if c.profile.exists() else ""}

    def get_api_export(self, q):
        c = get_campaign(self.root, q.get("c"))
        rows = c.load()
        if q.get("grade"):
            g = set(q["grade"].upper().split(","))
            rows = [r for r in rows if r["grade"].upper() in g]
        if q.get("status"):
            s = set(q["status"].split(","))
            rows = [r for r in rows if r["status"] in s]
        if q.get("email_check"):
            ec = set(q["email_check"].split(","))
            rows = [r for r in rows if r.get("email_check") in ec]
        buf = io.StringIO()
        w = csv.DictWriter(buf, fieldnames=FIELDS, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)
        self.send_bytes(("\ufeff" + buf.getvalue()).encode("utf-8"), "text/csv; charset=utf-8",
                        f"{c.dir.name}_leads.csv")
        return None

    # ---------- POST api ----------
    def post_api_campaign_create(self, q):
        name = str(self.body_json().get("name", "")).strip()
        if not name or not NAME_RE.match(name) or name in (".", "..") or ".." in name:
            raise ApiError(400, "项目名称无效（请使用中英文、数字、短横线或下划线）")
        c = Campaign(self.root / name)
        c.ensure()
        if not c.profile.exists():
            shutil.copy(SKILL_DIR / "templates" / "profile.md", c.profile)
        return {"ok": True, "name": name, "campaigns": campaigns(self.root)}

    def post_api_lead(self, q):
        c = get_campaign(self.root, q.get("c"))
        data = self.body_json()
        lid, changes = data.get("id"), data.get("changes") or {}
        rows = c.load()
        row = next((r for r in rows if r["id"] == lid), None)
        if not row:
            raise ApiError(404, f"客户不存在: {lid}")
        for k, v in changes.items():
            row[k] = _validate_field(k, v)
        row["updated_at"] = now()
        c.save(rows)
        return row

    def post_api_lead_add(self, q):
        c = get_campaign(self.root, q.get("c"))
        data = self.body_json()
        rec: dict = {}
        for k, v in data.items():
            if k in EDITABLE and v not in (None, ""):
                rec[k] = _validate_field(k, v)
        if not rec.get("company") and not rec.get("website"):
            raise ApiError(400, "请至少填写公司名称或官网网址")
        rec.setdefault("source", "manual")
        rows = c.load()
        lid, res = upsert(rows, rec, overwrite=True)
        c.save(rows)
        row = next(r for r in rows if r["id"] == lid)
        return {"ok": True, "id": lid, "result": res, "lead": row}

    def post_api_lead_import(self, q):
        c = get_campaign(self.root, q.get("c"))
        data = self.body_json()
        text = str(data.get("content", "")).lstrip("\ufeff").strip()
        fmt = str(data.get("format", "csv")).lower()
        default_source = str(data.get("source") or "manual_import").strip()
        default_country = str(data.get("country") or "").strip()
        if not text:
            raise ApiError(400, "导入内容为空")
        try:
            if fmt in ("json", "jsonl") or text[0] in "[{":
                if text[0] == "[":
                    raw_recs = json.loads(text)
                else:
                    raw_recs = [json.loads(line) for line in text.splitlines() if line.strip()]
            else:
                raw_recs = list(csv.DictReader(io.StringIO(text)))
        except Exception as e:
            raise ApiError(400, f"解析失败：{e}")

        rows = c.load()
        st = {"added": 0, "merged": 0, "unchanged": 0, "skipped": 0}
        for rec in raw_recs:
            if not isinstance(rec, dict):
                st["skipped"] += 1
                continue
            norm = {}
            for k, v in rec.items():
                if k is None:
                    continue
                key = leads_mod.ALIASES.get(k.strip().lower(), k.strip().lower())
                if isinstance(v, list):
                    v = ";".join(map(str, v))
                if key in EDITABLE and v not in (None, ""):
                    norm[key] = str(v).strip()
            if default_source and not norm.get("source"):
                norm["source"] = default_source
            if default_country and not norm.get("country"):
                norm["country"] = default_country
            if not norm.get("company") and not norm.get("website"):
                st["skipped"] += 1
                continue
            _, res = upsert(rows, norm)
            st[res] += 1
        c.save(rows)
        st["total"] = len(rows)
        return st

    def post_api_lead_batch(self, q):
        c = get_campaign(self.root, q.get("c"))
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
            affected = 0
            for r in rows:
                if r["id"] in ids:
                    r.update(changes)
                    r["updated_at"] = now()
                    affected += 1
            c.save(rows)
            return {"ok": True, "affected": affected}
        raise ApiError(400, f"未知批量操作: {action}")

    def post_api_verify(self, q):
        c = get_campaign(self.root, q.get("c"))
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
        c = get_campaign(self.root, q.get("c"))
        data = self.body_json()
        lead_id = str(data.get("lead_id") or "").strip()
        to = str(data.get("to") or "").strip()
        subject = str(data.get("subject") or "").strip()
        body = str(data.get("body") or "").strip()
        followup = int(data.get("followup") or 0)
        base_name = str(data.get("name") or lead_id or slug(to.split("@")[0] if to else "draft")).strip()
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
        if not to and lead_id:
            lead = next((r for r in c.load() if r["id"] == lead_id), None)
            if lead and lead.get("emails"):
                to = split_list(lead["emails"])[0]
        content = (
            f"---\nto: {to}\nlead_id: {lead_id}\nsubject: {subject or 'Inquiry'}\nfollowup: {followup}\n---\n"
            + (body or "Hi team,\n\n\n\nBest regards,\n")
            + "\n"
        )
        target.write_text(content, encoding="utf-8")
        if lead_id:
            rows = c.load()
            lead = next((r for r in rows if r["id"] == lead_id), None)
            if lead and lead["status"] in ("new", "enriched", "scored"):
                lead["status"] = "drafted"
                lead["updated_at"] = now()
                c.save(rows)
        return {"ok": True, "name": base_name}

    def post_api_draft(self, q):
        c = get_campaign(self.root, q.get("c"))
        data = self.body_json()
        name, content = data.get("name", ""), data.get("content", "")
        if not DRAFT_RE.match(name) or not (c.drafts / name).exists():
            raise ApiError(404, "草稿不存在")
        if not content.startswith("---"):
            raise ApiError(400, "草稿必须以 --- 开头的头信息（to / subject）开始")
        (c.drafts / name).write_text(content.replace("\r\n", "\n"), encoding="utf-8")
        return {"ok": True}

    def post_api_draft_delete(self, q):
        c = get_campaign(self.root, q.get("c"))
        name = self.body_json().get("name", "")
        if not DRAFT_RE.match(name) or not (c.drafts / name).exists():
            raise ApiError(404, "草稿不存在")
        trash = c.drafts / "deleted"
        trash.mkdir(exist_ok=True)
        (c.drafts / name).replace(trash / f"{send_mod.today()}_{name}")  # soft delete
        return {"ok": True}

    def post_api_profile(self, q):
        c = get_campaign(self.root, q.get("c"))
        text = str(self.body_json().get("text", ""))
        c.profile.write_text(text.replace("\r\n", "\n"), encoding="utf-8")
        return {"ok": True}

    def post_api_inbox_fetch(self, q):
        c = get_campaign(self.root, q.get("c"))
        data = self.body_json()
        days = max(1, min(365, int(data.get("days") or 30)))
        max_msgs = max(1, min(1000, int(data.get("max") or 150)))
        cfg = inbox_mod.load_imap_config(c)
        raw = inbox_mod.fetch_imap_raw(cfg, days=days, max_msgs=max_msgs)
        return inbox_mod.process_messages(c, raw, self_email=cfg.get("self_email", ""))

    def post_api_inbox_import(self, q):
        c = get_campaign(self.root, q.get("c"))
        items = self.body_json().get("files") or []
        if not items:
            raise ApiError(400, "未选择 .eml 邮件文件")
        raws = [base64.b64decode(it["b64"]) for it in items if it.get("b64")]
        cfg = inbox_mod.load_imap_config(c)
        return inbox_mod.process_messages(c, raws, self_email=cfg.get("self_email", ""))

    def post_api_reply_intent(self, q):
        c = get_campaign(self.root, q.get("c"))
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
        c = get_campaign(self.root, q.get("c"))
        item = str(self.body_json().get("item", "")).strip().lower()
        if not re.match(r"^(@?[a-z0-9.\-]+\.[a-z]{2,24}|[^@\s]+@[a-z0-9.\-]+\.[a-z]{2,24})$", item):
            raise ApiError(400, "请输入邮箱或 @域名")
        c.ensure()
        if item not in c.suppressed():
            with open(c.suppression, "a", encoding="utf-8") as f:
                f.write(item + "\n")
        rows = c.load()
        for r in rows:
            if item in r["emails"].lower() and r["status"] not in ("bounced", "unsubscribed"):
                r["status"], r["updated_at"] = "unsubscribed", now()
        c.save(rows)
        return {"ok": True}

    def post_api_unsuppress(self, q):
        c = get_campaign(self.root, q.get("c"))
        item = str(self.body_json().get("item", "")).strip().lower()
        lines = c.suppression.read_text(encoding="utf-8").splitlines() if c.suppression.exists() else []
        c.suppression.write_text("\n".join(l for l in lines if l.strip().lower() != item) + "\n", encoding="utf-8")
        return {"ok": True}


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--root", default="trade-leads", help="folder containing campaign folders (default ./trade-leads)")
    ap.add_argument("--port", type=int_range(1024, 65535), default=8765)
    ap.add_argument("--no-browser", action="store_true")
    a = ap.parse_args()

    Handler.root = Path(a.root).resolve()
    try:
        srv = ThreadingHTTPServer(("127.0.0.1", a.port), Handler)
    except OSError as e:
        sys.exit(f"端口 {a.port} 无法使用（可能已被占用）：{e}\n换一个端口：--port 8766")
    url = f"http://127.0.0.1:{a.port}/"
    print(f"外贸猎客面板已启动: {url}")
    print(f"数据目录: {Handler.root}  ({len(campaigns(Handler.root))} 个项目)")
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
