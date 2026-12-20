#!/usr/bin/env python3
"""Lead database for a campaign (CSV, deduplicated by domain).

Commands:
  root     [--set <dir>]                      show or set the unified campaign data root
  init     <campaign>                         create folders, profile.md, leads.csv
  add      <campaign> --company .. [--website ..] [...]
  import   <campaign> <file.csv|file.json> [--source ..] [--overwrite]
  update   <campaign> <id> [<id>...] --set key=value [key=value ...]
  list     <campaign> [--status ..] [--grade A,B] [--fields id,company,...] [--limit N] [--json]
  show     <campaign> <id>
  stats    <campaign>
  export   <campaign> --out file.csv [--grade A,B] [--status ..]
  delete   <campaign> <id> [<id>...]
  suppress <campaign> <email-or-@domain> [...]
  sync-suppression <campaign>                 audit & backfill unsubscribes/statuses in legacy data
"""
from __future__ import annotations

import argparse
import csv
import io
import json
import re
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _common import (EMAIL_CHECKS, FIELDS, REPLY_INTENTS, SKILL_DIR, STATUSES,  # noqa: E402
                     Campaign, get_data_root, int_range, is_suppressed, join_list,
                     load_app_config, normalize_grade, normalize_score,
                     normalize_status, now, safe_score_float, set_data_root,
                     split_list, upsert)

LEAD_ARGS = [f for f in FIELDS if f not in ("id", "domain", "created_at", "updated_at")]


def cmd_root(a):
    if a.set_dir:
        root = set_data_root(a.set_dir)
        print(f"Unified data root updated: {root}")
    else:
        cfg = load_app_config()
        print(f"data_root   : {get_data_root()}")
        if cfg.get("recent_roots"):
            print(f"recent_roots: {cfg['recent_roots']}")


def cmd_init(a):
    c = Campaign(a.campaign)
    c.ensure()
    if not c.profile.exists():
        shutil.copy(SKILL_DIR / "templates" / "profile.md", c.profile)
    print(f"Campaign ready: {c.dir}")
    print(f"  profile : {c.profile}")
    print(f"  leads   : {c.leads_csv}")
    print(f"  drafts  : {c.drafts}")
    print(f"Next: fill profile.md, then add leads. For sending later, copy "
          f"{SKILL_DIR / 'templates' / 'smtp.example.json'} -> {c.smtp}")


def cmd_add(a):
    c = Campaign(a.campaign)
    c.require()
    rows = c.load()
    data = {k: getattr(a, k) for k in LEAD_ARGS if getattr(a, k, None)}
    if not data.get("company") and not data.get("website"):
        sys.exit("Need at least --company or --website")
    if data.get("status"):
        st_c, st_ok = normalize_status(data["status"])
        if not st_ok:
            sys.exit(f"Bad status {data['status']}. Allowed: {', '.join(STATUSES)}")
        data["status"] = st_c
    lid, result = upsert(rows, data, overwrite=a.overwrite, campaign=c)
    c.save(rows)
    print(f"{result}: {lid}")


