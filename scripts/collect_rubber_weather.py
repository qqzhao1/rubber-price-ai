"""Archive dated CPC ENSO bulletins and rubber-region NASA POWER weather."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from html import unescape
from io import BytesIO
import json
from pathlib import Path
import re
from urllib.parse import urljoin

import numpy as np
import pandas as pd
from requests import RequestException

from scripts.collect_factors import WEATHER, fetch


CPC_ARCHIVE = "https://www.cpc.ncep.noaa.gov/products/expert_assessment/ENSO_DD_archive.php"
WEIGHT_SOURCE = "https://openknowledge.worldbank.org/bitstream/handle/10986/32633/CMO-October-2019.pdf#page=69"
# World Bank October 2019 Commodity Markets Outlook, printed p. 61. 2018 production, thousand tons.
PRODUCTION_2018 = {"th": 5145, "id": 3486, "vn": 1142, "cn": 811, "ci": 624, "my": 603}
POINTS = {
    "th_songkhla": ("th", 7.01, 100.47),
    "th_surat_thani": ("th", 9.12, 99.35),
    "vn_binh_phuoc": ("vn", 11.54, 106.89),
    "vn_dong_nai": ("vn", 11.00, 107.11),
    "id_jambi": ("id", -1.60, 103.43),
    "id_south_sumatra": ("id", -3.31, 104.55),
    "my_kedah": ("my", 6.12, 100.54),
    "my_kelantan": ("my", 5.90, 102.05),
    "cn_xishuangbanna": ("cn", 21.98, 100.81),
    "cn_hainan_danzhou": ("cn", 19.53, 109.50),
    "ci_aboisso": ("ci", 5.48, -3.21),
    "ci_dabou": ("ci", 5.33, -4.42),
}
POWER_FIELDS = {
    "PRECTOTCORR": ("precip", "mm/day", 0, 500),
    "T2M": ("temp", "degC", -60, 65),
    "T2M_MAX": ("temp_max", "degC", -60, 75),
    "GWETTOP": ("soil", "fraction", 0, 1),
}
WINDOWS = (7, 14, 30, 60, 90)
BASELINE_START = pd.Timestamp("2010-01-01")
BASELINE_END = pd.Timestamp("2019-12-31")
TEST_START = pd.Timestamp("2020-01-01")
STRICT = "verified_publication_date"
SENSITIVITY = "reanalysis_lag_sensitivity_only"
OUTPUT = ["series_id", "observation_time", "published_at", "available_at", "sensitivity_available_at",
          "ingested_at", "source", "revision_id", "unit", "quality_flag", "value"]
MONTH = r"Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|Aug(?:ust)?|Sep(?:tember)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?"
ARCHIVE_LINK = re.compile(r"""href=["']([^"']*/enso_disc_([a-z]{3})(20\d{2})/?)["']""", re.I)
ISSUE = re.compile(rf"(\d{{1,2}}\s+(?:{MONTH})\s+20\d{{2}})\s+ENSO Alert System Status\s*:\s*(.*?)\s+Synopsis\s*:", re.I)
NINO_NUMBER = re.compile(
    r"(?:latest|current) weekly Ni.o\s*[-–]?\s*3\.4(?: index)?(?: anomaly| value){0,2}\s+(?:was|is|of)\s+"
    r"([+\-−]?\d+(?:\.\d+)?)\s*°?\s*C\b", re.I)


def snapshot(cache, name, url, params=None):
    payload, meta = fetch(cache, name, url, params)
    path = cache / name
    if not path.exists():
        path.write_bytes(payload)
        path.with_suffix(".source.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
    return payload, meta


def power_point(cache, through, name, spec):
    country, latitude, longitude = spec
    payload, meta = snapshot(cache, f"power_{name}.json", WEATHER,
        {"parameters": ",".join(POWER_FIELDS), "community": "AG", "longitude": longitude,
         "latitude": latitude, "start": BASELINE_START.strftime("%Y%m%d"),
         "end": through.strftime("%Y%m%d"), "format": "JSON", "time-standard": "UTC"})
    doc = json.loads(payload)
    if doc["header"]["time_standard"] != "UTC":
        raise ValueError("Expected UTC POWER observations")
    frame = pd.DataFrame(doc["properties"]["parameter"]).reindex(columns=POWER_FIELDS)
    frame.index = pd.to_datetime(frame.index, format="%Y%m%d")
    if frame.index.has_duplicates or not frame.index.is_monotonic_increasing:
        raise ValueError("Unexpected POWER time index")
    frame = frame.reindex(pd.date_range(BASELINE_START, through))
    out = {}
    for code, (name, _, low, high) in POWER_FIELDS.items():
        series = pd.to_numeric(frame[code], errors="coerce")
        out[name] = series.where(series.between(low, high))
    return pd.DataFrame(out), {**meta, "country": country, "latitude": latitude, "longitude": longitude}


def document_text(payload):
    if payload.startswith(b"%PDF"):
        try:
            from pypdf import PdfReader
        except ImportError as exc:
            raise ValueError("Install pypdf to parse a migrated CPC PDF") from exc
        return " ".join((PdfReader(BytesIO(payload)).pages[0].extract_text() or "").split())
    return " ".join(unescape(re.sub(r"<[^>]+>", " ", payload.decode("utf-8", errors="replace"))).split())


def enso_bulletin(payload, expected_month, meta):
    text = document_text(payload)
    hit = ISSUE.search(text)
    if not hit:
        raise ValueError("Dated ENSO heading or alert status missing")
    issued = pd.Timestamp(hit[1])
    if issued.to_period("M") != expected_month.to_period("M"):
        raise ValueError("CPC issue date disagrees with archive month")
    status = unescape(hit[2]).lower().strip()
    phase = re.sub(r"[^a-z ]", "", status.replace("ñ", "n")).strip()
    advisory = (int("el nino advisory" in phase) - int("la nina advisory" in phase))
    if not re.search(r"not active|final advisory|watch|advisory", phase):
        raise ValueError("Unknown archived CPC alert status")
    # The page supplies the publication date, but not a guaranteed issue time.
    # Close of the printed Eastern date is conservative for an Asian market.
    known = (issued + pd.Timedelta(days=1)).tz_localize("America/New_York").tz_convert("UTC")
    base = {"observation_time": issued.date().isoformat(), "published_at": issued.date().isoformat(),
            "available_at": known.isoformat(), "sensitivity_available_at": "",
            "ingested_at": meta["retrieved_at_utc"], "source": meta["url"], "revision_id": meta["sha256"],
            "quality_flag": STRICT}
    result = [{"series_id": "enso_phase", "unit": "advisory_code", "value": advisory, **base}]
    number = NINO_NUMBER.search(text[hit.end():hit.end() + 2400])
    if number:
        value = float(number[1].replace("−", "-"))
        if -6 <= value <= 6:
            result.append({"series_id": "enso_latest_nino34", "unit": "degC_anomaly", "value": value, **base})
    return result, status


def load_enso(cache, through):
    content, archive = snapshot(cache, "cpc_enso_archive.html", CPC_ARCHIVE)
    links = {}
    for path, month, year in ARCHIVE_LINK.findall(content.decode("utf-8", errors="replace")):
        observed = pd.Timestamp(f"01 {month} {year}")
        if TEST_START <= observed <= through:
            links[observed] = urljoin(CPC_ARCHIVE, path.rstrip("/") + "/ensodisc.shtml")
    if len(links) < 12:
        raise ValueError("CPC archive lacks historical links")

    def get_bulletin(item):
        month, url = item
        try:
            payload, meta = snapshot(cache, f"cpc_{month:%Y%m}.html", url)
            rows, status = enso_bulletin(payload, month, meta)
            return rows, {**meta, "archive_month": str(month.date()), "advisory_text": status}
        except (RequestException, ValueError) as html_error:
            alternate = urljoin(url, "ensodisc.pdf")
            try:
                payload, meta = snapshot(cache, f"cpc_{month:%Y%m}.pdf", alternate)
                rows, status = enso_bulletin(payload, month, meta)
                return rows, {**meta, "archive_month": str(month.date()), "advisory_text": status,
                              "html_error": str(html_error)}
            except (RequestException, ValueError) as pdf_error:
                return [], {"archive_month": str(month.date()), "url": url, "error": str(html_error),
                            "pdf_error": str(pdf_error)}

    rows, evidence = [], []
    with ThreadPoolExecutor(max_workers=6) as pool:
        for part, metadata in pool.map(get_bulletin, sorted(links.items())):
            rows.extend(row for row in part if pd.Timestamp(row["published_at"]) <= through)
            evidence.append(metadata)
    return rows, {"index": archive, "bulletins": evidence}


def rolling_features(frame):
    rain, temp, high, soil = (frame[col] for col in ("precip", "temp", "temp_max", "soil"))
    # Thresholds are operational proxies, not observed farm interruptions or hazards.
    rain_day = rain.ge(1).where(rain.notna())
    high_day = high.ge(35).where(high.notna())
    streak = rain_day.eq(True).astype(int)
    streak = streak.groupby(streak.eq(0).cumsum()).cumsum().where(rain.notna())
    # A wet streak crossing missing data has unknown length until the next dry day.
    since_dry = rain_day.eq(False).cumsum()
    complete_streak = since_dry.gt(0) & ~rain.isna().groupby(since_dry).cummax()
    weather = {"wet_streak": streak.where(complete_streak),
               "temp_14d": temp.rolling(14).mean(), "high_days_14d": high_day.rolling(14).sum(),
               "soil_14d": soil.rolling(14).mean()}
    for lookback in WINDOWS:
        total = rain.rolling(lookback).sum()
        weather[f"precip_{lookback}d"] = total
        weather[f"wet_days_{lookback}d"] = rain_day.rolling(lookback).sum()
        baseline = total.loc[BASELINE_START:BASELINE_END].groupby(
            total.loc[BASELINE_START:BASELINE_END].index.strftime("%m-%d")).mean()
        expected = pd.Series(total.index.strftime("%m-%d"), index=total.index).map(baseline)
        weather[f"precip_anomaly_{lookback}d"] = total - expected
    return pd.DataFrame(weather)


def normalized_weather(name, data, source, units, lag_days, through):
    frame = data.loc[TEST_START:].rename_axis("observation_time").stack().rename("value").reset_index()
    frame.columns = ["observation_time", "parameter", "value"]
    frame["unit"] = frame["parameter"].map(units)
    frame["series_id"] = "wx_" + name + "_" + frame.pop("parameter")
    # A UTC-labelled day must first finish, then wait the assumed release lag.
    frame["sensitivity_available_at"] = (
        frame["observation_time"].dt.tz_localize("UTC") + pd.Timedelta(days=lag_days + 1))
    frame = frame.loc[frame["sensitivity_available_at"].le((through + pd.Timedelta(days=1)).tz_localize("UTC"))]
    frame["sensitivity_available_at"] = frame["sensitivity_available_at"].map(pd.Timestamp.isoformat)
    frame["observation_time"] = frame["observation_time"].dt.strftime("%Y-%m-%d")
    frame["published_at"], frame["available_at"] = "", ""
    frame["ingested_at"], frame["source"], frame["revision_id"] = (
        source["retrieved_at_utc"], source["url"], source["sha256"])
    frame["quality_flag"] = SENSITIVITY
    return frame[OUTPUT]


def country_weights(weighting):
    values = PRODUCTION_2018 if weighting == "production_2018" else dict.fromkeys(PRODUCTION_2018, 1)
    return {country: quantity / sum(values.values()) for country, quantity in values.items()}


def weather_plots(out, observation, coverage):
    # These charts use the same normalized observations exported to the replay engine.
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    tracked = ["enso_phase", "wx_panel_precip_30d", "wx_panel_precip_anomaly_30d", "wx_panel_soil_14d"]
    labels = {
        "enso_phase": "CPC advisory as originally published",
        "wx_panel_precip_30d": "Regional panel precipitation, trailing 30 d (mm)",
        "wx_panel_precip_anomaly_30d": "Regional panel precipitation anomaly, trailing 30 d (mm)",
        "wx_panel_soil_14d": "Regional panel soil wetness, trailing 14 d (fraction)",
    }
    trend = observation.loc[observation["series_id"].isin(tracked),
                            ["series_id", "observation_time", "quality_flag", "value"]]
    if trend.empty:
        return
    dates = coverage.loc[coverage["series_id"].isin(tracked)].set_index("series_id")
    dates.to_csv(out / "weather_coverage_chart.csv")
    trend.to_csv(out / "weather_trends_chart.csv", index=False)
    names = [n for n in tracked if n in dates.index]
    fig, ax = plt.subplots(figsize=(10, 1.3 + len(names) * .46), layout="constrained")
    for j, name in enumerate(names):
        row = dates.loc[name]
        days = pd.to_datetime([row["first"], row["last"]])
        c = "#116992" if row["quality_flag"] == STRICT else "#b26928"
        ax.plot(days, [j, j], marker="|", linewidth=5, color=c)
    ax.set(yticks=range(len(names)), yticklabels=[labels[key] for key in names],
           title="Climate archive coverage • Blue: dated publication | Amber: reanalysis sensitivity")
    ax.grid(axis="x", alpha=.3)
    for suffix in ("png", "svg"):
        fig.savefig(out / f"weather_coverage.{suffix}", dpi=200)
    plt.close(fig)
    fig, axes = plt.subplots(len(names), figsize=(11, len(names) * 1.75 + 1), sharex=True,
                             squeeze=False, layout="constrained")
    for ax, name in zip(axes.flat, names):
        part = trend.loc[trend["series_id"].eq(name)]
        days = pd.to_datetime(part["observation_time"])
        published = name == "enso_phase"
        values = pd.Series(part["value"].to_numpy(), index=days)
        if not published:
            values = values.asfreq("D")
        ax.plot(values.index, values, color="#116992" if published else "#b26928",
                drawstyle="steps-post" if published else "default")
        ax.set_title(labels[name], loc="left", fontsize=9)
        if published:
            ax.set_yticks([-1, 0, 1], ["La Niña", "No advisory", "El Niño"])
        ax.grid(axis="y", alpha=.3)
    fig.suptitle("Dated ENSO advisories and research-only regional weather")
    for suffix in ("png", "svg"):
        fig.savefig(out / f"weather_trends.{suffix}", dpi=200)
    plt.close(fig)


def collect(cache, out, through, lag_days, mode, weighting, charts):
    cache.mkdir(parents=True, exist_ok=True)
    out.mkdir(parents=True, exist_ok=True)
    weights = country_weights(weighting)
    evidence = {"requested_through": str(through.date()), "weather_sensitivity_lag_days": lag_days,
                "weather_country_weighting": weighting, "weather_country_weights": weights,
                "weather_weights_source": WEIGHT_SOURCE if weighting == "production_2018" else None,
                "weather_location_weighting": "two sampled points equal within each country",
                "climatology": "2010–2019 fixed prior calendar day (UTC) averages"}
    tables = []
    if mode in ("all", "enso"):
        rows, evidence["cpc_enso"] = load_enso(cache, through)
        if not rows:
            raise ValueError("No usable dated CPC bulletins")
        tables.append(pd.DataFrame(rows))
    if mode in ("all", "power"):
        def get_point(item):
            name, spec = item
            try:
                frame, meta = power_point(cache, through, name, spec)
                return name, frame, meta
            except (RequestException, ValueError, KeyError) as exc:
                return name, None, {"error": str(exc)}

        sources, data = {}, {}
        with ThreadPoolExecutor(max_workers=4) as pool:
            for name, frame, meta in pool.map(get_point, POINTS.items()):
                sources[name] = meta
                if frame is not None:
                    data[name] = frame
        evidence["power_points"] = sources
        raw_units = {name: units for name, units, *_ in POWER_FIELDS.values()}
        if not data:
            raise ValueError("No successful NASA POWER locations")
        for name, frame in data.items():
            tables.append(normalized_weather(name, frame, sources[name], raw_units, lag_days, through))
        if data.keys() == POINTS.keys():
            # The two sampled points in each country carry equal weight.
            # Missing a point invalidates the whole daily panel.
            weather = {name: rolling_features(f) for name, f in data.items()}
            aggregates = pd.concat(weather, axis=1)
            point_weights = {point: weights[spec[0]] / 2 for point, spec in POINTS.items()}
            panel = pd.DataFrame({
                col: aggregates.xs(col, axis=1, level=1).mul(point_weights, axis=1).sum(axis=1, min_count=len(POINTS))
                for col in next(iter(weather.values())).columns
            })
            panel_meta = {"retrieved_at_utc": max(info["retrieved_at_utc"] for info in sources.values()),
                          "sha256": "multi_source:manifest.json", "url": WEATHER}
            derived_units = {
                col: ("mm" if col.startswith("precip") else "degC" if col == "temp_14d"
                      else "fraction" if col == "soil_14d" else "day")
                for col in panel
            }
            tables.append(normalized_weather("panel", panel, panel_meta, derived_units, lag_days, through))
    observations = pd.concat(tables, ignore_index=True)[OUTPUT].sort_values(["series_id", "observation_time"])
    if observations.duplicated(["series_id", "observation_time", "revision_id"]).any():
        raise ValueError("Duplicate observations within a weather snapshot")
    window = (through - TEST_START).days + 1
    coverage = observations.groupby(["series_id", "quality_flag", "unit"], as_index=False).agg(
        first=("observation_time", "min"), last=("observation_time", "max"), rows=("value", "size"))
    coverage["expected_days"] = coverage["quality_flag"].eq(SENSITIVITY).map(
        {True: window - lag_days, False: np.nan})
    coverage["missing_pct"] = 100 * (1 - coverage["rows"] / coverage["expected_days"])
    observations.to_csv(out / "observations.csv", index=False)
    coverage.to_csv(out / "coverage.csv", index=False)
    (out / "manifest.json").write_text(json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf-8")
    if charts:
        weather_plots(out, observations, coverage)
    print(coverage.groupby("quality_flag")["rows"].agg(["count", "sum"]).to_string())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--through", required=True, type=pd.Timestamp)
    parser.add_argument("--cache", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--mode", choices=("all", "enso", "power"), default="all")
    parser.add_argument("--weather-lag-days", type=int, default=10)
    parser.add_argument("--country-weighting", choices=("equal", "production_2018"), default="equal")
    parser.add_argument("--charts", action="store_true")
    args = parser.parse_args()
    if args.weather_lag_days < 1 or args.through < TEST_START:
        parser.error("Choose a positive weather lag and date in or after 2020")
    collect(args.cache, args.out, args.through, args.weather_lag_days, args.mode, args.country_weighting, args.charts)


if __name__ == "__main__":
    main()
