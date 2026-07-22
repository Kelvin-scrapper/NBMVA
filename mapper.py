"""
NBMVA mapper — Norges Bank Investment Management

95 series (+ period column) loaded from headers.json. Codes/descriptions are
verbatim from the reference DATA file — never invented here.

Source layouts:

1. live_<asof>.json (Part 1 — "All investments" live page, Playwright DOM dump)
   {"total_market_value": "21,286,166,753,521",
    "asset_classes": [{"label": "Equities", "amount": "...", "pct": "71.3%"}, ...]}
   Always as-of a 31.12 year-end date -> period = "<year>-Q4".
   Feeds: TOTALMARKVAL, the 4 "Total X" allocation percents, and the 5
   MARKVAL*INV/FUND billions (at full precision, NOK / 1e9).

2. annual-report-<year>.pdf / half-year-report-<year>.pdf (Parts 2 & 3)
   Two tables inside, located by caption text (table *numbers* change between
   editions, e.g. "Table 9.2" one year, "Table 9.1" the next — never anchor on
   the number):
     a) "TABLE 1/5 Key figures ... in billions of kroner" - row-label matched,
        columns = one per period (annual: 5 yearly cols; half-year: "First
        half YYYY" / "First quarter YYYY" / prior full year).
     b) "Allocation by asset class, country and currency" - two-period table,
        country/currency rows nested under Equities>{Developed,Emerging},
        Bonds>{Developed,Emerging}, and Unlisted real estate (no sub-split).
        Column x-positions anchor the "current period" value (leftmost date),
        never ordinal word position (labels move as top-N countries rotate).

3. key-figures-<q>-<year>.txt (extra Q1/Q3 source — static prose page)
   Regex-matched sentences give the 5 MARKVAL*INV/FUND + Owner's capital
   (Fund value) billions for Q1/Q3, which the report PDFs don't cover.

Precedence when multiple sources give the same (period, code): live page >
report PDF > 1Q/3Q prose page (most to least precise/direct).
"""

import json
import os
import re
import sys

import pandas as pd
import pdfplumber

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

with open(os.path.join(os.path.dirname(__file__), "headers.json"), encoding="utf-8") as _f:
    COLUMN_HEADERS = json.load(_f)

# ── Allocation-table lookup, derived from headers.json descriptions ─────────
# "Allocation, Equities, Developed, United States" -> key ('Equities','Developed','United States')
# "Allocation, Equities,Total"                     -> key ('Equities','Total')
# "Allocation, Unlisted real estate, United States"-> key ('Unlisted real estate','United States')
_ALLOC_LOOKUP: dict[tuple, str] = {}
for _code, _desc in zip(COLUMN_HEADERS["codes"][1:], COLUMN_HEADERS["descriptions"][1:]):
    if not _desc or not _desc.startswith("Allocation,"):
        continue
    _parts = [p.strip() for p in _desc.split(",")]
    _ALLOC_LOOKUP[tuple(_parts[1:])] = _code

# "Key figures" table row label -> code (flat; a few historical label variants included)
_KEYFIG_LABEL_MAP = {
    "equity investments":                    "NBMVA.MARKVALEQINV.Q",
    "fixed-income investments":              "NBMVA.MARKVALFIXININV.Q",
    "unlisted real estate investments":      "NBMVA.MARKVALUNREALINV.Q",
    "unlisted infrastructure investments":   "NBMVA.MARKVALUNINFINV.Q",
    "market value of investment portfolio":  "NBMVA.MARKVALFUND.Q",
    "market value of fund":                  "NBMVA.MARKVALFUND.Q",
    "accrued, not paid, management fees":    "NBMVA.MARKVALACCUR.Q",
    "fund value":                            "NBMVA.MARKVALOWNCAP.Q",
    "owner's capital":                       "NBMVA.MARKVALOWNCAP.Q",
    "inflow of capital":                     "NBMVA.INFLOWCAPITAL.Q",
}

