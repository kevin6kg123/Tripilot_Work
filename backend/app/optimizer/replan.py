"""Rebuild just the unexecuted suffix and audit the complete resulting trip."""
from copy import deepcopy
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context

from .common import (VISITS, active, day_windows, days_of, endpoint, fits, frozen, iso, leg_minutes,
                     meals_for, metrics, minute, must_ids, required_slack)
from .solver import VARIANTS, solve_one


def materialize(places, ids, depart, routes, existing=None):
    """Take a static directed snapshot for DP. The audit checks actual departures."""
    def lookup(pair):
        a, b = pair
        key = f"{a}|{b}"
        leg = routes.get(places, a, b, None, depart) or (existing or {}).get(key)
        return key, leg

    pairs = [(a,b) for a in sorted(ids) for b in sorted(ids) if a != b]
    # Each directed pair has a distinct memo key. Preserve traveler count and per-trip logging.
    context = copy_context()
    with ThreadPoolExecutor(max_workers=4) as workers:
        results = workers.map(lambda p: context.copy().run(lookup,p), pairs)
        return {key:leg for key,leg in results if leg}


def describe(event, target, places):
    name = places.get((target or {}).get("place_id"), {}).get("name", "")
    mins = event.get("minutes", 0)
    return {"delay": f"因晚到 {mins} 分钟", "skip": f"跳过 {name}",
            "extend": f"在 {name} {'延长' if mins >= 0 else '缩短'} {abs(mins)} 分钟", "add": f"新增 {name}",
            "done": f"已完成 {name}", "return_now": "立即返程"}[event["type"]]


