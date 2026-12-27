# Tripilot 数据协议（已冻结，v1）

所有模块只通过 **TripPlan JSON** 交换数据。改字段要先找 KING，可以加字段，不能改名或删字段。
时间一律用本地时间 ISO 字符串 `YYYY-MM-DDTHH:MM`，跨天行程也用同一种格式。坐标用 GCJ-02 `[lng, lat]`（高德坐标系）。

## TripPlan
```jsonc
{
  "trip_id": "gz-1day-001",
  "mode": "live",                 // live = 本次真实调用高德生成；demo = 历史真实运行的快照，前端必须标注“历史演示案例”
  "title": "广州 · 一日城市漫游",
  "subtitle": "两人 · 摄影与美食",
  "city": "广州",
  "created_at": "2026-12-27T18:00",
  "request": {
    "raw_text": "用户原话",
    "origin":   {"name": "琶洲", "lng": 113.36, "lat": 23.10},
    "home":     {"name": "琶洲", "lng": 113.36, "lat": 23.10},   // 最终回家点
    "date_start": "2026-12-28", "days": 1, "travelers": 2,
    "budget_cny": 600,
    "earliest_depart": "2026-12-28T09:00",
    "latest_home":     "2026-12-28T21:00",
    "preferences": ["photography", "food", "citywalk"],      // 枚举见下
    "pace": "relaxed",                                        // relaxed | normal | intense
    "must_visit": ["沙面"], "avoid": ["广州塔"],
    "tickets": [ /* Ticket，用户导入或高德公交接口返回的列车 */ ]
  },
  "places": { "<place_id>": Place },
  "days": [ { "date": "2026-12-28", "items": [ Item ] } ],
  "metrics": {
    "total_travel_min": 0, "walk_m": 0, "cost_cny": 0,
    "return_slack_min": 0, "n_visits": 0, "must_coverage": 1.0, "utility": 0.0
  },
  "harness": {
    "rounds": [ { "round": 0, "checks": [ Check ], "actions": [ "人能读懂的修复动作" ] } ],
    "final_status": "PASS",        // PASS | WARNING | FAIL
    "before_metrics": {}, "after_metrics": {}
  },
  "tool_log": [ { "t": "2026-12-27T18:00:01", "tool": "amap.place_text", "args": "关键词=沙面 城市=广州", "ok": true, "ms": 210, "cached": false } ],
  "unverified": [ "需要用户自行确认的信息，例如车票余票、酒店价格" ]
}
```

## Place
```jsonc
{
  "id": "p_shamian", "name": "沙面岛", "amap_id": "B00140XXXX",   // amap_id 为空表示未经高德核验
  "lng": 113.24, "lat": 23.11, "address": "...",
  "category": "sight",            // sight | food | hotel | station | home | other
  "open_hours": { "text": "全天开放", "windows": [["00:00","23:59"]], "status": "verified" },  // verified | unknown
  "stay_min": 60, "utility": 0.8, "cost_cny": 0,
  "intro": "一句话介绍", "why": "和用户偏好有什么关系",
  "photo": { "tips": "构图建议", "focal": "70-200mm", "best_time": "16:00-17:30", "evidence": "inferred" },  // evidence: inferred | sourced
  "image": { "url": "...", "source": "高德 POI 图片", "license": "高德 POI 图片，仅作展示" },          // 拿不到就填 null，不准编造
  "tags": ["photography"], "rating": 4.6,
  "alternatives": ["p_xxx"]
}
```

## Item（时间轴上的一个节点）
```jsonc
{
  "id": "d1_03", "kind": "visit",   // visit | meal | hotel | transit | ticket | buffer | home
  "place_id": "p_shamian",
  "start": "2026-12-28T10:20", "end": "2026-12-28T11:20",
  "locked": false,                  // true = 硬约束（车票、已完成节点），优化器不许移动
  "status": "planned",              // planned | done | skipped
  "leg": {                          // 从上一个 item 到这里的交通；第一个 item 为 null
    "mode": "walking",              // walking | transit | driving | railway | ferry
    "minutes": 12, "meters": 850, "cost_cny": 0,
    "source": "amap",               // amap | user_ticket | estimate（estimate 必须被 harness 标 WARNING）
    "summary": "步行 850 米", "polyline": [[113.24, 23.11], [113.25, 23.12]]
  },
  "note": ""
}
```

## Ticket
```jsonc
{ "id": "t1", "kind": "rail", "code": "G6xxx", "from": "广州南", "to": "深圳北",
  "depart": "2026-12-28T08:54", "arrive": "2026-12-28T09:30",
  "source": "amap_transit | user_input", "verified": false }
```

## Check（harness 统一输出）
```jsonc
{ "checker": "timeline", "status": "FAIL", "severity": "HIGH",   // PASS | FAIL | WARNING | UNKNOWN；HIGH | MEDIUM | LOW
  "affected": ["d1_03", "d1_04"], "issue": "相邻地点之间交通时间不足",
  "detail": { "required_min": 28, "allocated_min": 15 }, "repair_action": "SHIFT_OR_REORDER" }
```
无法核验的信息只能标 UNKNOWN 或 WARNING，不能标 PASS。

## 偏好枚举
photography, food, citywalk, history, couple, family, shopping, nightview, christmas, nature, museum

## 重规划事件 `POST /api/replan`
```jsonc
{ "trip_id": "...", "now": "2026-12-28T10:00",
  "event": { "type": "delay", "minutes": 60 } }
// type: delay{minutes} | skip{item_id} | extend{item_id, minutes} | add{query|place_id} | return_now{} | done{item_id}
```
规则：状态为 done 的节点和 locked 节点不动，只重排剩余节点；改完必须重新跑 harness。

## v1.1 新增（18:40，只加字段，不改旧字段）
Place 新增：
```jsonc
"gallery": [ { "url": "...", "thumb": "...", "source": "高德 POI 图片 | Wikimedia Commons", "license": "CC BY-SA 4.0 / 高德 POI 图片仅作展示", "author": "", "page_url": "原图页面" } ],
"photo": {
  ... 原有字段 ...,
  "spots": [ { "name": "沙面大街东段林荫道", "desc": "站在路中央绿化带，朝西拍", "lnglat": [113.24, 23.11] } ],   // 机位，AI 推测时 evidence=inferred
  "poses": [ { "title": "拱廊下回眸", "how": "人站在拱廊第二根柱子旁，侧身回头，拍摄者退后 6-8 米用 85mm" } ],   // 2~4 条
  "refs":  [ { "platform": "小红书", "url": "https://www.xiaohongshu.com/search_result?keyword=沙面%20拍照姿势" },
             { "platform": "抖音",   "url": "https://www.douyin.com/search/沙面%20拍照机位" } ]           // 只给外部搜索跳转，不抓取第三方图片
}
```
Item 新增：`"checkin": {"done_at": "...", "note": ""}`（出行模式打卡后写入，可选）。
