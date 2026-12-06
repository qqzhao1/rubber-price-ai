"""Archive GDACS alerts and independent NR procurement stress scenarios."""

import argparse
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from hashlib import sha256
import json
from pathlib import Path
from urllib.request import urlopen
from xml.etree import ElementTree

import pandas as pd


SOURCE = "https://www.gdacs.org/xml/rss.xml"
COUNTRIES = {"CHN", "THA", "VNM", "IDN", "MYS", "CIV"}
TYPES = {"FL", "TC", "DR"}
NS = "{http://www.gdacs.org}"
FIELDS = ["event_id", "event_type", "country", "iso3", "alert_level", "event_start", "event_end",
          "published_at", "last_updated_at", "ingested_at", "revision_id", "source", "signal_status"]


def normalize(payload, now):
    events = ElementTree.fromstring(payload).findall("./channel/item")
    result = []
    for event in events:
        kind = event.findtext(NS + "eventtype", "").strip()
        iso = event.findtext(NS + "iso3", "").strip()
        country = event.findtext(NS + "country", "").strip()
        if kind not in TYPES or not COUNTRIES.intersection(iso.split(",")):
            continue
        published = parsedate_to_datetime(event.findtext("pubDate"))
        updated = parsedate_to_datetime(event.findtext(NS + "datemodified") or event.findtext("pubDate"))
        if max(published, updated) > now:
            continue
        start = parsedate_to_datetime(event.findtext(NS + "fromdate"))
        end = parsedate_to_datetime(event.findtext(NS + "todate"))
        alert = event.findtext(NS + "alertlevel")
        link = event.findtext("link").replace("http://", "https://", 1)
        version = sha256(ElementTree.tostring(event)).hexdigest()
        result.append(dict(event_id=event.findtext(NS + "eventid"), event_type=kind, country=country, iso3=iso,
                           alert_level=alert, event_start=start, event_end=end, published_at=published,
                           last_updated_at=updated, ingested_at=now, revision_id=version, source=link,
                           signal_status="future_dated_in_feed" if start > now else "reported"))
    return pd.DataFrame(result, columns=FIELDS).drop_duplicates(["event_id", "event_type", "revision_id"]), len(events)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--market", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--shock-pct", type=float, action="append", required=True)
    args = parser.parse_args()
    if any(not -100 < v < 100 for v in args.shock_pct):
        raise ValueError("Scenario percentage must be between -100 and 100")
    with urlopen(SOURCE, timeout=20) as response:
        payload = response.read()
    now = datetime.now(timezone.utc)
    signals, feed_count = normalize(payload, now)
    if not feed_count:
        raise ValueError("GDACS response has no recognizable feed entries")
    args.out.mkdir(parents=True, exist_ok=False)
    (args.out / "gdacs.xml").write_bytes(payload)
    signals.to_csv(args.out / "events.csv", index=False)
    anchor = pd.read_csv(args.market).iloc[-1]
    scenario = pd.DataFrame({"nr_anchor_date": anchor["date"], "nr_anchor_cny_t": anchor["nr_settle"],
                             "hypothetical_change_pct": args.shock_pct})
    scenario["stress_price_cny_t"] = (scenario["nr_anchor_cny_t"] *
                                    (1 + scenario["hypothetical_change_pct"] / 100)).round(2)
    scenario["interpretation"] = "manual stress assumption; no event effect or probability estimated"
    scenario.to_csv(args.out / "scenarios.csv", index=False)
    (args.out / "manifest.json").write_text(json.dumps({"ingested_at": now.isoformat(), "url": SOURCE,
        "attribution": "Global Disaster Awareness and Coordination System, GDACS",
        "sha256": sha256(payload).hexdigest(), "feed_entries": feed_count, "scoped_signals": len(signals),
        "scope": "country-level recent watch, not rubber-site exposure; independent of numerical forecasts"},
        indent=2), encoding="utf-8")
    print(f"{feed_count} published feed entries; {len(signals)} country/type watch records")


if __name__ == "__main__":
    main()
