# 广州五场景对比实验

从仓库根目录执行。实测使用 Windows、Python 3.11 和仓库 `requirements.txt` 中的 `httpx`、`python-dotenv`。其他系统可将 `py -3.11` 换成相应的 Python 3.11 解释器。

## 一条命令复现参赛数据

```powershell
py -3.11 experiments/run_all.py
```

默认离线运行，重新生成本目录的 `results.json`、`metrics.csv` 和 `experiment_report.md`。输入为 `experiment_config.json`、`test_cases.json`、`route_snapshot.json` 和 `model_samples.json`。无需旧结果、原始高德缓存、密钥或模型 CLI。程序会重新排程和核验，时间戳与运行耗时随机器和运行批次变化。

五个场景各有两份模型输出。第 1 份沿用 C2，第 2 份使用相同提示词和模型，单独启动新进程采样。五对输出都不同。S3 第 2 份首次调用时进程异常退出，未获得模型行程，重试一次后取得有效输出。错误码和耗时保存在该条记录的 `retries` 中。没有按行程质量重抽或剔除样本。

|方法|输入和处理|样本数|
|---|---|---:|
|A|LLM 自行安排顺序、停留和交通时间|10|
|B|按对应 A 的顺序、停留和非负等待，用高德时间重算|10|
|C|高德矩阵和优化器，S3 用 photo，其余用 balanced|5|
|D|同 C，允许 harness 修复|5|
|E|复制对应 B 的行程，调用 `run_harness` 自动修复，逐项核对 E 初检与 B 末检|10|

如需核对已有结果，运行 `py -3.11 experiments/run_all.py --replay`。该模式将副本写入 `cache/exp/replay/`，比对非性能指标、行程、各轮核验、保留和删除的地点、重规划日志、最小冲突集、修复率和全部有向路段。任何差异都会使程序以非零码退出。

本机还保留高德原始缓存时，可再次执行以下命令验证从高德响应到地点、路线和统计结果的整个过程。

```powershell
py -3.11 experiments/run_all.py --verify-cache
```

结果写入 `cache/exp/verify-cache/`。默认复现与两种核对模式都不联网。原始缓存核对只读取本地高德响应，缺失则报错。

## 重新采样

```powershell
py -3.11 experiments/run_all.py --resample
```

此命令会替换本目录的模型样本、快照和实验输出，每个场景重新调用两次模型。返回内容和耗时可能变化。运行前在仓库根目录的 `.env` 配置逗号分隔的 `AMAP_WEB_KEYS`，并保证当前终端能使用已配置的 `local-llm-cli`。脚本在独立临时目录中执行 `local-llm-cli run --format json -m claude-sonnet-5-5 (local CLI) "<prompt>"`，Windows 优先使用 `.cmd`。本次全局 Bun 启动器出现 EPERM，实测改用相同版本的临时 npm 安装和可写的缓存目录。无须修改项目依赖。遇到同一问题时，可在当前 PowerShell 会话使用以下命令。

```powershell
$cli = Join-Path ([IO.Path]::GetTempPath()) ("tripilot-codeo-" + [guid]::NewGuid())
New-Item -ItemType Directory -Path $cli | Out-Null
npm.cmd install --prefix $cli --cache "$cli\npm-cache" --ignore-scripts --no-fund --no-audit "@local-llm-cli (local CLI)@0.2.21"
$env:PATH = "$cli\node_modules\.bin;$env:PATH"
$env:TEMP = $cli
$env:TMP = $cli
$env:TMPDIR = $cli
$env:BUN_INSTALL_CACHE_DIR = "$cli\bun-cache"
$env:XDG_CACHE_HOME = "$cli\cache"
$env:XDG_STATE_HOME = "$cli\state"
$env:XDG_DATA_HOME = "$cli\data"
py -3.11 experiments/run_all.py --resample
```

模型只接收地点与约束，子进程移除高德环境变量。程序取最后一个文本事件，只保留结构化行程、提示词摘要和安全的错误代码。调用失败、超时或无法解析时，A 保持候选原序，用地球表面两点距离和 25 km/h 估时，B 继承其顺序，E 再尝试修复。三行均标为 `fallback`，回退样本不纳入模型偏差统计。不会因时间冲突、遗漏必去点或结果超时而重抽样。

## 数据与口径

