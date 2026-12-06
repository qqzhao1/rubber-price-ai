# 天然橡胶产业数据与历史发布审计

采集截止北京时间 2026-12-06。数据为各来源自身口径的月度数值。马来西亚统计量用于研究区域供给、库存和贸易，美国轮胎产出指数为需求代理。两者分别建字段，现有市场价格仍用 NR 结算指数。

## 已取得带发布日期的记录

马来西亚统计局（DOSM）的目录和月报正文分别提供发布日期。程序要求二者一致，从当月正文取本月生产、月末库存与出口吨数。发布时间精确至日期，按马来西亚及北京时间相同的 UTC+8，统一用发布日期下一日作为 `available_at`。这些日期是官方历史公报证据，早于当前下载时间。观察日只用于区分统计月份。 [DOSM 历史月报目录](https://www.dosm.gov.my/portal-main/release-archive/2087deb0-7b4d-11ed-80ec-0cc47a9b694a)

| 数据 | 字段 | 已取得月份 | 首末观察月 | 区间缺期 | 发布日相距月末 |
| --- | --- | ---: | --- | ---: | --- |
| 马来西亚天然橡胶产量 | `my_nr_production_t` | 92 | 2017-11 至 2026-09 | 15 | 36–46 天，中位 43 天 |
| 马来西亚天然橡胶月末库存 | `my_nr_stocks_t` | 72 | 2019-01 至 2026-09 | 21 | 36–46 天，中位 42 天 |
| 马来西亚天然橡胶出口 | `my_nr_exports_t` | 74 | 2017-11 至 2026-09 | 33 | 36–46 天，中位 43 天 |
| 美国轮胎制造季调指数 | `us_tire_ip_sa` | 82 | 2018-12 至 2026-10 | 13 | ALFRED 每月 25 日快照，按北京时间 27 日入模 |

最近的 DOSM 公告在 2026-11-10 发布，2026-09 的天然橡胶产量 31,657 吨，出口 29,438 吨，月末库存 142,523 吨。缺期包含既有目录空月、部分旧公告缺少某项当月可读文字，以及网络请求失败。CSV 保留缺期，跨月变化计算需按同一月跨度显式核对。 [DOSM 2026 年 9 月公报](https://www.dosm.gov.my/portal-main/release-content/monthly-rubber-statisticse-sep2026)

美国轮胎制造指数来自美联储 G.17 和 ALFRED。已下载 83 个当历史日期快照，82 个快照包含上一月，最新是 2026 年 10 月的 68.3014。索引数字来自历史当时版本，取证日期为快照日，精确首发时间待补。独立 ALFRED 多系列采集用其各自标注的版本规则，两个轮胎指数采集字段避免重复计入同一模型。 [IPG32621S](https://fred.stlouisfed.org/series/IPG32621S) · [ALFRED 历史快照说明](https://alfred.stlouisfed.org/help/downloaddata)

## 数据取得与授权情况

| 来源、口径 | 实测状态 | 历史范围、授权及替代 |
| --- | --- | --- |
| DOSM 月度橡胶公报 | 历史目录及月报正文 HTTP 200。下载 103 个可读取月报页面，正文有 238 条产量、库存及出口。 | 免费公开市况，逐期口径和缺期见表。用作内部研究，整库再发布权限待核。 [月报目录](https://www.dosm.gov.my/portal-main/release-archive/2087deb0-7b4d-11ed-80ec-0cc47a9b694a) |
| DOSM 完整月报 PDF 与 ANRPC 表 | 请求 81 个可预测文件地址，67 个 HTTP 200，6 个 HTTP 404，8 个连接中断。59 个月主表用两项同月正文数值交叉确认。 | 马来西亚进口与国内消费各 59 个月，泰国、印尼、越南估计产量各 58 个月，中国估计产量 51 个月。首末观察限于 2021-01 至 2026-09。完整 PDF 初次上架日没有独立档案，PDF 独有字段仅用于敏感性。PDF 内跨国产量为估计值，本文不视作官方终值。 [2026 年 9 月完整月报](https://storage.dosm.gov.my/rubber/rubber_2026-09.pdf) |
| ANRPC 全球天然橡胶产量、消费与缺口 | 2026 年 7 月公开统计报告摘要 HTTP 200，可用于核对宏观背景。 | 摘要免费、范围有缺期且会讨论累计、修订与预测；完整月报有订阅入口。采购时优先索取 2019 年起逐月首发原值、原始发布时间、数据库更新频率及内部回测使用授权。临时用 DOSM 锁定区域供给。 [公开摘要](https://www.anrpc.org/newsla/anrpc-releases-monthly-nr-statistical-report-july-2026) · [订阅说明](https://www.anrpc.org/library/subscription-info) |
| IRSG | 官方报告入口 HTTP 200，未取得可读的连续逐月原始表。 | 值得并行咨询长历史供需、天然与合成分类、替换胎和库存，以及修订机制/使用授权。当前覆盖和价格未核。 [报告入口](https://www.rubberstudy.org/reports) |
| FAOSTAT QCL | 门户 HTTP 200，直接查询泰国天然橡胶年产量返回 HTTP 401，旧 API 超时，试探批量文件地址返回 403。 | 官方 API 有身份机制。年频较适用于生产结构与气象权重研究。须取到首发或历史快照再进入严格模型。 [官方 API](https://www.fao.org/faostat/en/docs/redoc-static.html) |
| 中国工信部、CAAM | 工信部汽车页与一期公报本机 HTTP 403。搜索可读取 2024-12 原公报及 2025-01-13 17:03 的日期。CAAM 请求超时。 | 中国汽车/新能源/商用车指标待拿到机器可读的逐月公报。美国轮胎产出可独立用作外部需求代理，终端需求和中国汽车指标仍缺。 [工信部样例](https://www.miit.gov.cn/gxsj/tjfx/zbgy/qc/art/2025/art_a8895b6aa6d449e2861d027b0d85a2dd.html) |
| UN Comtrade | 中国 2025-11 HS 4001 进口预览请求 HTTP 200，0 行。 | 预览空响应只反映本试探。应通过授权批量取数或海关逐月原表并核对原发布时间；当前贸易代理为马来西亚出口。 [实际请求](https://comtradeapi.un.org/public/v1/preview/C/M/HS?period=202511&reporterCode=156&cmdCode=4001&flowCode=M&partnerCode=0) |
| FRED/ALFRED | 无密钥 FRED 请求 HTTP 400。ALFRED 官方 CSV 返回 HTTP 200，带日期标识。 | 本轮使用允许的公开快照形式，记录原发布机构与 CSV 哈希。指数和归档日期本地保存，复用应注明出处。 [ALFRED 来源](https://alfred.stlouisfed.org/graph/alfredgraph.csv?id=IPG32621S&cosd=2020-01-01&coed=2023-04-01&vintage_date=2023-05-20) |

为补齐日常采购直接关心的数据，优先采购或共享中国橡胶进口月度实绩和库存的可追溯发布快照；优先要求 ANRPC 或 IRSG 提供同口径主产国产量、全球消费量及供需缺口。询价材料宜要求至少覆盖 2019 年至今、原始发布时间、修订版本、机器可读格式和企业内部模型使用权。完整天然橡胶统计仍需核对中国轮胎开工、青岛社会库存及东南亚至中国港口物流的时效性。

## 复算

当前使用本地 Python 的 `lxml==6.0.2`。完整 PDF 路线另需 `pypdf==7.2.0`。移除 `--cached-only` 时只请求未归档的文件。输出使用新目录可以保留原严谨回放用的冻结数据。

```powershell
python -m pip install lxml==6.0.2 pypdf==7.2.0
python -m scripts.collect_global_industry --as-of 2026-12-06 --cached-only
python -m scripts.collect_global_industry --as-of 2026-12-06 --cached-only --reports --out data/clean/global_industry_extended_20261206
python -m unittest discover -s tests -p test_global_industry.py -v
```

严格归档有 320 条记录。扩展归档有 1,773 条，含 1,453 条滞后敏感性。保留 `observations.csv`、`coverage.csv`、`manifest.json`、原始公报和逐文件 SHA-256。验证了扩展归档的 320 条严格记录与原表逐行一致、无重复序列月份、发布日期和可用日依次晚于观察期。仅敏感性 PDF 的 `published_at` 与 `available_at` 保留为空，真正用于实验的是 `sensitivity_available_at`，取同月公报日期后 7 个自然日。这样即使增加外部数据，严格回放也会排除时间证据尚欠缺的资料。