ALIASES = {
    # English
    "name": "company", "company": "company", "companyname": "company", "company_name": "company",
    "title": "company", "business": "company", "businessname": "company",
    "url": "website", "site": "website", "web": "website", "website": "website",
    "homepage": "website", "domain": "website",
    "country": "country", "countryregion": "country", "nation": "country", "market": "country",
    "city": "city", "town": "city", "location": "city",
    "address": "address", "street": "address", "addr": "address",
    "category": "category", "type": "category", "industry": "category", "buyertype": "category", "niche": "category",
    "description": "description", "desc": "description", "summary": "description", "about": "description",
    "email": "emails", "emails": "emails", "mail": "emails", "e-mail": "emails",
    "emailaddress": "emails", "contactemail": "emails",
    "phone": "phones", "phones": "phones", "tel": "phones", "telephone": "phones",
    "mobile": "phones", "phonenumber": "phones",
    "whatsapp": "whatsapp", "wa": "whatsapp", "whatsappnumber": "whatsapp",
    "contactname": "contact_name", "contact_name": "contact_name", "contact": "contact_name",
    "person": "contact_name", "contactperson": "contact_name", "buyername": "contact_name",
    "contactrole": "contact_role", "contact_role": "contact_role", "role": "contact_role",
    "position": "contact_role", "jobtitle": "contact_role", "job_title": "contact_role",
    "score": "score", "grade": "grade", "tier": "grade", "level": "grade",
    "status": "status", "stage": "status",
    "notes": "notes", "note": "notes", "remark": "notes", "remarks": "notes", "comment": "notes",
    "source": "source", "channel": "source",
    "sourceurl": "source_url", "source_url": "source_url", "link": "source_url",
    "mapsurl": "source_url", "maps_url": "source_url",
    # Chinese common Excel headers
    "公司": "company", "公司名": "company", "公司名称": "company", "企业": "company",
    "企业名": "company", "企业名称": "company", "客户": "company", "客户名": "company",
    "客户名称": "company", "商家": "company", "商家名称": "company", "买家": "company", "买家名称": "company",
    "官网": "website", "官网网址": "website", "公司官网": "website", "网站": "website",
    "网址": "website", "主页": "website", "企业网址": "website", "企业网站": "website", "域名": "website",
    "国家": "country", "国家/地区": "country", "国家地区": "country", "地区": "country",
    "市场": "country", "所属国家": "country",
    "城市": "city", "所在地": "city", "所在城市": "city",
    "地址": "address", "详细地址": "address", "公司地址": "address", "街道地址": "address",
    "类型": "category", "买家类型": "category", "客户类型": "category", "行业": "category",
    "类别": "category", "分类": "category", "主营业务": "category",
    "简介": "description", "公司简介": "description", "业务描述": "description", "描述": "description",
    "邮箱": "emails", "电子邮箱": "emails", "邮件": "emails", "邮箱地址": "emails",
    "联系邮箱": "emails", "客户邮箱": "emails",
    "电话": "phones", "联系电话": "phones", "手机号": "phones", "手机": "phones",
    "电话号码": "phones", "座机": "phones",
    "whatsapp号": "whatsapp",
    "联系人": "contact_name", "联系人姓名": "contact_name", "姓名": "contact_name",
    "负责人": "contact_name", "采购负责人": "contact_name", "对接人": "contact_name",
    "职位": "contact_role", "职务": "contact_role", "岗位": "contact_role", "头衔": "contact_role",
    "分数": "score", "得分": "score", "匹配分": "score",
    "分级": "grade", "等级": "grade", "客户等级": "grade", "级别": "grade",
    "状态": "status", "跟进状态": "status", "阶段": "status",
    "备注": "notes", "说明": "notes", "跟进备注": "notes", "跟进记录": "notes",
    "来源": "source", "客户来源": "source", "渠道": "source",
    "来源链接": "source_url", "来源网址": "source_url",
}


def normalize_header(col: str) -> str:
    """Map an English or Chinese column header to a canonical lead field name (or '')."""
    if not col:
        return ""
    raw = col.strip().lstrip("\ufeff")
    low = raw.lower()
    if low in FIELDS:
        return low
    if low in ALIASES:
        return ALIASES[low]
    compact = re.sub(r"[\s*＊()（）\[\]【】_\-]+", "", low)
    compact = re.sub(r"(必填|选填|optional|required)$", "", compact)
    if compact in FIELDS:
        return compact
    return ALIASES.get(compact, "")


def detect_delimiter(header_line: str) -> tuple[str, str]:
    """Detect tab (Excel paste), semicolon, or comma delimiter from the header line."""
    tabs = header_line.count("\t")
    commas = header_line.count(",")
    semis = header_line.count(";")
    if tabs > 0 and tabs >= commas:
        return "\t", "tab"
    if semis > commas and semis > 0:
        return ";", "semicolon"
    return ",", "comma"