# Row-prefix synonyms in the allocation table -> semantic asset-class key
_ASSETCLASS_SYNONYMS = {
    "equities": "Equities",
    "bonds": "Fixed income",
    "fixed income": "Fixed income",
    "unlisted real estate": "Unlisted real estate",
}
_TOTAL_ROW_SYNONYMS = {
    "total equities": "Equities",
    "total bonds": "Fixed income",
    "total fixed income": "Fixed income",
    "total unlisted real estate": "Unlisted real estate",
}
# Country/currency label as printed in the PDF -> label as used in headers.json descriptions
_LABEL_SYNONYMS = {
    "US": "United States",
    "UK": "United Kingdom",
}


def _clean_num(text: str) -> float | None:
    if text is None:
        return None
    text = re.sub(r"[,\s]", "", text).strip()
    text = text.rstrip("%")
    if not text or text in ("-", "�"):
        return None
    try:
        return float(text)
    except ValueError:
        return None


def _strip_footnote(label: str) -> str:
    """'Emerging2' -> 'Emerging'; footnote markers are trailing digits."""
    return re.sub(r"\d+$", "", label).strip()


# ── Source 1: live all-investments page ─────────────────────────────────────

def map_live(json_path: str) -> tuple[str | None, dict]:
    """Returns (period, {code: value}) from the live-page DOM dump."""
    with open(json_path, encoding="utf-8") as f:
        data = json.load(f)

    asof = data.get("asof")
    if not asof:
        print("[mapper] live: no as-of date found, skipping")
        return None, {}
    year = asof.split("-")[0]
    period = f"{year}-Q4"

    out: dict = {}
    total_nok = _clean_num(data.get("total_market_value"))
    if total_nok is not None:
        out["NBMVA.TOTALMARKVAL.Q"] = total_nok

    # NOK-billion figures only — the live page rounds its % badges to 1 decimal,
    # while the allocation-table PDF (Table 9.x) publishes them to 2 decimals.
    # The reference history is built on the PDF's 2-decimal figures, so the
    # live page must not clobber them with a less precise value.
    _ASSET_CODE = {
        "Equities":                        "NBMVA.MARKVALEQINV.Q",
        "Fixed income":                    "NBMVA.MARKVALFIXININV.Q",
        "Real estate":                     "NBMVA.MARKVALUNREALINV.Q",
        "Renewable energy infrastructure": "NBMVA.MARKVALUNINFINV.Q",
    }
    for ac in data.get("asset_classes", []):
        label = (ac.get("label") or "").strip()
        nok_code = _ASSET_CODE.get(label)
        if not nok_code:
            continue
        nok = _clean_num(ac.get("amount"))
        if nok is not None:
            out[nok_code] = nok / 1e9

    print(f"[mapper] live: period={period}, matched={len(out)} series")
    return period, out


# ── Source 2a: Key figures table (annual / half-year report PDFs) ──────────

def _find_page_with(pdf, needle: str) -> int | None:
    needle_low = needle.lower()
    for i, page in enumerate(pdf.pages):
        text = page.extract_text() or ""
        if needle_low in text.lower():
            return i
    return None


def map_keyfigures(pdf_path: str, report_kind: str, year: int) -> dict:
    """
    Parse the 'Key figures ... in billions of kroner' table.
    report_kind: 'annual' -> single period year-Q4
                 'half_year' -> two periods: First half -> year-Q2, First quarter -> year-Q1
    Returns {period: {code: value}}.
    """
    with pdfplumber.open(pdf_path) as pdf:
        page_idx = _find_page_with(pdf, "in billions of kroner")
        if page_idx is None:
            print(f"[mapper] keyfigures: table not found in {pdf_path}")
            return {}
        text = pdf.pages[page_idx].extract_text() or ""

    lines = text.split("\n")
    header_idx = next((i for i, l in enumerate(lines) if re.match(r"^\d{4}\s", l) or "First half" in l or "First quarter" in l), None)
    if header_idx is None:
        print(f"[mapper] keyfigures: header row not found in {pdf_path}")
        return {}
    header_line = lines[header_idx]

    if report_kind == "annual":
        col_periods = [f"{year}-Q4"]
    else:
        col_periods = [f"{year}-Q2", f"{year}-Q1", None]  # 3rd col = prior full year, already covered elsewhere

    results: dict[str, dict] = {p: {} for p in col_periods if p}

    for line in lines[header_idx + 1:]:
        m = re.match(r"^([A-Za-z][A-Za-z\s,'\-]*?)\d*\s+(-?[\d,.\-]+(?:\s+-?[\d,.\-]+)*)\s*$", line.strip())
        if not m:
            continue
        label_raw = m.group(1).strip().lower()
        code = _KEYFIG_LABEL_MAP.get(label_raw)
        if not code:
            continue
        values_raw = m.group(2).split()
        for period, val_str in zip(col_periods, values_raw):
            if period is None:
                continue
            val = _clean_num(val_str)
            if val is not None:
                results[period][code] = val

    for period, vals in results.items():
        print(f"[mapper] keyfigures ({report_kind} {year}): period={period}, matched={len(vals)} series")
    return results


