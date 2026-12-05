"""Expose exchange publication times for recorded daily supplements."""

import argparse
import json
from pathlib import Path

import pandas as pd


def source_dates(document):
    records = source_dates(document["base"]) if "base" in document else {}
    for row in document.get("daily", ()):
        if row["product"] == "nr":
            stamp = pd.to_datetime(row["published_local"], format="%Y%m%d %H:%M:%S").tz_localize("Asia/Shanghai")
            records[stamp.date().isoformat()] = stamp.isoformat()
    return records


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    dates = source_dates(json.loads(args.manifest.read_bytes()))
    args.out.parent.mkdir(parents=True, exist_ok=True)
    pd.Series(dates, name="published_at").sort_index().to_csv(args.out, index_label="date")


if __name__ == "__main__":
    main()
