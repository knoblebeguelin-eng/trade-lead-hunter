---
name: trade-lead-hunter
description: >-
  外贸获客全流程技能（Foreign-trade B2B lead generation）。当用户想找海外客户/买家/进口商/
  分销商、做客户背调、从官网提取邮箱电话社媒、验证邮箱有效性、给潜在客户打分分级、写英文开发信、
  批量发送开发信、拉取收件箱回信识别客户意向或打开可视化客户管理面板时使用。
  Use when the user wants to find overseas B2B buyers, importers, distributors or wholesalers,
  scrape Google Maps for businesses, enrich leads with emails/phones/socials, verify email validity
  (DNS MX, disposable, role, typos), score and grade leads against an ideal customer profile,
  write personalized cold emails, send them via SMTP, fetch IMAP replies and classify buyer intent,
  or manage leads visually in the Chinese web CRM dashboard.
  No LLM API key needed: the host AI does all reasoning; bundled Python scripts do the crawling,
  verification, storage, inbox sync and sending.
---

# Trade Lead Hunter · 外贸猎客

You (the host AI) are the brain. The scripts in `scripts/` are your hands: they crawl, store and
send. **You never need an external LLM API key** — scoring, research and copywriting are done by you.

`SKILL_DIR` below means the folder containing this file. Run scripts with
`python "<SKILL_DIR>/scripts/<script>.py" ...` (Python 3.9+; only the optional Maps scraper needs
extra packages).

## Golden rules (always apply)

1. **Never fabricate.** Every company, email, phone and claim must come from a real source
   (a page you fetched, a search result, a Maps listing). Record `source_url`.
2. **Never guess emails** (no `firstname@domain` patterns presented as real). If no email was found,
   leave it blank and mark the lead `verified=no`. You may *suggest* the contact form URL instead.
3. **Mark uncertainty.** Anything inferred rather than seen goes into `notes` prefixed with `待核实:`.
4. **Human approval before sending.** Always show a dry run and get an explicit "yes, send" from the
   user before running `send.py --send`. Respect the daily cap and the suppression list.
5. **Stop at bot walls.** If Google / a website shows a CAPTCHA or "unusual traffic" page, stop that
   source and tell the user. Never try to solve or bypass it.
6. Talk to the user in their language (usually Chinese); write outreach emails in the buyer's
   language (English by default).

## Data layout (unified across AI assistant & desktop dashboard)

All campaigns default to a **unified user data root** configured in `~/.trade-lead-hunter/config.json`
(run `python "<SKILL_DIR>/scripts/leads.py" root` to inspect; on Windows defaults to
`D:\Workspace\trade-leads` or `~/trade-leads`). Passing `trade-leads/<campaign>` or `<campaign>` to
any script automatically resolves into that unified data root so projects you create in ANY
workspace immediately appear in the user's desktop dashboard!

```
<DATA_ROOT>/<campaign>/
├── profile.md        # product, ideal customer profile (ICP), target markets, sender info
├── leads.csv         # single source of truth for all leads (managed by leads.py)
├── pages/<id>.txt    # website text snapshots collected by enrich.py (read these to score)
├── drafts/<id>.md    # cold outreach drafts & manual inquiry replies (kind: reply)
├── drafts/sent/      # drafts moved here after sending
├── sent_log.csv      # every email sent (send.py)
├── email_verification.json # per-address syntax / disposable / DNS MX report (verify_emails.py)
├── replies.csv       # matched customer replies & buyer intent (inbox.py)
├── replies/<id>.json # full reply text & stripped customer message (inbox.py)
├── suppression.txt   # independent contact blocklist (unsubscribes, bounces — ALWAYS enforced)
└── smtp.json         # SMTP/IMAP settings (never commit / never print the password)
```

## Workflow

Pick up at whatever stage the user needs. Full pipeline:

