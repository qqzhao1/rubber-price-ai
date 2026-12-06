"""Official source adapters used by the scheduled workbench refresh."""
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from hashlib import sha256
import json
from math import isfinite
from pathlib import Path
import re
from urllib.parse import urljoin, urlsplit

from lxml import html
import pandas as pd
import requests

from scripts.collect_factors import ECB, EIA, WORLD_BANK, ecb_cross, fetch, world_bank, wti
from scripts.extend_exchange_data import DAILY, daily_rows
from scripts.collect_global_industry import DOSM, landing_links, parse_release
from scripts.collect_inventory_and_macro import exchange_jobs, retrieve_exchange
from scripts.snapshot_rubber_risk import SOURCE as GDACS, normalize


HOLIDAYS = "https://www.shfe.com.cn/services/calenderandholidays/holiday/"
ANRPC = "https://www.anrpc.org/media/news-from-secretariat"
HOLIDAY_RANGE = re.compile(r"(\d{1,2})月(\d{1,2})日(?:（[^）]+）)?至"
                           r"(\d{1,2})月(\d{1,2})日(?:（[^）]+）)?休市")
NEWS_DATE = re.compile(r"\d{1,2}\s+[A-Za-z]{3,9}\s+20\d{2}")


def archive(cache, file, url, params=None):
    cache.mkdir(parents=True, exist_ok=True)
    payload, meta = fetch(cache, file, url, params)
    path = cache / file
    if not path.exists():
        path.write_bytes(payload)
        path.with_suffix(".source.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
    return payload, meta, path


def holiday_ranges(payload, year):
    page = html.fromstring(payload)
    title = f"{year}年休市安排"
    for heading in page.xpath("//*[contains(@class, 'article_title')]"):
        if heading.text_content().strip() != title:
            continue
        body = re.sub(r"\s+", "", heading.getparent().text_content())
        ranges = [(date(year, int(a), int(b)), date(year, int(c), int(d)))
                  for a, b, c, d in HOLIDAY_RANGE.findall(body)]
        if len(ranges) >= 6 and all(start <= end for start, end in ranges):
            return ranges
    raise ValueError(f"上期所尚无可解析的 {year} 年休市公告")


def required_sessions(first, through, holidays):
    days = pd.date_range(first + timedelta(days=1), through)
    return [day.date() for day in days
            if day.weekday() < 5 and not any(a <= day.date() <= b for a, b in holidays)]


def fetch_exchange(base, through, market_clock, out):
    out.mkdir(parents=True, exist_ok=True)
    frame = pd.read_csv(base, parse_dates=["date"])
    seen = frame["date"].max().date()
    if seen > through:
        raise ValueError("行情种子晚于本次截止日")
    official, calmeta, calpath = archive(out / "raw", "shfe_holidays.html", HOLIDAYS)
    if through == seen:
        sessions = []
    else:
        closed = [period for year in range(seen.year, through.year + 1)
                  for period in holiday_ranges(official, year)]
        sessions = required_sessions(seen, through, closed)
    calendar = dict(url=HOLIDAYS, calendar_sha256=calmeta["sha256"], calendar_path=str(calpath))
    rows, published = [], []
    gaps = []
    for target in sessions:
        day = target.strftime("%Y%m%d")
        reports, failures = {}, {}
        for product, pattern in DAILY.items():
            url = pattern.format(day=day)
            try:
                payload, meta, path = archive(out / "raw", f"{product}_{day}.json", url)
                document = json.loads(payload)
                entries = daily_rows(document, day, product)
                available = pd.to_datetime(document["update_date"], format="%Y%m%d %H:%M:%S").tz_localize(
                    "Asia/Shanghai")
                if available > market_clock:
                    raise ValueError("日报发布时间晚于本次截止")
                if len(entries) < 8 or len({row[2] for row in entries}) != len(entries):
                    raise ValueError("合约覆盖不足或存在重复")
                reports[product] = (entries, {
                    "url": url, "product": product, "session": day, "rows": len(entries),
                    "published_local": document["update_date"], "sha256": meta["sha256"],
                    "raw": str(path), "retrieved_at_utc": meta["retrieved_at_utc"],
                })
            except (requests.RequestException, ValueError, KeyError) as error:
                failures[product] = str(error)
        if failures:
            gaps.append({"session": target.isoformat(), "feeds": failures})
            break
        for entries, sources in reports.values():
            rows.extend(entries)
            published.append(sources)
    if not rows:
        return base, published, gaps, calendar
    new = pd.concat([frame, pd.DataFrame(rows, columns=frame.columns)], ignore_index=True)
    new = new.sort_values(["date", "contract"])
    if (new.duplicated(["date", "contract"]).any() or new[["volume", "open_interest"]].lt(0).any().any()):
        raise ValueError("行情主键重复或出现非法交易量")
    destination = (out / "exchange_contracts.csv").resolve()
    new.to_csv(destination, index=False)
    original = base.with_suffix(".sources.json")
    manifest = {"base": json.loads(original.read_bytes()), "base_sha256": sha256(base.read_bytes()).hexdigest(),
                "daily": published, "calendar": calendar, "rows": len(new),
                "first_trade_date": new["date"].min().date().isoformat(),
                "last_trade_date": new["date"].max().date().isoformat(), "gaps": gaps}
    destination.with_suffix(".sources.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return destination, published, gaps, calendar


SERIES = {
    "usd_cny": ("美元兑人民币", "汇率", "人民币/美元", "日", "ECB", 5),
    "wti": ("WTI 原油现货", "能源", "美元/桶", "日", "EIA", 8),
    "tsr20": ("国际 TSR20 月均价", "国际胶价", "美元/千克", "月", "世界银行", 55),
    "rss3": ("国际 RSS3 月均价", "国际胶价", "美元/千克", "月", "世界银行", 55),
}


def collect_numeric(source, cutoff, root):
    inputs = {
        "ecb": ("ecb.csv", ECB, {"startPeriod": "2019-12-01", "endPeriod": cutoff.isoformat(), "format": "csvdata"},
                lambda raw: {"usd_cny": ecb_cross(raw)}),
        "eia": ("wti.xls", EIA, None, lambda raw: {"wti": wti(raw)}),
        "pink": ("pink.xlsx", WORLD_BANK, None, world_bank),
    }
    filename, url, params, parser = inputs[source]
    payload, meta, raw = archive(root / "raw", filename, url, params)
    result = []
    for ident, frame in parser(payload).items():
        name, group, unit, frequency, publisher, expiry = SERIES[ident]
        frame = frame.copy()
        frame["value"] = pd.to_numeric(frame["value"], errors="coerce")
        frame["observation_date"] = pd.to_datetime(frame["observation_date"])
        frame = frame.loc[frame["observation_date"].le(pd.Timestamp(cutoff))].sort_values("observation_date")
        if "available_date" in frame:
            frame = frame.loc[frame["available_date"].le(pd.Timestamp(cutoff))]
        valid = frame.dropna(subset=["value"])
        if (len(valid) < 2 or frame["observation_date"].duplicated().any()
                or not valid["value"].map(isfinite).all()):
            raise ValueError(f"无有效数据或日期重复：{ident}")
        # Blank rows before the first reported observation are outside this series' coverage.
        frame = frame.loc[frame["observation_date"].ge(valid["observation_date"].iloc[0])]
        output = (root / f"{ident}.csv").resolve()
        frame.to_csv(output, index=False)
        previous, latest = valid.iloc[-2:].to_dict("records")
        last = latest["observation_date"]
        period_end = last + pd.offsets.MonthEnd() if frequency == "月" else last
        result.append(dict(id=ident, name=name, category=group, publisher=publisher, frequency=frequency,
                           unit=unit, first=valid["observation_date"].iloc[0].date().isoformat(),
                           last=last.date().isoformat(), value=float(latest["value"]),
                           delta_pct=100 * (float(latest["value"]) / float(previous["value"]) - 1)
                           if previous["value"] else None, count=len(frame),
                           missing_pct=100 * (len(frame) - len(valid)) / len(frame), stale_after_days=expiry,
                           period_end=period_end.date().isoformat(),
                           availability=str(latest["available_date"].date()) if "available_date" in latest else None,
                           use="市场模型汇率组。历史可用日采用次日规则，修订历史不完整"
                           if ident == "usd_cny" else "首页观察。WTI 与 TSR20 在独立滞后敏感性中测试",
                           cleaned=str(output), raw=str(raw), source=meta["url"], sha256=meta["sha256"],
                           retrieved_at=meta["retrieved_at_utc"]))
    return result


def collect_dosm(cutoff, root):
    index, _, _ = archive(root / "raw", "dosm_index.html", DOSM)
    links = sorted((item for item in landing_links(index) if item[0] < cutoff), reverse=True)[:6]
    records = []
    for publication, url, title in links:
        raw, meta, path = archive(root / "raw", f"dosm_{publication:%Y%m%d}.html", url)
        month, fields = parse_release(raw, publication, title)
        for field, amount in fields.items():
            records.append(dict(series_id=f"my_nr_{field}_t", observation_date=month.isoformat(),
                value=amount, published_at=publication.isoformat(),
                available_at=(publication + timedelta(days=1)).isoformat(),
                source=url, ingested_at=meta["retrieved_at_utc"], revision_id=meta["sha256"], raw=str(path)))
    if not records:
        raise ValueError("DOSM 近六期原刊无可解析记录")
    labels = {"production":"马来西亚天然胶产量", "exports":"马来西亚天然胶出口",
              "imports":"马来西亚天然胶进口", "domestic_consumption":"马来西亚天然胶国内消费",
              "stocks":"马来西亚天然胶库存"}
    rows = []
    for ident, group in pd.DataFrame(records).groupby("series_id"):
        group = group.sort_values(["observation_date", "published_at"]).drop_duplicates("observation_date", keep="last")
        output = (root / f"{ident}.csv").resolve()
        group.drop(columns="raw").to_csv(output, index=False)
        latest = group.iloc[-1]
        first = group["observation_date"].iloc[0]
        expected = pd.Period(latest["observation_date"], freq="M").ordinal - pd.Period(first, freq="M").ordinal + 1
        number = float(latest["value"])
        before = float(group.iloc[-2]["value"]) if len(group) > 1 else 0
        name = labels.get(ident.removeprefix("my_nr_").removesuffix("_t"))
        if name:
            rows.append(dict(id=ident, name=name, category="产业基本面", publisher="马来西亚统计局", frequency="月",
                             unit="吨", first=first, last=latest["observation_date"], value=number,
                             delta_pct=100*(number/before-1) if before else None, count=len(group),
                             missing_pct=100*(expected-len(group))/expected, stale_after_days=85,
                             period_end=latest["observation_date"], availability=latest["available_at"],
                             published_at=latest["published_at"],
                             use="首刊用于产业基本面严格回放。首页稳健预测未使用",
                             cleaned=str(output), raw=latest["raw"], source=latest["source"],
                             sha256=latest["revision_id"], retrieved_at=latest["ingested_at"]))
    if not rows:
        raise ValueError("DOSM 公告缺少已验证的字段")
    return rows


def collect_inventory(tape, cutoff, root):
    raw = root / "raw"
    raw.mkdir(parents=True, exist_ok=True)
    dates = pd.read_csv(tape, parse_dates=["date"], usecols=["date"])["date"].unique()
    recent = pd.DatetimeIndex(dates).sort_values()
    recent = recent[recent <= pd.Timestamp(cutoff)][-24:]
    jobs = [job for job in exchange_jobs(recent, recent[-3])
            if job.kind == "daily" or job.date.to_period("W-FRI").end_time.date() <= cutoff]

    def read_one(job):
        try:
            rows, missing = retrieve_exchange(raw, job)
            rows = [dict(row, raw=str((raw / job.id).resolve())) for row in rows]
            return rows, [f"{job.id}: {', '.join(missing)}"] if missing else []
        except (requests.RequestException, ValueError, OSError, KeyError, IndexError) as error:
            return [], [f"{job.id}: {error}"]

    with ThreadPoolExecutor(max_workers=4) as executor:
        retrieved = list(executor.map(read_one, jobs))
    rows = [row for results, _ in retrieved for row in results]
    errors = [item for _, problems in retrieved for item in problems]
    if not rows:
        raise ValueError("国内周度库存与日仓单无有效数据：" + "; ".join(errors))
    names = {
        "nr_weekly_stock": "NR 周度交易所库存", "ru_weekly_stock": "RU 周度交易所库存",
        "nr_daily_warrant": "NR 日仓单", "ru_daily_warrant": "RU 日仓单",
    }
    series = []
    for ident, group in pd.DataFrame(rows).groupby("series_id"):
        if ident not in names:
            continue
        group = group.sort_values("observation_time")
        output = (root / f"{ident}.csv").resolve()
        group.drop(columns="raw").to_csv(output, index=False)
        latest = group.iloc[-1]
        frequency = "周" if "weekly" in ident else "日"
        opportunities = sum((job.kind == "weekly" and frequency == "周") or
                            (job.kind == "daily" and job.product == ident[:2] and frequency == "日")
                            for job in jobs)
        series.append(dict(id=ident, name=names[ident], category="仓单与库存", publisher="上期所 / 上期能源",
                           unit="吨", frequency=frequency, first=group["observation_time"].iloc[0],
                           last=latest["observation_time"], value=float(latest["value"]), count=len(group),
                           missing_pct=100*(opportunities-len(group))/max(1,opportunities),
                           stale_after_days=13 if frequency=="周" else 6, period_end=latest["observation_time"],
                           availability=None, use="首发时点待核验，仅作行情监测和独立滞后敏感性",
                           cleaned=str(output), raw=latest["raw"], source=latest["source_url"],
                           retrieved_at=latest["ingested_at"], sha256=latest["revision_id"]))
    return series, errors


def anrpc_headlines(payload, cutoff):
    page = html.fromstring(payload)
    entries = {}
    for link in page.xpath('//a[contains(@href, "/newsla/")]'):
        url = urljoin(ANRPC, link.get("href"))
        if urlsplit(url).hostname not in {"anrpc.org", "www.anrpc.org"}:
            continue
        for card in link.iterancestors():
            if "wixui-repeater__item" not in card.get("class", "").split():
                continue
            heads = card.xpath(".//h1|.//h2|.//h3|.//h4|.//h5|.//h6")
            dates = card.xpath(".//text()")
            matches = [str(text).strip() for text in dates if NEWS_DATE.fullmatch(str(text).strip())]
            if heads and matches:
                period = pd.to_datetime(matches[0].replace("Sept ", "Sep "), dayfirst=True).date()
                if period <= cutoff:
                    title = " ".join(heads[0].text_content().split())
                    category = "供需统计" if "Statistical Report" in title else "行业公告"
                    entries[url] = dict(title=title, published_at=period.isoformat(), source=url,
                                        category=category, publisher="ANRPC")
            break
    if not entries:
        raise ValueError("ANRPC 公告列表无可核验的日期及标题")
    return sorted(entries.values(), key=lambda row: row["published_at"], reverse=True)


def collect_events(source, cutoff, now, root):
    if source == "anrpc":
        payload, meta, raw = archive(root / "raw", "anrpc.html", ANRPC)
        items = anrpc_headlines(payload, cutoff)
        feed_count = len(items)
    else:
        payload, meta, raw = archive(root / "raw", "gdacs.xml", GDACS)
        events, feed_count = normalize(payload, min(now, pd.Timestamp(cutoff + timedelta(days=1), tz="Asia/Shanghai")))
        if not feed_count:
            raise ValueError("GDACS 公报无可识别条目")
        latest = events.sort_values("last_updated_at").drop_duplicates(["event_id", "event_type"], keep="last")
        labels = {"FL": "洪涝", "TC": "热带气旋", "DR": "干旱"}
        items = [{"title": f"{row.country} · {labels.get(row.event_type, row.event_type)}",
                  "published_at": row.published_at.isoformat(), "source": row.source,
                  "category": f"产区天气监测 · {row.alert_level}", "publisher": "GDACS"}
                 for row in latest.itertuples()]
    output = (root / "events.json").resolve()
    output.write_text(json.dumps(items, ensure_ascii=False, indent=2), encoding="utf-8")
    return items, dict(source=meta["url"], raw=str(raw), cleaned=str(output),
                       sha256=meta["sha256"], retrieved_at=meta["retrieved_at_utc"], count=feed_count)
