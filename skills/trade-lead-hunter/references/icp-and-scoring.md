# ICP & scoring rubric · 客户画像与打分

## Profile (fill in `profile.md` during Stage 0)
Product, key specs, selling points (price level, certifications CE/FCC/UL/RoHS, MOQ, lead time,
OEM/ODM), target countries, target buyer types, excluded types, preferred company size, sender info.

## Scoring (0–100) — sum of five dimensions

| Dimension | Points | What to look for (evidence from `pages/<id>.txt` or research) |
|---|---|---|
| Product fit | 0–35 | Sells/uses the same or adjacent product category. Same category & spec = 30–35; adjacent = 15–25; unrelated = 0–5 |
| Buyer type fit | 0–25 | Importer / distributor / wholesaler / brand owner = 20–25; retailer / installer = 10–18; end user = 0–8; manufacturer competitor = 0 |
| Import signal | 0–15 | States imports, sources from Asia, private label, multiple brands carried, "made in China" products listed |
| Scale & activity | 0–15 | Multiple locations, catalog size, team page, recent news/posts, active website (copyright year current) |
| Reachability | 0–10 | Same-domain business email found = 6–10; generic/free-mail only = 3–5; contact form only = 1–2 |

## Grades
- **A (80–100)** — strong fit, contact found. Write a highly personalized email first.
- **B (60–79)** — good fit or missing info. Personalized email using available evidence.
- **C (40–59)** — weak fit. Keep for later / generic nurture; don't send now.
- **D (<40)** — not a fit. Set `status=skip`.

## What to write back
- `score`, `grade`
- `score_reason` — 1–2 sentences of **evidence**, e.g. "Distributes 4 LED brands in Poland; catalog
  lists Chinese OEM panels; 3 branches." No vague praise.
- `hook` — one concrete, verifiable detail to open the email with (new product line, expansion,
  exhibition, recent post). Empty if nothing concrete.
- `contact_name` / `contact_role` — only if seen on their site (team/impressum page).
- `notes` — `待核实:` items you inferred but could not confirm.
