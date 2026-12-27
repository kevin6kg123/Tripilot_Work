"""End-to-end pipeline: parse -> candidates -> matrix -> optimizer.solve -> harness -> store. Also replan and baseline compare.

optimizer / harness are owned by another engineer: they are imported lazily; if the optimizer is missing, fails, or finds
nothing feasible, a plain greedy planner (below) takes over and the harness reports the truth about it.
"""
from __future__ import annotations

import copy
import json
import re
import threading
import traceback
import uuid
import os
from datetime import date, datetime, timedelta

from . import candidates as C
from . import railplan as R
from . import llm, matrix as M, parser as P, store
from .photos import enrich_photos
from .tools import amap as A

STEP_DEFS = [("parse", "解析需求"), ("rail", "查询城际列车"), ("candidates", "检索候选点"), ("enrich", "生成地点介绍"), ("matrix", "计算交通矩阵"),
             ("solve", "求解行程"), ("harness", "行程核验"), ("publish", "整理输出")]
VARIANT_LABEL = {"balanced": "综合", "photo": "摄影", "relaxed": "轻松", "max_coverage": "高效"}
CN_NUM = "零一二三四五六七八九十"


# ----------------------------------------------------------------- lazy imports of the other modules
def _optimizer():
    try:
        from . import optimizer
        return optimizer if hasattr(optimizer, "solve") and hasattr(optimizer, "replan") else None
    except Exception:
        return None


def _run_harness(plan: dict, matrix_fn=M.matrix_fn, max_rounds: int = 3) -> dict:
    try:
        from .harness import run_harness
    except Exception as e:                                           # harness not available: say so, never fake PASS
        plan["harness"] = {"rounds": [{"round": 0, "checks": [{"checker": "harness", "status": "UNKNOWN", "severity": "HIGH",
                           "affected": [], "issue": f"核验模块不可用：{type(e).__name__}", "detail": {}, "repair_action": None}],
                           "actions": []}], "final_status": "WARNING", "before_metrics": {}, "after_metrics": {}}
        return plan
    return run_harness(plan, matrix_fn, max_rounds=max_rounds)


