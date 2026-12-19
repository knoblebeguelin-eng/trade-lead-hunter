#!/usr/bin/env python3
"""Lead database for a campaign (CSV, deduplicated by domain).

Commands:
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
"""
from __future__ import annotations

import argparse
import csv
import json
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _common import (EMAIL_CHECKS, FIELDS, REPLY_INTENTS, SKILL_DIR, STATUSES,  # noqa: E402
                     Campaign, int_range, now, upsert)

LEAD_ARGS = [f for f in FIELDS if f not in ("id", "domain", "created_at", "updated_at")]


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
    lid, result = upsert(rows, data, overwrite=a.overwrite)
    c.save(rows)
    print(f"{result}: {lid}")


def _read_records(path: Path) -> list[dict]:
    if path.suffix.lower() in (".json", ".jsonl"):
        text = path.read_text(encoding="utf-8-sig").strip()
        if path.suffix.lower() == ".jsonl" or (text and text[0] != "["):
            return [json.loads(l) for l in text.splitlines() if l.strip()]
        data = json.loads(text)
        return data if isinstance(data, list) else [data]
    with open(path, newline="", encoding="utf-8-sig") as f:
        return list(csv.DictReader(f))


ALIASES = {
    "name": "company", "company_name": "company", "title": "company", "business": "company",
    "url": "website", "site": "website", "web": "website", "email": "emails", "mail": "emails",
    "phone": "phones", "tel": "phones", "telephone": "phones", "type": "category",
    "industry": "category", "location": "city", "link": "source_url", "maps_url": "source_url",
}


def cmd_import(a):
    c = Campaign(a.campaign)
    c.require()
    rows = c.load()
    stats = {"added": 0, "merged": 0, "unchanged": 0, "skipped": 0}
    for path in a.files:
        for rec in _read_records(Path(path)):
            norm = {}
            for k, v in rec.items():
                if k is None:
                    continue
                key = ALIASES.get(k.strip().lower(), k.strip().lower())
                if isinstance(v, list):
                    v = ";".join(map(str, v))
                if key in FIELDS and v not in (None, ""):
                    norm[key] = str(v)
            if a.source and not norm.get("source"):
                norm["source"] = a.source
            if a.country and not norm.get("country"):
                norm["country"] = a.country
            if not norm.get("company") and not norm.get("website"):
                stats["skipped"] += 1
                continue
            _, res = upsert(rows, norm, overwrite=a.overwrite)
            stats[res] += 1
    c.save(rows)
    print(json.dumps(stats), f"total={len(rows)}")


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
        if k == "status" and v not in STATUSES:
            sys.exit(f"Bad status {v}. Allowed: {', '.join(STATUSES)}")
        if k == "email_check" and v not in EMAIL_CHECKS:
            sys.exit(f"Bad email_check {v}. Allowed: {', '.join(x for x in EMAIL_CHECKS if x)}")
        if k == "reply_intent" and v not in REPLY_INTENTS:
            sys.exit(f"Bad reply_intent {v}. Allowed: {', '.join(x for x in REPLY_INTENTS if x)}")
        if k == "grade":
            v = v.upper()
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
        rows.sort(key=lambda r: float(r["score"] or 0), reverse=True)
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
                print(f"suppressed: {item}")
            for r in rows:
                if item in r["emails"].lower() and r["status"] not in ("bounced",):
                    r["status"] = "unsubscribed" if not a.bounced else "bounced"
                    r["updated_at"] = now()
    c.save(rows)


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)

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

    a = p.parse_args()
    a.fn(a)


if __name__ == "__main__":
    main()