# ── Source 2b: Allocation by asset class, country and currency ─────────────

def _find_allocation_page(pdf) -> int | None:
    for i, page in enumerate(pdf.pages):
        text = page.extract_text() or ""
        if "allocation by asset class" in text.lower() and "country and currency" in text.lower():
            return i
    return None


def map_allocation(pdf_path: str, period: str) -> dict:
    """
    Parse the 'Allocation by asset class, country and currency' table for the
    CURRENT (leftmost/most-recent) period column only. Returns {code: value}.
    """
    with pdfplumber.open(pdf_path) as pdf:
        page_idx = _find_allocation_page(pdf)
        if page_idx is None:
            print(f"[mapper] allocation: table not found in {pdf_path}")
            return {}
        words = pdf.pages[page_idx].extract_words()

    # Locate the table's top boundary via its caption, and column x-anchors
    # via the header row's date tokens (never hardcode a table number).
    caption_top = next((w["top"] for w in words if w["text"] == "Table"
                         and any(x["text"] == "class," for x in words if abs(x["top"] - w["top"]) < 1)), None)
    if caption_top is None:
        caption_top = next((w["top"] for w in words if w["text"].lower() == "table"), 0)

    # Cluster words into rows by 'top' with a tolerance band — pdfplumber can
    # report sub-pixel top drift (~0.5-1pt) between words on the same visual
    # line, so exact/rounded equality silently drops the misaligned word.
    body_words = sorted((w for w in words if w["top"] > caption_top), key=lambda w: w["top"])
    row_groups: list[list] = []
    for w in body_words:
        if row_groups and abs(w["top"] - row_groups[-1][0]["top"]) < 3:
            row_groups[-1].append(w)
        else:
            row_groups.append([w])

    out: dict = {}
    current_asset_class = None
    current_subsection = None

    for row_words in row_groups:
        row_words = sorted(row_words, key=lambda w: w["x0"])
        prefix_tokens = [w["text"] for w in row_words if w["x0"] < 110]
        labelA_tokens = [w["text"] for w in row_words if 110 <= w["x0"] < 190]
        valueA_tokens = [w["text"] for w in row_words if 190 <= w["x0"] < 240]
        valueC_tokens = [w["text"] for w in row_words if 370 <= w["x0"] < 420]

        prefix_text = " ".join(prefix_tokens).strip()
        prefix_low = prefix_text.lower()

        if prefix_low in _TOTAL_ROW_SYNONYMS:
            asset_class = _TOTAL_ROW_SYNONYMS[prefix_low]
            code = _ALLOC_LOOKUP.get((asset_class, "Total"))
            val = _clean_num(" ".join(valueC_tokens)) if valueC_tokens else None
            if code and val is not None:
                out[code] = val
            current_subsection = None
            continue

        if prefix_low == "total unlisted infrastructure":
            code = _ALLOC_LOOKUP.get(("Unlisted real estate", "Total unlisted infrastructure"))
            val = _clean_num(" ".join(valueC_tokens)) if valueC_tokens else None
            if code and val is not None:
                out[code] = val
            continue

        if prefix_low.startswith("market value investment"):
            continue  # redundant with MARKVALFUND from Part 1/3 — skip

        if prefix_low in _ASSETCLASS_SYNONYMS:
            current_asset_class = _ASSETCLASS_SYNONYMS[prefix_low]
            current_subsection = None

        if not labelA_tokens or not valueA_tokens or current_asset_class is None:
            continue

        label = _strip_footnote(" ".join(labelA_tokens))
        label = _LABEL_SYNONYMS.get(label, label)
        val = _clean_num(" ".join(valueA_tokens))
        if val is None:
            continue

        if label in ("Developed", "Emerging"):
            current_subsection = label
            code = _ALLOC_LOOKUP.get((current_asset_class, label))
        elif current_asset_class == "Unlisted real estate":
            code = _ALLOC_LOOKUP.get((current_asset_class, label))
        elif current_subsection:
            code = _ALLOC_LOOKUP.get((current_asset_class, current_subsection, label))
        else:
            code = None

        if code:
            out[code] = val
        else:
            print(f"[mapper] allocation: no code for ({current_asset_class}, {current_subsection}, {label!r}) — skipped")

    print(f"[mapper] allocation ({period}): matched={len(out)} series")
    return out


