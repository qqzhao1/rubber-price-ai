# 数据源核验 | 2026-12-04

通过的口径为请求取得数据文件并读取字段。仅取得页面、样本或空响应的来源列为候选。原始文件保存在本地，交易所、ECB、EIA、Pink Sheet 和 NASA 已采集序列保存来源地址和 SHA-256。下表缺失率按返回数据内空值计算，交易所不把节假日计入缺失。

## 可重复采集的来源

| 数据 | 实测状态、历史覆盖及缺失 | 频率、单位、发布规则 | 使用条件与替代 |
| --- | --- | --- | --- |
| 上期能源 NR 合约结算 | 档案与官方日报 HTTP 200。2020-01-02 至 2026-12-03，1,677 个交易日，20,114 条合约记录，保留记录结算价缺失 0% | 交易日，人民币/吨。12 月 1—3 日日报在中国时间 15:20–15:26 更新 | 公开查阅，分发许可待核实，原始行情本地存储。以 RU、SICOM TSR20、Pink Sheet 作为口径不同的备选 |
| 上期所 RU 合约结算 | 档案与官方日报 HTTP 200。同期 1,677 个交易日，16,770 条合约记录，保留记录结算价缺失 0% | 交易日，人民币/吨。同上，NR 与 RU 日期集合完全相同 | 同上。用作外部因子和替代基准 |
| ECB 交叉汇率 USD/CNY | SDMX CSV HTTP 200。2019-12-02 至 2026-12-03，1,795 组同日 CNY/EUR、USD/EUR，缺失 0% | 交易工作日，人民币/美元。欧洲通常 16:00 发布，盘后预测按下一自然日生效 | 公开参考汇率，注明 ECB 来源。替代 FRED 或中国外汇交易中心 |
| 世界银行 Pink Sheet RSS3 / TSR20 | 更新版 XLSX HTTP 200。RSS3 1960-01 至 2026-11 共 803 个有效月。TSR20 1999-01 至 2026-11 共 335 个有效月，在此区间缺失 0%，之前 468 月为空 | 月度均值，美元/千克。2026 年 11 月值于 12 月 3 日发布。建模须索引逐期发布及修订版本 | [世界银行数据条款](https://www.worldbank.org/en/about/legal/terms-of-use-for-datasets)要求署名并留意第三方例外。旧入口仍可访问，但读取到的月份仅截至 2024-12 |
| EIA WTI Cushing FOB | XLS HTTP 200，重试恢复。1986-01-02 至 2026-12-01，9,556 行，缺失 0% | 日度观测，美元/桶。需补齐每个观测值对应的公开发布批次及修订 | 公开 EIA 序列，记录来源。替代 Brent / FRED DCOILWTICO，本机 FRED 连接失败 |
| NASA POWER 泰国合艾单点 | JSON HTTP 200。2020-01-01 至 2026-12-03，2,529 日/变量，各 2 日填充值（0.079%），有效至 12 月 1 日 | 日度当地太阳时，降雨 mm/day，温度 °C。历史快照混合 MERRA2 / GEOSIT，首次可用时间尚未核验 | 公开 API，遵守 NASA POWER 引用要求。单点仅验证接口。Open-Meteo Archive 本机 TLS 失败，未来需按商业使用条款复查 |

- 合约档案和日报地址由采集清单给出。2026-12-03 对应 [上期能源日报](https://www.ine.cn/data/tradedata/future/dailydata/kx20261203.dat)、[上期所日报](https://www.shfe.com.cn/data/tradedata/future/dailydata/kx20261203.dat)、[上期所归档](https://www.shfe.com.cn/reports/tradedata/datadownload/)。
- 可直接验证的文件与接口见 [ECB SDMX CSV](https://data-api.ecb.europa.eu/service/data/EXR/D.CNY+USD.EUR.SP00.A?startPeriod=2019-12-01&endPeriod=2026-12-03&format=csvdata)、[ECB 汇率发布时间](https://data.ecb.europa.eu/methodology/exchange-rates)、[Pink Sheet XLSX](https://thedocs.worldbank.org/en/doc/74e8be41ceb20fa0da750cda2f6b9e4e-0050012026/related/CMO-Historical-Data-Monthly.xlsx)、[EIA WTI XLS](https://www.eia.gov/dnav/pet/hist_xls/RWTCd.xls)、[NASA POWER API](https://power.larc.nasa.gov/api/temporal/daily/point?parameters=PRECTOTCORR,T2M&community=AG&longitude=100.47&latitude=7.01&start=20200101&end=20261203&format=JSON)。

## 仅验证样本、页面或受限的来源

下表覆盖、行数和缺失仅适用于明确取到的样本。其余字段待取得连续数据后统计。原始响应快照保存在本地 `data/raw/source_audit_20261204/`。

| 数据 | 实测结果 | 口径、更新及备选 |
| --- | --- | --- |
| SGX SICOM TSR20 / RSS3 | 产品页 HTTP 200。官方样例有 2026-07-30 合约日报，本机请求该日报连接中断。完整日度历史和缺失率待核 | 报价为美分/千克，日度结算。历史数据订单及再分发条件需向 SGX 核对。月度备选为 Pink Sheet。 [SGX 产品](https://www.sgx.com/derivatives/products/sicom-rubber) · [官方日报样例](https://api2.sgx.com/sites/default/files/reports/settlement-prices/2026/07/wcm%40sgx_en%40sicom_rubber_dsp%4030-Jul-2026%40SICOM_Rubber_DSP_%28Volume_and_Open_Interest%29.html) |
| 越南 SVR10 | VRA 官方 PDF 实收 10 MB，含 2020—2024 年度出口量、金额表。未取得连续现货报价 | 年度吨数和货值可用于出口单价研究，具体单位以 PDF 表头为准。发布时间及转载授权待核。现货备选为授权报价。 [VRA 产地报告](https://vra.com.vn/download/tin-tuc/bao-cao-chuoi-cung-cao-su-tieu-dien-thuc-trang-va-kha-nang-dap-ung-eudr.16332.html) |
| 10CV | VRA 供应商资料 HTTP 200，明确分别列出 SVR 10CV、SVR 10、CV50、CV60。页面无历史价格 | 需供应商提供品级/规格、币种、单位、税运和贸易条件一致的历史报价。频率和授权以供应商数据为准。 [VRA 品级样例](https://vra.com.vn/thong-tin/nhan-hieu-cao-su-viet-nam/cong-ty-tnhh-cao-su-thuan-loi-doanh-nghiep-duoc-cap-quyen-su-dung-nhan-hieu-chung-nhan-cao-su-viet-nam.14512.html) |
| 合成橡胶 BR | 上期所 2026-12-03 日报 HTTP 200，12 条有效合约，样本结算字段缺失 0% | 日度人民币/吨，样本发布 15:20:27。优先扩展交易所年度档案。期货口径与现货 BR/SBR 分开，原始数据授权同上期所。 [官方日报](https://www.shfe.com.cn/data/tradedata/future/dailydata/kx20261203.dat) |
| 中国汽车产销 | CAAM 请求超时。工信部样例本机 403，联网检索可读取 2026 年 10 月产量与销量及发布时间 | 月度，万辆，10 月样本于 11 月 11 日 19:09 发布。候选为工信部逐期公告，使用公开发布内容并核对再利用条款。 [工信部公告](https://www.miit.gov.cn/gxsj/tjfx/zbgy/qc/art/2026/art_dcf1d4bac0964f13b6eb4a3aa062fc65.html) |
| 轮胎需求 | 橡胶工业协会首页 HTTP 200，国家统计局接口 403。辽宁统计公告 HTTP 200，有 2026 年 1—9 月轮胎外胎产量一条 | 万条，供给端产量代理。该公告发布于 10 月 22 日。开工率和终端消费的连续历史及再利用条件待核。 [辽宁省统计公告](https://www.ln.gov.cn/web/zfsj/sjfb/2026102710243387780/index.shtml) |
| 全球天然橡胶供需 | ANRPC 2026 年 7 月统计报告摘要 HTTP 200。能核对公开月报摘要中的吨数，未取得完整表 | 月度，吨。逐期发布日期和深度数据许可待核。可补充会员国官方统计。 [ANRPC 月报摘要](https://www.anrpc.org/newsla/anrpc-releases-monthly-nr-statistical-report-july-2026) |
| 交易所库存 | 更换到官方 HTML 后，2026-10-23 库存周报 HTTP 200。旧 URL 404 | 周度，按品种及仓库，吨。后续提取 RU/NR 并核对周报发布时间，按交易所再利用条件管理。 [库存周报](https://www.shfe.com.cn/data/tradedata/future/stockdata/weeklystock_20261023/ZH/all.html) |
| 橡胶进出口 | Comtrade 预览多期请求返回 400，改为单月后中国 2025-11 进口 HS 4001/400122 各返回 HTTP 200、0 行 | 月度，数量及货值取决于字段。空响应不代表没有进口。备选为中国海关及 VRA 统计，需核验发布时点、访问权限和商品编码。 [Comtrade 样例请求](https://comtradeapi.un.org/public/v1/preview/C/M/HS?period=202511&reporterCode=156&cmdCode=4001&flowCode=M&partnerCode=0) |

NR/RU 检查了交易日、档案追加记录日期、合约键唯一性、价格正值和成交/持仓量非负。连续收益指数作为本轮预测目标，原因是日度、口径可追溯、起止覆盖明确，支持五种自然日期限。月度橡胶报价可覆盖更早年份，但无法提供同口径的 7/14 天实测标签。
## 2026-12-05 更新

- INE/SHFE 2026-12-04 官方日报均返回 200，已追加 22 条记录。估算期限结构时，每日取非交割月、持仓为正的第一和第三近月，用两者对数结算价比除以交割月份距离。另保留原始所选合约和价差。 [上期能源日报](https://www.ine.cn/data/tradedata/future/dailydata/kx20261204.dat) · [上期所日报](https://www.shfe.com.cn/data/tradedata/future/dailydata/kx20261204.dat)
- EIA WTI 历史页 HTTP 200，网页标注上次发布 12-02、下次发布 12-09。仅核到当前批次。最新版本 WTI 使用观测日后 14 天作为假设可用日，只用于敏感性实验。 [EIA WTI](https://www.eia.gov/dnav/pet/hist/RWTCd.htm)
- 世界银行 12 月 PDF HTTP 200，封面为 12-02，发布博客为 12-03，均指向 2026 年 11 月数据。整段历史仍未获得每期首发值和时间，敏感性实验取月末后 45 天作为假设可用日。 [原始月报](https://thedocs.worldbank.org/en/doc/74e8be41ceb20fa0da750cda2f6b9e4e-0050012026/related/CMO-Pink-Sheet-December-2026.pdf) · [官方博客](https://blogs.worldbank.org/en/opendata/commodity-prices-fell-across-the-board-in-november-pink-sheet)
- 上期所 10-23 和 11-27 官方库存周报均返回 200，确认表含 RU、NR 仓库及厂库。仓单日报页面返回 200，尝试的 JSON 路径 404，旧入口连接失败。目前只有样本及原始响应，连续周度/日度序列和首发版本待补。库存、仓单及天气暂未进入正式训练。 [11-27 周报](https://www.shfe.com.cn/data/tradedata/future/stockdata/weeklystock_20261127/ZH/all.html) · [仓单日报样例](https://www.shfe.com.cn/reports/tradedata/dailyandweeklydata/?query_date=20261117&query_params=dailystock)

## 2026-12-05 追加因子档案

- 按交易日历请求 481 份上期所报表，规范化合计 8,586 行、14 序列。RU、NR 各取得 295 周库存与仓单，覆盖 2020-01-03 至 2026-12-04；355 个候选周中有 60 周缺报或未通过日期/格式校验。12-04 库存分别为 53,874 吨、4,535 吨。另取得两品种各 63 个交易日的日仓单，12-04 分别为 36,820 吨、3,628 吨。
- Brent 1,751 条，WTI 1,730 条，均至 12-01。ECB 美元兑人民币和泰铢各 1,776 条，至 12-04。World Bank TSR20 和 RSS3 各 83 月，至 2026-11。各源观测时刻、来源 URL、入库时间和哈希另存长表及快照。
- 得到的 246 个周报源站更新时间不能证明历史逐期首发，其余也没有可验证修订档案。严格回测暂不接入；历史诊断分别用库存次日、油价 14 日及胶价月末后 45 日等滞后假设。
- 30 天全因子在 2025/2026 历史折相对 Naive 的 MAE 改善为 +1.55%/+16.41%。60 天为 −2.98%/+16.91%，90 天为 +9.41%/−56.90%。因此 90 天全因子不升为采用模型。SGX 连续行情、进出口及产区多点气象仍需归档与发布时间证据。

## 2026-12-05 首页字段核对

运行模型的核心因子是 NR/RU 滞后收益与波动、盘后同日的期限结构与价差、以及按已可用日读取的 ECB 汇率。原油、库存、仓单、月度现货仅保留滞后敏感性或原始数据覆盖。逐期首版无法核验的数据继续排除出当前签发特征。气象、供需、车胎需求、贸易和事件状态见首页算法审计。

## 2026-12-06 产业与气候数据

取得马来西亚天然胶原刊、美国 ALFRED 逐期版本、NOAA CPC 原始公报，以及六个产国天气点位。各字段是否已经进入严格历史或仅进入敏感性，以及新源的历史范围和授权详见 [全球因素获取台账](global_fundamentals_catalog.md) 和 [补充来源实测](complementary_rubber_sources.md)。