def parse_import_text(
    text: str, fmt: str = "auto", column_map: dict[str, str] | None = None,
) -> dict:
    """Parse CSV / Excel-TSV / JSON / JSONL text with header mapping and 3-row preview."""
    cleaned = (text or "").lstrip("\ufeff").strip()
    if not cleaned:
        return {"format": "empty", "delimiter_name": "", "headers": [], "mapping": {},
                "has_identity_col": False, "preview_rows": [], "records": []}

    is_json = fmt in ("json", "jsonl") or (fmt == "auto" and cleaned[0] in "[{")
    if is_json:
        if cleaned[0] == "[":
            data = json.loads(cleaned)
            raw_list = data if isinstance(data, list) else [data]
        else:
            raw_list = [json.loads(line) for line in cleaned.splitlines() if line.strip()]
        headers: list[str] = []
        for item in raw_list:
            if isinstance(item, dict):
                for k in item.keys():
                    if k not in headers:
                        headers.append(str(k))
        mapping = {h: (column_map[h] if (column_map and h in column_map) else normalize_header(h))
                   for h in headers}
        records = []
        for idx, item in enumerate(raw_list, start=1):
            if not isinstance(item, dict):
                records.append((idx, {"_raw": str(item)}, {}))
                continue
            norm = {}
            for k, v in item.items():
                target = mapping.get(str(k), "")
                if isinstance(v, list):
                    v = ";".join(map(str, v))
                if target in FIELDS and target not in ("id", "created_at", "updated_at") and v not in (None, ""):
                    norm[target] = str(v).strip()
            records.append((idx, {str(k): ("" if v is None else str(v)) for k, v in item.items()}, norm))
        has_id = any(m in ("company", "website") for m in mapping.values())
        preview = [{"row": rnum, "raw": raw, "mapped": mp} for rnum, raw, mp in records[:3]]
        return {"format": "json", "delimiter_name": "json", "headers": headers, "mapping": mapping,
                "has_identity_col": has_id, "preview_rows": preview, "records": records}

    first_line = cleaned.splitlines()[0]
    delim, delim_name = detect_delimiter(first_line)
    reader = csv.reader(io.StringIO(cleaned), delimiter=delim)
    all_rows = list(reader)
    if not all_rows:
        return {"format": "csv", "delimiter_name": delim_name, "headers": [], "mapping": {},
                "has_identity_col": False, "preview_rows": [], "records": []}
    headers = [h.strip() for h in all_rows[0]]
    mapping = {h: (column_map[h] if (column_map and h in column_map) else normalize_header(h))
               for h in headers}
    has_id = any(m in ("company", "website") for m in mapping.values())
    records = []
    for row_idx, vals in enumerate(all_rows[1:], start=2):
        if not any(str(v).strip() for v in vals):
            continue  # skip completely empty lines
        raw_dict = {}
        norm = {}
        for ci, h in enumerate(headers):
            if not h:
                continue
            val = vals[ci].strip() if ci < len(vals) else ""
            raw_dict[h] = val
            target = mapping.get(h, "")
            if target in FIELDS and target not in ("id", "created_at", "updated_at") and val:
                norm[target] = (norm[target] + ";" + val) if target in norm else val
        records.append((row_idx, raw_dict, norm))
    preview = [{"row": rnum, "raw": raw, "mapped": mp} for rnum, raw, mp in records[:3]]
    return {"format": "csv", "delimiter_name": delim_name, "headers": headers, "mapping": mapping,
            "has_identity_col": has_id, "preview_rows": preview, "records": records}


