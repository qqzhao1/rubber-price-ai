"""Collect versioned SHFE/INE stock reports and official ECB/EIA research snapshots."""

from argparse import ArgumentParser
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timezone
from hashlib import sha256
from html.parser import HTMLParser
import io
import json
from pathlib import Path
import re

import pandas as pd
import requests
from requests.adapters import HTTPAdapter
from urllib3.util import Retry

from scripts.collect_factors import WORLD_BANK, world_bank, wti


SHFE = "https://www.shfe.com.cn/data/tradedata/future"
ECB = "https://data-api.ecb.europa.eu/service/data/EXR/D.CNY+THB+USD.EUR.SP00.A"
EIA = "https://www.eia.gov/dnav/pet/hist_xls"
PRODUCTS = {"天然橡胶": "ru", "20号胶": "nr"}
COLUMNS = [
    "observation_time", "published_at", "available_at", "ingested_at", "source", "series_id",
    "value", "unit", "currency", "revision_id", "quality_flag", "source_url",
    "source_updated_at", "provider_last_modified", "sensitivity_available_at",
]


class ReportTables(HTMLParser):
    """Collect cells, preserving horizontal column positions and final total rows."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.tables = []
        self.table = None
        self.row = None
        self.cell = None
        self.width = 1

    def handle_starttag(self, tag, attrs):
        if tag == "table":
            self.table = []
        elif tag == "tr" and self.table is not None:
            self.row = []
        elif tag in ("td", "th") and self.row is not None:
            self.cell = []
            self.width = int(dict(attrs).get("colspan", 1))

    def handle_endtag(self, tag):
        if tag in ("td", "th") and self.cell is not None:
            self.row.extend(["".join(self.cell).strip()] * self.width)
            self.cell = None
        elif tag == "tr" and self.row is not None:
            self.table.append(self.row)
            self.row = None
        elif tag == "table" and self.table is not None:
            self.tables.append(self.table)
            self.table = None

    def handle_data(self, data):
        if self.cell is not None:
            self.cell.append(data)


@dataclass(frozen=True)
class Job:
    date: pd.Timestamp
    kind: str
    product: str | None
    url: str
    fmt: str

    @property
    def id(self):
        return f"{self.kind}_{self.date.strftime('%Y%m%d')}_{self.product or 'all'}.{self.fmt}"


def parse_week_or_warrant_json(raw, day, weekly):
    report = json.loads(raw)
    if report.get("report_date") != day.strftime("%Y%m%d"):
        raise ValueError("unexpected date in exchange JSON")
    stamp = pd.to_datetime(report.get("update_date"), format="%Y%m%d %H:%M:%S", errors="coerce")
    if pd.notna(stamp) and stamp.normalize() != day:
        raise ValueError("update_date differs from trading date")
    records = {}
    for key in ("o_cursor", "o_cursorine"):
        for row in report.get(key, []):
            name = row["VARNAME"].split("$$", 1)[0].strip()
            product = PRODUCTS.get(name)
            if not product or str(row["ROWSTATUS"]) != "2" or str(row["WGHTUNIT"]) != "2":
                continue
            warehouse = str(row.get("WHTYPE", "1")) != "2"
            if warehouse and weekly:
                add_value(records, f"{product}_weekly_stock", row["SPOTWGHTS"])
            suffix = "_weekly_warrant" if weekly else "_daily_warrant"
            add_value(records, product + ("" if warehouse else "_factory") + suffix, row["WRTWGHTS"])
    return records, None if pd.isna(stamp) else stamp.tz_localize("Asia/Shanghai").isoformat()


def add_value(records, series, raw):
    # Report placeholders are missing observations. Zero is a valid warehouse quantity.
    value = str(raw).strip().replace(",", "")
    if not value.isdecimal() or series in records:
        raise ValueError(f"invalid or duplicate quantity for {series}: {value!r}")
    records[series] = int(value)


def parse_week_or_warrant_html(raw, day, weekly):
    page = raw.decode("utf-8-sig")
    if not re.search(r"(?<![0-9])" + day.strftime("%Y-%m-%d") + r"(?![0-9])", page):
        raise ValueError("unexpected date in exchange HTML")
    parser = ReportTables()
    parser.feed(page)
    records = {}
    for table in parser.tables:
        name = next((row[0].translate(str.maketrans("（）", "()"))
                     for row in table if row and row[-1].replace(" ", "") == "单位：吨"), None)
        product = PRODUCTS.get(name.split("(", 1)[0]) if name else None
        if product is None:
            continue
        warehouse = not name.endswith("(厂库)")
        totals = [row for row in table if row and row[0] == "总计"]
        if len(totals) == 1:
            row = totals[0]
        elif not totals:
            if warehouse:
                raise ValueError(f"missing warehouse total for {name}")
            # Some factory sheets report one factory and omit the total. Sum only their data rows.
            rows = [row for row in table if len(row) >= 4 and row[0] not in ("地区", "区域")
                    and row[0] != name and not row[-1].startswith("单位")]
            position = -5 if weekly else -2
            values = {}
            for index, row in enumerate(rows):
                add_value(values, str(index), row[position])
            suffix = "_weekly_warrant" if weekly else "_daily_warrant"
            if not values:
                raise ValueError(f"no factory values for {name}")
            add_value(records, f"{product}_factory{suffix}", sum(values.values()))
            continue
        else:
            raise ValueError(f"multiple totals for {name}")
        if warehouse and weekly:
            add_value(records, f"{product}_weekly_stock", row[-7])
        suffix = "_weekly_warrant" if weekly else "_daily_warrant"
        position = (-6 if warehouse else -5) if weekly else -2
        add_value(records, product + ("" if warehouse else "_factory") + suffix, row[position])
    return records, None


def exchange_jobs(dates, daily_start):
    transition = pd.Timestamp("2025-11-18")
    weeks = pd.Series(dates, index=dates).resample("W-FRI").last().dropna()
    for day in weeks:
        stamp = day.strftime("%Y%m%d")
        if day < transition:
            yield Job(day, "weekly", None, f"{SHFE}/weeklydata/{stamp}weeklystock.dat", "json")
        else:
            yield Job(day, "weekly", None, f"{SHFE}/stockdata/weeklystock_{stamp}/ZH/all.html", "html")
    for day in dates[dates >= daily_start]:
        stamp = day.strftime("%Y%m%d")
        if day < transition:
            yield Job(day, "daily", None, f"{SHFE}/dailydata/{stamp}dailystock.dat", "json")
        else:
            for product, market in (("ru", "shfe"), ("nr", "ine")):
                url = f"{SHFE}/stockdata/dailystock_{stamp}/ZH/{market}/{product}.html"
                yield Job(day, "daily", product, url, "html")


def fetch(cache, filename, url):
    path = cache / filename
    sidecar = cache / f"{filename}.meta.json"
    if path.exists() and sidecar.exists():
        meta = json.loads(sidecar.read_bytes())
        raw = path.read_bytes()
        if meta["requested_url"] != url or sha256(raw).hexdigest() != meta["sha256"]:
            raise ValueError(f"raw snapshot provenance mismatch: {filename}")
        return raw, meta

    retry = Retry(total=2, backoff_factor=.4, status_forcelist=(429, 500, 502, 503, 504))
    with requests.Session() as session:
        session.mount("https://", HTTPAdapter(max_retries=retry))
        response = session.get(url, timeout=(8, 16))
    response.raise_for_status()
    raw = response.content
    meta = {"requested_url": url, "source_url": response.url, "status_code": response.status_code,
            "ingested_at": datetime.now(timezone.utc).isoformat(), "sha256": sha256(raw).hexdigest(),
            "provider_last_modified": response.headers.get("Last-Modified")}
    path.write_bytes(raw)
    sidecar.write_text(json.dumps(meta, indent=2), encoding="utf-8")
    return raw, meta


def observation(day, series, value, unit, currency, publisher, meta, quality, lag, source_updated=None):
    local_date = pd.Timestamp(day).normalize()
    return {
        "observation_time": local_date.date().isoformat(), "published_at": None,
        "available_at": meta["ingested_at"], "ingested_at": meta["ingested_at"], "source": publisher,
        "series_id": series, "value": value, "unit": unit, "currency": currency,
        "revision_id": meta["sha256"], "quality_flag": quality, "source_url": meta["source_url"],
        "source_updated_at": source_updated, "provider_last_modified": meta.get("provider_last_modified"),
        "sensitivity_available_at": (local_date + lag).tz_localize("Asia/Shanghai").isoformat(),
    }


def retrieve_exchange(cache, job):
    raw, meta = fetch(cache, job.id, job.url)
    weekly = job.kind == "weekly"
    parser = parse_week_or_warrant_json if job.fmt == "json" else parse_week_or_warrant_html
    quantities, stamp = parser(raw, job.date, weekly)
    targets = (job.product,) if job.product else ("nr", "ru")
    expected = ({f"{product}_weekly_{name}" for product in targets for name in ("stock", "warrant")}
                if weekly else {f"{product}_daily_warrant" for product in targets})
    missing = sorted(expected - quantities.keys())
    publisher = "SHFE / INE public reports"
    quality = "source_update_known_first_release_unverified" if stamp else "post_close_schedule_first_release_unverified"
    rows = [observation(job.date, series, val, "metric ton", "", publisher, meta, quality,
                        pd.Timedelta(days=1), stamp) for series, val in quantities.items()]
    return rows, missing


def ecb_observations(raw, meta):
    csv = pd.read_csv(io.BytesIO(raw), usecols=["TIME_PERIOD", "CURRENCY", "OBS_VALUE"])
    rates = csv.pivot(index="TIME_PERIOD", columns="CURRENCY", values="OBS_VALUE")
    for currency in ("CNY", "THB"):
        quote = rates[currency] / rates["USD"].where(rates["USD"].gt(0))
        for day, rate in quote.dropna().items():
            if rate <= 0:
                raise ValueError(f"nonpositive ECB {currency} quote")
            yield observation(day, f"usd_{currency.lower()}", rate, f"{currency}/USD", currency,
                              "ECB SDMX", meta, "scheduled_release_first_vintage_unverified",
                              pd.Timedelta(days=1))


def macro_assumption_lag(day, is_pink):
    if is_pink:
        return day + pd.offsets.MonthEnd(0) - day + pd.Timedelta(days=45)
    return pd.Timedelta(days=14)


def get_macros(cache, start, through):
    token = f"{start.date()}_{through.date()}"
    periods = f"?startPeriod={start.date()}&endPeriod={through.date()}&format=csvdata"
    jobs = [("ecb", f"ecb_{token}.csv", ECB + periods),
            ("brent", "brent.xls", f"{EIA}/RBRTEd.xls"),
            ("wti", "wti.xls", f"{EIA}/RWTCd.xls"),
            ("pink", "pink.xlsx", WORLD_BANK)]
    rows, errors = [], []
    for label, filename, url in jobs:
        try:
            raw, meta = fetch(cache, filename, url)
            if label == "ecb":
                rows.extend(ecb_observations(raw, meta))
                continue
            snapshots = world_bank(raw) if label == "pink" else {label: wti(raw)}
            for series, frame in snapshots.items():
                frame["value"] = pd.to_numeric(frame["value"], errors="coerce")
                valid = frame.loc[frame["observation_date"].between(start, through) & frame["value"].notna()]
                if valid.empty:
                    raise ValueError(f"no observations in {series}")
                is_pink = label == "pink"
                publisher = "World Bank Pink Sheet" if is_pink else "EIA spot FOB"
                for day, value in valid.itertuples(index=False):
                    lag = macro_assumption_lag(day, is_pink)
                    rows.append(observation(day, series, value, "USD/kg" if is_pink else "USD/bbl",
                                            "USD", publisher, meta, "latest_vintage_lag_sensitivity_only", lag))
        except (requests.RequestException, ValueError, KeyError, OSError) as error:
            errors.append({"job": label, "url": url, "error": str(error)})
    return rows, errors


def summary(frame, jobs):
    result = []
    for series, group in frame.groupby("series_id", sort=True):
        expected = None
        if "_weekly_" in series and "_factory_" not in series:
            expected = sum(job.kind == "weekly" for job in jobs)
        if "_daily_" in series and "_factory_" not in series:
            product = series.split("_", 1)[0]
            expected = sum(job.kind == "daily" and job.product in (None, product) for job in jobs)
        result.append({
            "series_id": series, "observations": len(group), "first": group["observation_time"].min(),
            "last": group["observation_time"].max(), "latest_value": group["value"].iloc[-1],
            "candidate_report_dates": expected, "missing_candidate_dates": expected - len(group) if expected else None,
            "verified_first_publications": int(group["published_at"].notna().sum()),
            "source_updates_known": int(group["source_updated_at"].notna().sum()),
        })
    return result


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--tape", required=True, type=Path, help="official NR/RU trading calendar snapshot")
    parser.add_argument("--start", required=True, type=pd.Timestamp)
    parser.add_argument("--through", required=True, type=pd.Timestamp)
    parser.add_argument("--daily-start", required=True, type=pd.Timestamp)
    parser.add_argument("--cache", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--workers", type=int, choices=range(1, 9), default=4)
    parser.add_argument("--require-complete", action="store_true")
    args = parser.parse_args()
    args.cache.mkdir(parents=True, exist_ok=True)
    args.out.mkdir(parents=True, exist_ok=True)
    tape = pd.read_csv(args.tape, parse_dates=["date"], usecols=["date", "product"])
    dates = pd.DatetimeIndex(tape.loc[tape["product"].eq("nr"), "date"].unique()).sort_values()
    dates = dates[(dates >= args.start) & (dates <= args.through)]
    if not len(dates):
        parser.error("trading calendar has no matching NR dates")
    jobs = list(exchange_jobs(dates, args.daily_start))

    def one(job):
        try:
            rows, missing = retrieve_exchange(args.cache, job)
            issues = [{"job": job.id, "url": job.url, "error": f"missing series: {', '.join(missing)}"}] if missing else []
            return rows, issues
        except (requests.RequestException, ValueError, KeyError, IndexError, OSError) as error:
            return [], [{"job": job.id, "url": job.url, "error": str(error)}]

    rows, errors = [], []
    with ThreadPoolExecutor(max_workers=args.workers) as workers:
        macro_task = workers.submit(get_macros, args.cache, args.start, args.through)
        for number, (values, issues) in enumerate(workers.map(one, jobs), 1):
            rows.extend(values)
            errors.extend(issues)
            if number % 50 == 0:
                print(f"SHFE: {number}/{len(jobs)} reports attempted", flush=True)
        values, issues = macro_task.result()
        rows.extend(values)
        errors.extend(issues)
    frame = pd.DataFrame(rows, columns=COLUMNS).sort_values(["series_id", "observation_time"])
    if frame.empty or frame.duplicated(["series_id", "observation_time"]).any():
        raise ValueError("empty collection or duplicate series and observation key")
    status = summary(frame, jobs)
    frame.to_csv(args.out / "observations.csv", index=False)
    pd.DataFrame(status).to_csv(args.out / "coverage.csv", index=False)
    (args.out / "report.json").write_text(
        json.dumps({"rows": len(frame), "exchange_jobs": len(jobs), "coverage": status, "issues": errors,
                    "time_policy": "available_at records verified ingestion; sensitivity dates are assumptions"},
                   indent=2, ensure_ascii=False), encoding="utf-8")
    print(pd.DataFrame(status).to_string(index=False))
    print(f"{len(frame)} observations / {len(errors)} collection issues", flush=True)
    if args.require_complete and errors:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
