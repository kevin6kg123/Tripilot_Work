# Tripilot 架构（v1，已冻结）

Python 3.11 + FastAPI 后端；前端是静态文件，不需要构建（HTML + CSS + 原生 ES modules），由后端托管。
启动方式：`python -m backend.app.main`，然后打开 http://127.0.0.1:8765。

```
自然语言需求
  → parser.py         需求解析：LLM 把需求转成 TripRequest JSON；没有 LLM 时用规则解析兜底
  → tools/amap.py     高德 Web 服务：输入提示 / 关键字搜索 / 周边搜索 / 地理编码 / 步行·公交·驾车路径（磁盘缓存）
  → candidates.py     候选池：必去点 + 按偏好检索的 POI + 餐厅 + 起终点，总数 ≤ 14
  → matrix.py         非对称交通成本矩阵：先用直线距离初筛，再用高德真实路径计算 k 近邻边；矩阵按 (起点, 终点, 方式) 缓存
  → optimizer/        带时间窗的定向越野问题（TOPTW）：标号 DP 精确求解 + 束搜索 + 2-opt；输出 4 套方案
  → harness/          9 个确定性核验器 → 修复器 → 最多 3 轮 → before/after 指标
  → TripPlan JSON     （docs/CONTRACT.md）
  → 前端 / publisher（DOCX 旅行手册、ICS 日历）
```

## HTTP API（后端负责实现，前端只调用这些接口）
| 方法 | 路径 | 说明 |
|---|---|---|
| GET | /api/config | 返回 `{amap_js_key, amap_js_security, llm_ready, amap_ready}`。JS key 本来就会出现在浏览器里，Web 服务 key 绝不下发 |
| GET | /api/examples | 历史演示案例列表 `[{trip_id,title,subtitle,mode:"demo"}]` |
| POST | /api/plan | `{text, overrides?}` → `{job_id}` |
| GET | /api/jobs/{job_id} | `{status: running/done/error, steps:[{name,status,detail,t}], trip_id?}`。steps 由真实流水线逐步写入，不允许做假进度 |
| GET | /api/trips/{trip_id} | TripPlan |
| POST | /api/replan | 见 CONTRACT，返回新的 TripPlan（包含新的 harness 结果） |
| POST | /api/compare/{trip_id} | 用同一候选池计算 baseline（LLM 直接排的顺序 / 原始顺序），返回 `{baseline: TripPlan, optimized: TripPlan}` |
| GET | /api/export/{trip_id}.docx | 旅行手册（调用 publisher.export_docx） |
| GET | /api/export/{trip_id}.ics | 日历文件 |
| GET | /api/navurl?lng=&lat=&name= | 高德 URI 导航链接 |

## 文件所有权（不要改别人负责的文件，需要改就在自己的 NOTES 里提出）
| 负责人 | 路径 |
|---|---|
| 后端（S） | backend/app/main.py, api.py, parser.py, candidates.py, matrix.py, pipeline.py, store.py, llm.py, tools/*, examples/*, requirements.txt, start.* |
| 算法（C） | backend/app/optimizer/*, backend/app/harness/*, tests/test_optimizer*.py, tests/test_harness*.py |
| 前端（F） | frontend/* |
| KING | docs/*, backend/app/publisher/*（不许改） |

## 模块之间的函数接口
```python
# optimizer（C 实现，S 调用）
from backend.app.optimizer import solve, replan
plans = solve(problem: dict) -> list[dict]       # 4 套方案：balanced, photo, relaxed, max_coverage；每套都是完整 TripPlan 的 days+metrics
new_plan = replan(plan: dict, event: dict, now: str, matrix_fn) -> dict

# harness（C 实现，S 调用）
from backend.app.harness import run_harness
plan = run_harness(plan: dict, matrix_fn, max_rounds=3) -> dict   # 写入 plan["harness"]

# matrix_fn（S 实现）
matrix_fn(from_place: dict, to_place: dict, mode: str|None, depart: str) -> {"mode","minutes","meters","cost_cny","source","summary","polyline"}

# publisher（KING 实现）
from backend.app.publisher import export_docx, export_ics
export_docx(plan: dict, out_path: str) -> str
```

`problem` 的格式：
```python
{"places": {id: Place}, "start": {"place_id", "time"}, "end": {"place_id", "latest"},
 "fixed": [Item...],                 # 锁定节点（车票、酒店入住等）
 "must": [place_id], "candidates": [place_id],
 "meal_windows": [["11:30","13:30"], ["17:30","19:30"]],
 "pace": "relaxed", "budget_cny": 600, "preferences": [...],
 "matrix": {"i|j": {"minutes","meters","mode","cost_cny","source"}},   # 非对称
 "weights": {"utility":1.0, "travel":0.6, "walk":0.3, "cost":0.2, "slack":0.4}}
```
