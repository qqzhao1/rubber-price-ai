import unittest

import pandas as pd

from scripts.collect_inventory_and_macro import (
    ecb_observations, exchange_jobs, macro_assumption_lag, observation, parse_week_or_warrant_html, parse_week_or_warrant_json,
)


class OfficialFactorControls(unittest.TestCase):
    def test_weekly_json_total_retains_stock_and_warrant_separately(self):
        raw = """{"report_date":"20251114","update_date":"20251114 15:22:01",
          "o_cursor":[{"VARNAME":"天然橡胶$$Rubber","ROWSTATUS":"0","WGHTUNIT":"2","SPOTWGHTS":50,"WRTWGHTS":10},
                      {"VARNAME":"天然橡胶$$Rubber","ROWSTATUS":"2","WGHTUNIT":"2","SPOTWGHTS":99,"WRTWGHTS":23}],
          "o_cursorine":[{"VARNAME":"20号胶$$TSR 20","ROWSTATUS":2,"WGHTUNIT":"2","SPOTWGHTS":30,"WRTWGHTS":2}]}
        """.encode()
        result, update = parse_week_or_warrant_json(raw, pd.Timestamp("2025-11-14"), True)
        self.assertEqual(result, {"ru_weekly_stock": 99, "ru_weekly_warrant": 23,
                                  "nr_weekly_stock": 30, "nr_weekly_warrant": 2})
        self.assertEqual(update, "2025-11-14T15:22:01+08:00")

    def test_factory_row_does_not_double_count_warehouse_or_drop_zero(self):
        raw = """<p>2026-12-04 报表</p>
        <table><tr><td colspan="3">20号胶(仓库)</td><td>单位：吨</td></tr>
        <tr><td colspan="2">总计</td><td>3,628</td><td>-101</td></tr></table>
        <table><tr><th>地区</th><th>厂库</th><th>期货</th><th>增减</th></tr>
        <tr><td colspan="3">20号胶(厂库)</td><td>单位：吨</td></tr>
        <tr><td>泰国</td><td>泰华树胶</td><td>0</td><td>0</td></tr></table>""".encode()
        result, update = parse_week_or_warrant_html(raw, pd.Timestamp("2026-12-04"), False)
        self.assertEqual(result, {"nr_daily_warrant": 3628, "nr_factory_daily_warrant": 0})
        self.assertIsNone(update)

    def test_weekly_html_warehouse_and_factory_columns_are_distinct(self):
        raw = """<p>2026-12-04 报表</p>
        <table><tr><td colspan="10">20号胶(仓库)</td><td>单位：吨</td></tr>
        <tr><td colspan="2">总计</td><td>4435</td><td>3629</td><td>4535</td><td>3628</td><td>100</td>
        <td>-1</td><td>391371</td><td>391372</td><td>1</td></tr></table>
        <table><tr><td colspan="7">20号胶(厂库)</td><td>单位：吨</td></tr>
        <tr><td>泰国</td><td>名称</td><td>2</td><td>9</td><td>7</td><td>20000</td><td>20000</td><td>0</td>
        </tr></table>""".encode()
        result, _ = parse_week_or_warrant_html(raw, pd.Timestamp("2026-12-04"), True)
        self.assertEqual(result, {"nr_weekly_stock": 4535, "nr_weekly_warrant": 3628,
                                  "nr_factory_weekly_warrant": 9})

    def test_rejects_mismatched_report_date(self):
        with self.assertRaisesRegex(ValueError, "unexpected date"):
            parse_week_or_warrant_html(b"<p>2026-12-03</p>", pd.Timestamp("2026-12-04"), False)

    def test_closed_week_friday_uses_last_real_trade_and_routes_by_format(self):
        dates = pd.to_datetime(["2025-11-13", "2025-11-17", "2025-11-18", "2025-11-21"])
        jobs = list(exchange_jobs(dates, pd.Timestamp("2025-11-17")))
        self.assertEqual([(str(j.date.date()), j.fmt) for j in jobs if j.kind == "weekly"],
                         [("2025-11-13", "json"), ("2025-11-21", "html")])
        self.assertEqual([(j.product, j.fmt) for j in jobs if j.kind == "daily"],
                         [(None, "json"), ("ru", "html"), ("nr", "html"), ("ru", "html"), ("nr", "html")])

    def test_assumed_availability_is_not_first_release(self):
        meta = {"ingested_at": "2026-12-05T03:00:00+00:00", "sha256": "test", "source_url": "https://test"}
        row = observation("2020-01-03", "nr_weekly_stock", 250, "metric ton", "", "SHFE", meta,
                          "historical", pd.Timedelta(days=1), "2020-01-03T20:00:00+08:00")
        self.assertEqual(row["sensitivity_available_at"], "2020-01-04T00:00:00+08:00")
        self.assertEqual(row["source_updated_at"], "2020-01-03T20:00:00+08:00")
        self.assertEqual(row["available_at"], meta["ingested_at"])
        self.assertIsNone(row["published_at"])

    def test_crosses_use_same_day_and_known_currency_direction(self):
        quotes = b"TIME_PERIOD,CURRENCY,OBS_VALUE\n2026-12-03,USD,1.2\n2026-12-03,CNY,8.4\n2026-12-03,THB,38.4\n"
        meta = {"ingested_at": "2026-12-05T03:00:00+00:00", "sha256": "test", "source_url": "https://test"}
        result = {row["series_id"]: row["value"] for row in ecb_observations(quotes, meta)}
        self.assertAlmostEqual(result["usd_cny"], 7)
        self.assertAlmostEqual(result["usd_thb"], 32)


    def test_oil_and_pink_lags_apply_to_different_observation_grains(self):
        month = pd.Timestamp("2026-11-01")
        self.assertEqual(month + macro_assumption_lag(month, True), pd.Timestamp("2027-01-14"))
        self.assertEqual(month + macro_assumption_lag(month, False), pd.Timestamp("2026-11-15"))
