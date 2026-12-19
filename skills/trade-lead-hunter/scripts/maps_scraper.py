#!/usr/bin/env python3
"""Google Maps business search -> leads (optional source, requires Playwright).

  pip install playwright && python -m playwright install chromium
  python maps_scraper.py "furniture wholesaler in Dubai" --max 60 --campaign trade-leads/uae
  python maps_scraper.py --queries-file queries.txt --out maps_results.csv

Stops immediately if Google shows a CAPTCHA / unusual-traffic page (never bypasses it).
Selectors live in SEL below — update them if Google changes its layout.
"""
from __future__ import annotations

import argparse
import csv
import random
import re
import sys
import time
from pathlib import Path
from urllib.parse import quote_plus, unquote, urlparse, parse_qs

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _common import Campaign, FIELDS, int_range, upsert  # noqa: E402

SEL = {
    "feed": 'div[role="feed"]',
    "result_link": 'a.hfpxzc, a[href*="/maps/place/"]',
    "end_of_list": "span.HlvSq, p.fontBodyMedium > span > span",
    "name": "h1.DUwDvf, h1",
    "category": 'button[jsaction*="category"]',
    "address": 'button[data-item-id="address"]',
    "website": 'a[data-item-id="authority"]',
    "phone": 'button[data-item-id^="phone:tel:"]',
    "rating": 'div.F7nice span[aria-hidden="true"]',
    "reviews": 'div.F7nice span[aria-label*="review"], div.F7nice > span:nth-child(2)',
    "consent_buttons": ['button[aria-label*="Accept all"]', 'button:has-text("Accept all")',
                        'button:has-text("Alle akzeptieren")', 'button:has-text("Tout accepter")',
                        'button:has-text("Aceptar todo")', 'form[action*="consent"] button'],
}
BLOCK_MARKERS = ("unusual traffic", "/sorry/", "recaptcha", "not a robot")


class Blocked(Exception):
    pass


def pause(a=0.6, b=1.6):
    time.sleep(random.uniform(a, b))


def check_block(page):
    url = page.url.lower()
    if "/sorry/" in url:
        raise Blocked(url)
    try:
        body = page.inner_text("body", timeout=2000).lower()[:3000]
    except Exception:
        return
    if any(m in body for m in BLOCK_MARKERS):
        raise Blocked("Google is showing a CAPTCHA / unusual-traffic page")


def handle_consent(page):
    if "consent." not in page.url:
        return
    for sel in SEL["consent_buttons"]:
        try:
            btn = page.locator(sel).first
            if btn.count():
                btn.click(timeout=3000)
                page.wait_for_load_state("domcontentloaded")
                pause()
                return
        except Exception:
            continue


def text_of(page, sel, attr=None):
    try:
        loc = page.locator(sel).first
        if not loc.count():
            return ""
        if attr:
            return (loc.get_attribute(attr, timeout=1500) or "").strip()
        return loc.inner_text(timeout=1500).strip()
    except Exception:
        return ""


def clean_website(href: str) -> str:
    if not href:
        return ""
    if "google.com/url" in href:
        q = parse_qs(urlparse(href).query).get("q") or parse_qs(urlparse(href).query).get("url")
        href = q[0] if q else href
    return unquote(href)


def collect_links(page, query, max_results, lang):
    page.goto(f"https://www.google.com/maps/search/{quote_plus(query)}?hl={lang}", wait_until="domcontentloaded")
    handle_consent(page)
    pause(1.5, 2.5)
    check_block(page)
    links: dict[str, str] = {}
    if not page.locator(SEL["feed"]).count():  # single result -> place page directly
        if "/maps/place/" in page.url:
            return {page.url: ""}
        return {}
    stale = 0
    while len(links) < max_results and stale < 6:
        before = len(links)
        for a in page.locator(SEL["result_link"]).all():
            try:
                href = a.get_attribute("href") or ""
                if "/maps/place/" in href and href not in links:
                    links[href] = a.get_attribute("aria-label") or ""
            except Exception:
                continue
        page.locator(SEL["feed"]).evaluate("el => el.scrollBy(0, el.scrollHeight)")
        pause(1.2, 2.2)
        check_block(page)
        if page.locator(SEL["end_of_list"]).filter(has_text=re.compile("end of the list|Ende der Liste", re.I)).count():
            break
        stale = stale + 1 if len(links) == before else 0
    return dict(list(links.items())[:max_results])


