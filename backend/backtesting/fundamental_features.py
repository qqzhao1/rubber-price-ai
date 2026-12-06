"""Build timestamped economic, weather and market features without looking past an origin."""

from collections import defaultdict
from dataclasses import dataclass

import numpy as np
import pandas as pd


RELEASE_FLAGS = ("verified_release", "verified_publication_date", "verified_vintage")
REQUIRED = {"series_id", "observation_time", "published_at", "available_at", "ingested_at", "source",
            "revision_id", "unit", "quality_flag", "value"}
TZ = "Asia/Shanghai"


@dataclass(frozen=True)
class Driver:
    group: str
    transform: str
    maximum_age: int


DRIVERS = {
    "us_tire_ip": Driver("vehicle_tire", "monthly", 100),
    "us_motor_parts_ip": Driver("vehicle_tire", "monthly", 100),
    "us_other_rubber_ip": Driver("demand", "monthly", 100),
    "us_manufacturing_ip": Driver("macro", "monthly", 100),
    "my_nr_production_t": Driver("supply", "monthly", 120),
    "my_nr_domestic_consumption_t": Driver("demand", "monthly", 120),
    "my_nr_stocks_t": Driver("inventory", "monthly", 120),
    "my_nr_exports_t": Driver("trade", "monthly", 120),
    "my_nr_imports_t": Driver("trade", "monthly", 120),
    "enso_phase": Driver("climate", "level", 85),
    "wti": Driver("oil", "weekly", 110),
    "brent": Driver("oil", "weekly", 110),
    "nr_weekly_stock": Driver("inventory", "weekly", 65),
    "ru_weekly_stock": Driver("inventory", "weekly", 65),
    "nr_weekly_warrant": Driver("inventory", "weekly", 65),
    "ru_weekly_warrant": Driver("inventory", "weekly", 65),
    "tsr20": Driver("spot", "monthly", 140),
    "usd_thb": Driver("macro", "weekly", 110),
}


def normalized(path):
    rows = pd.read_csv(path, low_memory=False)
    missing = REQUIRED - set(rows)
    if missing:
        raise ValueError(f"{path} lacks {sorted(missing)}")
    dates = pd.to_datetime(rows["observation_time"], format="mixed", errors="raise")
    if isinstance(dates.dtype, pd.DatetimeTZDtype):
        dates = dates.dt.tz_convert(TZ).dt.tz_localize(None)
    rows["observation_time"] = dates.dt.normalize()
    for key in ("available_at", "sensitivity_available_at", "ingested_at"):
        values = rows[key] if key in rows else pd.Series(pd.NaT, index=rows.index)
        rows[key] = pd.to_datetime(values, format="mixed", utc=True, errors="raise")
    rows["value"] = pd.to_numeric(rows["value"], errors="raise")
    return rows


def timeline(rows, scope):
    rows = rows.copy()
    verified = rows["quality_flag"].isin(RELEASE_FLAGS)
    if scope == "strict":
        rows = rows.loc[verified].copy()
        rows["known"] = rows["available_at"]
        if (rows["known"].isna() | rows["published_at"].isna() | rows["ingested_at"].isna() |
                rows["source"].isna() | rows["revision_id"].isna()).any():
            raise ValueError("A verified historical record is missing publication or provenance")
    elif scope == "sensitivity":
        proxy_time = rows["sensitivity_available_at"]
        rows = rows.assign(known=rows["available_at"].where(verified, proxy_time))
    else:
        raise ValueError(f"Unknown evidence scope {scope}")
    rows = rows.dropna(subset=["known", "value"])
    if not np.isfinite(rows["value"]).all():
        raise ValueError("Non-finite factor value")
    observed_day = rows["known"].dt.tz_convert(TZ).dt.tz_localize(None).dt.normalize()
    if observed_day.lt(rows["observation_time"]).any():
        raise ValueError("Availability precedes its observation")
    verified_rows = rows.loc[rows["quality_flag"].isin(RELEASE_FLAGS)]
    published = pd.to_datetime(verified_rows["published_at"], utc=True, format="mixed", errors="raise")
    if (published.isna() | verified_rows["known"].lt(published)).any():
        raise ValueError("A verified input is marked available before it was published")
    if verified_rows["known"].gt(verified_rows["ingested_at"]).any():
        raise ValueError("Archive availability is after ingestion")
    keys = ["series_id", "observation_time", "known"]
    conflict = rows.groupby(keys)["value"].nunique().gt(1)
    if conflict.any():
        raise ValueError("Conflicting vintage values at the same availability instant")
    return rows.sort_values("known").drop_duplicates(keys)


