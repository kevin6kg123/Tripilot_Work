# Tripilot · 从出门到回家的旅行助手

[作品主页](https://www.geolearn.help/Tripilot/) · [下载方案 PDF](https://www.geolearn.help/Tripilot/media/Tripilot.pdf?v=1228) · [打开工作台](https://www.geolearn.help/Tripilot/app/) · [视频演示](https://www.geolearn.help/Tripilot/media/Tripilot.mp4?v=1228)

![Tripilot 首页](docs/screens/web/home.png)

想在沙面多拍半小时，晚上九点还赶得回琶洲吗？Tripilot 把高德地图、逐站时间表和返程期限放在同一张工作台上。拖动黄色手柄或使用方向键，先看对到家时间的影响，再确认重排后面的行程。

## 先试一份行程

| 历史案例 | 推荐操作 |
| --- | --- |
| [广州一日游](https://www.geolearn.help/Tripilot/app/#/trip/demo-guangzhou-1day) | 打开运行图，延长停留时间，再看回家余量 |
| [广深两天一夜](https://www.geolearn.help/Tripilot/app/#/trip/demo-gz-sz-2day) | 按天查看酒店、车次和接驳，比较不同排法 |
| [粘贴攻略体检](https://www.geolearn.help/Tripilot/app/#/trip/demo-audit) | 展开体检明细，查看路线冲突与修复记录 |

在 [模板中心](https://www.geolearn.help/Tripilot/app/#/templates) 回放广州案例的七个子任务。左侧可暂停、跳转步骤，右侧可在地图与逐站清单之间切换。可以试算额外停留时间，再用同一模板发起自己的规划。

![模板回放与地图选点](docs/screens/web/preview.png)

示例的首次调整会另存行程。任务中心只在当前浏览器保存入口。在线规划会将文本交给服务端解析，避免填写证件号码和联系方式。行程链接可以打开对应内容，请勿公开私人行程。

![高德地图与时间表](docs/screens/web/trip.png)

| 任务监控 | 近期天气 |
| --- | --- |
| ![任务分解](docs/screens/web/monitor.png) | ![通过高德 MCP 加载预报](docs/screens/web/weather.png) |

**随身文件**　在「行程文件」导出 HTML、Word 或日历。HTML 单文件支持离线展开站点、打印和返程试算。导航与重新规划需要联网。

## MCP 与 Skill

- **使用高德工具**　工作台的「近期天气」调用[高德官方 MCP](https://developer.amap.com/api/mcp-server/gettingstarted) 的 `maps_weather`，路线仍使用高德 Web 服务。
- **接入 Tripilot**　将 [mcp.json](skills/tripilot/mcp.json) 中的 Streamable HTTP 地址添加至兼容客户端。可使用 `trip_examples`、`trip_itinerary`、`check_return`。仅提供历史案例与返程试算，不开放访客行程。
- **旅行 Skill**　查看 [SKILL.md](skills/tripilot/SKILL.md) 中的工具选择与交付流程。本项目为独立应用，未在千舆官方上架。
- **本地 MCP 服务**　安装 `python -m pip install -r requirements-mcp.txt`，在仓库根目录执行 `python -m backend.app.bridge`。客户端连接 `http://127.0.0.1:8766/mcp`，示例中的交互链接默认指向公开站点。

## 架构

```
自然语言需求
  → parser.py        需求解析：LLM 把需求转成结构化约束；没有 LLM 时用规则解析兜底
  → railplan.py      城际列车：12306 公开时刻表选去程/返程各 1 趟，作为锁定节点
  → candidates.py    候选池：必去点 + 按偏好检索的 POI + 餐厅 + 车站 + 酒店（均经高德核验）
  → matrix.py        非对称交通矩阵：步行 / 公交 / 驾车真实路径，磁盘缓存
  → optimizer/       带时间窗的定向越野（TOPTW）：标号 DP 精确求解 + 束搜索 + 2-opt，输出 4 套方案
  → harness/         9 个确定性核验器 → 自动修复 → 最多 3 轮，输出 PASS / WARNING / FAIL / UNKNOWN
  → TripPlan JSON    （协议见 docs/CONTRACT.md）
  → 前端（静态 ES modules，由后端托管）/ publisher（DOCX 旅行手册、ICS 日历），浏览器生成离线 HTML
```

- 后端：Python 3.11 + FastAPI，入口 `python -m backend.app.main`，默认 http://127.0.0.1:8765
- 前端：原生 HTML/CSS/ES modules，无需构建，由后端静态托管
- 数据：`backend/app/` 为后端代码，`frontend/` 为前端，`docs/` 为协议与说明，`experiments/` 为离线实验

## 使用的高德能力

Web 服务 API（`restapi.amap.com`，Key 只在服务端使用，绝不下发浏览器）：

| 能力 | 接口 | 用途 |
|---|---|---|
| POI 关键字搜索 | `/v5/place/text` | 必去点核验、按偏好检索景点、餐厅 |
| POI 周边搜索 | `/v5/place/around` | 路线周边餐厅、到达站附近酒店、拍照机位 |
| POI 详情与图片 | `/v5/place/detail` | 景点图廊与照片 |
| 输入提示 | `/v3/assistant/inputtips` | 地名补全兜底 |
| 地理编码 | `/v3/geocode/geo` | 地名 → 坐标 |
| 逆地理编码 | `/v3/geocode/regeo` | 坐标 → 城市 / 区县 |
| 步行路径规划 | `/v5/direction/walking` | ≤1.2 km 的步行路段 |
| 公交路径规划 | `/v5/direction/transit/integrated` | 公交 / 地铁综合方案（含票价、步行距离） |
| 驾车路径规划 | `/v5/direction/driving` | 驾车对照路线、公交不可用时的降级 |
| 静态地图 | `/v3/staticmap` | 旅行手册的路线总览图 |

JS API 2.0（`webapi.amap.com/maps?v=2.0`，浏览器端使用 JS Key + 安全密钥）：

| 能力 | 用途 |
|---|---|
| `AMap.Map` | 交互地图（行程路线、拍照机位） |
| `AMap.Marker` | 站点 / 机位标注 |
| `AMap.Polyline` | 路线折线与机位连线 |
| 高德 URI（`uri.amap.com`） | 导航跳转、地点标记、搜索跳转 |

## 运行环境

- Python 3.11（Windows 用 `py -3.11`，macOS / Linux 用 `python3`）
- 依赖见 `requirements.txt`（fastapi、uvicorn、httpx、pydantic、python-dotenv、python-docx、qrcode、Pillow）
- 高德开放平台账号：一个 Web 服务 Key（可逗号分隔多个，填在 `AMAP_WEB_KEYS`），一个 JS API Key 及其安全密钥
- 可选：任意 OpenAI 兼容的 LLM 接口；不填则全部使用规则解析与模板

## 安装与启动

1. 安装依赖（推荐用启动脚本自动建虚拟环境 `.venv`）：

   Windows：双击 `start.bat`，或命令行执行

   ```bat
   start.bat
   ```

   `start.bat` 优先使用 `py -3.11`，找不到时退回 `python`；随后创建 `.venv`、安装依赖、在缺少 `.env` 时从 `.env.example` 复制一份，然后启动服务。

   macOS / Linux：

   ```bash
   ./start.sh
   ```

   `start.sh` 使用 `python3` 创建 `.venv`、安装依赖并以同样方式启动。

2. 打开 http://127.0.0.1:8765

3. 手动启动（等价）：

   ```bash
   python -m backend.app.main
   ```

   可用环境变量 `TRIPILOT_HOST`、`TRIPILOT_PORT` 修改监听地址和端口。

## API Key 配置

复制 `.env.example` 为 `.env`，把占位符换成自己的 Key（Key 由用户自己填写，仓库里不包含任何真实 Key）：

```ini
# 高德开放平台 https://console.amap.com
AMAP_WEB_KEY=your_web_service_key
AMAP_JS_KEY=your_js_api_key
AMAP_JS_SECURITY=your_js_security_code
# 可选：多个 Web 服务 Key 逗号分隔（轮换限流）
# AMAP_WEB_KEYS=key1,key2
# 可选：任意 OpenAI 兼容接口（不填则使用规则解析器）
LLM_PROVIDER=openai
LLM_BASE_URL=https://api.deepseek.com/v1
LLM_API_KEY=
LLM_MODEL=deepseek-chat
```

- `AMAP_WEB_KEY` / `AMAP_WEB_KEYS` 只用于服务端调用 Web 服务 API，不会出现在 `/api/config` 或任何响应里。
- `AMAP_JS_KEY` 与 `AMAP_JS_SECURITY` 会下发到浏览器，用于 JS API 2.0（这是高德的要求）。
- `.env` 已被 `.gitignore` 忽略，请勿提交。

## 示例模式

`examples/` 下的 JSON 是**历史真实运行快照**（`mode: "demo"`），不是实时调用高德生成的结果：

| 文件 | 内容 |
|---|---|
| `examples/demo-gz-sz-2day.json` | 广州琶洲 → 深圳两天一夜（两人、预算 1500、拍照 / 海边 / 夜景 / 潮汕菜）：12306 选出的往返车次（锁定车票）、深圳住宿酒店节点、`rail_options` 备选车次 |
| `examples/demo-guangzhou-1day.json` | 广州一日游（两人、预算 600、必去沙面、不去广州塔） |
| `examples/demo-audit.json` | 对 `examples/audit_sample.txt` 粘贴攻略的体检与自动修复结果（第 0 轮 9 处路段 FAIL，修复后 0 FAIL） |

- `GET /api/examples` 列出这些案例；`GET /api/trips/{trip_id}` 读取（如 `/api/trips/demo-gz-sz-2day`）。
- 前端会把示例标注为「历史演示案例」。示例里的车次余票、票价、酒店房态均未核验，请以 12306 / 酒店官方为准。
- 重新生成案例：按对应需求调用 `POST /api/plan`（或 `POST /api/audit`），把结果 JSON 的 `mode` 改为 `"demo"`、`trip_id` 改成文件名，存到 `examples/`。

## 实验复现

`experiments/` 是「广州五场景 × 方法 A/B/C/D/E」的离线复现（高德真实路网快照，不联网）：

```bash
py -3.11 experiments/run_all.py            # 默认离线：从快照与模型记录重建 results.json / metrics.csv / experiment_report.md
py -3.11 experiments/run_all.py --replay   # 核对已有结果，任何差异都会以非零码退出
py -3.11 experiments/run_all.py --resample # 重新调用模型与高德采样（会覆盖实验输入）
```

测试：

```bash
py -3.11 -m unittest discover -s tests -p "test_optimizer*.py"
py -3.11 -m unittest discover -s tests -p "test_harness*.py"
py -3.11 -m pytest experiments/test_experiments.py -q
```

详见 `experiments/README.md`。安装 Playwright 并准备好 Edge 后，可运行 `py -3.11 tests/web_smoke.py` 验证线上入口、回放、试算、出行模式及断网打开的 HTML。

## 已知限制

- **12306 车次**：时刻来自 12306 公开查询，余票与票价以 12306 官方为准，购票请走 12306 链接；未查到车次时可自行导入车票。
- **高德境外配额**：高德 Web 服务对港澳等境外区域有单独的日配额（`USER_ABROAD_DAILY_QUERY_OVER_LIMIT`），配额用尽时境外 POI / 路线检索会失败并如实提示，不会编造数据。
- **拍照机位**：机位、拍照姿势与最佳时段为 AI 推测（`evidence: "inferred"`），仅作参考；小红书 / 抖音只提供搜索跳转，不抓取第三方内容。
- **费用**：餐厅人均来自高德并按人数计算；景点门票高德不提供，车票票价、酒店价格未核验，预算项标为 UNKNOWN / 待确认。
- **核验边界**：无法核验的信息只会标 UNKNOWN 或 WARNING，不会判 PASS。
- 实验样本量小，属于原型实验，不做统计显著性推断。
