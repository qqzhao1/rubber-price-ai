"""Snapshot official benchmark and driver feeds, with auditable source metadata."""

import argparse
from datetime import datetime, timezone
from hashlib import sha256
import io
import json
from pathlib import Path

import pandas as pd
import requests
from requests.adapters import HTTPAdapter
from urllib3.util import Retry


ECB = "https://data-api.ecb.europa.eu/service/data/EXR/D.CNY+USD.EUR.SP00.A"
EIA = "https://www.eia.gov/dnav/pet/hist_xls/RWTCd.xls"
WORLD_BANK = "https://thedocs.worldbank.org/en/doc/74e8be41ceb20fa0da750cda2f6b9e4e-0050012026/related/CMO-Historical-Data-Monthly.xlsx"
WEATHER = "https://power.larc.nasa.gov/api/temporal/daily/point"


def ecb_cross(payload):
    quotes = pd.read_csv(io.BytesIO(payload), usecols=["TIME_PERIOD", "CURRENCY", "OBS_VALUE"],
                         parse_dates=["TIME_PERIOD"])
    wide = quotes.pivot(index="TIME_PERIOD", columns="CURRENCY", values="OBS_VALUE")
    fx = (wide["CNY"] / wide["USD"].where(wide["USD"] > 0)).rename("value").reset_index()
    fx = fx.rename(columns={"TIME_PERIOD": "observation_date"})
    # The regular publication is after the Chinese futures settlement cutoff.
    fx["available_date"] = fx["observation_date"] + pd.Timedelta(days=1)
    return fx


def wti(payload):
    table = pd.read_excel(io.BytesIO(payload), sheet_name="Data 1", header=2, engine="calamine")
    table.columns = ["observation_date", "value"]
    return table


def world_bank(payload):
    table = pd.read_excel(io.BytesIO(payload), sheet_name="Monthly Prices", header=None, engine="calamine")
    header = table.iloc[4].astype(str).str.strip()
    rows = table.iloc[:, 0].astype(str).str.fullmatch(r"\d{4}M\d{2}")
    dates = pd.to_datetime(table.loc[rows, 0], format="%YM%m")
    result = {}
    for name in ("TSR20", "RSS3"):
        column, = header.index[header.str.contains(name, case=False, regex=False)]
        result[name.lower()] = pd.DataFrame({"observation_date": dates, "value": table.loc[rows, column]})
    return result


def power(payload):
    document = json.loads(payload)
    result = {}
    for key, values in document["properties"]["parameter"].items():
        table = pd.Series(values, name="value").rename_axis("observation_date").reset_index()
        table["observation_date"] = pd.to_datetime(table["observation_date"], format="%Y%m%d")
        table["value"] = table["value"].replace(document["header"]["fill_value"], float("nan"))
        result[key.lower()] = table
    return result


def fetch(cache, filename, url, params=None):
    path = cache / filename
    if path.exists():
        snapshot = json.loads(path.with_suffix(".source.json").read_bytes())
        if snapshot["requested_url"] != requests.Request("GET", url, params=params).prepare().url:
            raise ValueError("Snapshot parameters differ. Use a new cache directory.")
        payload = path.read_bytes()
        if snapshot["sha256"] != sha256(payload).hexdigest():
            raise ValueError(f"Raw snapshot checksum mismatch: {path}")
        return payload, snapshot
    with requests.Session() as session:
        session.mount("https://", HTTPAdapter(max_retries=Retry(2, backoff_factor=0.5,
                                                               status_forcelist=(429, 500, 502, 503, 504))))
        response = session.get(url, params=params, timeout=(10, 20))
    response.raise_for_status()
    meta = {"requested_url": requests.Request("GET", url, params=params).prepare().url,
            "url": response.url, "http_status": response.status_code,
            "retrieved_at_utc": datetime.now(timezone.utc).isoformat(),
            "sha256": sha256(response.content).hexdigest()}
    return response.content, meta


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--through", required=True, type=pd.Timestamp)
    parser.add_argument("--cache", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--only", nargs="+", choices=("ecb", "eia", "pink", "power"),
                        default=["ecb", "eia", "pink", "power"])
    args = parser.parse_args()
    through = args.through.date().isoformat()
    args.cache.mkdir(parents=True, exist_ok=True)
    args.out.mkdir(parents=True, exist_ok=True)
    feeds = {
        "ecb": ("ecb.csv", ECB, {"startPeriod": "2019-12-01", "endPeriod": through, "format": "csvdata"},
                lambda raw: {"usd_cny": ecb_cross(raw)}),
        "eia": ("wti.xls", EIA, None, lambda raw: {"wti": wti(raw)}),
        "pink": ("pink.xlsx", WORLD_BANK, None, world_bank),
        "power": ("power.json", WEATHER, {"parameters": "PRECTOTCORR,T2M", "community": "AG",
                  "longitude": 100.47, "latitude": 7.01, "start": "20200101",
                  "end": args.through.strftime("%Y%m%d"), "format": "JSON"}, power),
    }
    failures = {}
    for source in args.only:
        try:
            filename, url, params, parse = feeds[source]
            payload, meta = fetch(args.cache, filename, url, params)
            for name, frame in parse(payload).items():
                frame["value"] = pd.to_numeric(frame["value"], errors="coerce")
                frame = frame.loc[frame["observation_date"].le(args.through)].sort_values("observation_date")
                if frame.empty or frame["observation_date"].duplicated().any() or frame["value"].notna().sum() == 0:
                    raise ValueError(f"Invalid or empty series: {name}")
                frame.to_csv(args.out / f"{name}.csv", index=False)
                series = dict(meta, rows=len(frame), missing=int(frame["value"].isna().sum()),
                              first=frame["observation_date"].min().date().isoformat(),
                              last=frame["observation_date"].max().date().isoformat())
                (args.out / f"{name}.source.json").write_text(json.dumps(series, indent=2), encoding="utf-8")
                print(name, series["rows"], series["missing"], series["first"], series["last"], flush=True)
            raw_path = args.cache / filename
            if not raw_path.exists():
                raw_path.write_bytes(payload)
                raw_path.with_suffix(".source.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
        except (requests.RequestException, ValueError) as error:
            failures[source] = str(error)
            print(f"{source}: {error}", flush=True)
    (args.out / "collection_status.json").write_text(json.dumps(
        {"sources_requested": args.only, "failures": failures}, indent=2), encoding="utf-8")
    if failures:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
