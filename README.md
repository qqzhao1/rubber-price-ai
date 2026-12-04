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