### Stage 0 · Set up the campaign
```
python "<SKILL_DIR>/scripts/leads.py" init trade-leads/<campaign>
```
Then interview the user (briefly, max ~6 questions) and fill `profile.md`: product & specs,
selling points/certifications/MOQ, target countries, target buyer types (importer, distributor,
wholesaler, brand owner, retailer chain, contractor…), buyer types to exclude, company size
preference, sender name/company/website. Read `references/icp-and-scoring.md` for what matters.

### Stage 1 · Find leads (two sources, combine freely)
Read `references/lead-sources.md` for the query playbook.

- **A. Web search (default, zero install)** — use your own web search / browsing tools with the
  query patterns in the playbook (multi-language, directories, trade-show exhibitor lists,
  competitor distributor pages). For each real company found:
  ```
  python "<SKILL_DIR>/scripts/leads.py" add trade-leads/<c> --company "ACME GmbH" \
    --website https://acme.de --country Germany --category "distributor" \
    --source web_search --source-url "<page where you found it>"
  ```
  For many results, write them to a CSV/JSON file and use `leads.py import` (deduplicates by domain).
- **B. Google Maps scraper (local businesses, needs Playwright)** — see `references/maps-scraper.md`.
  ```
  python "<SKILL_DIR>/scripts/maps_scraper.py" "furniture wholesaler in Dubai" \
    --max 60 --campaign trade-leads/<c> --country "United Arab Emirates"
  ```

Aim for quality over volume: 30 well-matched leads beat 500 random ones.

### Stage 2 · Enrich & verify contacts
```
python "<SKILL_DIR>/scripts/enrich.py" trade-leads/<c> --workers 8
python "<SKILL_DIR>/scripts/verify_emails.py" trade-leads/<c> --prune-invalid
```
- `enrich.py` visits each lead's homepage plus contact/about/impressum pages, extracts emails
  (incl. obfuscated and Cloudflare-protected), phones, WhatsApp and social links, and saves a text
  snapshot to `pages/<id>.txt`. Options: `--status new` (default), `--all`, `--id <id>`, `--max-pages 6`.
  Leads that end in `status=error` (site down, or protected by a bot challenge — never bypassed) can be
  checked manually with your own browse tool; add any contacts you find with `leads.py update`.
- `verify_emails.py` independently checks RFC syntax, domain typos (`gmial.com`), disposable mail
  providers, blocked roles (`noreply@`, `privacy@`), and real DNS MX / Null-MX / NXDOMAIN records
  (immune to `198.18.0.0/15` Fake-IP proxies), ranking valid corporate emails first.

### Stage 3 · Score & grade (you do this)
For each `enriched` lead: read `profile.md` and `pages/<id>.txt` (do extra web research if the
snapshot is thin), then apply the rubric in `references/icp-and-scoring.md` and write the result:
```
python "<SKILL_DIR>/scripts/leads.py" update trade-leads/<c> <id> \
  --set score=82 grade=A status=scored "score_reason=Imports LED panels from Asia; 3 showrooms in Bavaria; sells B2B to contractors" \
  "hook=Just opened a new warehouse in Munich (news page, Oct 2026)"
```
Leads that clearly don't fit → `grade=D status=skip`. Summarise the grade distribution to the user
(`leads.py stats`) and show the top leads with reasons before moving on.

### Stage 4 · Write outreach drafts (you do this)
Follow `references/outreach.md` (full example: `templates/draft.example.md`). For each A/B lead
with an email, create `drafts/<id>.md`:
```
---
to: buyer@acme.de
lead_id: acme.de
subject: LED panels for ACME's new Munich warehouse
---
Hi Mr. Weber,
...
```
Then `leads.py update ... --set status=drafted`. Write each paragraph on ONE line (no hard wraps).
Show the user 2–3 drafts for feedback and adjust
the style before writing the rest. Run `send.py <campaign>` (dry run) to validate all drafts.

