"""
NBMVA Scraper — Norges Bank Investment Management (NBIM)

Sources (all downloaded, no parsing here — mapper.py extracts data):

1. Live "All investments" page (Part 1 of runbook)
   https://www.nbim.no/en/investments/all-investments/#/
   Angular SPA — aggregate figures are JS-rendered, not in raw HTML.
   Fetched via Playwright DOM extraction. Updates only at year-end (annual).
   Saved as downloads/live_<asof>.json.

2. Annual / Half-year report PDFs (Part 2 & 3 of runbook)
   https://www.nbim.no/en/news-and-insights/reports/
   Static HTML listing page (requests works). Latest "Annual report YYYY" and
   "Half-year report YYYY" detail pages are found, and their PDF is downloaded.
   Saved as downloads/annual-report-<year>.pdf / half-year-report-<year>.pdf.

3. "Key figures 1Q/3Q" page (extra Part 3 source — Q1/Q3 only)
   https://www.nbim.no/en/publications/1q-3q  (redirects to /en/news-and-insights/1q-3q/)
   Static HTML prose page (requests works). Latest "Key figures NQ YYYY" detail
   page is found and its rendered text is saved.
   Saved as downloads/key-figures-<q>-<year>.txt.

Usage: fetch_data(downloads_dir) -> dict of {source: path_or_None, ...metadata}
"""

import os
import re

import requests
from bs4 import BeautifulSoup

REPORTS_URL = "https://www.nbim.no/en/news-and-insights/reports/"
Q1Q3_URL = "https://www.nbim.no/en/publications/1q-3q"
LIVE_URL = "https://www.nbim.no/en/investments/all-investments/#/"

_HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                          "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"}


def _fetch_live(downloads_dir: str) -> dict:
    """
    Load the Angular "All investments" page and pull the aggregate figures
    straight out of the rendered DOM (no OCR — see PATTERNS.md § DOM extraction).
    Returns {"path": <json path>, "asof": "YYYY-MM-DD"} or {"path": None} on failure.
    """
    from playwright.sync_api import sync_playwright
    import json
    import time

    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="chrome", headless=True)
        ctx = browser.new_context(viewport={"width": 1920, "height": 1080})
        page = ctx.new_page()
        print("[scraper] Loading live all-investments page...")
        page.goto(LIVE_URL, wait_until="domcontentloaded", timeout=60000)
        time.sleep(6)

        result = page.evaluate("""
            () => {
                const out = {};
                const h1 = Array.from(document.querySelectorAll('h1'))
                    .find(h => h.textContent.trim() === 'Total market value');
                let totalMv = null;
                if (h1) {
                    const wrapper = h1.closest('div');
                    const counter = wrapper ? wrapper.parentElement.querySelector('.counter .will-change-contents') : null;
                    totalMv = counter ? counter.textContent.trim() : null;
                }
                out.total_market_value = totalMv;

                out.asset_classes = [];
                document.querySelectorAll('.asset-type-box').forEach(box => {
                    const label = box.querySelector('.text-mute');
                    const amount = box.querySelector('.amount-text');
                    const link = box.querySelector('a[href*="#/"]');
                    const pctEl = box.querySelector('.animated-bar .whitespace-nowrap');
                    out.asset_classes.push({
                        label: label ? label.textContent.trim() : null,
                        amount: amount ? amount.textContent.trim() : null,
                        href: link ? link.getAttribute('href') : null,
                        pct: pctEl ? pctEl.textContent.trim() : null,
                    });
                });
                return out;
            }
        """)
        browser.close()

    if not result.get("total_market_value") or not result.get("asset_classes"):
        print("[scraper] WARNING: live page extraction returned no data")
        os.makedirs(downloads_dir, exist_ok=True)
        debug_path = os.path.join(downloads_dir, "debug_live_empty.json")
        with open(debug_path, "w", encoding="utf-8") as f:
            json.dump(result, f, indent=2)
        return {"path": None, "asof": None}

    asof = None
    for ac in result["asset_classes"]:
        m = re.search(r"#/(\d{4}-\d{2}-\d{2})/", ac.get("href") or "")
        if m:
            asof = m.group(1)
            break

    os.makedirs(downloads_dir, exist_ok=True)
    out_path = os.path.join(downloads_dir, f"live_{(asof or 'unknown').replace('-', '')}.json")
    result["asof"] = asof
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(result, f, indent=2)
    print(f"[scraper] Live page saved: {out_path} (as of {asof})")
    return {"path": out_path, "asof": asof}


def _find_report_pdf(detail_url: str) -> str | None:
    """Given a report detail page, find its 'Download the report' PDF link."""
    r = requests.get(detail_url, headers=_HEADERS, timeout=30)
    r.raise_for_status()
    soup = BeautifulSoup(r.text, "html.parser")
    for a in soup.find_all("a", href=True):
        txt = a.get_text(strip=True).lower()
        href = a["href"]
        if href.lower().endswith(".pdf") and "download the report" in txt:
            return href if href.startswith("http") else f"https://www.nbim.no{href}"
    # fallback: first pdf link containing 'report' in the filename
    for a in soup.find_all("a", href=True):
        href = a["href"]
        if href.lower().endswith(".pdf") and "report" in href.lower():
            return href if href.startswith("http") else f"https://www.nbim.no{href}"
    return None


