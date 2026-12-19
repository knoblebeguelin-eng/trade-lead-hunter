# Outreach writing guide · 开发信写作规范

## Principles
1. **Short**: 60–120 words body. Mobile readable. Plain text, no images/attachments/links-heavy HTML.
2. **About them first**: the first line uses the lead's `hook` or a specific fact from their website.
   Never generic flattery ("I came across your esteemed company").
3. **One clear value**: why your product matters *to this buyer type* (margin, lead time, certification,
   MOQ, local stock, private label). Pick 1–2 points from `profile.md`, not a catalog dump.
4. **Proof**: one credible fact (years, certifications, known markets/clients if allowed).
5. **Low-friction CTA**: a yes/no question — "Would a price list for the 600×600 models be useful?"
   Not "Please contact us at your earliest convenience".
6. **No fabrication**: never invent mutual contacts, prior conversations, discounts, stock or awards.
7. **Language**: buyer's language if known and you can write it well; otherwise English.
   Address by name only if `contact_name` was found; else "Hi {Company} team,".
8. Subject line: 3–8 words, specific, no spam triggers (FREE, !!!, $$$, "best price", ALL CAPS).

## Template skeleton (adapt, don't copy verbatim)
```
Subject: {specific topic tied to their business}

Hi {Name or Company team},

{Hook: one sentence about something specific to them.}

{Who we are in one line} — {1–2 value points relevant to their buyer type}.
{One proof point.}

{Yes/no CTA question}?

Best regards,
{Sender name}
{Title}, {Company}
{Website} | {WhatsApp/phone}
```
send.py appends the opt-out line automatically (configurable in `smtp.json`).

## Draft file format (`drafts/<id>.md`)
```
---
to: buyer@acme.de
lead_id: acme.de
subject: LED panels for ACME's new Munich warehouse
followup: 0
---
Hi Mr. Weber,
...
```
- `to` may contain one address only. Prefer named person > role address (sales@, purchase@,
  info@). Never send to `noreply@`, `privacy@`, `jobs@`, `career@`, `abuse@`.
- **Write each paragraph on a single line** (blank line between paragraphs). Hard-wrapped lines
  are sent as-is and break mid-sentence in mail apps. Signature lines may be separate lines.
- `followup: 1` (or 2) for follow-up mails — keep them even shorter, reference the first mail, add one
  new piece of value (case, new model, sample offer). Max 2 follow-ups.

## Self-check before saving each draft
- [ ] First line is specific to this company and true
- [ ] ≤120 words, no attachments, ≤1 link
- [ ] Single clear question as CTA
- [ ] No invented facts; numbers come from `profile.md`
- [ ] Correct name/company spelling
