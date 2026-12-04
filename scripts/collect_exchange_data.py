"""Build a local NR/RU contract tape from official exchange archives."""

import argparse
from datetime import datetime, timezone
from hashlib import file_digest
import io
import json
from pathlib import Path
import re
import tempfile
from urllib.parse import urljoin, urlsplit
from zipfile import ZipFile

import pandas as pd
from python_calamine import CalamineWorkbook
import requests


DISPLAYS = {
    "shfe": "https://www.shfe.com.cn/reports/tradedata/datadownload/download.json",
    "ine": "https://www.ine.cn/reports/tradedata/datadownload/download.json",
}
CONTRACT = re.compile(r"(nr|ru)\d{4}")
FIELDS = ("contract", "date", "settle", "volume", "oi")
HEADER_ALIASES = {
    "合约": "contract", "日期": "date", "交易日期": "date",
    "结算价": "settle", "成交量": "volume", "持仓量": "oi",
}


def archives(manifest_url, cache):
    cache.mkdir(parents=True, exist_ok=True)
    manifest = cache / "download.json"
    if not manifest.exists():
        response = requests.get(manifest_url, timeout=30)
        response.raise_for_status()
        json.loads(response.content)["data"]
        manifest.write_bytes(response.content)
    payload = json.loads(manifest.read_bytes())["data"]
    return {
        int(item["year"]): urljoin(manifest_url, item["url"])
        for group in ("latestData", "historicalData")
        for item in payload[group]
        if item["type"] == "1"
    }


def download_archive(url, path):
    if path.exists():
        return
    if urlsplit(url).hostname not in {"www.shfe.com.cn", "www.ine.cn"}:
        raise ValueError(f"Unexpected archive source: {url}")
    with tempfile.TemporaryDirectory(dir=path.parent) as directory:
        temporary = Path(directory) / path.name
        with requests.get(url, stream=True, timeout=(15, 90)) as response:
            response.raise_for_status()
            with temporary.open("wb") as handle:
                for chunk in response.iter_content(chunk_size=256 * 1024):
                    handle.write(chunk)
        with ZipFile(temporary) as archive:
            if not archive.namelist():
                raise ValueError(f"Empty exchange archive: {url}")
        temporary.replace(path)


def contract_rows(rows, products):
    """Old workbooks print the contract once per block."""
    rows = iter(rows)
    for row in rows:
        header = [str(cell).strip().lower() for cell in row]
        header = [HEADER_ALIASES.get(cell, cell) for cell in header]
        if set(FIELDS).issubset(header):
            indices = [header.index(field) for field in FIELDS]
            break
    else:
        raise ValueError("Missing exchange workbook header")
    contract = ""
    for row in rows:
        if len(row) <= max(indices):
            continue
        name, date, settle, volume, oi = (row[i] for i in indices)
        if str(name).strip():
            contract = str(name).strip().lower()
        if not CONTRACT.fullmatch(contract) or contract[:2] not in products:
            continue
        date = str(date).strip().removesuffix(".0")
        if not re.fullmatch(r"\d{8}", date):
            continue
        if settle in ("", "-", "--", None) or float(settle) <= 0:
            continue
        yield date, contract[:2], contract, float(settle), float(volume), float(oi)


def extract(path, products):
    with ZipFile(path, metadata_encoding="gbk") as archive:
        names = [name for name in archive.namelist() if name.lower().endswith((".xls", ".xlsx"))]
        if not names:
            raise ValueError(f"No workbooks in {path}")
        for name in names:
            workbook = CalamineWorkbook.from_filelike(io.BytesIO(archive.read(name)))
            try:
                for index in range(len(workbook.sheet_names)):
                    try:
                        yield from contract_rows(workbook.get_sheet_by_index(index).iter_rows(), products)
                    except ValueError as error:
                        raise ValueError(f"{path.name}: {name}: {error}") from error
            finally:
                workbook.close()


def collect(start_year, through, cache):
    if not 2020 <= start_year <= through.year:
        raise ValueError("NR archive collection requires 2020 <= start year <= cutoff year")
    available = {
        source: archives(url, cache / source)
        for source, url in DISPLAYS.items()
    }
    frames, lineage = [], []
    for year in range(start_year, through.year + 1):
        jobs = {"shfe": {"ru", "nr"}} if year >= 2024 else {"shfe": {"ru"}, "ine": {"nr"}}
        for source, products in jobs.items():
            url = available[source][year]
            path = cache / source / f"{year}.zip"
            download_archive(url, path)
            frame = pd.DataFrame.from_records(
                extract(path, products),
                columns=["date", "product", "contract", "settle", "volume", "open_interest"],
            )
            if set(frame["product"]) != products:
                raise ValueError(f"Missing product in {path}")
            frame["date"] = pd.to_datetime(frame["date"], format="%Y%m%d")
            if not frame["date"].dt.year.eq(year).all():
                raise ValueError(f"Unexpected trade year in {path}")
            with path.open("rb") as handle:
                checksum = file_digest(handle, "sha256").hexdigest()
            lineage.append({
                "source": source, "year": year, "products": sorted(products), "url": url,
                "sha256": checksum, "rows_before_date_filter": len(frame),
            })
            frames.append(frame)
            print(f"{source} {year}: {len(frame):,} contract rows", flush=True)
    tape = pd.concat(frames, ignore_index=True)
    tape = tape[tape["date"].le(through)].sort_values(["date", "contract"])
    if tape.duplicated(["date", "contract"]).any():
        raise ValueError("Duplicate (date, contract) in exchange data")
    if tape[["volume", "open_interest"]].lt(0).any().any():
        raise ValueError("Negative volume/open interest in exchange data")
    return tape, lineage


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--start-year", type=int, default=2020)
    parser.add_argument("--through", required=True, type=pd.Timestamp)
    parser.add_argument("--cache", type=Path, default=Path("data/raw"))
    parser.add_argument("--out", type=Path, default=Path("data/clean/exchange_contracts.csv"))
    args = parser.parse_args()
    tape, lineage = collect(args.start_year, args.through, args.cache)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    tape.to_csv(args.out, index=False)
    metadata = {
        "requested_through": str(args.through.date()),
        "actual_start": str(tape["date"].min().date()),
        "actual_end": str(tape["date"].max().date()),
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "rows": len(tape), "archives": lineage,
    }
    args.out.with_suffix(".sources.json").write_text(
        json.dumps(metadata, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(f"{args.out}: {len(tape):,} contract rows")


if __name__ == "__main__":
    main()