def import_parsed_records(
    rows: list[dict], parsed: dict, default_source: str = "", default_country: str = "",
    overwrite: bool = False, campaign: Campaign | None = None,
) -> dict:
    stats: dict = {
        "added": 0, "merged": 0, "unchanged": 0, "skipped": 0,
        "failed_rows": [], "warnings": [], "suppressed_emails": [],
    }
    for row_num, raw_dict, norm in parsed["records"]:
        rec = dict(norm)
        if default_source and not rec.get("source"):
            rec["source"] = default_source
        if default_country and not rec.get("country"):
            rec["country"] = default_country
        sample = " | ".join(f"{k}={v}" for k, v in list(raw_dict.items())[:4] if v)[:120]
        if not rec.get("company") and not rec.get("website"):
            stats["skipped"] += 1
            stats["failed_rows"].append({
                "row": row_num,
                "reason": "缺少“公司名称”和“官网网址”",
                "sample": sample or "（空行或列名未匹配）",
            })
            continue

        # Validate & normalize status (pause row as 'skip' if status is unknown!)
        if rec.get("status"):
            raw_st = rec["status"]
            st_canon, st_ok = normalize_status(raw_st)
            if st_ok:
                rec["status"] = st_canon
            else:
                rec["status"] = "skip"
                note = f"原导入状态待核实({raw_st})"
                rec["notes"] = (rec["notes"] + " | " + note) if rec.get("notes") else note
                stats["warnings"].append({
                    "row": row_num,
                    "reason": f"未知状态“{raw_st}”，已暂设为“不合适(skip)”暂停联系，请人工确认",
                    "sample": sample,
                })

        # Validate & normalize score (e.g. "85分" -> "85"; non-numeric -> "" + row warning)
        if rec.get("score"):
            raw_sc = rec["score"]
            sc_canon, sc_ok = normalize_score(raw_sc)
            if sc_ok:
                rec["score"] = sc_canon
            else:
                rec["score"] = ""
                note = f"原导入分数无效({raw_sc})"
                rec["notes"] = (rec["notes"] + " | " + note) if rec.get("notes") else note
                stats["warnings"].append({
                    "row": row_num,
                    "reason": f"分数“{raw_sc}”不是 0-100 的有效数值，已留空",
                    "sample": sample,
                })

        # Validate & normalize grade (e.g. "A级" -> "A")
        if rec.get("grade"):
            raw_gr = rec["grade"]
            gr_canon, gr_ok = normalize_grade(raw_gr)
            if gr_ok:
                rec["grade"] = gr_canon
            else:
                rec["grade"] = ""
                stats["warnings"].append({
                    "row": row_num,
                    "reason": f"分级“{raw_gr}”不是 A/B/C/D，已留空",
                    "sample": sample,
                })

        before_supp = set(campaign.suppressed()) if campaign is not None else set()
        _, res = upsert(rows, rec, overwrite=overwrite, campaign=campaign)
        if campaign is not None:
            newly_supp = sorted(campaign.suppressed() - before_supp)
            for addr in newly_supp:
                if addr not in stats["suppressed_emails"]:
                    stats["suppressed_emails"].append(addr)
        stats[res] += 1
    return stats


def backfill_suppression(c: Campaign) -> dict:
    """Audit already-imported legacy leads: normalize Chinese statuses/scores and sync suppression.txt."""
    c.require()
    rows = c.load()
    summary = {"normalized_status": 0, "paused_unknown_status": 0, "normalized_score": 0,
               "newly_suppressed_emails": [], "leads_marked_unsubscribed": 0}
    for r in rows:
        raw_st = (r.get("status") or "").strip()
        if raw_st:
            st_c, st_ok = normalize_status(raw_st)
            if st_ok and st_c != raw_st:
                r["status"] = st_c
                r["updated_at"] = now()
                summary["normalized_status"] += 1
            elif not st_ok:
                r["status"] = "skip"
                note = f"历史未知状态已暂停({raw_st})"
                r["notes"] = (r["notes"] + " | " + note) if r.get("notes") else note
                r["updated_at"] = now()
                summary["paused_unknown_status"] += 1

        raw_sc = (r.get("score") or "").strip()
        if raw_sc:
            sc_c, sc_ok = normalize_score(raw_sc)
            if sc_ok and sc_c != raw_sc:
                r["score"] = sc_c
                r["updated_at"] = now()
                summary["normalized_score"] += 1
            elif not sc_ok:
                r["score"] = ""
                note = f"历史异常分数({raw_sc})"
                r["notes"] = (r["notes"] + " | " + note) if r.get("notes") else note
                r["updated_at"] = now()

        if r.get("status") in ("unsubscribed", "bounced") or r.get("reply_intent") in ("unsubscribe", "bounce"):
            if r.get("emails"):
                added = c.add_suppression(r["emails"])
                summary["newly_suppressed_emails"].extend(added)

    supp = c.suppressed()
    for r in rows:
        addrs = split_list(r.get("emails", ""))
        if not addrs:
            continue
        blocked = [e for e in addrs if is_suppressed(e, supp)]
        active = [e for e in addrs if not is_suppressed(e, supp)]
        if blocked and not active and r.get("status") not in ("unsubscribed", "bounced"):
            r["status"] = "unsubscribed"
            r["updated_at"] = now()
            summary["leads_marked_unsubscribed"] += 1
        elif blocked and active:
            reordered = join_list(active + blocked)
            tag = f"受退订限制邮箱: {', '.join(blocked)}"
            if reordered != r.get("emails", "") or tag not in (r.get("notes") or ""):
                r["emails"] = reordered
                if tag not in (r.get("notes") or ""):
                    r["notes"] = (r["notes"] + " | " + tag) if r.get("notes") else tag
                r["updated_at"] = now()
    c.save(rows)
    return summary


