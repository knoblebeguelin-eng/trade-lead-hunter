# Sending & deliverability · 发送与送达

## Before the first send
1. **Use a dedicated sending domain or mailbox** (e.g. `mycompany-trade.com` or a sub-mailbox), not
   your main domain, to protect its reputation.
2. **DNS records** on the sending domain: SPF, DKIM, DMARC (`p=none` to start). Most providers
   (Google Workspace, Microsoft 365, Zoho, Tencent Exmail, Alibaba Mail) document these.
3. **Warm up**: new mailbox → 10–20 mails/day in week 1, +10/day per week, stay under ~100/day per
   mailbox. Set `daily_cap` in `smtp.json` accordingly.
4. Send a `--test-to` mail to yourself (Gmail + Outlook if possible) and check it lands in Inbox.

## smtp.json
Copy `templates/smtp.example.json` into the campaign folder as `smtp.json` and let the **user** fill
it in. Use an app password / authorization code (授权码), not the login password. Common hosts:

| Provider | host | port | ssl |
|---|---|---|---|
| Gmail / Google Workspace | smtp.gmail.com | 465 | true |
| Microsoft 365 / Outlook | smtp.office365.com | 587 | false (STARTTLS) |
| Zoho | smtp.zoho.com | 465 | true |
| Tencent Exmail 腾讯企业邮 | smtp.exmail.qq.com | 465 | true |
| Alibaba Mail 阿里企业邮 | smtp.qiye.aliyun.com | 465 | true |
| 163 / NetEase 企业邮 | smtphz.qiye.163.com | 465 | true |

Environment variables `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASSWORD`, `SMTP_SSL`,
`SMTP_FROM_EMAIL`, `SMTP_FROM_NAME` override the file (useful for CI or to avoid storing passwords).

## Safety features in send.py
- Dry run by default; real sending only with `--send`.
- Skips addresses/domains in `suppression.txt` and leads with status `unsubscribed`/`bounced`/`skip`.
- Never sends the same non-follow-up draft twice to an address (checks `sent_log.csv`).
- `daily_cap` across runs (counts today's entries in `sent_log.csv`).
- Random delay `min_delay`–`max_delay` seconds between mails.
- Appends `optout_text` footer and a `List-Unsubscribe` mailto header.

## Compliance (B2B cold email)
- **US CAN-SPAM**: truthful headers/subject, physical address in signature, working opt-out honored
  within 10 days.
- **EU/UK GDPR & PECR**: B2B emails to corporate addresses can rely on legitimate interest — keep it
  relevant to their business, identify yourself, offer opt-out, don't email personal free-mail
  addresses of individuals in bulk. Germany is stricter (UWG) — be conservative, prefer generic
  company addresses and very low volume.
- **Canada CASL**: requires implied/express consent — only email addresses conspicuously published
  for business inquiries, with relevant messages.
- Honor every unsubscribe immediately: `leads.py suppress <campaign> <email>`.
