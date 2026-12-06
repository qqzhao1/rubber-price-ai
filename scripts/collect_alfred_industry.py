"""Archive historical US industrial series from the public ALFRED vintage download."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import re
from time import sleep
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import urlopen

import pandas as pd


SERIES = {
    "IPG32621S": "us_tire_ip",
    "IPG3361T3S": "us_motor_parts_ip",
    "IPG32622A9S": "us_other_rubber_ip",
    "IPMAN": "us_manufacturing_ip",
}
ALFRED = "https://alfred.stlouisfed.org"
VINTAGE_LIST = ALFRED + "/series/downloaddata?seid="
GRAPH = ALFRED + "/graph/alfredgraph.csv?"
OPTIONS = re.compile(r'<option value="(\d{4}-\d{2}-\d{2})">\1</option>')


def request(url):
    for attempt in range(3):
        try:
            with urlopen(url, timeout=12) as response:
                if response.status != 200:
                    raise ValueError(f"HTTP {response.status} for {url}")
                return response.read()
        except (URLError, TimeoutError) as error:
            if isinstance(error, HTTPError) and error.code not in (429, 500, 502, 503, 504) or attempt == 2:
                raise
            sleep(1 + attempt)


def graph_url(dates):
    return GRAPH + urlencode({"id": ",".join(code for _ in dates for code in SERIES),
                              "vintage_date": ",".join(day for day in dates for _ in SERIES)})


def digest(data):
    return sha256(data).hexdigest()


def parse_snapshot(data, day, start, url, ingested):
    frame = pd.read_csv(BytesIO(data), parse_dates=["observation_date"])
    names = {f"{code}_{day.replace('-', '')}": series for code, series in SERIES.items()}
    if set(names) - set(frame) or frame["observation_date"].duplicated().any():
        raise ValueError(f"Snapshot schema/vintage mismatch at {day}")
    date = pd.Timestamp(day)
    observations = frame["observation_date"] + pd.offsets.MonthEnd(0)
    data = frame.loc[observations.between(start, date, inclusive="left"), list(names)].rename(columns=names)
    data = data.assign(observation_time=observations).melt(id_vars="observation_time", var_name="series_id")
    data["value"] = pd.to_numeric(data["value"], errors="coerce")
    data = data.dropna(subset=["value"]).loc[lambda f: f["value"].gt(0)]
    if data["series_id"].nunique() != len(SERIES):
        raise ValueError(f"Missing archived observations at {day}")
    # ALFRED dates report a real vintage without intra-day precision. On the following
    # Beijing day the value is conservative even for a US afternoon availability.
    known = (date.tz_localize("America/New_York") + pd.DateOffset(days=1)).tz_convert("UTC")
    return data.assign(published_at=day, available_at=known.isoformat(), ingested_at=ingested, source=url,
                       revision_id="alfred-" + day, unit="seasonally adjusted index, vintage-specific base",
                       quality_flag="verified_vintage")


def collect(start, through, output):
    output.mkdir(parents=True, exist_ok=False)
    raw = output / "raw"
    raw.mkdir()
    dates = set()
    checks = []
    for code in SERIES:
        url = VINTAGE_LIST + code
        evidence = request(url)
        (raw / f"{code}_vintages.html").write_bytes(evidence)
        found = set(OPTIONS.findall(evidence.decode("utf-8")))
        if not found:
            raise ValueError(f"No archived vintage dates found in {url}")
        checks.append({"series": code, "source": url, "vintage_count": len(found),
                       "first": min(found), "last": max(found), "sha256": digest(evidence)})
        dates.update(d for d in found if start <= d <= through)
    dates = sorted(dates)
    if not dates:
        raise ValueError(f"No archived dates from {start} through {through}")
    # Separate requests keep the public chart endpoint's series limit below ten.
    batches = [dates[i:i + 2] for i in range(0, len(dates), 2)]
    market_start = pd.Timestamp(start) - pd.DateOffset(years=2)
    snapshots = []
    manifest = []
    with ThreadPoolExecutor(max_workers=3) as pool:
        for days, payload in zip(batches, pool.map(request, map(graph_url, batches))):
            stamp = datetime.now(timezone.utc).isoformat()
            url = graph_url(days)
            file = raw / f"vintages_{days[0]}.csv"
            file.write_bytes(payload)
            manifest.append({"dates": days, "source": url, "file": file.name,
                             "ingested_at": stamp, "sha256": digest(payload)})
            for day in days:
                snapshots.append(parse_snapshot(payload, day, market_start, url, stamp))
    observations = pd.concat(snapshots, ignore_index=True).sort_values(["series_id", "observation_time", "published_at"])
    # Save revisions, including genuinely revised prior months, alongside first appearance.
    last = observations.groupby(["series_id", "observation_time"])["value"].shift()
    changes = observations.loc[observations["value"].ne(last)]
    changes.to_csv(output / "observations.csv", index=False)
    observed_start = changes.loc[changes["published_at"].ge(start)]
    summary = observed_start.groupby("series_id").agg(
        stored_releases=("value", "size"), distinct_months=("observation_time", "nunique"),
        first_observation=("observation_time", "min"), last_observation=("observation_time", "max"),
        first_vintage=("published_at", "min"), last_changed_vintage=("published_at", "max"))
    summary.to_csv(output / "coverage.csv")
    (output / "manifest.json").write_text(json.dumps({"vintage_date_sources": checks, "snapshots": manifest,
        "date_precision": "ALFRED archival vintage, local date; not asserted as issuer's exact first timestamp",
        "scope": "US sector proxy; cannot be generalized to global or China output", "vintages": len(dates)},
        ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"{len(dates)} verified archival dates, {len(changes)} new/revised observations")
    print(summary.to_string())


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--start", default="2019-01-01")
    parser.add_argument("--through", required=True, help="Last archival vintage date to request")
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    collect(args.start, args.through, args.out)