def cmd_import(a):
    c = Campaign(a.campaign)
    c.require()
    rows = c.load()
    totals = {"added": 0, "merged": 0, "unchanged": 0, "skipped": 0}
    all_failures = []
    for p_str in a.files:
        path = Path(p_str)
        fmt = "json" if path.suffix.lower() in (".json", ".jsonl") else "auto"
        parsed = parse_import_text(path.read_text(encoding="utf-8-sig"), fmt=fmt)
        if not parsed["has_identity_col"] and parsed["headers"]:
            print(f"WARNING ({path.name}): 未识别到公司名称或官网列，当前表头: {parsed['headers']}", file=sys.stderr)
        st = import_parsed_records(rows, parsed, default_source=a.source or "",
                                   default_country=a.country or "", overwrite=a.overwrite, campaign=c)
        for k in totals:
            totals[k] += st[k]
        all_failures.extend(st["failed_rows"])
    c.save(rows)
    print(json.dumps(totals, ensure_ascii=False), f"total={len(rows)}")
    for fail in all_failures[:10]:
        print(f"  skipped row {fail['row']}: {fail['reason']} ({fail['sample']})", file=sys.stderr)


def _find(rows, lid):
    for r in rows:
        if r["id"] == lid or r.get("domain") == lid:
            return r
    return None


def cmd_update(a):
    c = Campaign(a.campaign)
    c.require()
    rows = c.load()
    pairs = {}
    for item in a.set:
        if "=" not in item:
            sys.exit(f"Bad --set item (need key=value): {item}")
        k, v = item.split("=", 1)
        k = k.strip()
        if k not in FIELDS or k in ("id", "created_at"):
            sys.exit(f"Unknown/readonly field: {k}. Fields: {', '.join(FIELDS)}")
        if k == "status":
            st_c, st_ok = normalize_status(v)
            if not st_ok:
                sys.exit(f"Bad status {v}. Allowed: {', '.join(STATUSES)}")
            v = st_c
        if k == "score" and v:
            sc_c, sc_ok = normalize_score(v)
            if not sc_ok:
                sys.exit(f"Bad score {v} (must be 0-100).")
            v = sc_c
        if k == "email_check" and v not in EMAIL_CHECKS:
            sys.exit(f"Bad email_check {v}. Allowed: {', '.join(x for x in EMAIL_CHECKS if x)}")
        if k == "reply_intent" and v not in REPLY_INTENTS:
            sys.exit(f"Bad reply_intent {v}. Allowed: {', '.join(x for x in REPLY_INTENTS if x)}")
        if k == "grade" and v:
            gr_c, gr_ok = normalize_grade(v)
            if not gr_ok:
                sys.exit(f"Bad grade {v} (allowed: A, B, C, D).")
            v = gr_c
        pairs[k] = v
    missing = []
    for lid in a.ids:
        r = _find(rows, lid)
        if not r:
            missing.append(lid)
            continue
        if "notes" in pairs and a.append_notes and r.get("notes"):
            pairs_local = dict(pairs, notes=r["notes"] + " | " + pairs["notes"])
        else:
            pairs_local = pairs
        r.update(pairs_local)
        if r.get("status") == "unsubscribed" or r.get("reply_intent") == "unsubscribe":
            if r.get("emails"):
                c.add_suppression(r["emails"])
        r["updated_at"] = now()
        print(f"updated: {r['id']}")
    c.save(rows)
    if missing:
        sys.exit(f"Not found: {', '.join(missing)}")


