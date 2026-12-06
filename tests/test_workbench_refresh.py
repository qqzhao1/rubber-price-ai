from datetime import date, datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import json
import unittest

import pandas as pd

from backend.backtesting.frozen_blend import evaluate
from backend.dashboard import active_options, collection_download
from scripts.refresh_workbench import market_through
from scripts.workbench_sources import holiday_ranges, required_sessions


class RefreshTest(unittest.TestCase):
    def test_sessions_respect_official_closures(self):
        ranges = ["1月1日（周四）至1月3日（周六）休市", "2月15日至2月23日休市",
                  "4月4日至4月6日休市", "5月1日至5月5日休市",
                  "6月19日至6月21日休市", "10月1日至10月7日休市"]
        page = ('<html><meta charset="utf-8"><section><div class="article_title">2026年休市安排</div>'
                + "。".join(ranges) + '</section></html>').encode()
        closed = holiday_ranges(page, 2026)
        self.assertEqual(required_sessions(date(2026, 9, 30), date(2026, 10, 9), closed),
                         [date(2026, 10, 8), date(2026, 10, 9)])
        with self.assertRaisesRegex(ValueError, "2027"):
            holiday_ranges(page, 2027)

    def test_beijing_cutoff_defers_before_settlement(self):
        cutoff = date(2026, 12, 7)
        self.assertEqual(market_through(cutoff, datetime(2026, 12, 7, 7, 59, tzinfo=timezone.utc)),
                         date(2026, 12, 6))
        self.assertEqual(market_through(cutoff, datetime(2026, 12, 7, 8, 0, tzinfo=timezone.utc)), cutoff)

    def test_bundle_switch_does_not_change_other_artifact_paths(self):
        base = SimpleNamespace(business=Path("archived"), home_explain=Path("archive_explanation"),
                               nested=Path("frozen"), ledger=Path("ledger.csv"))
        fresh = {key: key for key in ("business", "reference", "delivery", "home_candidates")}
        resolved = active_options(base, {"bundle": fresh})
        self.assertEqual(resolved.business, Path("business"))
        self.assertEqual(resolved.nested, Path("frozen"))
        self.assertEqual(base.business, Path("archived"))
        self.assertEqual(resolved.home_explain, base.home_explain)

    def test_collection_download_stays_in_refresh_root(self):
        with TemporaryDirectory() as folder:
            parent = Path(folder)
            root = parent / "live"
            root.mkdir()
            archived, outside = root / "rates.csv", parent / "outside.csv"
            archived.touch()
            outside.touch()
            state = {"stages": {"ecb": {"series": [{"id": "ecb", "cleaned": str(archived), "raw": str(outside)}]}}}
            (root / "state.json").write_text(json.dumps(state), encoding="utf-8")
            self.assertEqual(collection_download(root, "ecb", "cleaned"), archived.resolve())
            self.assertIsNone(collection_download(root, "ecb", "raw"))

    def test_2026_outcomes_cannot_change_frozen_selection(self):
        origins = pd.date_range("2025-01-01", periods=30, freq="7D").append(
            pd.date_range("2026-01-01", periods=12, freq="7D"))
        data = pd.DataFrame(dict(horizon_days=30, origin=origins, due=origins + pd.Timedelta(days=30),
            target=origins + pd.Timedelta(days=30), actual=103., origin_value=100., year=origins.year,
            naive=100., core=99., prediction=103., lightgbm_core=98.))
        _, frozen = evaluate(data)
        data.loc[data["year"].eq(2026), "actual"] = 300
        _, changed = evaluate(data)
        self.assertEqual(frozen, changed)
        self.assertEqual(frozen[30]["candidate"], "forest")


if __name__ == "__main__":
    unittest.main()
