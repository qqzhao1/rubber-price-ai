# 天然橡胶 10CV 价格预测与采购辅助决策

面向制造企业的天然橡胶市场行情、价格预测、滚动回测和采购风险监测项目。

已实现以 20 号胶 NR 期货结算指数为目标的历史行情采集和滚动回测。获得可比的 10CV 报价后，再验证价格映射并校准预测。

| 目录 | 用途 |
| --- | --- |
| `backend/` | 数据采集、预测、回测与服务接口 |
| `frontend/` | 团队可视化界面 |
| `configs/` | 可纳入版本控制的配置 |
| `scripts/`、`tests/` | 运行脚本与测试 |
| `docs/`、`experiments/` | 技术文档与实验设计 |

阶段安排见 [TASKS.md](TASKS.md)。本地完整需求保存为 `PROJECT_SPEC.md`。企业数据、密钥和生成的模型文件采用本地存储。

## 打开持续更新的本机工作台

```powershell
python -m backend.dashboard
python -m scripts.refresh_workbench --force
.\scripts\register_workbench_refresh.ps1
```

主入口为 [本机采购工作台](http://127.0.0.1:8765)。选择「全球数据中心」可即时更新并核对来源、观测日期和日志。Windows 计划任务使用本地登录账号，在北京时间 08:20 和 17:30 检查。已有快照和签发记录是续跑基础，新批次保存在 `data/workbench_live/`。 [本轮数据、模型和调度验收](docs/workbench_iteration.md)

## 运行回测

在仓库根目录使用 Python 3.12 执行。历史数据从交易所下载到本地，首次下载约需数百 MB。以不同的 `--cache` 目录保存不同日期的原始数据快照。

```powershell
python -m pip install -r requirements-backtest.txt
python scripts/collect_exchange_data.py --through 2026-11-30
python -m unittest discover -s tests -v
python -m backend.backtesting.rolling
python -m backend.backtesting.rolling --window-years 0 --out data/backtests/nr_window_0
python -m backend.backtesting.rolling --window-years 5 --out data/backtests/nr_window_5
```

`--window-years 0` 表示扩展训练窗口，默认使用最近 3 年。逐次预测、各期限评估和数据质量摘要保存在 `data/backtests/`。首轮实测结论见 [NR 滚动回测报告](reports/NR滚动回测_2026-11-30.md)。
## 调优、独立测试和最新预测

本轮使用上期能源 NR 连续结算收益指数，预测 7、14、30、60、90 自然日后的指数。先用 2024—2025 验证期选择参数，再单独评价 2026 年的历史测试期。数据截止于 2026-12-03，各期限测试末日随到期规则变化。单位为指数点。回测、测试和最新预测均可仅用本地 Python 运行。

已有 11 月 30 日基础快照时，从第 2 条命令开始。新的 World Bank 月度文件通过本轮采集器的更新入口获取。复现时使用新的因素快照目录，避免混用先前的 URL 版本。

```powershell
python scripts/collect_exchange_data.py --through 2026-11-30
python -m scripts.extend_exchange_data --sessions 2026-12-01 2026-12-02 2026-12-03 --cache data/raw/daily_20261203 --out data/clean/exchange_contracts_20261203.csv
python -m scripts.collect_factors --through 2026-12-03 --cache data/raw/factors_repro_20261203 --out data/clean/factors_repro_20261203
python -m unittest discover -s tests -v
python -m backend.backtesting.experiment --input data/clean/exchange_contracts_20261203.csv --fx data/clean/factors_repro_20261203/usd_cny.csv --out data/backtests/nr_20261203
python -m scripts.plot_backtest data/backtests/nr_20261203
```

使用 `--only ecb` 可仅采集回测需要的汇率。运行前备份希望保留的生成结果，或指定新的 `--out` 目录。源站历史可能修订，要重现同一次实验应复用已存的原始快照，并核对 `config.json` 里的指纹。

| 输出 | 对应内容 |
| --- | --- |
| `config.json`、`validation_selection.json` | 数据和来源清单指纹、候选参数、测试前冻结选择 |
| `validation_predictions.csv`、`test_predictions.csv` | 第一阶段验证逐次预测与独立测试逐次预测 |
| `validation_metrics.csv`、`test_metrics.csv` | 完整模型指标、训练耗时和推理耗时 |
| `test_metrics_by_regime.csv`、`test_metrics_nonoverlap.csv` | 市场波动分组及非重叠观察 |
| `latest_forecasts.csv`、`test_intervals.csv` | 最新预测、经验区间、方向概率及历史区间验收 |
| `actual_vs_forecast.png`、`algorithm_mae_30d.png`、`horizon_skill_heatmap.png` | 实际与预测曲线、算法对比、期限热力图 |

详细口径与结果见 [回测规范](docs/backtest_protocol.md)、[选型报告](docs/model_selection.md) 和 [数据源审计](docs/data_source_audit.md)。`PROJECT_SPEC.md` 采用本地完整版本。团队可从 README、TASKS 和 PROGRESS 查阅公开开发文档。
## 采购图表、区间与前瞻台账

2026-12-05 实跑保存在 `data/backtests/nr_business_live_20261205/`，打开 `index.html` 可选择 16 个模型和五个期限。新增 NR/RU 嵌套实验保存在 `data/backtests/nr_ru_nested_20261205/`，相应未来预测及图在 `data/backtests/nr_ru_delivery_20261205/`。原始实验 `nr_20261203` 用作参数与历史快照依据。

```powershell
python -m scripts.extend_exchange_data --base data/clean/exchange_contracts_20261203.csv --sessions 2026-12-04 --cache data/raw/daily_20261204 --out data/clean/exchange_contracts_20261204.csv
python -m backend.backtesting.business_run --run data/backtests/nr_20261203 --input data/clean/exchange_contracts_20261203.csv --fx data/clean/factors_20261203/usd_cny.csv --live-input data/clean/exchange_contracts_20261204.csv --out data/backtests/nr_business_live_20261205
python -m backend.backtesting.multifactor --run data/backtests/nr_20261203 --input data/clean/exchange_contracts_20261203.csv --fx data/clean/factors_20261203/usd_cny.csv --wti data/clean/factors_20261203/wti.csv --tsr20 data/clean/pink_20261204/tsr20.csv --out data/backtests/nr_ru_nested_20261205
python -m backend.backtesting.market_delivery --run data/backtests/nr_20261203 --input data/clean/exchange_contracts_20261203.csv --live-input data/clean/exchange_contracts_20261204.csv --fx data/clean/factors_20261203/usd_cny.csv --wti data/clean/factors_20261203/wti.csv --tsr20 data/clean/pink_20261204/tsr20.csv --nested data/backtests/nr_ru_nested_20261205 --out data/backtests/nr_ru_delivery_20261205
python -m backend.backtesting.ledger --db data/forward/nr.sqlite3 --export data/forward/prediction_ledger.csv record --run data/backtests/nr_business_live_20261205 --version nr-v1-adaptive
python -m scripts.nr_publications data/clean/exchange_contracts_20261204.sources.json data/forward/nr_publications.csv
python -m backend.backtesting.ledger --db data/forward/nr.sqlite3 --export data/forward/prediction_ledger.csv --metrics data/forward/rolling_metrics.csv settle --index data/backtests/nr_business_live_20261205/market_series.csv --published data/forward/nr_publications.csv
```

正式重跑请指定新的输出目录，前瞻签发命令会拒绝已到期节点。正在运行的交易日用更新且完整的官方日结快照，回填必须有对应日报发布时刻。看板连接当前文件结果，任务调度等待部署。业务结论见 [采购监测](docs/business_validation_20261205.md)。

新版预测可通过独立的 --live-fx 参数接收新采集的 ECB 快照，只影响签发时点，不改写历史回放。

## 企业阶段工作台及新实验

在已生成上一轮 NR/RU 快照的仓库根目录运行以下命令。参考价结果、因子和校准的输出路径必须为新的目录。首次运行列出的历史快照和现有台账已经保存在本机。切换到同日重跑时，保留原签发时间与原记录。

```powershell
python -m backend.backtesting.reference_price --business data/backtests/nr_business_live_20261205 --nested data/backtests/nr_ru_nested_20261205 --delivery data/backtests/nr_ru_delivery_20261205 --out data/backtests/market_reference_20261205 --ledger-db data/forward/nr.sqlite3 --ledger-export data/forward/prediction_ledger.csv
python -m scripts.collect_inventory_and_macro --tape data/clean/exchange_contracts_20261204.csv --start 2020-01-01 --through 2026-12-04 --daily-start 2026-09-01 --cache data/raw/driver_archive_20261205 --out data/clean/driver_archive_20261205 --workers 6
python -m scripts.replay_inventory_sensitivity --run data/backtests/nr_20261203 --input data/clean/exchange_contracts_20261203.csv --fx data/clean/factors_20261203/usd_cny.csv --observations data/clean/driver_archive_20261205/observations.csv --out data/backtests/nr_factor_sensitivity_20261205
python -m backend.backtesting.calibration_trial --validation data/backtests/nr_20261203/validation_predictions.csv --business data/backtests/nr_business_live_20261205 --out data/backtests/nr_calibration_20261205
python -m scripts.decision_cycle --db data/forward/nr.sqlite3 --market data/backtests/nr_business_live_20261205/market_series.csv --manifest data/clean/exchange_contracts_20261204.sources.json --reference data/backtests/market_reference_20261205 --report data/backtests/market_reference_20261205/enterprise_report.md --export data/forward/prediction_ledger.csv --metrics data/forward/rolling_metrics.csv
python -m backend.dashboard --reference data/backtests/market_reference_20261205 --business data/backtests/nr_business_live_20261205 --nested data/backtests/nr_ru_nested_20261205 --delivery data/backtests/nr_ru_delivery_20261205 --ledger data/forward/prediction_ledger.csv --factor-metrics data/clean/driver_archive_20261205/coverage.csv --factor-replay data/backtests/nr_factor_sensitivity_20261205/metrics.csv --calibration data/backtests/nr_calibration_20261205
```

工作台地址为 [本机采购工作台](http://127.0.0.1:8765)。服务监听本机，目录限制见 `backend/dashboard.py`。期货结算、指数映射参考价、到期所选合约直接预测及 10CV 企业采购价各有独立口径。可在工作台下载逐模型历史和未来 PNG/SVG。已有授权人员在部署或定时调用前，应配置官方快照更新与企业访问控制。 [企业阶段验收](docs/enterprise_release_20261205.md)

### 递归路径、采购策略与完整工作台

```powershell
python -m backend.backtesting.recursive_path --market data/backtests/nr_business_live_20261205/market_series.csv --out data/backtests/nr_recursive_path_20261205
python -m backend.procurement --market data/backtests/nr_business_live_20261205/market_series.csv --predictions data/backtests/nr_ru_nested_20261205/predictions.csv --out data/backtests/procurement_scenarios_20261205
python -m scripts.decision_cycle --db data/forward/nr.sqlite3 --market data/backtests/nr_business_live_20261205/market_series.csv --manifest data/clean/exchange_contracts_20261204.sources.json --reference data/backtests/market_reference_20261205 --report data/backtests/market_reference_20261205/enterprise_report.md --export data/forward/prediction_ledger.csv --metrics data/forward/rolling_metrics.csv --cost-csv data/backtests/market_reference_20261205/cost_scenarios.csv --strategy-metrics data/backtests/procurement_scenarios_20261205/metrics.csv --tons 100 --change 3
python -m backend.dashboard --reference data/backtests/market_reference_20261205 --business data/backtests/nr_business_live_20261205 --nested data/backtests/nr_ru_nested_20261205 --delivery data/backtests/nr_ru_delivery_20261205 --ledger data/forward/prediction_ledger.csv --factor-metrics data/clean/driver_archive_20261205/coverage.csv --factor-replay data/backtests/nr_factor_sensitivity_20261205/metrics.csv --calibration data/backtests/nr_calibration_20261205 --midterm-metrics data/backtests/nr_recursive_path_20261205/metrics.csv --midterm-path data/backtests/nr_recursive_path_20261205/future_paths.csv --simulation data/backtests/procurement_scenarios_20261205/metrics.csv --quote-template templates/10cv_quotes.csv
python -m unittest discover -s tests -v
```

递归输出逐自然日生成。历史非交易日沿用最后一个结算，未来周末延续前一日，其他日期的预测是模型路径。采购回放采用 4 吨/交易日、3 个交易日交期等演示假设，并另列期末库存估值调整。空白 10CV 模板预留业务口径，填完后请保存到忽略目录 `data/` 中。

## 首页多模型专项

首页现并列保留稳健、Naive、多因素 AI 与已回放的融合，默认同时绘制稳健和 AI。当前行情快照和第一次签发记录均可通过台账核对。

从仓库根目录重新计算相同证据时，请使用新输出目录，或保留已有只读回放。

```powershell
python -m backend.backtesting.portfolio_replay --nested data/backtests/nr_ru_nested_20261205 --delivery data/backtests/nr_ru_delivery_20261205 --out data/backtests/nr_home_portfolio_20261205
python -m backend.backtesting.lightgbm_explain
python -m backend.backtesting.multi_family_trial
python -m unittest discover -s tests -v
```

首页服务默认从 `nr_home_portfolio_20261205`、`nr_lightgbm_90_explain_20261205` 和 `nr_multi_family_extended_20261206` 读取上述真实生成物。用 `--home-candidates`、`--home-explain` 指定其他对应实验目录时，预测起点必须匹配当前行情锚。用 `--home-family-trial` 可挂载同目标的其他因子实验。详细命令和边界见 [首页模型审计](docs/home_model_audit.md)、[专项验收](docs/workbench_model_comparison.md)、[90 天模型说明](docs/lightgbm_90_explanation.md)、[多算法回放](docs/multi_family_trial.md)。

## 全球产业基本面专项

本轮研究口径为 NR 收益指数与锚定的元/吨，实际 10CV 映射待企业数据。采集和授权见 [全球因素获取台账](docs/global_fundamentals_catalog.md)。核心回放与稳定性见 [基本面回放证据](docs/global_fundamentals_replay.md)。输出目录已存在时，复跑需更换 `--out`，原归档供结果核验。

```powershell
python -m scripts.collect_alfred_industry --through 2026-12-05 --out data/clean/alfred_industry_vintages_20261206
python -m scripts.collect_global_industry --as-of 2026-12-06 --reports --out data/clean/global_industry_extended_20261206
python -m scripts.collect_rubber_weather --through 2026-12-04 --cache data/raw/global_weather_20261206 --out data/clean/global_weather_weighted_20261206 --country-weighting production_2018 --charts
python -m backend.backtesting.fundamental_replay --scope strict --scope sensitivity --observations data/clean/alfred_industry_vintages_20261206/observations.csv --observations data/clean/global_industry_extended_20261206/observations.csv --observations data/clean/global_weather_weighted_20261206/observations.csv --observations data/clean/driver_archive_20261205/observations.csv --out data/backtests/nr_global_fundamentals_verified_20261206
python -m backend.backtesting.fundamental_replay --scope strict --missing-policy training_median --only-linear --observations data/clean/alfred_industry_vintages_20261206/observations.csv --observations data/clean/global_industry_extended_20261206/observations.csv --observations data/clean/global_weather_weighted_20261206/observations.csv --observations data/clean/driver_archive_20261205/observations.csv --out data/backtests/nr_fundamentals_coverage_20261206
python -m backend.backtesting.fundamental_replay --scope sensitivity --missing-policy training_median --only-linear --observations data/clean/alfred_industry_vintages_20261206/observations.csv --observations data/clean/global_industry_extended_20261206/observations.csv --observations data/clean/global_weather_weighted_20261206/observations.csv --observations data/clean/driver_archive_20261205/observations.csv --out data/backtests/nr_fundamentals_sensitivity_coverage_20261206
python -m backend.backtesting.monthly_rubber_benchmark --input data/clean/pink_20261204/tsr20.csv --through 2026-12-04 --out data/backtests/pink_tsr20_monthly_replay_20261206
python -m scripts.snapshot_rubber_risk --market data/backtests/nr_business_live_20261205/market_series.csv --out data/backtests/rubber_risk_20261206 --shock-pct -5 --shock-pct 0 --shock-pct 5
python -m unittest discover -s tests -v
```

90 天随机森林共样本核验可用 `python -m backend.backtesting.forest_forward --out data/backtests/rf_recheck`。已有前瞻记录见 [随机森林候选](docs/forest_forward_90.md)。企业工作台使用原启动命令即可读取当前验证摘要，`--fundamentals` 和 `--forest-forward` 可指定其他经验证的对应目录。