### Stage 5 · Send (only after explicit approval)
Read `references/sending.md`. Ensure `smtp.json` exists (copy from `templates/smtp.example.json`
and ask the user to fill it in themselves — do not ask them to paste the password into chat).
```
python "<SKILL_DIR>/scripts/send.py" trade-leads/<c>                 # dry run: validates & previews
python "<SKILL_DIR>/scripts/send.py" trade-leads/<c> --test-to me@mycompany.com   # one test mail to self
python "<SKILL_DIR>/scripts/send.py" trade-leads/<c> --send --limit 20  # real send, after user says yes
```
send.py enforces: suppression list, no duplicate sends, daily cap, random delay between mails,
opt-out footer, and logs to `sent_log.csv` while updating lead status to `sent`.

### Stage 6 · Inbox sync, reply intent & visual CRM
- **Fetch & classify customer replies (`inbox.py`)**:
  ```
  python "<SKILL_DIR>/scripts/inbox.py" fetch trade-leads/<c> --days 30
  python "<SKILL_DIR>/scripts/inbox.py" list trade-leads/<c> --pending-ai
  ```
  Reuses `smtp.json` credentials (auto-infers IMAP host, or reads `imap.json`), strips quoted
  cold-email text, auto-suppresses bounces & unsubscribes, extracts referred colleague emails, and
  classifies replies (`interested`, `question`, `referral`, `out_of_office`, `not_interested`,
  `unsubscribe`, `bounce`). For every `--pending-ai` reply, run `inbox.py show <c> <reply_id>`, read
  the buyer's exact message yourself, refine intent/summary with
  `inbox.py set-intent <c> <reply_id> --intent ... --summary "..." [--status meeting]`, and if the
  buyer asked a question or requested a quote (and is NOT unsubscribed/bounced), draft a **manual
  inquiry reply** (`drafts/reply_<id>.md` with `kind: reply`, `reply_to_id: <reply_id>`,
  `in_reply_to: <message_id>`, and if replying to a referred colleague from `extracted_contacts`
  after user confirmation, `confirmed_referral: yes` in front matter). Manual inquiry replies are
  strictly isolated from the batch cold-email queue: preview/send them with
  `send.py <c> --replies [--send]`.
- **Visual CRM dashboard (中文客户管理面板)**:
  `python "<SKILL_DIR>/scripts/dashboard.py" --root trade-leads` opens http://127.0.0.1:8765 —
  create campaigns, add/import/batch-edit/delete leads, switch between list table and **Sales Kanban
  pipeline**, verify emails, review/edit drafts, view & classify inbox replies, edit `profile.md`,
  manage suppression list and export CSV. Localhost only; it cannot send email.
- Follow-up emails (3–5 days, then 7–10 days later): write new drafts with `followup: 1` in the front
  matter; send.py allows re-sending to the same address only for follow-up drafts.
- Export for Excel: `leads.py export <c> --out leads_export.csv [--grade A,B]`.

## Script reference

| Script | Purpose |
|---|---|
| `leads.py root/init/add/import/update/list/show/stats/export/delete/suppress/sync-suppression` | Lead database (CSV), dedupe by domain, legacy unsubscribe backfill |
| `enrich.py` | Crawl websites → emails, phones, socials, page snapshot |
| `verify_emails.py` | Independent email verifier (syntax, typo, disposable, DNS MX / Null-MX) |
| `maps_scraper.py` | Google Maps search → business listings (optional, Playwright) |
| `send.py` | Validate drafts, dry run, rate-limited SMTP sending |
| `inbox.py fetch/import-eml/list/show/set-intent` | IMAP reply & bounce sync + buyer intent recognition |
| `ai_workbench.py status/test/daily-plan` | Dual-mode AI engine (CLI + API Key) & background workbench tasks |
| `dashboard.py` | Local Chinese visual AI workbench, CRM, Kanban board, email verifier & inbox UI |

Run any script with `-h` for all options.