def _filter(rows, a):
    if getattr(a, "status", None):
        allowed = set(a.status.split(","))
        rows = [r for r in rows if r["status"] in allowed]
    if getattr(a, "grade", None):
        allowed = set(a.grade.upper().split(","))
        rows = [r for r in rows if r["grade"].upper() in allowed]
    if getattr(a, "has_email", False):
        rows = [r for r in rows if r["emails"]]
    return rows


def cmd_list(a):
    c = Campaign(a.campaign)
    c.require()
    rows = _filter(c.load(), a)
    if a.sort == "score":
        rows.sort(key=lambda r: safe_score_float(r.get("score", ""), -1.0), reverse=True)
    if a.limit:
        rows = rows[: a.limit]
    fields = a.fields.split(",") if a.fields else ["id", "company", "country", "grade", "score", "status", "emails"]
    if a.json:
        print(json.dumps([{k: r.get(k, "") for k in fields} for r in rows], ensure_ascii=False, indent=1))
        return
    print(" | ".join(fields))
    for r in rows:
        print(" | ".join((r.get(k, "") or "-").replace("\n", " ")[:80] for k in fields))
    print(f"({len(rows)} rows)")


def cmd_show(a):
    c = Campaign(a.campaign)
    c.require()
    r = _find(c.load(), a.id)
    if not r:
        sys.exit(f"Not found: {a.id}")
    for k in FIELDS:
        if r.get(k):
            print(f"{k:14}: {r[k]}")
    page = c.pages / f"{r['id']}.txt"
    if page.exists():
        print(f"{'page_snapshot':14}: {page}")


def cmd_stats(a):
    c = Campaign(a.campaign)
    c.require()
    rows = c.load()
    by = lambda key: {v: sum(1 for r in rows if (r[key] or "-") == v) for v in sorted({r[key] or "-" for r in rows})}
    print(f"total leads : {len(rows)}")
    print(f"with email  : {sum(1 for r in rows if r['emails'])}")
    if any(r.get("email_check") for r in rows):
        print(f"email check : {by('email_check')}")
    print(f"by status   : {by('status')}")
    if any(r.get("reply_intent") for r in rows):
        print(f"reply intent: {by('reply_intent')}")
    print(f"by grade    : {by('grade')}")
    print(f"by country  : {by('country')}")
    drafts = list(c.drafts.glob("*.md")) if c.drafts.exists() else []
    print(f"drafts ready: {len(drafts)}")


