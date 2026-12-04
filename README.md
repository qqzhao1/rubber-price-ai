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
