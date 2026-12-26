---
name: traffic-ledger
description: 查询本机 Traffic Ledger 流量账本。用户询问 Clash 或 Mihomo 流量去向、进程和服务用量、用量增长、疑似重复、代理中转、套餐对账或采集器状态时使用。
---

# Traffic Ledger

用只读命令 `traffic-ledger` 查询本机已保存的账本。输出为单个 JSON 对象，`*_mb` 字段单位为十进制 MB。命令在项目虚拟环境中安装时也可用 `.venv/bin/traffic-ledger`。用 `traffic-ledger <子命令> --help` 查看该查询的参数。

## 从问题选择查询

- 流量去向用 `traffic-ledger summary --range 30d --limit 5`，同时给出进程和服务排行。默认仅统计代理，直连用 `--route direct`，内部转发用 `--route internal`。
- 核实进程和服务的交集用 `traffic-ledger summary --process magpie --service ChatGPT --range 30d`。查看目标用 `hosts`，按路径拆分同名进程用 `processes --details`。
- 比较用量增长用 `traffic-ledger compare --range 7d-full`，比较截至昨天的两个完整 7 天。用户希望包含今天时用 `--range 7d`，注明今天尚未结束。先说明覆盖情况，再列出增加与减少最多的项。缺少服务历史时 `services_partial` 为真。
- 中转归属用 `traffic-ledger explain --process magpie --range 7d`，省略进程可汇总已知中转。用 `--details` 展开出口节点，区分已观察到的进程、目标服务和无法确定的原始调用方。
- 旧账异常用 `traffic-ledger audit --range 30d`。分别说明原始代理量 `raw_mb`、疑似重复量 `suspected_mb` 和扣除后的参考值 `estimated_mb`。用 `minute_overlap_mb` 核对同分钟、同方向的重合量，`services` 给出全部配对的服务分布。仅匹配部分旧 TCP 记录，结果不能证明重复收费。用 `--service` 或 `--host` 筛选证据，筛选后看 `matched_count`、`matched_mb` 和 `has_more`。仅在需要域名排行或两端明细时加 `--details`。
- 检查当前内部转发用 `traffic-ledger audit --range 1h` 的 `inner` 或 `doctor` 的 `inner_24h`。先看 `status`，`unobserved` 表示没有可核验样本，`ok` 表示已观察到的 Inner 全部归入内部转发，`misclassified` 表示存在错分。报告 `connections`、`proxy_connections` 和 `proxy_mb`。旧账配对数量无法说明当前转发归类是否正确。
- 异常用 `traffic-ledger anomalies --range 7d`。`event_count` 是命中总数，同一笔流量可触发多种异常，不能相加。精确定位时加 `--details`，把事件的 `start`、`end_exclusive` 传给 `connections --start ... --end ...`，沿用原路由和事件的 `--process`、`--path` 或 `--host`。异常和连接的 `--page` 从 1 开始，按 `has_more` 翻页时固定时间范围和 `--limit`。
- 早于明细保留期的进程排行用 `traffic-ledger daily --by-process --start YYYY-MM-DD --end YYYY-MM-DD`。起日包含，止日排除。去掉 `--by-process` 获取按日合计，`--process` 可限定进程。按日结果从最新日期开始，留意 `days_recorded` 和 `--limit`。
- 超过明细保留期的服务排行用 `traffic-ledger daily --by-service --range month`，核实 `first_service_date` 和首日是否完整。
- `traffic-ledger budget` 读取网页保存的套餐。留意 `settings_source`，默认值为 300000 MB、每月 1 日重置、节点倍率 1。通过 `--quota-mb`、`--reset-day`、`--rates` 仅覆盖当次查询。`reading` 中差额等于服务商已用减去录入当时的本机预估，说明时间和口径。
- 本期重复观测对套餐的影响用 `traffic-ledger budget --audit`。单列 `review.estimated_mb`、`review.remaining_mb` 和覆盖情况。该参考假设保留域名端，仅按 IP 端倍率扣除同分钟、同方向的重合量。沿用 `review.start` 与 `review.end_exclusive` 查询 `audit`，不要把最近 30 天的总量直接从本期扣除。
- `traffic-ledger doctor` 主动检查本机采集器、Mihomo 和账本。`status` 仅查已保存的日期。历史库离线时也能读取。

## 解读

`stale` 表示最近采样已有至少两分钟或缺少记录，`partial` 提示覆盖不足。明细看 `coverage` 的缺少分钟数与最大连续缺口，按天汇总看有记录的日期数。给出实际覆盖时间，避免把缺记录解读为零用量。

进程和服务是同一批流量的两个维度。标记为 `relay` 的 Magpie、Mihomo 等可能代其他应用发起请求。服务按目标域名归类。全部路由含内部转发，采样差额是全部路由的估计值。仅在排查需要时展开路径、地址和节点明细。