def _fetch_reports(downloads_dir: str) -> dict:
    """
    Find the latest Annual report and Half-year report links on the reports
    listing page and download both PDFs.
    Returns {"annual": {"path":..., "year":...} or None,
             "half_year": {"path":..., "year":...} or None}
    """
    r = requests.get(REPORTS_URL, headers=_HEADERS, timeout=30)
    r.raise_for_status()
    soup = BeautifulSoup(r.text, "html.parser")

    annual_link, half_year_link = None, None
    annual_year, half_year_year = None, None
    for a in soup.find_all("a", href=True):
        txt = a.get_text(strip=True)
        href = a["href"]
        # Match on both link text and href path — the listing page also has an
        # upcoming "Half-year report 2026" link pointing at /calendar/ (not a
        # real report page yet), which text-only matching would pick up first.
        m_a = re.match(r"Annual report (\d{4})$", txt)
        m_h = re.match(r"Half[\s-]?year report (\d{4})$", txt)
        if m_a and annual_link is None and f"annual-report-{m_a.group(1)}" in href:
            annual_link, annual_year = href, int(m_a.group(1))
        elif m_h and half_year_link is None and f"half-year-report-{m_h.group(1)}" in href:
            half_year_link, half_year_year = href, int(m_h.group(1))
        if annual_link and half_year_link:
            break

    os.makedirs(downloads_dir, exist_ok=True)
    result = {"annual": None, "half_year": None}

    if annual_link:
        detail_url = annual_link if annual_link.startswith("http") else f"https://www.nbim.no{annual_link}"
        pdf_url = _find_report_pdf(detail_url)
        if pdf_url:
            out_path = os.path.join(downloads_dir, f"annual-report-{annual_year}.pdf")
            resp = requests.get(pdf_url, headers=_HEADERS, timeout=90)
            resp.raise_for_status()
            with open(out_path, "wb") as f:
                f.write(resp.content)
            print(f"[scraper] Annual report {annual_year} saved: {out_path}")
            result["annual"] = {"path": out_path, "year": annual_year}

    if half_year_link:
        detail_url = half_year_link if half_year_link.startswith("http") else f"https://www.nbim.no{half_year_link}"
        pdf_url = _find_report_pdf(detail_url)
        if pdf_url:
            out_path = os.path.join(downloads_dir, f"half-year-report-{half_year_year}.pdf")
            resp = requests.get(pdf_url, headers=_HEADERS, timeout=90)
            resp.raise_for_status()
            with open(out_path, "wb") as f:
                f.write(resp.content)
            print(f"[scraper] Half-year report {half_year_year} saved: {out_path}")
            result["half_year"] = {"path": out_path, "year": half_year_year}

    return result


def _fetch_q1q3(downloads_dir: str) -> dict:
    """
    Find the latest "Key figures NQ YYYY" detail page and save its rendered text.
    Returns {"path":..., "quarter": 1|3, "year": YYYY} or {"path": None}.
    """
    r = requests.get(Q1Q3_URL, headers=_HEADERS, timeout=30, allow_redirects=True)
    r.raise_for_status()
    soup = BeautifulSoup(r.text, "html.parser")

    latest_href, latest_q, latest_year = None, None, None
    for a in soup.find_all("a", href=True):
        txt = a.get_text(strip=True)
        m = re.match(r"Key figures ([13])Q\s*(\d{4})", txt)
        if m:
            latest_href = a["href"]
            latest_q, latest_year = int(m.group(1)), int(m.group(2))
            break  # page lists newest first

    if not latest_href:
        print("[scraper] WARNING: no 'Key figures NQ YYYY' link found")
        return {"path": None}

    detail_url = latest_href if latest_href.startswith("http") else f"https://www.nbim.no{latest_href}"
    resp = requests.get(detail_url, headers=_HEADERS, timeout=30)
    resp.raise_for_status()
    page_soup = BeautifulSoup(resp.text, "html.parser")
    main = page_soup.find("main") or page_soup.body
    text = main.get_text("\n", strip=True)

    os.makedirs(downloads_dir, exist_ok=True)
    out_path = os.path.join(downloads_dir, f"key-figures-{latest_q}q-{latest_year}.txt")
    with open(out_path, "w", encoding="utf-8") as f:
        f.write(text)
    print(f"[scraper] Key figures {latest_q}Q{latest_year} saved: {out_path}")
    return {"path": out_path, "quarter": latest_q, "year": latest_year}


def fetch_data(downloads_dir: str = "downloads") -> dict:
    """
    Download all three NBMVA sources.
    Returns dict: {"live": {...}, "reports": {"annual":..., "half_year":...}, "q1q3": {...}}
    """
    os.makedirs(downloads_dir, exist_ok=True)

    live = _fetch_live(downloads_dir)
    reports = _fetch_reports(downloads_dir)
    q1q3 = _fetch_q1q3(downloads_dir)

    return {"live": live, "reports": reports, "q1q3": q1q3}
