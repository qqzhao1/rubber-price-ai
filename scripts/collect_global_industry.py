"""Collect dated rubber releases and vintage U.S. tire output for NR replay."""

import argparse
from calendar import month_abbr, month_name, monthrange
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import re
from urllib.parse import urlencode, urljoin, urlsplit

from lxml import html
import pandas as pd
import requests


DOSM = "https://www.dosm.gov.my/portal-main/release-archive/2087deb0-7b4d-11ed-80ec-0cc47a9b694a"
ALFRED = "https://alfred.stlouisfed.org/graph/alfredgraph.csv"
PDF_ROOT = "https://storage.dosm.gov.my/rubber/"
MONTHS = {name.lower(): i for i in range(1, 13) for name in (month_name[i], month_abbr[i])}
MONTH = re.compile(r"\b(" + "|".join(sorted(MONTHS, key=len, reverse=True)) + r")\.?\s+(20\d{2})\b", re.I)
ARCHIVE_LINK = re.compile(r"^(\d{2}\.\d{2}\.\d{4})\s+-\s+.*monthly rubber", re.I)
PUBDATE = re.compile(r"Latest Release\s*:\s*(\d{1,2}\s+[A-Za-z]+\s+\d{4})", re.I)
TONNES = re.compile(r"(?<![\d,.])([\d,]+)\s+(?:metric\s+)?tonnes\b", re.I)
FIELDS = ["series_id", "observation_time", "published_at", "available_at", "ingested_at", "source",
          "revision_id", "unit", "quality_flag", "value"]
REPORT_FIELDS = ("production", "exports", "imports", "domestic_consumption", "stocks")
COUNTRIES = {"thailand": "th", "indonesia": "id", "viet nam": "vn", "vietnam": "vn", "p.r.china": "cn",
             "cambodia": "kh", "india": "in", "philippines": "ph", "sri lanka": "lk"}


def document_text(payload):
    return html.fromstring(payload.decode("utf-8", errors="replace"))


def landing_links(payload):
    for node in document_text(payload).xpath('//h6/a[@href]'):
        text = " ".join(node.text_content().split())
        match = ARCHIVE_LINK.search(text)
        if not match:
            continue
        release = datetime.strptime(match[1], "%d.%m.%Y").date()
        url = urljoin(DOSM, node.get("href"))
        if urlsplit(url).hostname == urlsplit(DOSM).hostname:
            yield release, url, text


def monthly(text):
    match = MONTH.search(text)
    if not match:
        return None
    month = MONTHS[match[1].lower()]
    year = int(match[2])
    return date(year, month, monthrange(year, month)[1])


def chapter_value(sentence, month):
    first_month = monthly(sentence)
    match = TONNES.search(sentence)
    if first_month != month or not match:
        return None
    return int(match[1].replace(",", ""))


def parse_release(payload, release, label):
    page = document_text(payload)
    published = PUBDATE.search(" ".join(page.text_content().split()))
    if not published or datetime.strptime(published[1], "%d %B %Y").date() != release:
        raise ValueError("release date not confirmed by the article")
    values = {}
    observation = monthly(label)
    paragraphs = [" ".join(node.text_content().split()) for node in page.xpath("//p | //li")]
    if observation is None:
        observation = next((monthly(p) for p in paragraphs if len(p) <= 1400 and "production" in p.lower()[:140]
                            and re.search(r"natural rubber|\bnr\b", p.lower()[:140]) and TONNES.search(p)), None)
    for text in paragraphs:
        if not 30 <= len(text) <= 1400:
            continue
        head = text.lower().split(" as compared", 1)[0]
        # Current-month headline only. Later values in the same paragraph can be revisions.
        if "production" in head[:140] and re.search(r"natural rubber|\bnr\b", head[:140]):
            value = chapter_value(head, observation) if observation else None
            if value and "production" not in values:
                values["production"] = value
        if observation and re.search(r"^total stocks|^stocks of", head):
            value = chapter_value(head, observation)
            if value and "stocks" not in values:
                values["stocks"] = value
        if observation and re.search(r"^exports?\b|^the exports?\b|^malaysia.s.*exports", head):
            value = chapter_value(head, observation)
            if value and "exports" not in values:
                values["exports"] = value
    if not observation or not 0 < (release - observation).days <= 75:
        raise ValueError("target month cannot be confirmed")
    return observation, {k: v for k, v in values.items() if v is not None and v > 0}