def place_details(page, url, fallback_name, lang):
    page.goto(url + ("&" if "?" in url else "?") + f"hl={lang}", wait_until="domcontentloaded")
    pause(1.0, 2.0)
    check_block(page)
    try:
        page.wait_for_selector(SEL["name"], timeout=8000)
    except Exception:
        pass
    phone_raw = text_of(page, SEL["phone"], "data-item-id")
    rating = text_of(page, SEL["rating"])
    reviews = re.sub(r"[^\d]", "", text_of(page, SEL["reviews"]) or "")
    address = text_of(page, SEL["address"], "aria-label")
    address = re.sub(r"^(Address|Adresse|Dirección|Indirizzo)\s*:\s*", "", address, flags=re.I)
    return {
        "company": text_of(page, SEL["name"]) or fallback_name,
        "category": text_of(page, SEL["category"]),
        "address": address,
        "website": clean_website(text_of(page, SEL["website"], "href")),
        "phones": phone_raw.replace("phone:tel:", "") if phone_raw else "",
        "rating": rating.replace(",", "."),
        "reviews": reviews,
        "source_url": page.url.split("?")[0],
    }


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("queries", nargs="*", help='e.g. "tile wholesaler in Riyadh"')
    ap.add_argument("--queries-file")
    ap.add_argument("--max", type=int_range(1, 500), default=60, help="max results per query (Maps caps ~120)")
    ap.add_argument("--campaign", help="import results directly into this campaign")
    ap.add_argument("--country", help="value for the country field")
    ap.add_argument("--out", default="maps_results.csv", help="CSV output when --campaign is not given")
    ap.add_argument("--lang", default="en")
    ap.add_argument("--headful", action="store_true", help="show the browser window")
    ap.add_argument("--no-details", action="store_true", help="only read result list (fast, fewer fields)")
    a = ap.parse_args()

    queries = list(a.queries)
    if a.queries_file:
        queries += [l.strip() for l in Path(a.queries_file).read_text(encoding="utf-8").splitlines() if l.strip()]
    if not queries:
        ap.error("give at least one query")
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        sys.exit("Playwright not installed. Run:\n  pip install playwright\n  python -m playwright install chromium")

    results: list[dict] = []
    seen = set()
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=not a.headful)
        ctx = browser.new_context(locale=f"{a.lang}-US" if a.lang == "en" else a.lang,
                                  viewport={"width": 1300, "height": 900})
        page = ctx.new_page()
        try:
            for q in queries:
                print(f"== {q}")
                links = collect_links(page, q, a.max, a.lang)
                print(f"   {len(links)} listings")
                for i, (url, label) in enumerate(links.items(), 1):
                    key = url.split("?")[0]
                    if key in seen:
                        continue
                    seen.add(key)
                    if a.no_details:
                        rec = {"company": label, "source_url": key}
                    else:
                        try:
                            rec = place_details(page, url, label, a.lang)
                        except Blocked:
                            raise
                        except Exception as e:
                            print(f"   [{i}] detail failed: {e}")
                            rec = {"company": label, "source_url": key}
                    rec.update({"source": "google_maps", "notes": f"maps query: {q}"})
                    if a.country:
                        rec["country"] = a.country
                    results.append(rec)
                    print(f"   [{i}/{len(links)}] {rec.get('company', '')[:40]:40} {rec.get('website', '')[:40]}")
        except Blocked as e:
            print(f"\nSTOPPED: {e}\nGoogle is asking for human verification. Not bypassing it — "
                  f"wait a while or use web-search sourcing instead. Partial results are kept.")
        finally:
            browser.close()

    if not results:
        print("No results.")
        return
    if a.campaign:
        c = Campaign(a.campaign)
        c.ensure()
        rows = c.load()
        stats = {"added": 0, "merged": 0, "unchanged": 0}
        for rec in results:
            parts = [x.strip() for x in rec.get("address", "").split(",") if x.strip()]
            if not rec.get("city") and len(parts) >= 2:
                # "Leopoldstraße 256, 80807 München, Germany" -> "München"
                city = re.sub(r"\b[A-Z]{0,3}[- ]?\d[\d\- ]{2,}\b", "", parts[-2]).strip(" -")
                rec["city"] = city or parts[-2]
            _, res = upsert(rows, rec)
            stats[res] += 1
        c.save(rows)
        print(f"Imported into {c.leads_csv}: {stats}")
    else:
        out = Path(a.out)
        cols = [f for f in FIELDS if any(r.get(f) for r in results)]
        with open(out, "w", newline="", encoding="utf-8-sig") as f:
            w = csv.DictWriter(f, fieldnames=cols, extrasaction="ignore")
            w.writeheader()
            w.writerows(results)
        print(f"Saved {len(results)} rows -> {out.resolve()}")


if __name__ == "__main__":
    main()