def replan(plan: dict, event: dict, now: str, matrix_fn) -> dict:
    from ..harness import run_harness
    from ..harness.common import Routes

    new = deepcopy(plan)
    items = active(new)
    places, request = new["places"], new["request"]
    constraints = new.setdefault("constraints", {})
    kind = event["type"]
    time = minute(now)
    minutes = int(event.get("minutes", 0))
    target = next((item for item in items if item["id"] == event.get("item_id")), None)
    before = metrics(new)["return_slack_min"]

    def reject(reason, conflicts=None):
        unchanged = deepcopy(plan)
        unchanged["feasible"] = False
        unchanged["reason"] = reason
        unchanged["conflicts"] = conflicts or {}
        unchanged.setdefault("metrics", {})["feasible"] = False
        unchanged.setdefault("replan_log", []).append("无法重排，保留原行程。" + reason)
        return run_harness(unchanged, matrix_fn, max_rounds=1)

    if not items or not request.get("latest_home"):
        return reject("缺少当前位置或返程期限")
    if kind not in ("delay", "skip", "extend", "add", "return_now", "done") or (minutes < 0 and kind != "extend") or abs(minutes) > 1440:
        return reject("事件类型或时长无效")
    if kind in ("skip", "extend", "done"):
        if not target:
            return reject("找不到需要修改的节点")
        if kind != "done" and (frozen(target) or target["kind"] not in VISITS):
            return reject("不能跳过或延长锁定、已完成或非到访节点")
        if kind == "done":
            target["status"] = "done"
    if kind == "add":
        pid = event.get("place_id")
        if not pid and event.get("query"):
            pid = next((k for k, p in places.items() if p.get("name") == event["query"]), None)
        if pid not in places:
            return reject("新增地点尚未放入 places")
        target = {"place_id": pid}
    message = describe(event, target, places)
    home = items[-1]["place_id"]
    prefix, fixed, future = [], [], []
    durations = {}
    for n, item in enumerate(items):
        if item is target and kind == "skip":
            continue
        a, b = minute(item["start"]), minute(item["end"])
        if item is target and kind == "extend":
            if b + minutes <= a or (minutes < 0 and b + minutes < time):
                return reject("缩短后停留时间无效或早于当前时刻")
            b += minutes
            item["end"] = iso(b)
            item["extended"] = True
            durations[item["place_id"]] = b - a
        started = a < time or (a == time and (kind == "return_now" or item is target))
        if item.get("status") == "done" or n == 0 or (started and n < len(items)-1):
            if a <= time < b and kind == "return_now" and not frozen(item):
                item["end"] = now
            prefix.append(item)
        elif frozen(item):
            fixed.append(item)
        elif item["kind"] in VISITS:
            future.append(item)

    current = (event.get("current_place_id") or new.get("current_place_id")
               or endpoint(prefix[-1], "to", places))
    if current not in places:
        return reject("当前位置不在 places 中")
    depart = max(time + (minutes if kind == "delay" else 0), minute(prefix[-1]["end"]))
    completed = {i["place_id"] for i in prefix}
    pool = set(constraints.get("candidates", new.get("candidates", [])))
    pool.update(i["place_id"] for i in future)
    pool.difference_update(completed)
    pool.difference_update(i["place_id"] for d in new["days"] for i in d["items"]
                           if i.get("status") == "skipped")
    remaining = set(pool)
    remaining.update(i["place_id"] for i in future if i["kind"] == "meal")
    required = must_ids(new) - completed
    if kind == "skip" and target["place_id"] in required:
        return reject("该地点为必去点，请先取消必去要求")
    if kind in ("extend", "add") and target["place_id"] not in completed:
        required.add(target["place_id"])
        remaining.add(target["place_id"])
    windows = constraints.get("meal_windows", request.get("meal_windows"))
    if windows is None:
        windows = [i["meal_window"] for i in items if i.get("meal_window")]
    start, latest = minute(items[0]["start"]), minute(request["latest_home"])
    all_meals = meals_for(windows, start, latest, day_windows(start, latest, items))
    pending = all_meals[:]
    for item in prefix:
        if item["kind"] == "meal" or places.get(item["place_id"], {}).get("category") == "food":
            for slot in pending:
                if fits([slot], minute(item["start"]), minute(item["end"])):
                    pending.remove(slot)
                    break
    if kind == "return_now":
        required.clear()
        remaining.clear()
        pending.clear()
    elif pending:
        for meal in items:
            if meal["kind"] == "meal":
                remaining.update(pid for pid in places[meal["place_id"]].get("alternatives") or []
                                 if pid in places and places[pid].get("category") == "food")
    elif all_meals:
        remaining = {pid for pid in remaining if places.get(pid, {}).get("category") != "food"}
    if kind == "skip":
        constraints.setdefault("skipped", []).append(target["place_id"])
    if kind == "add" and target["place_id"] in constraints.get("skipped", []):
        constraints["skipped"].remove(target["place_id"])
    remaining.difference_update(constraints.get("skipped", []))
    constraints["candidates"] = sorted(remaining)
    positions = remaining | required | {current, home}
    for item in fixed:
        positions.update(endpoint(item, side, places) for side in ("from", "to"))
    routes = Routes(matrix_fn)
    problem = {
        "places": places, "start": {"place_id": current, "time": iso(depart)},
        "end": {"place_id": home, "latest": request["latest_home"]},
        "fixed": fixed, "must": sorted(required), "candidates": sorted(remaining),
        "meal_windows": [[iso(a), iso(b)] for a, b in pending],
        "slack_min": required_slack({**request, **constraints}, items),
        "preferences": request.get("preferences", []), "pace": request.get("pace"),
        "weights": constraints.get("weights", {}),
        "budget_cny": request.get("budget_cny"), "_durations": durations,
        "matrix": materialize(places, positions, iso(depart), routes, new.get("matrix")),
    }
    variant = new.get("variant", "balanced")
    result = solve_one(problem, variant if variant in VARIANTS else "balanced")
    late_reason = None
    if not result["feasible"] and kind == "return_now" and not fixed:
        # Still show the direct journey if it is too late to make the deadline.
        # Keep the original deadline for the final audit, and report the failure.
        direct = problem["matrix"].get(f"{current}|{home}")
        if current == home or direct:
            late_reason = result["reason"]
            arrival = depart + leg_minutes(direct)
            problem["end"] = {"place_id": home, "latest": iso(arrival + problem["slack_min"])}
            result = solve_one(problem, variant if variant in VARIANTS else "balanced")
    if not result["feasible"]:
        return reject(message + "，" + result["reason"], result["conflicts"])

    # Preserve historical IDs and records. Only newly inserted items get new IDs.
    used = {i["id"] for i in items}
    fixed_by_id = {i["id"]: i for i in fixed}
    suffix = active(result)[1:]
    seq = 0

    def fresh_id():
        nonlocal seq
        seq += 1
        while f"replan_{seq}" in used:
            seq += 1
        return f"replan_{seq}"

    if current != endpoint(prefix[-1], "to", places) or depart > minute(prefix[-1]["end"]):
        changed = current != endpoint(prefix[-1], "to", places)
        leg = None
        if changed:
            leg = routes.get(places, endpoint(prefix[-1], "to", places),
                             current, None, prefix[-1]["end"])
        prefix.append(dict(id=fresh_id(), kind="buffer", place_id=current,
                           start=now if changed else prefix[-1]["end"], end=iso(depart),
                           locked=True, status="done", leg=leg, note=message))
    unused = future[:]
    rebuilt = prefix[:]
    for item in suffix:
        if item["id"] in fixed_by_id and item["locked"]:
            locked = fixed_by_id[item["id"]]
            if locked["kind"] in ("ticket", "hotel"):
                # The reservation is fixed, but its access leg belongs to the
                # new predecessor. Fall back only to the solver's new edge.
                prev = rebuilt[-1]
                src = endpoint(prev, "to", places)
                dst = endpoint(locked, "from", places)
                if src == dst:
                    locked["leg"] = None
                else:
                    leg = routes.get(places, src, dst, None, prev["end"])
                    locked["leg"] = deepcopy(leg) if leg else item["leg"]
            rebuilt.append(locked)
            continue
        if item["kind"] == "home":
            if frozen(items[-1]) and items[-1]["place_id"] == home:
                continue
            item["id"] = items[-1]["id"]
        else:
            old = next((i for i in unused if i["place_id"] == item["place_id"]), None)
            if old:
                item["id"] = old["id"]
                item["note"] = old.get("note", "")
                unused.remove(old)
            else:
                item["id"] = fresh_id()
            if item["place_id"] in durations:
                item["extended"] = True
        rebuilt.append(item)
    new.update(days=days_of(rebuilt), metrics=result["metrics"], feasible=True)
    new.pop("reason", None)
    new.pop("conflicts", None)
    if late_reason:
        new["reason"] = late_reason
        new["feasible"] = new["metrics"]["feasible"] = False
    if kind == "return_now":
        constraints.update(meal_windows=[], return_now=True)
    else:
        constraints.pop("return_now", None)
    # Never reinsert canceled stops on an immediate return. Outstanding musts
    # still appear in the audit of the original request.
    run_harness(new, matrix_fn, max_rounds=1 if kind == "return_now" else 3)
    kept = {i["id"] for i in active(new)}
    removed = [places[i["place_id"]].get("name", i["place_id"]) for i in future
               if i["id"] not in kept]
    if removed:
        message += "，删去 " + "、".join(removed)
    after = new["metrics"]["return_slack_min"]
    new.setdefault("replan_log", []).append(f"{message}，返程缓冲 {before}→{after} 分钟")
    return new