def parse_pdf(raw, observation, headline):
    from pypdf import PdfReader
    from pypdf.errors import PdfReadError

    try:
        reader = PdfReader(BytesIO(raw))
    except PdfReadError as error:
        raise ValueError("unreadable report PDF") from error
    domestic, estimates = {}, {}
    target = re.compile(rf"\b(?:{month_name[observation.month]}|{month_abbr[observation.month]})\.?\s+{observation.year}\b", re.I)
    table_row = re.compile(r"(?P<country>[A-Za-z.* ]+?)\s+(?P<values>(?:[\d.,]+[eEpP]?|[-–])(?:\s+(?:[\d.,]+[eEpP]?|[-–])){2})\s*$")
    for page in reader.pages[:40]:
        text = page.extract_text()
        flat = " ".join(text.split())
        if "PRINCIPAL STATISTICS OF RUBBER" in flat.upper() and target.search(text):
            rows = {}
            for key, label in zip(REPORT_FIELDS, ("Production", "Exports", "Imports", "Domestic consumption", "Closing stocks")):
                pattern = re.escape(label) + r"\s*\(tan metrik\s*/\s*tonnes\)\s*([\d,]+)\s+([\d,]+)\s+([\d,]+)"
                match = re.search(pattern, flat, re.I)
                if match:
                    rows[key] = int(match[3].replace(",", ""))
            matches = set(rows) & set(headline)
            # Confirm the report corresponds to the archive release with two independent headline values.
            if len(matches) >= 2 and all(rows[key] == headline[key] for key in matches):
                domestic = {key: value for key, value in rows.items() if value > 0}
        if "RUBBER STATISTICS BY PRODUCING COUNTRIES" in flat.upper() and target.search(text):
            for line in text.splitlines():
                row = table_row.search(line.strip())
                if not row:
                    continue
                key = row["country"].replace("*", "").strip().lower()
                if key in COUNTRIES:
                    for metric, token in zip(("production", "consumption", "exports"), row["values"].split()):
                        if token.upper().endswith("E"):
                            value = round(1000 * float(token[:-1].replace(",", "")), 3)
                            if value > 0:
                                estimates[f"anrpc_{COUNTRIES[key]}_nr_{metric}_estimate_t"] = value
        if domestic and estimates:
            break
    return domestic, estimates if domestic else {}


def fetch(url, destination, cached_only):
    if not destination.is_file():
        if cached_only:
            raise FileNotFoundError(destination)
        with requests.get(url, timeout=(8, 30), stream=True) as response:
            response.raise_for_status()
            tmp = destination.with_suffix(destination.suffix + ".part")
            with tmp.open("wb") as out:
                for block in response.iter_content(65536):
                    out.write(block)
            tmp.replace(destination)
    return destination.read_bytes()


def provenance(path, url, payload):
    digest = sha256(payload).hexdigest()
    return {"source": url, "file": str(path), "sha256": digest, "bytes": len(payload),
            "ingested_at": datetime.fromtimestamp(path.stat().st_mtime, timezone.utc).isoformat()}


def observation(series, month, known_on, value, unit, meta, kind="verified_release"):
    # Day precision is explicit. US vintage days end during the next Beijing day, so US
    # vintage calls pass a safe date separately when no precise release timestamp exists.
    return dict(series_id=series, observation_time=month.isoformat(), published_at=known_on.isoformat(),
                available_at=(known_on + timedelta(days=1)).isoformat(), ingested_at=meta["ingested_at"],
                source=meta["source"], revision_id=meta["sha256"], unit=unit, quality_flag=kind, value=value)


def collect_release(item, raw, cached_only, include_reports):
    release, url, title = item
    path = raw / f"dosm_{release:%Y%m%d}.html"
    try:
        payload = fetch(url, path, cached_only)
        month, headline = parse_release(payload, release, title)
    except (ValueError, OSError, requests.RequestException) as error:
        return [], [], [dict(source=url, release=release.isoformat(), error=str(error))]
    meta = provenance(path, url, payload)
    rows = [observation(f"my_nr_{name}_t", month, release, value, "tonne", meta) for name, value in headline.items()]
    errors = []
    sources = [meta]
    if include_reports:
        path = raw / f"dosm_report_{month:%Y-%m}.pdf"
        url = f"{PDF_ROOT}rubber_{month:%Y-%m}.pdf"
        try:
            payload = fetch(url, path, cached_only)
            report, estimates = parse_pdf(payload, month, headline)
            if not report:
                raise ValueError("no principal table could be cross-checked against the release")
        except (ValueError, OSError, requests.RequestException) as error:
            errors.append(dict(source=url, release=release.isoformat(), error=str(error)))
        else:
            meta = provenance(path, url, payload)
            sources.append(meta)
            # Full-report supplement lacks an independent first-file publication clock.
            # Archive the values with the release anchor and a 7-day sensitivity assumption.
            supplemental = [(f"my_nr_{name}_t", value) for name, value in report.items() if name not in headline]
            supplemental.extend(estimates.items())
            rows.extend(dict(observation(key, month, release, value, "tonne", meta, "lag_sensitivity_only"),
                             published_at=None, available_at=None,
                             sensitivity_available_at=(release + timedelta(days=7)).isoformat())
                        for key, value in supplemental)
    return rows, sources, errors


