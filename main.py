"""
NBMVA — Main Pipeline
Outputs: output/NBMVA_DATA_YYYYMMDD.xlsx
         output/NBMVA_META_YYYYMMDD.xlsx
         output/NBMVA_YYYYMMDD.ZIP
Usage  : python main.py
"""

import os
import zipfile
from datetime import date

import openpyxl
import pandas as pd

import scraper
import mapper

OUTPUT_DIR = "output"
DOWNLOADS_DIR = "downloads"
OUTPUT_PREFIX = "NBMVA"


def _datestamp() -> str:
    return date.today().strftime("%Y%m%d")


def _apply_number_format(filepath: str) -> None:
    wb = openpyxl.load_workbook(filepath)
    ws = wb.active
    for row in ws.iter_rows(min_row=3, min_col=2):
        for cell in row:
            if isinstance(cell.value, (int, float)):
                cell.number_format = "#,##0.##"
    wb.save(filepath)


def _save_data(df: pd.DataFrame, datestamp: str) -> str:
    filename = f"{OUTPUT_PREFIX}_DATA_{datestamp}.xlsx"
    filepath = os.path.join(OUTPUT_DIR, filename)
    df.to_excel(filepath, index=False, header=False, engine="openpyxl")
    _apply_number_format(filepath)
    print(f"[main] DATA saved: {filepath}")
    return filepath


def _save_metadata(datestamp: str, latest_period: str) -> str:
    filename = f"{OUTPUT_PREFIX}_META_{datestamp}.xlsx"
    filepath = os.path.join(OUTPUT_DIR, filename)
    next_release = mapper.next_release_date(latest_period)
    meta_rows = mapper.build_metadata_rows(next_release)
    pd.DataFrame(meta_rows).to_excel(filepath, index=False)
    print(f"[main] META saved: {filepath} (NEXT_RELEASE_DATE={next_release})")
    return filepath


def _latest_populated_period(df: pd.DataFrame) -> str:
    """Latest period (row) that has at least one non-null series value."""
    data = df.iloc[2:]
    has_value = data.iloc[:, 1:].notna().any(axis=1)
    populated = data[has_value]
    return populated.iloc[-1, 0] if len(populated) else data.iloc[-1, 0]


def _create_zip(data_path: str, meta_path: str, datestamp: str) -> str:
    zip_name = f"{OUTPUT_PREFIX}_{datestamp}.ZIP"
    zip_path = os.path.join(OUTPUT_DIR, zip_name)
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.write(data_path, arcname=os.path.basename(data_path))
        zf.write(meta_path, arcname=os.path.basename(meta_path))
    print(f"[main] ZIP created: {zip_path}")
    return zip_path


def _find_existing_data() -> str | None:
    if not os.path.isdir(OUTPUT_DIR):
        return None
    files = sorted(
        f for f in os.listdir(OUTPUT_DIR)
        if f.startswith(f"{OUTPUT_PREFIX}_DATA_") and f.endswith(".xlsx")
    )
    return os.path.join(OUTPUT_DIR, files[-1]) if files else None


def scrape() -> None:
    """Full pipeline: fetch -> parse -> merge -> save DATA + META + ZIP."""
    os.makedirs(OUTPUT_DIR, exist_ok=True)
    os.makedirs(DOWNLOADS_DIR, exist_ok=True)

    datestamp = _datestamp()

    print("[main] Step 1: Fetching data from all NBMVA sources...")
    data_paths = scraper.fetch_data(downloads_dir=DOWNLOADS_DIR)

    existing = _find_existing_data()
    if existing:
        print(f"[main] Merging with existing data: {existing}")

    print("[main] Step 2: Parsing and mapping to output format...")
    out_df = mapper.map_to_output(data_paths, existing_path=existing)
    print(f"[main] Output shape: {out_df.shape}  "
          f"(2 header rows + {out_df.shape[0] - 2} data rows)")

    print("[main] Step 3: Saving files...")
    data_path = _save_data(out_df, datestamp)
    latest_period = _latest_populated_period(out_df)
    meta_path = _save_metadata(datestamp, latest_period)
    _create_zip(data_path, meta_path, datestamp)

    print("[main] Done.")


def main() -> None:
    scrape()


if __name__ == "__main__":
    main()
