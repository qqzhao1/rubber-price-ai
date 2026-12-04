"""Extend an archived NR/RU tape with explicitly verified exchange sessions."""

import argparse
from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
import re

import pandas as pd
import requests


DAILY = {
    "nr": "https://www.ine.cn/data/tradedata/future/dailydata/kx{day}.dat",
    "ru": "https://www.shfe.com.cn/data/tradedata/future/dailydata/kx{day}.dat",
}


def daily_rows(document, day, product):
    if document["report_date"] != day or not document["update_date"].startswith(day):
        raise ValueError(f"Wrong session or publication date for {product} {day}")
    rows = []
    for row in document["o_curinstrument"]:
        month = row["DELIVERYMONTH"].strip()
        if row["PRODUCTID"].strip() != f"{product}_f" or not re.fullmatch(r"\d{4}", month):
            continue
        price = pd.to_numeric(row["SETTLEMENTPRICE"], errors="coerce")
        if pd.notna(price) and price > 0:
            rows.append((pd.Timestamp(day), product, product + month, price,
                         float(row["VOLUME"]), float(row["OPENINTEREST"])))
    if not rows:
        raise ValueError(f"No {product} settlement rows for {day}")
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", type=Path, default=Path("data/clean/exchange_contracts.csv"))
    parser.add_argument("--sessions", type=pd.Timestamp, nargs="+", required=True)
    parser.add_argument("--cache", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    base_bytes = args.base.read_bytes()
    base_sources = json.loads(args.base.with_suffix(".sources.json").read_bytes())
    tape = pd.read_csv(args.base, parse_dates=["date"])
    if (args.out.resolve() == args.base.resolve() or len(set(args.sessions)) != len(args.sessions)
            or min(args.sessions) <= tape["date"].max()):
        parser.error("Declare distinct new exchange sessions and a separate output tape")
    rows, daily_sources = [], []
    args.cache.mkdir(parents=True, exist_ok=True)
    for date in sorted(args.sessions):
        day = date.strftime("%Y%m%d")
        for product, template in DAILY.items():
            url = template.format(day=day)
            path = args.cache / f"{product}_{day}.json"
            if path.exists():
                payload = path.read_bytes()
            else:
                response = requests.get(url, timeout=(10, 25))
                response.raise_for_status()
                payload = response.content
            document = json.loads(payload)
            entries = daily_rows(document, day, product)
            if not path.exists():
                path.write_bytes(payload)
            rows.extend(entries)
            daily_sources.append({"url": url, "product": product, "session": day, "rows": len(entries),
                                  "published_local": document["update_date"],
                                  "sha256": sha256(payload).hexdigest()})
    tape = pd.concat([tape, pd.DataFrame(rows, columns=tape.columns)], ignore_index=True)
    if tape.duplicated(["date", "contract"]).any() or tape[["volume", "open_interest"]].lt(0).any().any():
        raise ValueError("Invalid daily contract records")
    args.out.parent.mkdir(parents=True, exist_ok=True)
    tape.sort_values(["date", "contract"]).to_csv(args.out, index=False)
    manifest = {"base_sha256": sha256(base_bytes).hexdigest(), "base": base_sources,
                "daily": daily_sources, "rows": len(tape),
                "generated_at_utc": datetime.now(timezone.utc).isoformat()}
    args.out.with_suffix(".sources.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    print(f"{len(rows)} new observations, {len(tape)} total, through {tape.date.max().date()}")


if __name__ == "__main__":
    main()