def collect_tire_vintage(vintage, raw, cached_only):
    params = {"id": "IPG32621S", "cosd": "2017-01-01", "coed": vintage.isoformat(), "vintage_date": vintage.isoformat()}
    url = ALFRED + "?" + urlencode(params)
    path = raw / f"alfred_{vintage}.csv"
    try:
        payload = fetch(url, path, cached_only)
        data = pd.read_csv(BytesIO(payload))
        column = "IPG32621S_" + vintage.strftime("%Y%m%d")
        if list(data) != ["observation_date", column]:
            raise ValueError("unexpected ALFRED vintage or content")
    except (ValueError, OSError, requests.RequestException) as error:
        return [], [], [dict(source=url, release=vintage.isoformat(), error=str(error))]
    month = vintage.replace(day=1) - timedelta(days=1)
    values = data.loc[data["observation_date"].eq(month.replace(day=1).isoformat()), column].dropna()
    meta = provenance(path, url, payload)
    if len(values) != 1 or not 0 < float(values.iat[0]) < 500:
        return [], [meta], [dict(source=url, release=vintage.isoformat(), error="No exact preceding month in this vintage")]
    row = observation("us_tire_ip_sa", month, vintage, float(values.iat[0]), "index", meta)
    # ALFRED proves the value existed by the sampled US real-time date. Use the following
    # day in Beijing plus one day to cover clock ambiguity, and preserve that date precision.
    row["available_at"] = (vintage + timedelta(days=2)).isoformat()
    return [row], [meta], []


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--raw", type=Path, default=Path("data/raw/global_industry_20261206"))
    parser.add_argument("--out", type=Path, default=Path("data/clean/global_industry_20261206"))
    parser.add_argument("--since", type=date.fromisoformat, default=date(2017, 12, 1))
    parser.add_argument("--as-of", type=date.fromisoformat, required=True)
    parser.add_argument("--reports", action="store_true", help="Also collect full official monthly PDF supplements")
    parser.add_argument("--cached-only", action="store_true", help="Normalize previously archived responses without network")
    args = parser.parse_args()
    args.raw.mkdir(parents=True, exist_ok=True)
    args.out.mkdir(parents=True, exist_ok=True)
    archive_payload = fetch(DOSM, args.raw / "dosm_index.html", args.cached_only)
    releases = [r for r in landing_links(archive_payload) if args.since <= r[0] < args.as_of]
    with ThreadPoolExecutor(max_workers=5) as pool:
        dosm = list(pool.map(lambda row: collect_release(row, args.raw, args.cached_only, args.reports), releases))
        vintages = pd.date_range(max(args.since, date(2019, 1, 1)), args.as_of, freq="MS") + pd.Timedelta(days=24)
        tire = list(pool.map(lambda day: collect_tire_vintage(day.date(), args.raw, args.cached_only),
                             [v for v in vintages if v.date() + timedelta(days=2) <= args.as_of]))
    rows, sources, errors = map(lambda groups: [item for part in groups for item in part], zip(*(dosm + tire)))
    columns = FIELDS + (["sensitivity_available_at"] if args.reports else [])
    rows = pd.DataFrame(rows, columns=columns).sort_values(["series_id", "observation_time", "available_at"])
    if rows.empty or rows.duplicated(["series_id", "observation_time"]).any():
        raise ValueError("empty results or duplicate series/month rows")
    verified = rows.loc[rows["quality_flag"].eq("verified_release")]
    if not (verified["available_at"].gt(verified["published_at"]) &
            verified["published_at"].gt(verified["observation_time"])).all():
        raise ValueError("invalid time order")
    known = rows["available_at"].fillna(rows["sensitivity_available_at"]) if args.reports else rows["available_at"]
    if known.isna().any() or not known.gt(rows["observation_time"]).all():
        raise ValueError("missing or invalid sensitivity cutoff")
    rows = rows.loc[known.le(args.as_of.isoformat())].copy()
    rows.to_csv(args.out / "observations.csv", index=False)
    coverage = rows.groupby(["series_id", "quality_flag", "unit"]).agg(
        rows=("value", "size"), first_observation=("observation_time", "min"), last_observation=("observation_time", "max"),
        first_available=("available_at", "min"), last_available=("available_at", "max")).reset_index()
    if args.reports:
        assumed = rows.groupby(["series_id", "quality_flag", "unit"])["sensitivity_available_at"].agg(
            first_sensitivity="min", last_sensitivity="max").reset_index()
        coverage = coverage.merge(assumed, on=["series_id", "quality_flag", "unit"], validate="one_to_one")
    coverage["missing_months"] = (pd.PeriodIndex(coverage["last_observation"], freq="M").asi8 -
                                  pd.PeriodIndex(coverage["first_observation"], freq="M").asi8 + 1 - coverage["rows"])
    coverage.to_csv(args.out / "coverage.csv", index=False)
    sources.insert(0, provenance(args.raw / "dosm_index.html", DOSM, archive_payload))
    (args.out / "manifest.json").write_text(json.dumps(dict(as_of=args.as_of.isoformat(), rows=len(rows),
        sources=sources, errors=errors), ensure_ascii=False, indent=2), encoding="utf-8")
    print(coverage.to_string(index=False))
    print(f"{len(rows)} observations; {len(sources)} payloads; {len(errors)} issues (see manifest)", flush=True)


if __name__ == "__main__":
    main()
