# Lead sources playbook · 找客户渠道手册

Use your own web search / browse tools. Combine several patterns; record the page where each company
was found as `source_url`.

## 1. Core search query patterns

Replace `{product}` with 2–3 variants (generic name, technical name, HS-code wording) and `{country}`
with the target market. Run in English **and** the local language.

| Goal | Query pattern |
|---|---|
| Importers | `{product} importer {country}` · `import {product} {country}` |
| Distributors | `{product} distributor {country}` · `authorized distributor {product}` |
| Wholesalers | `{product} wholesale {city}` · `{product} wholesaler supplier {country}` |
| Brand owners / private label | `{product} brand {country} "our products"` · `private label {product}` |
| Retail chains / e-commerce sellers | `{product} online shop {country}` · `buy {product} {country}` |
| Project buyers (contractors, installers) | `{product} installer {city}` · `{product} contractor {country}` |
| Competitor channels | `"{competitor brand}" distributor` · `"{competitor brand}" dealer {country}` · competitor site "where to buy" pages |
| Contact pages directly | `{product} {country} "contact us" email` · `site:.de {product} großhandel impressum` |

### Local-language keywords
| Language | importer | distributor | wholesaler | contact |
|---|---|---|---|---|
| German | Importeur | Vertriebspartner, Händler | Großhandel | Kontakt, Impressum |
| French | importateur | distributeur | grossiste | contact |
| Spanish | importador | distribuidor | mayorista | contacto |
| Portuguese | importador | distribuidor | atacadista | contato |
| Italian | importatore | distributore | grossista | contatti |
| Dutch | importeur | distributeur | groothandel | contact |
| Polish | importer | dystrybutor | hurtownia | kontakt |
| Turkish | ithalatçı | distribütör | toptancı | iletişim |
| Russian | импортёр | дистрибьютор | оптовик | контакты |
| Arabic | مستورد | موزع | تاجر جملة | اتصل بنا |
| Japanese | 輸入 | 代理店 | 卸売 | お問い合わせ |
| Korean | 수입 | 대리점 | 도매 | 문의 |

Use country TLDs with `site:` to stay in-market: `site:.de`, `site:.fr`, `site:.es`, `site:.it`,
`site:.co.uk`, `site:.com.au`, `site:.ae`, `site:.com.br`, `site:.pl`, `site:.nl`, `site:.jp`.

## 2. High-yield sources

- **Trade-show exhibitor lists** — search `{industry} exhibition {year} exhibitor list` (e.g.
  Canton Fair buyers, Messe Frankfurt, Interzum, CES, Big 5 Dubai, Automechanika, Ambiente).
  Exhibitors and visitors in your category are often distributors.
- **Industry associations** — `{industry} association {country} members`.
- **B2B directories** — Europages, Kompass, Thomasnet (US), Yellow Pages of the country, IndiaMART
  (buyers' side), Made-in-Turkey directories, chamber-of-commerce member lists.
- **Marketplaces** — Amazon / eBay / Etsy store names in the category → find their company website.
- **LinkedIn (via search engine only)** — `site:linkedin.com/company {product} distributor {country}`.
  Do not log in or automate LinkedIn itself.
- **Google Maps** — local shops, wholesalers, installers; use `maps_scraper.py`.
- **Customs / import data mentions** — public news or company "about" pages stating they import from
  China/Asia are strong signals (note the evidence in `hook` or `score_reason`).

## 3. What to record per lead

Minimum: `company`, `website`, `country`, `source`, `source_url`. Nice to have: `city`, `category`
(buyer type), `description` (one line from their site). Contacts are filled by `enrich.py`.

## 4. Quality filters while searching

Skip immediately: marketplaces/directories themselves, Chinese/Asian manufacturers (competitors),
news sites, job boards, companies clearly outside the product category, dead websites.