# ── Source 3: Key figures 1Q/3Q prose page ──────────────────────────────────

def map_q1q3(text_path: str, quarter: int, year: int) -> tuple[str, dict]:
    period = f"{year}-Q{quarter}"
    with open(text_path, encoding="utf-8") as f:
        text = f.read()

    out: dict = {}

    m = re.search(r"market value of the investment portfolio was ([\d,.]+) billion", text, re.IGNORECASE)
    if m:
        out["NBMVA.MARKVALFUND.Q"] = _clean_num(m.group(1))

    m = re.search(r"(?:fund had a value of|fund'?s? value was) ([\d,.]+) billion", text, re.IGNORECASE)
    if m:
        out["NBMVA.MARKVALOWNCAP.Q"] = _clean_num(m.group(1))

    m = re.search(
        r"equity investments had a market value of ([\d,.]+) billion kroner,\s*"
        r"fixed-income investments ([\d,.]+) billion kroner,\s*"
        r"unlisted real estate investments ([\d,.]+) billion kroner\s*"
        r"and renewable energy infrastructure ([\d,.]+) billion kroner",
        text, re.IGNORECASE,
    )
    if m:
        out["NBMVA.MARKVALEQINV.Q"] = _clean_num(m.group(1))
        out["NBMVA.MARKVALFIXININV.Q"] = _clean_num(m.group(2))
        out["NBMVA.MARKVALUNREALINV.Q"] = _clean_num(m.group(3))
        out["NBMVA.MARKVALUNINFINV.Q"] = _clean_num(m.group(4))

    m = re.search(
        r"Equities made up ([\d.]+) percent of the fund,\s*fixed income ([\d.]+) percent,\s*"
        r"unlisted real estate ([\d.]+) percent\s*and renewable energy infrastructure ([\d.]+) percent",
        text, re.IGNORECASE,
    )
    if m:
        code_eq = _ALLOC_LOOKUP.get(("Equities", "Total"))
        code_fi = _ALLOC_LOOKUP.get(("Fixed income", "Total"))
        code_re = _ALLOC_LOOKUP.get(("Unlisted real estate", "Total"))
        code_infra = _ALLOC_LOOKUP.get(("Unlisted real estate", "Total unlisted infrastructure"))
        if code_eq:
            out[code_eq] = _clean_num(m.group(1))
        if code_fi:
            out[code_fi] = _clean_num(m.group(2))
        if code_re:
            out[code_re] = _clean_num(m.group(3))
        if code_infra:
            out[code_infra] = _clean_num(m.group(4))

    out = {k: v for k, v in out.items() if v is not None}
    print(f"[mapper] q1q3 ({period}): matched={len(out)} series")
    return period, out


# ── Output row assembly ──────────────────────────────────────────────────────

def _row_from_dict(period: str, data: dict) -> list:
    codes = COLUMN_HEADERS["codes"]
    row = [period] + [None] * (len(codes) - 1)
    for i, code in enumerate(codes[1:], start=1):
        val = data.get(code)
        if val is not None:
            row[i] = float(val)
    return row


