# Traffic Ledger

**查看每个进程通过代理传了多少数据，以及流量去了哪里。**

面向 macOS + Mihomo / Clash Verge Rev 的本地流量账本。可以在网页上查看，也可以让有本机终端权限的 [Agent 直接查账](#agent-native)。采集器、SQLite 数据库和只读命令行都使用 Python 标准库，无运行时第三方依赖。

> 仅统计安装后经过 Mihomo 的连接。采样结果适合分析用量，实际扣费以服务商账单为准。Traffic Ledger 是独立社区项目，与 Clash、Mihomo 或 Clash Verge Rev 无隶属关系。

**0.5.0** 新增内部转发核对、疑似重复流量排行、按节点倍率计算的套餐参考值，以及完整周对比。[已有账本的升级步骤](#升级到-05)

## 功能

- 按进程名称和可执行文件路径累计上传、下载及总量。
- 点击进程查看域名、IP、代理节点和连接明细。
- 连接详情包括 PID、完整路径、协议、源端口、规则、代理链和观察时间。
- 默认仅显示代理，可切换直连、内部转发或全部路由。支持按进程、目标地址和服务筛选及 CSV 导出。
- 分析用量突增、大额上传、集中下载、持续传输与新域名，点击事件查看对应时段的连接。
- 配置每月额度、重置日和节点倍率，查看本期传输、预估扣费、剩余额度和周期预测。
- 对比相邻两个周期，找出流量变化最大的进程和服务，点击用量查看去向。
- 查看中转路径、进程识别依据和疑似重复连接，保留原始账单。
- 连接明细保留 30 天，每日进程汇总和每日服务汇总长期保存。
- 提供 `traffic-ledger` 命令和 [Agent Skill](skills/traffic-ledger/SKILL.md)，按需返回精简 JSON，无需额外常驻服务。
- 登录自动启动；关闭网页不停止记录。
- 显示未知进程流量、采样差额和运行中的采样中断。
- 暖白与陶土色界面，支持系统 / 浅色 / 深色主题；无远程字体或前端依赖。
- 只监听本机地址，不上传数据，不修改代理规则或节点。

## 环境要求

- macOS，Python 3.10 或更新版本。
- 已运行的 Mihomo。自动识别 Clash Verge Rev 服务模式、旧版与用户临时目录中的 Unix socket。
- 当前用户能读取该 socket；应用归属使用 macOS `lsof` 和 `libproc`，不需要 root。

## 快速开始

```sh
git clone https://github.com/OHHHHHHei/traffic-ledger.git
cd traffic-ledger
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e .
mac-traffic-ledger
```

打开 **http://127.0.0.1:8766**。前台运行时用 Ctrl+C 停止。

也可不安装包，直接从源码运行：

```sh
PYTHONPATH=src python3 -m mac_traffic_ledger.ledger
```

不要同时运行前台实例和后台服务，否则会发生端口冲突。

## Agent Native

`traffic-ledger` 按需以只读模式查询本机 SQLite 账本，输出 JSON 后退出。采集器离线时也能查已有记录。启动采集器用 `mac-traffic-ledger`，两条命令用途不同。

### 安装与接入

按快速开始安装并运行过采集器后，在项目根目录的另一个终端查看状态和用量。

```sh
.venv/bin/traffic-ledger status
.venv/bin/traffic-ledger summary --range 7d
```

查询其他数据目录可设置 `LEDGER_DATA`。查询命令不会创建缺失的数据库，也不会执行升级。只有 `doctor` 还会主动检查本机采集器和 Mihomo。

要让 Agent 在项目目录外也能查账，可以在 `~/.local/bin` 创建命令的符号链接，并将 [Skill](skills/traffic-ledger/SKILL.md) 链接到技能目录。以 Codex 为例，在项目根目录执行一次以下命令。

```sh
mkdir -p "$HOME/.local/bin" "$HOME/.codex/skills"
ln -s "$PWD/.venv/bin/traffic-ledger" "$HOME/.local/bin/"
ln -s "$PWD/skills/traffic-ledger" "$HOME/.codex/skills/"
```

确保 Agent 的 `PATH` 包含 `~/.local/bin`。在新会话里可以直接问「最近 7 天哪些进程的代理用量突然增加了？列出时段和主要去向。」其他能运行本机命令的 Agent 也可直接使用下列查询。

### 常用查询

| 目标 | 命令 |
|---|---|
| 最近采样时间和可查日期 | `traffic-ledger status` |
| 检查采集器、Mihomo、账本和过去 24 小时的采集覆盖与内部转发 | `traffic-ledger doctor` |
| 近 7 天相比前 7 天，哪些进程和服务变化最大 | `traffic-ledger compare --range 7d` |
| 比较截至昨天的连续两个完整 7 天 | `traffic-ledger compare --range 7d-full` |
| 检查疑似重复代理连接和采样空白 | `traffic-ledger audit --range 30d --limit 5` |
| 查看某项服务的疑似重复配对和域名 | `traffic-ledger audit --range 30d --service GitHub --details` |
| 只看指定域名的配对证据 | `traffic-ledger audit --range 30d --host example.org --details` |
| 查看中转进程的入站类型、出口节点、归属依据和服务排行 | `traffic-ledger explain --process magpie --range 7d --details` |
| 最近 30 天代理总量、进程和服务前五名 | `traffic-ledger summary --range 30d --limit 5` |
| 按可执行文件路径拆分同名进程 | `traffic-ledger processes --details --range 7d` |
| 某进程访问的服务 | `traffic-ledger services --process magpie --range 7d` |
| 昨天某服务的目标地址和节点 | `traffic-ledger hosts --service ChatGPT --range yesterday` |
| 过去一小时的直连趋势 | `traffic-ledger trend --route direct --range 1h` |
| 近 7 天的异常时段与触发原因 | `traffic-ledger anomalies --range 7d --details` |
| 某进程访问特定服务的最大连接 | `traffic-ledger connections --process magpie --service ChatGPT --range 30d --limit 5` |
| 用长期每日汇总查某月进程排行 | `traffic-ledger daily --by-process --start 2026-01-01 --end 2026-02-01` |
| 用每日服务汇总查看本月服务排行 | `traffic-ledger daily --by-service --range month` |
| 使用本机共享套餐设置，查看本期估算和最近一次对账 | `traffic-ledger budget` |
| 核对本期旧连接，查看按节点倍率折算后的参考余量 | `traffic-ledger budget --audit` |
| 按额度、重置日和节点倍率估算本期余量 | `traffic-ledger budget --quota-mb 300000 --reset-day 1 --rates '{"Example":1.5}'` |

不带参数的 `traffic-ledger` 返回今天的代理概览。用 `traffic-ledger <子命令> --help` 查看可选参数。

- 默认只查代理。可用 `--route direct`、`--route internal` 或 `--route all` 查看直连、内部转发或全部路由。审计与套餐的用量只计代理，审计另列内部转发的归类检查。省略 `--process` 时，`explain` 汇总所有已标记的中转进程。
- 日期按本机时区计算，包含 `--start`，排除 `--end`。每日账单、周期对比和异常分析按整天查询，明细查询还接受精确到分钟的 ISO 时间。`--range 1h` 选取最近 60 分钟，含当前分钟。
- 排查异常时，把事件的 `start` 和 `end_exclusive` 分别传给 `connections --start` 和 `--end`，沿用对应路由、进程与路径或目标域名。连接加 `--details` 可查看路径、IP、端口、规则和节点。

### JSON 结果

成功时标准输出为单个 JSON 对象，`schema_version` 为 1，`*_mb` 使用十进制 MB。错误以 JSON 写入标准错误，退出码 1 表示数据库错误，2 表示参数错误。

- `stale` 表示缺少采样或最近采样分钟距今已达两分钟。`partial` 提示所选时段记录不足。每日账单的 `days_recorded` 是有记录的日期数，`days_matching` 是符合筛选的日期数。
- `coverage` 根据有采样记录的分钟计算，区分静默与采样中断。留意 `missing_minutes` 和 `longest_gap_minutes`。未提交的当前分钟及提交延迟暂不计入缺口。超过明细保留期的日期请改查每日汇总。
- 异常、审计与连接支持 `--limit` 和 `--page`，页码从 1 开始。`has_more` 表示仍有下一页。`event_count` 统计所有命中事件，同一笔流量可能触发多条规则。
- 审计的 `pair_count`、`suspected_mb`、`minute_overlap_mb` 和 `services` 覆盖整个时段。加 `--details` 还会返回前 10 个域名和两端明细。`--host` 与 `--service` 只筛选配对列表，筛选后的总对数、疑似量和翻页状态看 `matched_count`、`matched_mb` 和 `has_more`。
- `audit.inner` 与 `doctor.inner_24h` 分别核对所选时段和最近 24 小时。`status` 为 `ok` 表示观察到的 Inner 全部归入内部转发。`unobserved` 表示缺少带标记的有效样本。`misclassified` 表示至少一条归类异常，此时 `doctor` 的 `ok` 为假。具体计入代理的数量和流量看 `proxy_connections` 与 `proxy_mb`。
- 进程与服务是同一批流量的两个维度，不能相加。`role: relay` 表示该进程可能代其他应用转发流量。

## 登录自动记录

先停止前台实例，然后运行：

```sh
python3 scripts/manage.py install
python3 scripts/manage.py status
```

若通过 pip 安装，也可使用 `mac-traffic-ledger-service install`。

其他命令：

```sh
python3 scripts/manage.py stop       # 停止本次会话；下次登录仍启动
python3 scripts/manage.py start      # 启动服务，首次运行时安装
python3 scripts/manage.py uninstall  # 停止并取消自动启动，保留数据库
```

服务固定使用执行安装命令时的 Python 解释器和代码位置。移动项目或删除虚拟环境前请先卸载服务；迁移后重新执行 install。

日常打开页面可双击项目内的 `scripts/open-ledger.command`。它会在需要时启动后台服务，再用默认浏览器打开账本；关闭网页或终端窗口后仍会继续记录。也可以在桌面为此脚本创建替身，方便快速打开。

## 升级到 0.5

使用原来的项目位置、Python 环境和数据目录。通过快速开始安装并启用登录自动记录的用户，可在项目根目录执行以下命令。

```sh
git pull --ff-only
.venv/bin/python -m pip install -e .
.venv/bin/mac-traffic-ledger-service stop
.venv/bin/mac-traffic-ledger-service start
.venv/bin/traffic-ledger doctor
```

前台用户在更新后重新启动原来的采集命令即可。从 0.4 升级只需为带 Inner 标记的连接建立一个 SQLite 部分索引。更早的版本会用现有小时汇总回填每日服务用量。0.2 账本还会先建立小时、连接和节点汇总。升级期间采集短暂停顿，大账本可能需要等待一段时间。如果 `doctor` 暂时显示不可用，待启动完成后再检查。

原有进程账单、连接归属和路由保持不变。已经过期的域名明细无法补回，服务排行会标明可用起始日和覆盖情况。如旧浏览器有自定义套餐，在原浏览器的“套餐预算”中导入并保存一次，命令行即可共用。

## 使用

1. 选择“今天”“最近 7 天”“本月”或自定义日期。
2. 在进程排行点击某个进程，查看访问去向。点击“服务”可以按目标域名归类查看，选择服务后可切换到连接明细。
3. 在“连接明细”展开“详情”，查看 PID、入站类型、规则、路径和代理链。
4. 在“每日账单”中切换进程账单和服务排行，查看超过 30 天的历史汇总。
5. 连接明细和每日进程账单支持 CSV 导出。

同一路径的多个 PID 合并展示；不同路径分别记账。连接详情仍保留各自 PID。域名排行最多显示 100 项。连接明细按需加载，每页 50 条，所有匹配连接均可翻页查看；连接 CSV 导出当前页，每日账单 CSV 导出当前筛选结果。汇总卡片包含所有匹配记录。明细筛选精度为分钟；每日账单按整天筛选，搜索只匹配进程和路径。

“最近 7 天”和“最近 30 天”包含今天，从首个本地自然日的零点开始。每日账单、用量对比和异常分析按日期筛选，从“最近一小时”进入这些页面时自动选择今天。

### 用量对比

选择连续 N 天，自动对比紧邻的前 N 个自然日。进程和服务按变化量的绝对值排序，正数为增加，负数为减少。点击本期或上期用量可以查看对应时段的去向。超过明细保留期时只能查留存的汇总。

含今天的周期只统计至当前分钟，上期使用完整自然日。选择“过去 7 个完整日”或 `--range 7d-full`，可对比截至昨天的 7 天和此前的 7 天。任一期缺少整段记录时不计算增减。任一期缺少服务历史时不显示服务变化，避免把缺失当成零用量。

### 代理审计

审计同时提供两种独立的核对方式。

- **内部转发**按 Mihomo 上报的入站类型查找所有有流量的 Inner 连接，逐条核对实际入账路由。即使流量小于 1 MB 也会计入。缺少入站标记的记录无法用这种方式核验。
- **旧账配对**列出原始代理流量、疑似重复量和扣除后的参考值。点击服务或域名筛选下方的配对，展开查看观察时间、出口节点、上下行和逐分钟重合量。服务与域名是同一批配对的两个维度。按需加载中转路径可查看进程识别依据，目标服务无法证明最初发起请求的应用。

当前规则针对旧版未记录入站类型的未知 TCP 代理连接。回环来源的域名连接和缺少来源的 IP 连接须一一匹配，首次与最后观察时间各相差至多 2 秒，IP 一侧整条连接多上传 32–80 字节、多下载 14 字节。按选定时段两个方向各自的较小值相加，至少 1 MB 才列入。已标记的内部转发不参加匹配。

网页先按页读取证据。点击“按分钟核对全部配对”或运行 `traffic-ledger audit`，会只比较双方都有记录的分钟，每分钟分别取上传和下载的较小值，再求和。此值可能低于整个时段的疑似重复量。两者均为观测估算，无法由此认定服务商重复扣费。

### 异常分析

网页按流量显示每类最多 5 条事件，点击事件可查看对应时段、进程或目标的连接。命令行可翻页查看全部事件。以下阈值用于提示用量变化。

- 用量突增需要过去 7 天都有记录，日均用量大于零，本日用量至少为日均的 2 倍且多出 200 MB。
- 单小时上传达到 200 MB 或下载达到 500 MB 时，分别标为大额上传、集中下载。
- 同一进程连续至少 6 小时每小时用量达到 10 MB，显示最长一段持续传输。
- 保留期内首次观察到的域名，当天用量达到 100 MB 且已有至少 7 天的对照范围，标为新域名。

### 套餐预算

默认每月 1 日重置，额度为 300000 MB，1 MB 按 1000000 字节计算。“套餐设置”可修改额度、重置日和各节点倍率。网页与命令行共用数据目录下的 `budget.json`。命令行参数仅覆盖本次查询。短月缺少所选日期时取当月最后一天。倍率可设为 0，修改后按新倍率重算本周期。缺少节点信息的部分按 1 倍估算。剩余天数包含今天，预测按已过时间折算全周期，首日或已知记录缺失时暂停预测。

在“服务商对账”里手动录入服务商显示的本期已用 MB。每个周期保存最近一次读数，差额等于服务商用量减去录入时的本机预估计费。之后产生的新流量、临时改倍率都不会改动已保存的对账值。可以重新录入或清除本期读数。差额也可能来自其他设备、采样缺口或不同计费口径。

“旧账核对”和 `traffic-ledger budget --audit` 的 `review` 使用同一个套餐周期。假设保留域名端，从 IP 端所在节点减去同一分钟、同一方向的重合字节，再按各节点倍率计算预估计费和剩余额度。比如 IP 端倍率为 2，重合 100 MB 时，参考计费量下降 200 MB。实际扣费以服务商为准。

网页先显示原始套餐数值，再读取旧账。点“查看本期审计”可核对同一时段。旧账核对仅覆盖仍保留的明细，31 天周期的前段可能已过期，采集缺口也会影响结果。参考值不会改写历史记录、套餐设置、用量预测或已录入的服务商对账。

## 数据存储与配置

默认数据库：`~/Library/Application Support/LocalTrafficLedger/ledger.sqlite3`。

默认服务标识：`local.traffic-ledger`。LaunchAgent 文件位于 `~/Library/LaunchAgents/`，日志位于数据库所在目录。程序源码和历史数据相互独立。

前台运行支持以下环境变量：

| 变量 | 默认值 | 用途 |
|---|---|---|
| `MIHOMO_SOCKET` | 自动识别 | 手动指定内核 Unix socket |
| `LEDGER_PORT` | `8766` | 本机网页端口 |
| `LEDGER_DATA` | 上述 Application Support 目录 | 数据目录 |

后台服务管理器目前使用默认配置，不会自动继承终端里的上述自定义环境变量。多实例和跨平台服务安装尚未支持。

数据库包含应用路径和访问域名等个人使用记录，请保存在自己的电脑上。程序不记录请求正文、聊天内容或 URL 查询参数。没有云端遥测，也不会公开监听局域网。

## 统计口径与限制

- 首次启动、采集器重启均以活跃连接当前计数作为基线，仅记后续新增字节；停机期间数据不会补算。
- 每秒采样可能漏掉极短连接或连接关闭前的最后一段数据。休眠和离线期间不能记录。
- 运行中恢复采集后，仍存活连接的新增流量会归入恢复时所在分钟，无法还原间隔内的精确发生时间。
- 进程信息优先采用 Mihomo 元数据，否则用完整网络端点匹配系统连接。HTTP(S) 代理连接可按本地监听地址和入站端口匹配。无法唯一确定的标为“未知进程”。
- Mihomo 明确标为 Inner 的连接单列为内部转发，仅代理与套餐统计均排除这部分。全部路由包括内部转发，存在嵌套转发时，各层观测字节之和可能高于终端应用用量。
- Magpie、Mihomo 等中转进程保留原始归属。服务按域名后缀分类，表示网络目标。经网关转发后，原始发起应用可能无法从该连接确定。
- 明细使用连接最新识别结果；每日汇总保留入账时的归属，两种视图可能有少量未知进程分配差异，总字节数不变。
- 未归属字节是逐次内核总增量与捕获连接增量的正差估计，含采样边界误差，不是精确漏采率，也不能确定全部属于代理。
- 常规账单显示未乘倍率的传输量。套餐预估只对代理流量应用手动配置的倍率，实际扣费受隧道开销和服务商计费方式影响。
- 连接“最后观察”不是准确断开时间；空闲连接约 15 秒更新一次。采集器离线时活跃状态可能过时。

## 性能设计

正常每秒读取一次内核快照。需要识别新连接时才扫描系统套接字。未知连接在新增或传输后可延迟重试，持续空闲时停止周期性扫描。归属缓存只保留当前活跃连接，空闲连接每 15 秒更新观察时间。

采集线程复用一个 SQLite 写连接，页面查询使用短生命周期读连接。写缓存目标 2 MiB（不是整个进程内存硬上限），每 10 秒或累计 5000 次数据库行变更提交一次事务；单次大型快照可超过该阈值，下一次循环前立即提交。读查询使用一致性快照，不读取未提交事务。正常退出及离线退避前保存待提交数据，写入异常回滚到上一次已提交的计数基线。

**数据刷新最多延迟约 10 秒；强制终止进程或断电可能丢失尚未提交的最后约 10 秒数据。** 网页自动刷新还有最多 10 秒间隔，看到的数据可能更晚。采集器退出时仍会主动保存。首轮基线行为保持不变。

采集器合并写入，在同一事务中增量更新小时、连接、服务及节点汇总。小时和连接汇总随 30 天明细清理，节点用量保留最近 31 个自然日以覆盖最长套餐周期。每日进程汇总与服务汇总长期保存。服务汇总只存日期、服务类别、路由和上下行字节数。

超过一天的查询组合小时汇总与边界分钟数据。跨越所选日期的连接按实际落在范围内的样本计数。明细每页 50 行，相邻 5 页可以在两分钟内共享排序。手动刷新重建排序，网页切回最近浏览的长时段时先显示带时间的结果，再更新数据。首页查询完成后间隔 10 秒刷新，长时段间隔 60 秒。其他视图按需读取。网页隐藏时暂停刷新。Mihomo 不可用时逐步退避，最多每 30 秒重试。

用 `PYTHONPATH=src python benchmarks/collector.py` 测试 200 条连接、60 次采样。用 `PYTHONPATH=src python benchmarks/history.py` 生成 30 天、17280 条合成连接，记录写入 CPU 时间、进程峰值内存、存储增长和各视图查询耗时。CI 检查合成数据上三次查询的中位数是否低于 1 秒。结果不含真实网络、系统进程扫描和浏览器开销，无法代表任意规模账本的首次查询速度。

## 项目结构

```text
src/mac_traffic_ledger/
  ledger.py       # 运行入口、Mihomo 通信与本地 HTTP API
  collector.py    # 快照差量、事务及采集状态
  attribution.py  # 进程归属与中转标记
  database.py     # SQLite 连接与基础表
  aggregation.py  # 升级回填、增量汇总和保留期清理
  queries.py      # 账单查询、服务分类及分页
  audit.py        # 旧连接配对及中转路径
  periods.py      # 采样覆盖、历史服务和周期对比
  services.py     # 域名与服务分类
  plans.py        # 本机套餐设置与对账快照
  diagnostics.py # 本机采集器和 Mihomo 状态检查
  cli.py          # 只读 JSON 命令行入口
  insights.py     # 异常分析与套餐估算
  index.html      # 本地统计页面
  style.css       # 主题与响应式布局
  app.js          # 查询、筛选和页面交互
  insights.js     # 异常事件和套餐设置
  manage.py       # macOS 后台服务管理
scripts/manage.py # 源码运行入口
skills/traffic-ledger/SKILL.md  # Agent 查询指南
tests/            # 计数、升级、统计、命令行、服务与 HTTP 回归测试
```

## 开发与测试

```sh
python -m pip install -e .
python -m unittest discover -s tests -v
```

GitHub Actions 在 macOS/Linux、Python 3.10/3.12 上运行数据层测试。Linux 测试通过不表示支持 Linux 实时进程采集。请参阅 [CONTRIBUTING.md](CONTRIBUTING.md)。

## License

[MIT](LICENSE)