- `experiment_config.json` 固定行程日、检索词、高德 ID、候选原序、停留时长、摄影标签和场景约束。S1、S2、S3 使用同一批 10 个候选。S4 从 S1 的 C 行程续排。S5 使用其中 4 个点，全为必去。两人同行，交通时间和步行长度按单条路径计。
- `test_cases.json` 是五个可执行输入，包含 GCJ-02 坐标与高德营业周历原文。地点以 `/v5/place/text` 的广州搜索结果和指定 ID 同时匹配，避免地铁站、景区、附属设施同名误选。实验日为 2026-12-31，按日期范围与星期匹配周历。12 月 27 日主教堂的今日字段为空，周历显示当日关闭，没有借用附近设施的时间。
- 除 S3 指定窗口外，实验为 S1、S4 设置午餐 11:00–14:00、晚餐 17:00–20:00，S2 仅午餐，S5 无强制用餐。S5 设为 12:00–17:00。停留下限为建议值的 70% 向上取整，所有到访点基础效用相同。S3 的 photo 方案给摄影标签加权。没有推测最佳拍摄时刻。
- S2 在到达广州南站时结束。题设车票作为 `departure_ticket` 锁定在 18:05，以发车减去 35 分钟推导最晚到站时间，再和 17:30 取较早值。harness 的 return 检查该期限。未补造列车目的地、到达时刻或车程。所有场景额外缓冲为零。
- S4 的共同前缀包含 11:00 前已经开始的节点。现有 `replan` 按“当前时间加延误”和“已开始节点结束时间”的较晚值续程，故本次 11:54 至 12:00 等待 6 分钟。A、B、E 同样保留此前真实路段、到访及延误等待，E 只修复余程。C、D 均调用 `replan`，它内部已执行核验。若将来 C 在内部实际发生修复，程序会标为错误，避免把修复后的结果记到未修复组。
- `amap_lite.py` 逐方向按需查询 `/v5/direction/walking`，取实际步行路径长度。超过 1200 米或无步行方案时使用 `/v5/direction/transit/integrated` 第一条路线。公交统一请求实验日 10:00，形成静态有向矩阵。高德秒数按段向上取整到分钟。路网数据缺失会明确报错，绝不用均速补成高德实测。
- 原始响应存放在 `cache/exp/<snapshot>/`，请求签名排除密钥，错误响应单独归档，限流轮换。默认复现直接复用标准化路段，每种方法每次采样首次读取一条有向边计一次快照命中。核对原始响应或重新采样时，分别统计高德 HTTP 请求与原始文件命中，准备阶段单列。`route_snapshot.json` 仅保存本次实际使用的 121 条标准化路段，含方向、距离、时间、步行、费用与简化轨迹。
- 在线命令复用匹配的缓存。若要另采日期，修改配置中的 `date` 和 `snapshot`，保留旧缓存。高德服务范围、营业信息和 POI 搜索结果可能变化，遇到主教堂关闭、周历缺失或 ID 不匹配时会报错。不要把新日期与历史样本混在一起。

## 输出和检查

`results.json` 的 `results[]` 按场景和方法排序。每项由 `case`、`method`、`repeat` 唯一定位，C、D 固定为第 1 次。`plan` 包含 TripPlan 的地点、时间轴、交通、核验记录和约束，`metrics` 对应 CSV 行。A 还包括 `llm` 和逐段 `leg_comparison`。D、E 另存 `visit_changes`，列出保留和丢掉的地点编号。顶层 `repair_summary` 按方法汇总成功数、初检失败行程数和修复成功率。S5 的 C 另存 `certificate.subsets` 和全部最小基数冲突集。无解方案保留空 `days`、`reason` 和 `conflicts`，前端应展示原因。

|CSV 列|含义|
|---|---|
|`status`、`baseline`、`failure`|运行状态、A/B/E 来源与失败原因。运行完成和行程可执行分别记录。|
|`feasible_rate`、`conflicts`、`hard_violations`|沿用 bench 的逐行 0/1、时间相关 FAIL 数与所有 FAIL 数，详见报告。|
|`a_claimed_travel_min`、`a_amap_travel_min`、`a_gap_min`|仅对 A 新估时的路段求和，差值为高德减声称。S4 的全程交通另含历史 34 分钟。|
|`conflicts_before/after`、`hard_violations_before/after`|初检、末检的时间冲突数和硬约束违反数。旧字段 `initial_failures` 仍是单份行程的初检 FAIL 条数。|
|`repair_rounds`、`repair_success_rate`|轮数为通过复核并写回的修复次数。沿用 C2 的单行标志，D/E 有行程且初检失败时，成功记 1，失败记 0，其余留空。|
|`method_initial_failures`、`method_repair_successes`、`method_repair_success_rate`|同一方法的初检失败行程数、修复成功数、成功数除以初检失败数。方法内各行重复展示，不能求和。分母为零时成功率留空。未找到可行编辑也计入分母。|
|`visits_before`、`dropped_visits`、`retained_visits`|按地点编号和出现次数匹配，含餐厅及已开始的到访，不含起终点和等待。新增必去或替换餐厅不能抵消删点。|
|`return_slack_before_min`、`return_slack_after_min`、`return_slack_delta_min`|返程余量为截止时刻减实际排程到达时刻。变化为末检减初检，无行程留空。|
|`elapsed_ms`、`incremental_ms`、`llm_ms`|本次端到端耗时、本方法新增耗时、原模型采样耗时。B 加回 A 的生成部分，E 加回 B 耗时。离线端到端时间仅含本地重建，不加原采样延迟。子集枚举单独复核。|
|`amap_calls`、`amap_cache_hits`、`directed_edges`|实际请求、缓存命中、方法内查询过的不同有向边数。|

```powershell
py -3.11 -m unittest experiments.test_experiments
```

测试覆盖全部 40 行、两次采样与 A/B/E 配对、修复前后指标、必去保留、延误前缀、锁定到站、营业周历、冲突子集、事件流、回退、限流轮换和脱敏。运行 `py -3.11 -m pytest -q` 可检查全套测试。样本量很小，场景共享候选和历史，不讨论统计显著性。
