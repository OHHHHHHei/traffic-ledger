---
name: traffic-ledger
description: 查询本机 Traffic Ledger 流量账本。用户询问 Clash 或 Mihomo 代理流量去了哪里、某进程或服务的上传下载、异常时段、套餐余量或采集记录的新鲜度时使用。
---

# Traffic Ledger

用只读命令 `traffic-ledger` 查询本机已保存的账本。输出为单个 JSON 对象，`*_mb` 字段单位为十进制 MB。命令在项目虚拟环境中安装时也可用 `.venv/bin/traffic-ledger`。用 `traffic-ledger <子命令> --help` 查看该查询的参数。

## 从问题选择查询

- 流量去向用 `traffic-ledger summary --range 30d --limit 5`，同时给出进程和服务排行。默认仅统计代理，直连用 `--route direct`，内部转发用 `--route internal`。
- 核实进程和服务的交集用 `traffic-ledger summary --process magpie --service ChatGPT --range 30d`。查看目标用 `hosts`，按路径拆分同名进程用 `processes --details`。
- 异常用 `traffic-ledger anomalies --range 7d`。`event_count` 是命中总数，同一笔流量可触发多种异常，不能相加。精确定位时加 `--details`，把事件的 `start`、`end_exclusive` 传给 `connections --start ... --end ...`，沿用原路由和事件的 `--process`、`--path` 或 `--host`。异常和连接的 `--page` 从 1 开始，按 `has_more` 翻页时固定时间范围和 `--limit`。
- 早于明细保留期的进程排行用 `traffic-ledger daily --by-process --start YYYY-MM-DD --end YYYY-MM-DD`。起日包含，止日排除。去掉 `--by-process` 获取按日合计，`--process` 可限定进程。按日结果从最新日期开始，留意 `days_recorded` 和 `--limit`。
- `traffic-ledger budget` 默认 300000 MB、每月 1 日重置、节点倍率 1。浏览器单独保存用户设置。用户提供的配置通过 `--quota-mb`、`--reset-day`、`--rates` 传入，说明估算依据。

## 解读

用 `status` 检查可查询日期。结果中的 `stale` 表示最近采样已有至少两分钟或缺少记录，`partial` 提示时段覆盖不足。给出实际覆盖时间，避免把缺记录解读为零用量。

进程和服务是同一批流量的两个维度。标记为 `relay` 的 Magpie、Mihomo 等可能代其他应用发起请求。服务按目标域名归类。全部路由含内部转发，采样差额是全部路由的估计值。仅在排查需要时展开路径、地址和节点明细。