# ----------------------------------------------------------------- helpers
def _minute(s: str) -> int:
    return int((datetime.fromisoformat(s) - datetime(1970, 1, 1)).total_seconds() // 60)


def _iso(m: int) -> str:
    return (datetime(1970, 1, 1) + timedelta(minutes=m)).isoformat(timespec="minutes")


def _endpoint(item: dict, side: str, places: dict) -> str | None:
    if item.get("kind") == "ticket":
        return item.get(side + "_place_id") or (item.get("ticket") or {}).get(side + "_place_id") or item.get("place_id")
    return item.get("place_id")


def make_title(req: dict) -> tuple[str, str]:
    days = req.get("days", 1)
    city = req.get("city", "")
    oc, dc = req.get("origin_city", ""), req.get("dest_city", "")
    if dc:
        title = f"{oc or '出发地'} → {dc} · {CN_NUM[days] if days <= 10 else days}天{CN_NUM[days - 1] if days - 1 <= 10 else days - 1}夜" if days > 1 \
            else f"{dc} · 一日往返"
    else:
        title = f"{city} · 一日城市漫游" if days == 1 else f"{city} · {CN_NUM[days] if days <= 10 else days}日游"
    n = req.get("travelers", 1)
    who = "情侣" if "couple" in req.get("preferences", []) and n == 2 else ("独行" if n == 1 else f"{CN_NUM[n] if n != 2 else '两'}人")
    prefs = [P.PREF_LABEL[p] for p in req.get("preferences", []) if p in P.PREF_LABEL and p != "couple"][:3]
    return title, who + (" · " + "与".join(prefs) if prefs else "")


def _item_pairs(days: list[dict]) -> list[tuple[dict, dict]]:
    items = [i for d in days for i in d["items"] if i.get("status") != "skipped"]
    return list(zip(items, items[1:]))


def _stale_transit_legs(variants: list[dict], prob: dict) -> dict[tuple[str, str], dict]:
    """Transit legs whose stored duration differs by >30% from the AMap route at the time the plan really departs
    (the same comparison harness.route makes). Returns {"src|dst": fresh leg}."""
    places = prob["places"]
    stale: dict[tuple[str, str], dict] = {}
    for v in variants:
        if not (v.get("feasible", True) and v.get("days")):
            continue
        for a, b in _item_pairs(v["days"]):
            lg = b.get("leg")
            if not lg or lg.get("mode") != "transit" or lg.get("source") not in ("amap", "estimate"):
                continue
            src, dst = _endpoint(a, "to", places), _endpoint(b, "from", places)
            if src not in places or dst not in places or src == dst or (src, dst) in stale:
                continue
            try:
                ref = M.matrix_fn(places[src], places[dst], "transit", a.get("end"))
            except Exception:
                continue
            if not ref or ref.get("minutes") is None:
                continue
            if abs(lg["minutes"] - ref["minutes"]) > 0.3 * ref["minutes"]:
                stale[(src, dst)] = ref
    return stale


def attach_drive(days: list[dict], places: dict, depart: str | None = None) -> int:
    """Keep the driving comparison (time + polyline) next to every transit leg that was chosen."""
    n = 0
    items = [i for d in days for i in d["items"] if i.get("status") != "skipped"]
    for a, b in zip(items, items[1:]):
        lg = b.get("leg")
        if not lg or lg.get("mode") != "transit" or lg.get("source") != "amap" or "drive" in lg:
            continue
        src, dst = _endpoint(a, "to", places), _endpoint(b, "from", places)
        if src in places and dst in places and src != dst:
            r = M.matrix_fn(places[src], places[dst], None, depart)
            if r.get("drive"):
                lg["drive"] = r["drive"]
                n += 1
    return n


def _sig(v: dict) -> str:
    return json.dumps([(i["kind"], i["place_id"], i["start"]) for d in v["days"] for i in d["items"]])


# ----------------------------------------------------------------- greedy fallback planner
def greedy_plan(problem: dict) -> dict:
    """Very simple planner: nearest-useful-next with opening hours, meals and deadline checks. Fallback only."""
    places, mx = problem["places"], problem["matrix"]
    origin, home = problem["start"]["place_id"], problem["end"]["place_id"]
    t = _minute(problem["start"]["time"])
    latest = _minute(problem["end"]["latest"])
    slack = 40 if problem.get("fixed") and any(f["kind"] == "ticket" for f in problem["fixed"]) else 20
    fixed = sorted(problem.get("fixed", []), key=lambda f: f["start"])
    meals = sorted(([_minute(a), _minute(b)] for a, b in problem.get("meal_windows", [])))
    foods = {p for p in problem["candidates"] if places[p]["category"] == "food"}
    rest = [p for p in dict.fromkeys(problem["candidates"] + problem.get("must", [])) if p not in foods]
    must = set(problem.get("must", []))

    def leg(a, b):
        if a == b:
            return {"mode": "walking", "minutes": 0, "meters": 0, "cost_cny": 0, "source": "amap", "summary": "原地", "polyline": []}
        return mx.get(f"{a}|{b}") or M.estimate_leg(places[a], places[b])

    def open_start(pid, arrive, stay):
        oh = places[pid].get("open_hours") or {}
        if oh.get("status") != "verified" or not oh.get("windows"):
            return arrive
        day0 = arrive // 1440 * 1440
        for d in (0, 1440):
            for a, b in oh["windows"]:
                ha, hb = [int(x) for x in a.split(":")], [int(x) for x in b.split(":")]
                wa, wb = day0 + d + ha[0] * 60 + ha[1], day0 + d + hb[0] * 60 + hb[1]
                if wb < wa:
                    wb += 1440
                s = max(arrive, wa)
                if s + stay <= wb:
                    return s
        return None

    items: list[dict] = []
    seq = [0]

    def add(kind, pid, a, b, lg, **extra):
        seq[0] += 1
        it = {"id": f"g_{seq[0]:02d}", "kind": kind, "place_id": pid, "start": _iso(a), "end": _iso(b), "locked": False,
              "status": "planned", "leg": copy.deepcopy(lg) if lg else None, "note": ""}
        it.update(extra)
        items.append(it)
        return it

    add("home", origin, t, t, None)
    cur = origin
    while True:
        nf = fixed[0] if fixed else None
        limit_pos = _endpoint(nf, "from", places) if nf else home
        limit_t = _minute(nf["start"]) - 30 if nf else latest - slack
        pick = None
        want_meal = [m for m in meals if m[1] > t and (m[0] - 45 <= t or True)]
        meal = want_meal[0] if want_meal and t >= want_meal[0][0] - 50 else None
        pool = [p for p in foods if p not in {i["place_id"] for i in items}] if meal else rest
        best = -1.0
        for pid in pool:
            lg = leg(cur, pid)
            arrive = t + lg["minutes"]
            stay = places[pid].get("stay_min", 60)
            s = open_start(pid, arrive, stay)
            if s is None:
                continue
            if meal and not (s >= meal[0] - 5 and s + stay <= meal[1] + 20):
                if s + stay > meal[1] + 20:
                    continue
                s = max(s, meal[0])
            e = s + stay
            if e + leg(pid, limit_pos)["minutes"] > limit_t:
                continue
            score = (places[pid].get("utility") or 0.3) * (3 if pid in must else 1) / (20 + lg["minutes"])
            if score > best:
                best, pick = score, (pid, lg, s, e)
        if pick:
            pid, lg, s, e = pick
            add("meal" if pid in foods else "visit", pid, s, e, lg)
            if pid in foods:
                meals.remove(meal)
            else:
                rest.remove(pid)
            cur, t = pid, e
            continue
        if meal and t > meal[1]:
            meals.remove(meal)
            continue
        if nf:
            fixed.pop(0)
            src = _endpoint(nf, "from", places)
            it = copy.deepcopy(nf)
            it["leg"] = copy.deepcopy(leg(cur, src))
            items.append(it)
            cur, t = _endpoint(nf, "to", places), _minute(nf["end"])
            continue
        break
    lg = leg(cur, home)
    add("home", home, t + lg["minutes"], t + lg["minutes"], lg)
    days = []
    for it in items:
        d = it["start"][:10]
        if not days or days[-1]["date"] != d:
            days.append({"date": d, "items": []})
        days[-1]["items"].append(it)
    return {"variant": "balanced", "feasible": True, "days": days, "metrics": {"solver": "greedy_fallback"}, "constraints": {
        "must": list(problem.get("must", [])), "candidates": list(problem["candidates"]), "slack_min": slack,
        "meal_windows": problem.get("meal_windows", [])}}


# ----------------------------------------------------------------- solving with refinement
def _solve(problem: dict, say) -> tuple[list[dict], dict]:
    opt = _optimizer()
    info = {"solver": "greedy_fallback", "feasible_variants": 0, "refined_edges": 0, "relaxations": []}
    if opt is None:
        info["note"] = "optimizer 模块不可用，使用贪心排序临时顶替"
        return [greedy_plan(problem)], info
    prob = copy.deepcopy(problem)
    variants: list[dict] = []
    for attempt in range(3):
        for rnd in range(4):
            try:
                variants = opt.solve(prob)
            except Exception as e:
                info["note"] = f"optimizer 异常 {type(e).__name__}: {str(e)[:120]}"
                variants = []
                break
            todo = set()
            for v in variants:
                if v.get("feasible", True) and v.get("days"):
                    for a, b in _item_pairs(v["days"]):
                        lg = b.get("leg")
                        if not lg or lg.get("source") != "estimate":
                            continue
                        pa, pb = _endpoint(a, "to", prob["places"]), _endpoint(b, "from", prob["places"])
                        if pa in prob["places"] and pb in prob["places"] and pa != pb:
                            todo.add((pa, pb))
            todo = {p for p in todo if prob["matrix"].get(f"{p[0]}|{p[1]}", {}).get("source") == "estimate"}
            changed = False
            if todo and rnd < 3:
                say(f"补算求解器选中的 {len(todo)} 条估算路段")
                n = M.refine_edges(prob["places"], prob["matrix"], set(list(todo)[:40]), prob["start"]["time"])
                info["refined_edges"] += n
                changed = changed or n > 0
            # The matrix is queried at the trip's first departure; a bus/metro leg actually ridden hours later
            # runs on a different timetable. The harness re-queries every leg at its real departure time, so
            # refresh those matrix entries and solve again until the legs agree.
            stale = _stale_transit_legs(variants, prob)
            if stale and rnd < 3:
                say(f"按实际出发时段重算 {len(stale)} 条公交路段")
                for (pa, pb), ref in stale.items():
                    prob["matrix"][f"{pa}|{pb}"] = {k: ref[k] for k in ("minutes", "meters", "mode", "cost_cny", "cost_per_person",
                                                                         "source", "summary", "polyline", "walk_m", "drive", "fallback") if k in ref}
                info["retimed_edges"] = info.get("retimed_edges", 0) + len(stale)
                changed = True
            if not changed:
                break
        feas = [v for v in variants if v.get("feasible", True) and v.get("days")]
        if feas:
            info["feasible_variants"] = len(feas)
            m = (feas[0].get("metrics") or {})
            info["solver"] = m.get("solver", "optimizer")
            info["states"] = sum((v.get("metrics") or {}).get("states_expanded", 0) or 0 for v in variants)
            problem.update({k: prob[k] for k in ("matrix",)})
            return feas, info
        reason = (variants[0].get("reason") if variants else info.get("note")) or "无可行方案"
        if attempt == 0 and prob.get("meal_windows"):
            prob["meal_windows"] = []
            info["relaxations"].append("放宽：取消正餐时段约束")
        elif attempt == 1 and prob.get("slack_min", 20) > 10:
            prob["slack_min"] = 10
            info["relaxations"].append("放宽：返程缓冲降到 10 分钟")
        else:
            info["note"] = reason
            break
        say(f"无可行方案（{reason[:60]}），{info['relaxations'][-1]}")
    plan = greedy_plan(prob)
    info.update(solver="greedy_fallback", feasible_variants=1, note=info.get("note", "") + "；改用贪心方案")
    problem.update({k: prob[k] for k in ("matrix",)})
    return [plan], info


# ----------------------------------------------------------------- the pipeline
def _hotel_midpoint(days: list[dict], places: dict) -> tuple[float, float] | None:
    """Midpoint of the last sight on day 1 and the first sight on day 2 (falls back to any visit, then None)."""
    def sights(d, kinds):
        return [places[i["place_id"]] for i in d["items"] if i["kind"] in kinds and i.get("place_id") in places
                and places[i["place_id"]].get("category") in ("sight",)]
    if len(days) < 2:
        return None
    a, b = sights(days[0], ("visit",)), sights(days[1], ("visit",))
    if not a or not b:
        return None
    p, q = a[-1], b[0]
    return ((p["lng"] + q["lng"]) / 2, (p["lat"] + q["lat"]) / 2)


def _relocate_hotel(problem: dict, pool: dict, variants: list[dict], sinfo: dict, say) -> tuple[list[dict], dict]:
    """No district named in the request: put the hotel at the midpoint of day-1's last sight and day-2's first sight.

    The first solve used a hotel by the arrival station only to learn where those two sights are; the hotel is a locked
    node, so after moving it the plan is solved again (matrix edges to the new hotel are real AMap routes).
    """
    mid = _hotel_midpoint(variants[0]["days"], problem["places"])
    if not mid or not sinfo.get("feasible_variants") or sinfo["solver"] == "greedy_fallback":
        return variants, sinfo
    h = C.search_hotel(A.get_client(), mid)
    old_id = pool["hotel_id"]
    if not h:
        pool["notes"].append("按第一天最后一个景点和第二天第一个景点的中点没检索到合适酒店，保留到达站周边的酒店")
        return variants, sinfo
    new_id = C._slug("h", h)
    if new_id == old_id:
        pool["notes"].append("酒店位于第一天最后一个景点与第二天第一个景点的中点附近（3 km 内评分最高）")
        return variants, sinfo
    places, matrix = problem["places"], problem["matrix"]
    first = dict(places[old_id])
    trip_dates = [date.fromisoformat(problem["start"]["time"][:10]) + timedelta(days=i) for i in range(len(variants[0]["days"]))]
    pl = C.make_place(h, new_id, "hotel", 1, trip_dates, 0.0, [], stay_min=600)
    pl["open_hours"] = {"text": "住宿，入住时间以订单为准", "windows": [], "status": "unknown"}
    pl["intro"] = f"{h['name']}：位于当天最后一个景点与次日第一个景点的中点附近，高德评分较高，仅作示意，价格与房态需自行核实"
    pl["cost_cny"] = None
    trial = copy.deepcopy(problem)
    trial["places"][new_id] = pl
    del trial["places"][old_id]
    trial["matrix"] = {k: v for k, v in matrix.items() if old_id not in k.split("|")}
    for f in trial["fixed"]:
        if f["kind"] == "hotel":
            f["place_id"] = new_id
    pairs = {(new_id, o) for o in trial["places"] if o != new_id} | {(o, new_id) for o in trial["places"] if o != new_id}
    for a, b in pairs:
        trial["matrix"][f"{a}|{b}"] = M._entry(M.estimate_leg(trial["places"][a], trial["places"][b]))
    say(f"酒店移到两天景点的中点：{h['name']}，补算 {len(pairs)} 条路线")
    M.refine_edges(trial["places"], trial["matrix"], pairs, problem["start"]["time"])
    new_variants, new_info = _solve(trial, say)
    if not new_info.get("feasible_variants") or new_info["solver"] == "greedy_fallback":
        pool["notes"].append(f"酒店移到景点中点（{h['name']}）后排不出可行方案，保留到达站周边的酒店")
        return variants, sinfo
    # `places` / `fixed` are shared with the pool and the rest of _run: update them in place
    places.pop(old_id, None)
    places[new_id] = trial["places"][new_id]
    for f in problem["fixed"]:
        if f["kind"] == "hotel":
            f["place_id"] = new_id
    problem["matrix"] = trial["matrix"]
    pool["unverified"] = [u for u in pool["unverified"] if not u.startswith(f"酒店“{first['name']}”")]
    pool["unverified"].append(f"酒店“{h['name']}”价格和房态未核验，仅作住宿位置示意")
    pool["notes"].append(f"需求没提区域：酒店取第一天最后一个景点与第二天第一个景点的中点（{mid[0]:.4f},{mid[1]:.4f}）周边 3 km 评分最高的一家")
    pool["hotel_id"] = new_id
    new_info["refined_edges"] = new_info.get("refined_edges", 0) + sinfo.get("refined_edges", 0)
    return new_variants, new_info


# ----------------------------------------------------------------- the pipeline
def _count(log: list, prefix: str) -> tuple[int, int]:
    real = sum(1 for e in log if e["tool"].startswith(prefix) and not e["cached"])
    cached = sum(1 for e in log if e["tool"].startswith(prefix) and e["cached"])
    return real, cached


def run_pipeline(job: dict, text: str, overrides: dict | None = None) -> str:
    log: list = []
    with store.tool_log_scope(log):
        try:
            return _run(job, text, overrides, log)
        except Exception as e:
            traceback.print_exc()
            msg = "服务暂时无法完成规划，请稍后再试或打开历史案例。" if os.getenv("TRIPILOT_PUBLIC") else f"{type(e).__name__}: {e}"
            for s in job["steps"]:
                if s["status"] == "running":
                    store.step_end(job, s["key"], "error", msg[:200])
            store.finish_job(job, error=msg[:300])
            raise


def _run(job: dict, text: str, overrides: dict | None, log: list) -> str:
    say = lambda key: (lambda msg: store.step_update(job, key, msg))

    # 1 parse
    store.step_begin(job, "parse", "调用 LLM 解析需求，规则解析兜底" if llm.llm_ready() else "LLM 未配置，使用规则解析")
    req, meta = P.parse_request(text, overrides)
    d = f"出发/返回 {req['origin']['name']}→{req['home']['name']}；{req['date_start']} 起 {req['days']} 天，{req['travelers']} 人；" \
        f"偏好 {'、'.join(P.PREF_LABEL.get(p, p) for p in req['preferences'])}；必去 {'、'.join(req['must_visit']) or '无'}；" \
        f"不去 {'、'.join(req['avoid']) or '无'}；车票 {len(req['tickets'])} 张；" + ("LLM+规则" if meta["used_llm"] else "规则解析")
    store.step_end(job, "parse", "done", d)

    # 1b rail: only for intercity trips; the user's own trains always win per leg
    rail_res = None
    if R.needs_rail(req):
        store.step_begin(job, "rail", f"查询 12306 公开时刻表：{req['origin_city']}⇄{req['dest_city']}")
        rail_res = R.plan_rail(req, say("rail"))
        req["tickets"] = sorted(list(req["tickets"]) + rail_res["tickets"], key=lambda t: t["depart"])
        if rail_res["tickets"]:
            ts = rail_res["tickets"]
            store.step_end(job, "rail", "done", "；".join(f"{t['leg']}: {t['code']} {t['from']}→{t['to']} {t['depart'][5:].replace('T', ' ')}" for t in ts)
                           + f"；另有候选 去程 {len(rail_res['options']['outbound'])} / 返程 {len(rail_res['options']['return'])}")
        else:
            store.step_end(job, "rail", "done" if rail_res["ok"] else "warning",
                           "；".join(rail_res["notes"] + rail_res["unverified"]) or "去程、返程均使用用户提供的车次")
    else:
        with store._lock:
            job["steps"] = [s_ for s_ in job["steps"] if s_["key"] != "rail"]

    # 2 candidates
    store.step_begin(job, "candidates", "高德关键字/周边检索中")
    pool = C.build_pool(req, say("candidates"))
    if rail_res:
        pool["unverified"].extend(rail_res["unverified"])
        pool["notes"].extend(rail_res["notes"])
    places = pool["places"]
    cats = {c: sum(1 for p in places.values() if p["category"] == c) for c in ("sight", "food", "station", "hotel")}
    s_real, s_cached = _count(log, "amap.place")
    detail = (f"拿到 {sum(cats.values())} 个 POI（景点 {cats['sight']}、餐厅 {cats['food']}、车站 {cats['station']}、酒店 {cats['hotel']}），"
              f"高德检索 {s_real} 次，命中缓存 {s_cached} 次；必去点核验 {pool['stats']['must_verified']}/{len(req['must_visit'])}")
    if pool["notes"]:
        detail += "；" + "；".join(pool["notes"])
    store.step_end(job, "candidates", "done" if (cats["sight"] or pool["must"]) else "error", detail)
    if not (cats["sight"] or pool["must"]):
        raise RuntimeError("没有检索到任何可去的景点，请换个说法或补充目的地")

    _tv = M.travelers_scope(req["travelers"])
    _tv.__enter__()
    # 3a/3b enrich (LLM) in parallel with matrix (AMap)
    enrich_res: dict = {}

    def do_enrich():
        with store.tool_log_scope(log):
            enrich_res.update(C.enrich(places, req))

    store.step_begin(job, "enrich", "批量生成介绍与摄影建议（evidence=inferred）")
    th = threading.Thread(target=do_enrich, daemon=True)
    th.start()

    store.step_begin(job, "matrix", "高德步行/公交/驾车路径计算中")
    mx_places = {pid: p for pid, p in places.items()}
    n = len(mx_places)
    anchors = {pool["home_id"], pool["origin_id"]} | {p for f in pool["fixed"] for p in (f.get("from_place_id"), f.get("to_place_id"), f["place_id"]) if p}
    extra = {(a, b) for a in anchors for b in mx_places if a != b} | {(b, a) for a in anchors for b in mx_places if a != b}
    # Every directed pair gets a real AMap route: an estimate the solver leans on can be far off the real bus/metro
    # time, and the harness (correctly) fails a leg whose duration disagrees with the matrix by >30%.
    k = n - 1
    matrix, mstats = M.build_matrix(mx_places, k=k, depart=req["earliest_depart"], extra_pairs=extra,
                                    progress=lambda i, t: store.step_update(job, "matrix", f"已计算 {i}/{t} 条路线"))
    store.step_end(job, "matrix", "done" if mstats["edges_real"] else "error",
                   f"{n} 个地点，计算了 {mstats['edges_real']} 条真实路线（高德调用 {mstats['amap_calls']} 次，缓存命中 {mstats['cache_hits']} 次），"
                   f"其余 {mstats['edges_estimated']} 条为直线估算，仅在被选中时补算")
    th.join(timeout=240)
    store.step_end(job, "enrich", "done" if enrich_res else "error",
                   f"{enrich_res.get('targets', 0)} 个地点：LLM 生成 {enrich_res.get('llm_items', 0)} 个，模板兜底 {enrich_res.get('templated', 0)} 个"
                   if enrich_res else "介绍生成失败，使用空模板")
    if not enrich_res:
        for p in places.values():
            if p["category"] in ("sight", "food") and not p["intro"]:
                p["intro"], p["why"] = C._template_text(p, req["preferences"])
                if p["category"] == "sight":
                    p["photo"] = C._template_photo(p, req["preferences"])

    # earliest departure when a train must be caught and the user gave no start time
    if pool["fixed"] and not meta.get("earliest_explicit"):
        first = next((f for f in sorted(pool["fixed"], key=lambda f: f["start"]) if f["kind"] == "ticket"), None)
        if first and first["start"][:10] == req["date_start"]:
            lg = matrix.get(f"{pool['origin_id']}|{first['from_place_id']}")
            if lg:
                lead = int(lg["minutes"]) + 30 + 20
                earliest = max(_minute(f"{req['date_start']}T05:30"), _minute(first["start"]) - lead)
                if earliest < _minute(req["earliest_depart"]):
                    req["earliest_depart"] = _iso(earliest)
                    pool["notes"].append(f"为赶 {first['ticket']['code']} 将出发时间提前到 {req['earliest_depart'][11:]}")

    # 4 solve  (travelers scope stays open: matrix_fn / harness spot checks keep scaling fares by group size)
    store.step_begin(job, "solve", "时间窗定向越野求解中")
    req["meal_windows"] = pool["meal_windows"]
    problem = {"places": places, "start": {"place_id": pool["origin_id"], "time": req["earliest_depart"]},
               "end": {"place_id": pool["home_id"], "latest": req["latest_home"]}, "fixed": pool["fixed"],
               "must": pool["must"], "candidates": pool["candidates"], "meal_windows": pool["meal_windows"],
               "pace": req["pace"], "budget_cny": req.get("budget_cny"), "preferences": req["preferences"], "matrix": matrix,
               "tickets": req["tickets"], "weights": {"utility": 1.0, "travel": 0.6, "walk": 0.3, "cost": 0.2, "slack": 0.4}}
    variants, sinfo = _solve(problem, say("solve"))
    if pool.get("hotel_mode") == "midpoint" and pool.get("hotel_id"):
        variants, sinfo = _relocate_hotel(problem, pool, variants, sinfo, say("solve"))
    main = variants[0]
    n_visits = sum(1 for dd in main["days"] for i in dd["items"] if i["kind"] in ("visit", "meal"))
    store.step_end(job, "solve", "done" if sinfo["solver"] != "greedy_fallback" else "warning",
                   f"求解器 {sinfo['solver']}，展开 {sinfo.get('states', '—')} 个状态，{sinfo['feasible_variants']} 套方案可行；主方案安排 {n_visits} 个地点；"
                   f"补算 {sinfo['refined_edges']} 条估算路段" + ("；" + "；".join(sinfo["relaxations"]) if sinfo["relaxations"] else "")
                   + (f"；{sinfo['note']}" if sinfo.get("note") else ""))

    # 5 assemble + harness
    store.step_begin(job, "harness", "9 个确定性核验器运行中")
    for v in variants:
        attach_drive(v["days"], places, req["earliest_depart"])
    title, subtitle = make_title(req)
    trip_id = "trip-" + uuid.uuid4().hex
    req_clean = {k_: v for k_, v in req.items() if not k_.startswith("_")}
    plan = {
        "trip_id": trip_id, "mode": "live", "title": title, "subtitle": subtitle, "city": req["city"],
        "created_at": store.now_iso(seconds=False), "request": req_clean, "places": places,
        "days": main["days"], "metrics": main.get("metrics") or {}, "constraints": main.get("constraints") or {},
        "variant": main.get("variant", "balanced"), "harness": {}, "tool_log": [], "unverified": list(pool["unverified"]),
        "notes": list(meta["notes"]) + list(pool["notes"]),
    }
    if rail_res:
        plan["rail_options"] = rail_res["options"]
        plan["rail_meta"] = rail_res["meta"]
    plan = _run_harness(plan)
    alts = []
    for v in variants:
        alt = {"key": v.get("variant", "balanced"), "label": VARIANT_LABEL.get(v.get("variant", ""), v.get("variant", "")),
               "days": v["days"], "metrics": v.get("metrics") or {}}
        if v is not main:
            tmp = copy.deepcopy(plan)
            tmp["days"] = copy.deepcopy(v["days"])
            tmp["constraints"] = v.get("constraints") or tmp.get("constraints")
            tmp = _run_harness(tmp, max_rounds=2)
            alt.update(days=tmp["days"], metrics=tmp.get("metrics", alt["metrics"]))
            alt["harness_status"] = tmp["harness"]["final_status"]
        else:
            alt["harness_status"] = plan["harness"]["final_status"]
            alt["days"] = plan["days"]
            alt["metrics"] = plan.get("metrics", alt["metrics"])
        alts.append(alt)
    plan["alternatives"] = alts
    statuses = [c["status"] for r in plan["harness"]["rounds"][-1:] for c in r["checks"]]
    rounds = len(plan["harness"]["rounds"])
    store.step_end(job, "harness", "done" if plan["harness"]["final_status"] != "FAIL" else "warning",
                   f"{rounds} 轮核验，最终 {plan['harness']['final_status']}（PASS {statuses.count('PASS')} / WARNING {statuses.count('WARNING')} / "
                   f"UNKNOWN {statuses.count('UNKNOWN')} / FAIL {statuses.count('FAIL')}）")

    # 6 publish
    store.step_begin(job, "publish", "写入存储")
    plan = enrich_photos(plan, log)
    plan["tool_log"] = list(log)[:600]
    plan["steps"] = [{k_: v for k_, v in s.items() if not k_.startswith("_")} for s in job["steps"]]
    store.save_trip(plan)
    store.step_end(job, "publish", "done", f"行程 {trip_id} 已保存；工具调用 {len(log)} 次（高德 {sum(1 for e in log if e['tool'].startswith('amap'))}，LLM {sum(1 for e in log if e['tool'].startswith('llm'))}）")
    plan["steps"] = [{k_: v for k_, v in s.items() if not k_.startswith("_")} for s in job["steps"]]
    store.save_trip(plan)
    _tv.__exit__(None, None, None)
    store.finish_job(job, trip_id=trip_id)
    return trip_id


def start_job(text: str, overrides: dict | None = None) -> str:
    job = store.new_job(text, STEP_DEFS)
    th = threading.Thread(target=lambda: _safe_run(job, text, overrides), daemon=True)
    th.start()
    return job["job_id"]


def _safe_run(job, text, overrides):
    try:
        run_pipeline(job, text, overrides)
    except Exception:
        pass


# ----------------------------------------------------------------- replan
def replan_trip(plan: dict, event: dict, now: str) -> dict:
    opt = _optimizer()
    if opt is None:
        raise RuntimeError("optimizer.replan 暂不可用")
    old_log = list(plan.get("tool_log", []))
    with store.tool_log_scope([]) as log, M.travelers_scope(plan["request"].get("travelers", 1)):
        ev = dict(event)
        plan = copy.deepcopy(plan)
        if ev.get("type") == "add" and not ev.get("place_id"):
            q = (ev.get("query") or "").strip()
            if not q:
                raise ValueError("add 事件需要 query 或 place_id")
            pid = _add_place_by_query(plan, q)
            if not pid:
                raise ValueError(f"高德没有找到“{q}”")
            ev["place_id"] = pid
        new = opt.replan(plan, ev, now, M.matrix_fn)
        new = _run_harness(new)
        new["tool_log"] = (old_log + log)[-800:]
        new["mode"] = "live"
        new.setdefault("replan_events", []).append({"now": now, "event": event})
    if new["trip_id"].startswith("demo-"):
        new["trip_id"] = "trip-" + uuid.uuid4().hex
    store.save_trip(new)
    return new


def _ticket_items(plan: dict) -> dict[str, dict]:
    """leg -> ticket item. Auto-picked tickets carry `leg`; user tickets: first = outbound, last = return."""
    items = sorted([i for d in plan["days"] for i in d["items"] if i["kind"] == "ticket"], key=lambda i: i["start"])
    out: dict[str, dict] = {}
    for n, it in enumerate(items):
        leg = (it.get("ticket") or {}).get("leg") or ("outbound" if n == 0 else ("return" if n == len(items) - 1 else None))
        if leg and leg not in out:
            out[leg] = it
    return out


def switch_ticket(plan: dict, leg: str, code: str, depart: str) -> dict:
    """Swap the outbound/return train, re-solve everything that is not locked/done, re-run the harness."""
    opt = _optimizer()
    if opt is None:
        raise RuntimeError("optimizer.replan 暂不可用")
    if leg not in ("outbound", "return"):
        raise ValueError("leg 必须是 outbound 或 return")
    plan = copy.deepcopy(plan)
    req = plan["request"]
    slots = _ticket_items(plan)
    if leg not in slots:
        raise ValueError("这个行程没有可更换的城际车票（同城行程不需要车次）")
    old_item = slots[leg]
    with store.tool_log_scope([]) as log, M.travelers_scope(req.get("travelers", 1)):
        train = R.find_train(leg, code, depart, plan)
        if train is None:
            raise ValueError(f"没有在 12306 候选/当日时刻表里找到 {code}（{depart}）")
        tid = (old_item.get("ticket") or {}).get("id") or old_item.get("ticket_id") or ("r_out" if leg == "outbound" else "r_ret")
        new_t = R.ticket_of(train, leg, tid)
        d0 = date.fromisoformat(req["date_start"])
        dates = [d0 + timedelta(days=i) for i in range(req.get("days", 1))]
        stats: dict = {}
        unv: list = []
        fx = C.tickets_to_fixed([new_t], plan["places"], A.get_client(), req.get("travelers", 1), dates, stats, unv)
        if not fx:
            raise ValueError("新车次的车站未能经高德核验：" + "；".join(unv))
        new_item = fx[0]
        new_item["id"] = old_item["id"]
        # drop stale notices about the replaced train, add the new one
        old_ticket = dict(old_item.get("ticket") or {})
        old_code = old_ticket.get("code")
        plan["unverified"] = [u for u in plan.get("unverified", []) if not (old_code and u.startswith(f"车次 {old_code}"))] + unv
        req["tickets"] = sorted([t for t in req.get("tickets", []) if t.get("id") != tid] + [new_t], key=lambda t: t["depart"])
        old_item.clear()
        old_item.update(new_item)
        # chosen train leaves the option list; the replaced 12306 train goes back into it (user-typed trains have no booking list)
        opts = plan.setdefault("rail_options", {"outbound": [], "return": []})
        opts[leg] = [o for o in opts.get(leg, []) if not (o["code"] == code and o["depart"] == depart)]
        if old_ticket.get("source") == "12306_public":
            opts[leg] = sorted(opts[leg] + [R.option_of(old_ticket)], key=lambda o: o["depart"])
        # constraints: meal windows depend on where the locked items sit
        all_fixed = [i for d in plan["days"] for i in d["items"] if i.get("locked") and i["kind"] in ("ticket", "hotel")]
        cons = plan.setdefault("constraints", {})
        was_relaxed = not cons.get("meal_windows")          # the original solve may already have dropped the meal windows
        fresh = C.meal_windows_for(req, all_fixed, any(p["category"] == "food" for p in plan["places"].values()))
        done_ends = [i["end"] for d in plan["days"] for i in d["items"] if i.get("status") == "done"]
        first = plan["days"][0]["items"][0]["start"]
        now = max([first] + done_ends)
        trial = copy.deepcopy(plan)
        for d in trial["days"]:                      # old flexible items are regenerated from `candidates`
            d["items"] = [i for i in d["items"] if i.get("locked") or i.get("status") == "done" or i["kind"] == "home"]
        new, relaxed_note = None, ""
        for windows in ([[]] if was_relaxed else [fresh, []]):
            attempt = copy.deepcopy(trial)
            attempt["constraints"]["meal_windows"] = windows
            new = opt.replan(attempt, {"type": "delay", "minutes": 0}, now, M.matrix_fn)
            if new.get("feasible") is not False:
                if not windows and not was_relaxed:
                    relaxed_note = "；正餐时段排不开，已放宽"
                break
        if new.get("feasible") is False:
            raise ValueError("换成这趟车后行程无法排开：" + (new.get("reason") or "与其他约束冲突") + "。原行程未改动")
        new = _run_harness(new)
        new["tool_log"] = (list(plan.get("tool_log", [])) + log)[-800:]
        new["mode"] = "live"
        new.pop("alternatives", None)          # the other variants still carry the old train
        new.setdefault("replan_log", []).append(f"换乘 {leg}: {code} {depart[5:].replace('T', ' ')}{relaxed_note}")
    if new["trip_id"].startswith("demo-"):
        new["trip_id"] = "trip-" + uuid.uuid4().hex
    store.save_trip(new)
    return new


def _add_place_by_query(plan: dict, query: str) -> str | None:
    req = plan["request"]
    centre = None
    ps = [p for p in plan["places"].values() if p["category"] in ("sight", "food")]
    if ps:
        centre = (sum(p["lng"] for p in ps) / len(ps), sum(p["lat"] for p in ps) / len(ps))
    poi = C.resolve(query, plan.get("city") or req.get("city"), near=centre)
    if not poi or poi["lng"] is None:
        return None
    for pid, p in plan["places"].items():
        if p.get("amap_id") and p["amap_id"] == poi["amap_id"]:
            return pid
    pid = C._slug("p", poi)
    d0 = date.fromisoformat(req["date_start"])
    dates = [d0 + timedelta(days=i) for i in range(req.get("days", 1))]
    cat = "food" if poi.get("typecode", "").startswith("05") else "sight"
    pl = C.make_place(poi, pid, cat, req.get("travelers", 1), dates, 0.8, ["user_added"])
    pl["intro"], pl["why"] = C._template_text(pl, req.get("preferences", []))
    pl["why"] = "你在行程中临时添加；" + pl["why"]
    if cat == "sight":
        pl["photo"] = C._template_photo(pl, req.get("preferences", []))
    plan["places"][pid] = pl
    return pid


# ----------------------------------------------------------------- baseline compare
def _baseline_order(plan: dict) -> tuple[list[str], str]:
    places = plan["places"]
    cons = plan.get("constraints", {})
    pool = [pid for pid in dict.fromkeys(list(cons.get("must", [])) + list(cons.get("candidates", []))) if pid in places]
    if not pool:
        pool = [pid for pid, p in places.items() if p["category"] in ("sight", "food")]
    must = [p for p in cons.get("must", []) if p in places]
    req = plan["request"]
    order, source = None, "estimate"
    if llm.llm_ready():
        brief = [{"id": pid, "name": places[pid]["name"], "category": places[pid]["category"], "lng": round(places[pid]["lng"], 4),
                  "lat": round(places[pid]["lat"], 4), "rating": places[pid].get("rating")} for pid in pool]
        prompt = f"""你是一个普通的 AI 旅行助手，没有路网和营业时间数据。请只根据下面的候选点，为这次旅行直接排出游览顺序。
需求原文：{req.get('raw_text')}
{req['days']} 天，{req['earliest_depart']} 出发，{req['latest_home']} 前到家。必去：{[places[m]['name'] for m in must]}。
候选点：{brief}
输出 JSON：{{"order": ["候选点 id，按游览先后排列，只包含你认为一天/全程能玩完的点，必须包含必去点，餐厅按你认为合适的位置穿插"]}}"""
        obj = llm.chat_json(prompt, tag="llm.baseline_order", timeout=170)
        if isinstance(obj, dict) and isinstance(obj.get("order"), list):
            ids = [i for i in obj["order"] if i in pool]
            if ids:
                order, source = list(dict.fromkeys(ids)), "llm"
    if order is None:
        order = pool
    return order, source


def baseline_plan(plan: dict) -> tuple[dict, str]:
    places = plan["places"]
    req = plan["request"]
    order, source = _baseline_order(plan)
    fixed = sorted([copy.deepcopy(i) for d in plan["days"] for i in d["items"] if i.get("locked") and i["kind"] in ("ticket", "hotel")],
                   key=lambda i: i["start"])
    origin = next(i["place_id"] for d in plan["days"] for i in d["items"] if i["kind"] == "home")
    home = req.get("_home_id") or next(i["place_id"] for d in reversed(plan["days"]) for i in reversed(d["items"]) if i["kind"] == "home")
    t = _minute(req["earliest_depart"])
    latest = _minute(req["latest_home"])
    items: list[dict] = []
    seq = [0]

    def leg(a, b):
        e = M.estimate_leg(places[a], places[b])
        e["summary"] = "AI 直排：按直线距离与平均车速估算"
        return e

    def add(kind, pid, a, b, lg, **extra):
        seq[0] += 1
        it = {"id": f"b_{seq[0]:02d}", "kind": kind, "place_id": pid, "start": _iso(a), "end": _iso(b), "locked": False,
              "status": "planned", "leg": lg, "note": ""}
        it.update(extra)
        items.append(it)

    add("home", origin, t, t, None)
    cur = origin

    def push_fixed(f):
        nonlocal cur, t
        src = _endpoint(f, "from", places)
        it = copy.deepcopy(f)
        it["leg"] = leg(cur, src) if cur != src else None
        items.append(it)
        cur, t = _endpoint(f, "to", places), _minute(f["end"])

    for pid in order:
        stay = places[pid].get("stay_min", 60)
        lg = leg(cur, pid)
        while fixed and _minute(fixed[0]["start"]) <= t + lg["minutes"]:
            push_fixed(fixed.pop(0))
            lg = leg(cur, pid)
        start = t + lg["minutes"]
        # a naive planner starts a new day when the evening is over
        if start % 1440 >= 21 * 60 + 30 or start % 1440 < 6 * 60:
            start = (start // 1440 + (0 if start % 1440 < 6 * 60 else 1)) * 1440 + 9 * 60
        add("meal" if places[pid]["category"] == "food" else "visit", pid, start, start + stay, lg)
        cur, t = pid, start + stay
    for f in fixed:
        push_fixed(f)
    lg = leg(cur, home)
    add("home", home, t + lg["minutes"], t + lg["minutes"], lg)
    days = []
    for it in items:
        dd = it["start"][:10]
        if not days or days[-1]["date"] != dd:
            days.append({"date": dd, "items": []})
        days[-1]["items"].append(it)
    base = copy.deepcopy(plan)
    base.update(trip_id=plan["trip_id"] + "-baseline", mode="live", title="普通 AI 直排（对照）",
                subtitle="同一候选池，按" + ("大模型直接排序" if source == "llm" else "候选原始顺序") + "，交通时间按平均车速估算",
                days=days, alternatives=[], replan_log=[], harness={}, baseline_source=source)
    base.pop("steps", None)
    base["metrics"] = {}
    return base, source


def compare_trip(plan: dict) -> dict:
    with store.tool_log_scope([]) as log, M.travelers_scope(plan["request"].get("travelers", 1)):
        base, source = baseline_plan(plan)
        base = _run_harness(base, max_rounds=1)      # one audit round, no repair: an objective baseline
        base["tool_log"] = list(log)
    opt = copy.deepcopy(plan)
    opt["metrics"] = opt.get("metrics", {})
    return {"baseline": base, "optimized": opt, "baseline_source": source,
            "note": "baseline 与 optimized 使用同一候选池；baseline 的核验只检查、不自动修复"}
