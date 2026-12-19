# Google Maps scraper · 谷歌地图采集

Optional source for local businesses (wholesalers, showrooms, installers, shops).

## Install (once)
```
pip install playwright
python -m playwright install chromium
```

## Usage
```
python "<SKILL_DIR>/scripts/maps_scraper.py" "<query>" [--max 60] [--campaign trade-leads/<c>]
       [--country Germany] [--out results.csv] [--headful] [--lang en] [--no-details]
```
- Several queries at once: repeat the positional argument or use `--queries-file queries.txt`
  (one query per line).
- Query tips: `"{buyer type} {product} in {city}"`, e.g. `"tile wholesaler in Riyadh"`,
  `"LED lighting store in Warsaw"`. Use city-level queries — Maps returns at most ~120 results per
  search, so split big countries into cities.
- With `--campaign`, results are imported directly into `leads.csv` (deduped by domain, then by
  name+address). Without it, they are written to `--out` (CSV) for review.
- `--no-details` only reads the result list (faster, but no website/phone for many entries).

## Behaviour & limits
- Polite by design: one browser, sequential, small random pauses. Keep runs modest (≤ a few hundred
  listings per session).
- Handles the Google cookie-consent page automatically.
- If Google shows a CAPTCHA / "unusual traffic" page, the script **stops** and reports it. Do not
  retry aggressively; wait, or switch to web-search sourcing.
- Google changes its page structure occasionally. If fields come back empty, run with `--headful`
  to observe, and update the selectors at the top of `maps_scraper.py`.
- Review Google's Terms of Service for your use case; use the data for individual B2B outreach,
  not for republishing.
