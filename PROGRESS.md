# 开发进度

## 2026-12-04 | 环境与数据闭环

- 按现有 `main` 分支续做。开始时工作区干净，`origin` 指向目标仓库，`git ls-remote --heads origin main` 返回原提交 `a717fc3`。网络偶有连接重置，HTTP/1.1 重试成功。
- Windows Python 3.12.8、Node 24.22.3、Git 2.56.0。CPU 为 Core Ultra 5 125U（12 核/14 线程），内存 15.52 GiB，系统报告 Intel Graphics。PATH 中未发现 Docker、Compose、npm 或 NVIDIA CLI。当前使用本地 CPU。
- 已安装采集依赖并验过原有 4 项单测。审查原有忽略规则，已覆盖本地需求文件、原始数据、企业数据、密钥和权重。
- 基于原行情快照追加 3 个交易日，重新跑通 ECB、EIA、世界银行和 NASA 的公开接口；单次原油和部分站点传输失败经重试或官方替代入口继续。具体入口、质量指标和授权限制见 [数据源审计](docs/data_source_audit.md)。
- 核心命令为 `python -m scripts.extend_exchange_data --sessions 2026-12-01 2026-12-02 2026-12-03 --cache data/raw/daily_20261203 --out data/clean/exchange_contracts_20261203.csv` 与 `python -m scripts.collect_factors --through 2026-12-03 --cache data/raw/factors_20261203 --out data/clean/factors_20261203`。目标覆盖 2020-01-02 至 2026-12-03。
- 本阶段成果为本地有源数据快照、汇率可用日规则和可重跑的采集器。模型调优、回测和区间验收接续记录。