def cmd_export(a):
    c = Campaign(a.campaign)
    c.require()
    rows = _filter(c.load(), a)
    out = Path(a.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    with open(out, "w", newline="", encoding="utf-8-sig") as f:  # BOM -> Excel opens UTF-8 correctly
        w = csv.DictWriter(f, fieldnames=FIELDS, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)
    print(f"exported {len(rows)} rows -> {out.resolve()}")


def cmd_delete(a):
    c = Campaign(a.campaign)
    c.require()
    rows = c.load()
    targets = set(a.ids)
    kept = [r for r in rows if r["id"] not in targets and r.get("domain") not in targets]
    removed = len(rows) - len(kept)
    c.save(kept)
    print(f"deleted {removed} lead(s), remaining={len(kept)}")


def cmd_suppress(a):
    c = Campaign(a.campaign)
    c.ensure()
    existing = c.suppressed()
    rows = c.load()
    with open(c.suppression, "a", encoding="utf-8") as f:
        for item in a.items:
            item = item.strip().lower()
            if item and item not in existing:
                f.write(item + "\n")
                existing.add(item)
                print(f"suppressed: {item}")
    supp = c.suppressed()
    for r in rows:
        addrs = split_list(r.get("emails", ""))
        if not addrs:
            continue
        blocked = [e for e in addrs if is_suppressed(e, supp)]
        active = [e for e in addrs if not is_suppressed(e, supp)]
        if blocked and not active and r["status"] not in ("bounced",):
            r["status"] = "unsubscribed" if not a.bounced else "bounced"
            r["updated_at"] = now()
        elif blocked and active:
            reordered = join_list(active + blocked)
            label = "退信失效邮箱" if a.bounced else "受退订限制邮箱"
            tag = f"{label}: {', '.join(blocked)}"
            r["emails"] = reordered
            if tag not in (r.get("notes") or ""):
                r["notes"] = (r["notes"] + " | " + tag) if r.get("notes") else tag
            r["updated_at"] = now()
    c.save(rows)


def cmd_sync_suppression(a):
    c = Campaign(a.campaign)
    res = backfill_suppression(c)
    print(json.dumps(res, ensure_ascii=False))


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("root"); s.add_argument("--set", dest="set_dir"); s.set_defaults(fn=cmd_root)
    s = sub.add_parser("init"); s.add_argument("campaign"); s.set_defaults(fn=cmd_init)

    s = sub.add_parser("add"); s.add_argument("campaign")
    for f in LEAD_ARGS:
        s.add_argument(f"--{f.replace('_', '-')}", dest=f)
    s.add_argument("--overwrite", action="store_true", help="overwrite non-empty fields on merge")
    s.set_defaults(fn=cmd_add)

    s = sub.add_parser("import"); s.add_argument("campaign"); s.add_argument("files", nargs="+")
    s.add_argument("--source"); s.add_argument("--country"); s.add_argument("--overwrite", action="store_true")
    s.set_defaults(fn=cmd_import)

    s = sub.add_parser("update"); s.add_argument("campaign"); s.add_argument("ids", nargs="+")
    s.add_argument("--set", nargs="+", required=True, metavar="KEY=VALUE")
    s.add_argument("--append-notes", action="store_true", help="append to notes instead of replacing")
    s.set_defaults(fn=cmd_update)

    s = sub.add_parser("list"); s.add_argument("campaign")
    s.add_argument("--status"); s.add_argument("--grade"); s.add_argument("--fields")
    s.add_argument("--has-email", action="store_true"); s.add_argument("--limit", type=int_range(1))
    s.add_argument("--sort", choices=["score", "none"], default="none"); s.add_argument("--json", action="store_true")
    s.set_defaults(fn=cmd_list)

    s = sub.add_parser("show"); s.add_argument("campaign"); s.add_argument("id"); s.set_defaults(fn=cmd_show)
    s = sub.add_parser("stats"); s.add_argument("campaign"); s.set_defaults(fn=cmd_stats)

    s = sub.add_parser("export"); s.add_argument("campaign"); s.add_argument("--out", required=True)
    s.add_argument("--status"); s.add_argument("--grade"); s.add_argument("--has-email", action="store_true")
    s.set_defaults(fn=cmd_export)

    s = sub.add_parser("delete"); s.add_argument("campaign"); s.add_argument("ids", nargs="+")
    s.set_defaults(fn=cmd_delete)

    s = sub.add_parser("suppress"); s.add_argument("campaign"); s.add_argument("items", nargs="+")
    s.add_argument("--bounced", action="store_true", help="mark matching leads as bounced")
    s.set_defaults(fn=cmd_suppress)

    s = sub.add_parser("sync-suppression"); s.add_argument("campaign")
    s.set_defaults(fn=cmd_sync_suppression)

    a = p.parse_args()
    a.fn(a)


if __name__ == "__main__":
    main()