def release_panel(rows, dates, spec):
    columns = {}
    metadata = {}
    origin_times = (dates + pd.Timedelta(hours=18)).tz_localize(TZ).tz_convert("UTC")
    for name, incoming in rows.groupby("series_id", sort=True):
        if name not in spec:
            continue
        rule = spec[name]
        if rule.transform == "monthly":
            incoming = incoming.assign(observation_time=incoming["observation_time"].dt.to_period("M").dt.to_timestamp("M"))
        incoming = incoming.sort_values("known")
        events = list(incoming[["observation_time", "known", "value"]].itertuples(index=False, name=None))
        cursor, last_day = 0, pd.NaT
        values, used = {}, {}
        samples = []
        vintages = []
        for date, cutoff in zip(dates, origin_times):
            while cursor < len(events) and events[cursor][1] <= cutoff:
                obs, known, data = events[cursor]
                values[obs] = data
                used[obs] = known
                last_day = obs if pd.isna(last_day) else max(obs, last_day)
                cursor += 1
            newest = pd.notna(last_day) and (date - last_day).days <= rule.maximum_age
            if not newest:
                samples.append((np.nan, np.nan))
                vintages.append(pd.NaT)
                continue
            value, known = values[last_day], used[last_day]
            short = long = np.nan
            if rule.transform == "monthly":
                def change(lag):
                    earlier = last_day - pd.offsets.MonthEnd(lag)
                    previous = values.get(earlier, np.nan)
                    return (np.log(value / previous), max(known, used[earlier])) if value > 0 and previous > 0 else (np.nan, known)
                short, short_known = change(1)
                long, long_known = change(3)
                known = max(short_known, long_known)
            elif rule.transform == "weekly":
                old = [d for d in values if d <= last_day - pd.Timedelta(days=28)]
                if old:
                    prev = max(old)
                    short = (value - values[prev]) / max(abs(values[prev]), 1.)
                    known = max(known, used[prev])
            else:
                short = value
            samples.append((short, long))
            vintages.append(known)
        data = np.asarray(samples)
        stem = name + ({"monthly": "_m1", "weekly": "_d28", "level": ""}[rule.transform])
        columns[stem] = data[:, 0]
        metadata[stem] = vintages
        if rule.transform == "monthly":
            columns[name + "_m3"] = data[:, 1]
            metadata[name + "_m3"] = vintages
    return pd.DataFrame(columns, index=dates), pd.DataFrame(metadata, index=dates)


def driver_spec(names):
    spec = dict(DRIVERS)
    spec.update({name: Driver("climate", "level", 16) for name in names if name.startswith("wx_panel_")})
    for country in ("th", "id", "vn", "cn"):
        for item, group in (("production", "supply"), ("consumption", "demand"), ("exports", "trade")):
            series = f"anrpc_{country}_nr_{item}_estimate_t"
            if series in names:
                spec[series] = Driver(group, "monthly", 135)
    return spec


def driver_blocks(panel, spec):
    groups = defaultdict(list)
    for name, rule in spec.items():
        for field in (name, name + "_m1", name + "_m3", name + "_d28"):
            if field in panel and panel[field].notna().any():
                groups[rule.group].append(field)
    return dict(groups)


def seasonal_index(dates):
    years = np.where(dates.is_leap_year, 366, 365)
    phase = 2 * np.pi * (dates.dayofyear - 1) / years
    return pd.DataFrame({"calendar_sin": np.sin(phase), "calendar_cos": np.cos(phase)}, index=dates)