def map_to_output(data_paths: dict, existing_path: str | None = None) -> pd.DataFrame:
    """
    Parse all downloaded sources and merge into existing history.

    data_paths: dict returned by scraper.fetch_data()
    existing_path: path to existing DATA xlsx (rows 0/1 = headers, row 2+ = data)

    Precedence per (period, code) when sources overlap: 1Q/3Q page, then report
    PDFs, then the live page (applied last so it wins ties).
    """
    existing_rows: dict[str, list] = {}
    if existing_path and os.path.exists(existing_path):
        ex = pd.read_excel(existing_path, header=None)
        for _, r in ex.iloc[2:].iterrows():
            period = str(r.iloc[0]) if pd.notna(r.iloc[0]) else None
            if period:
                existing_rows[period] = list(r)
        print(f"[mapper] Loaded {len(existing_rows)} existing rows from {existing_path}")

    period_data: dict[str, dict] = {}

    def _merge_into(period: str, data: dict) -> None:
        if not period or not data:
            return
        period_data.setdefault(period, {}).update(data)

    q1q3 = data_paths.get("q1q3") or {}
    if q1q3.get("path"):
        period, data = map_q1q3(q1q3["path"], q1q3["quarter"], q1q3["year"])
        _merge_into(period, data)

    reports = data_paths.get("reports") or {}
    annual = reports.get("annual")
    if annual and annual.get("path"):
        keyfig = map_keyfigures(annual["path"], "annual", annual["year"])
        for period, data in keyfig.items():
            _merge_into(period, data)
        alloc_period = f"{annual['year']}-Q4"
        _merge_into(alloc_period, map_allocation(annual["path"], alloc_period))

    half_year = reports.get("half_year")
    if half_year and half_year.get("path"):
        keyfig = map_keyfigures(half_year["path"], "half_year", half_year["year"])
        for period, data in keyfig.items():
            _merge_into(period, data)
        alloc_period = f"{half_year['year']}-Q2"
        _merge_into(alloc_period, map_allocation(half_year["path"], alloc_period))

    live = data_paths.get("live") or {}
    if live.get("path"):
        period, data = map_live(live["path"])
        _merge_into(period, data)

    for period, data in period_data.items():
        new_row = _row_from_dict(period, data)
        if period in existing_rows:
            merged = list(existing_rows[period])
            for i, val in enumerate(new_row):
                if val is not None:
                    merged[i] = val
            existing_rows[period] = merged
        else:
            existing_rows[period] = new_row

    sorted_rows = [existing_rows[p] for p in sorted(existing_rows)]
    all_rows = [COLUMN_HEADERS["codes"], COLUMN_HEADERS["descriptions"]] + sorted_rows
    return pd.DataFrame(all_rows)


SOURCE_URL = "https://www.nbim.no/en/investments/all-investments/"


def build_metadata_rows(next_release_date: str = "") -> list[dict]:
    """Return metadata dicts for each series — used by main.py for META xlsx."""
    codes = COLUMN_HEADERS["codes"][1:]
    descs = COLUMN_HEADERS["descriptions"][1:]
    rows = []
    for code, desc in zip(codes, descs):
        unit = "NOK" if code == "NBMVA.TOTALMARKVAL.Q" else ("billion NOK" if desc.startswith("Market value") else "%")
        rows.append({
            "CODE":              code,
            "DESCRIPTION":       desc,
            "FREQUENCY":         "Quarterly",
            "UNIT":              unit,
            "SOURCE_NAME":       "Norges Bank Investment Management (NBIM)",
            "SOURCE_URL":        SOURCE_URL,
            "DATASET":           "NBMVA",
            "NEXT_RELEASE_DATE": next_release_date,
        })
    return rows


def next_release_date(latest_period: str) -> str:
    """
    Per the runbook SLA: "Check for a new report daily one month after the
    end of quarter. For example, for 1st quarter - start checking from the
    1st April, for 2d quarter - from the 1st July, etc." i.e. checks begin on
    the 1st of the calendar month right after the quarter following the
    latest captured period.
    e.g. latest captured period "2026-Q1" -> next quarter is Q2 (ends June)
    -> checks start 2026-07-01.
    """
    year, q = latest_period.split("-Q")
    year, q = int(year), int(q)
    q += 1
    if q > 4:
        q, year = 1, year + 1
    quarter_end_month = {1: 3, 2: 6, 3: 9, 4: 12}[q]
    check_month, check_year = quarter_end_month + 1, year
    if check_month > 12:
        check_month, check_year = 1, check_year + 1
    return f"{check_year:04d}-{check_month:02d}-01T00:00:00"
