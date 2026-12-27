"""Deterministic repairs. Try each edit on a copy before accepting it."""
from copy import deepcopy

from ..optimizer.common import (VISITS, arrival_deadline, charges, days_of, frozen, intervals,
                                iso, leg_minutes, minute, missing_must, must_ids,
                                numeric, opening, stay_bounds, transfer_gap, valid_leg)


def suggestions(failures):
    advice = []
    for failure in failures:
        detail = failure["detail"]
        ids = "、".join(str(x) for x in failure["affected"])
        short = detail.get("shortfall_min")
        if failure.get("repair_action") == "REVIEW_CONSTRAINTS":
            targets = [*detail.get("must", []), *detail.get("fixed", [])]
            if targets:
                action = "请调整以下冲突项之一或放宽返程期限：" + "、".join(targets)
            elif detail.get("meal_windows"):
                action = "请放宽冲突的用餐时段，或补充该时段营业的候选餐厅"
            else:
                action = "请核对出发地点、返程路段或最晚到家时间"
        elif short:
            action = f"请为 {ids} 再预留 {short} 分钟"
        elif failure["checker"] == "budget":
            action = f"请减少至少 {detail['excess_cny']} 元开销，或相应增加预算"
        else:
            action = {
                "poi": f"请补全 {ids} 的 {'、'.join(detail.get('missing', []))}",
                "route": f"请重新查询 {ids} 之间的交通",
                "transfer": f"请核对 {ids} 的车票和进出站时刻",
                "must": "请为必去点 " + "、".join(detail.get("missing", [])) + " 留出时间",
                "hours": f"请按营业或用餐时间调整 {ids or '餐厅'} 的到访时段",
                "return": "请补全正确的返家地点和返程路段",
                "timeline": f"请调整 {ids} 的起止时间",
            }.get(failure["checker"], failure["issue"])
        if action not in advice:
            advice.append(action)
    return advice


class Repair:
    def __init__(self, ctx, failures):
        self.ctx = ctx
        self.items = ctx.items
        self.places = ctx.places
        self.must = must_ids(ctx.plan)
        self.bad_legs = {c["affected"][-1] for c in failures if c["checker"] == "route"}
        self.problems = {c["checker"] for c in failures}
        self.previous = {b["id"]: a for a, b in zip(self.items, self.items[1:])}
        self.by_id = {item["id"]: item for item in self.items}
        self.latest = ctx.request.get("latest_home")
        self.limit = minute(self.latest) - ctx.slack if self.latest else None
        self.budget = ctx.request.get("budget_cny")
        # A delay can have a completed buffer after visits still marked "planned".
        # Never move, compress or insert anything into the committed history.
        now = (ctx.plan.get("replan_request") or {}).get("now_iso")
        self.prefix_len = max((n for n, i in enumerate(self.items, 1)
                               if i.get("status") == "done" or (now and i["start"] < now)),
                              default=0)
        self.history = {i["id"] for i in self.items[:self.prefix_len]}
        self.meals = ctx.meals

    def movable(self, item):
        return (item["id"] not in self.history and not frozen(item)
                and item["kind"] in ("visit", "meal"))

    def schedule(self, order, mode):
        if not order or order[:self.prefix_len] != self.items[:self.prefix_len]:
            return None
        # Plain itineraries often carry the windows only on the request. If
        # every meal is needed, reserve them in the candidate's visit order.
        dining = [i["id"] for i in order if i["kind"] == "meal"
                  or self.places.get(i["place_id"], {}).get("category") == "food"]
        reserved = dict(zip(dining, self.meals)) if len(dining) == len(self.meals) else {}
        result = order[:self.prefix_len]
        for original in order[self.prefix_len:]:
            item = dict(original)
            a, b = minute(item["start"]), minute(item["end"])
            p = self.places.get(item.get("place_id"), {})
            duration = max(0, b - a)
            if self.movable(item):
                lo, base, hi = stay_bounds(p)
                if b < a:
                    duration = base
                if not item.get("extended"):
                    duration = lo if mode == "short" else max(lo, min(duration, hi))
            if not result:
                earliest = self.ctx.request.get("earliest_depart")
                ready = max(a, minute(earliest)) if earliest else a
            else:
                prev = result[-1]
                src, dst = self.ctx.endpoints(prev, item)
                old = self.previous.get(item["id"])
                changed = not old or (src, dst) != self.ctx.endpoints(old, self.original(item))
                leg = item.get("leg")
                if changed or item["id"] in self.bad_legs or not valid_leg(leg):
                    mode_hint = None if changed else (leg or {}).get("mode")
                    ref = self.ctx.lookup(prev, item, mode_hint) if src != dst else None
                    if src != dst and not ref:
                        return None
                    if frozen(item) and leg != ref:
                        return None
                    if not frozen(item):
                        item["leg"] = leg = deepcopy(ref)
                ready = minute(prev["end"]) + leg_minutes(leg) + transfer_gap(prev, item)
            if frozen(item):
                if ready > arrival_deadline(item) or a > b:
                    return None
            else:
                if mode == "shift":
                    ready = max(ready, a)
                start = ready
                if item["kind"] in VISITS:
                    horizon = self.limit if self.limit is not None else ready + 1440
                    slots = opening(p, ready, horizon)
                    if self.ctx.days and item["kind"] in ("visit", "meal"):
                        slots = [(max(s, u), min(t, v)) for u, v in self.ctx.days for s, t in slots]
                    if item["id"] in reserved:
                        u, v = reserved[item["id"]]
                        slots = [(max(s, u), min(t, v)) for s, t in slots]
                    if item.get("meal_window"):
                        meals = intervals([item["meal_window"]], ready, horizon)
                        slots = [(max(s, u), min(t, v)) for s, t in slots for u, v in meals]
                    start = next((s for s, t in slots if s + duration <= t), None)
                    if start is None:
                        return None
                item["start"], item["end"] = iso(start), iso(start + duration)
            result.append(item)
        if self.limit is not None and minute(result[-1]["end"]) > self.limit:
            return None
        if numeric(self.budget):
            total = sum(cost for _, cost in charges(self.ctx.plan, result) if numeric(cost))
            if round(total, 2) > self.budget:
                return None
        return result

    def original(self, item):
        return self.by_id.get(item["id"], item)

    def trials(self, order, actions):
        for mode in ("shift", "early", "short"):
            result = self.schedule(order, mode)
            if result and result != self.items:
                edits = actions[:]
                if self.bad_legs:
                    edits.append("按交通矩阵重新计算异常路段")
                if mode == "short":
                    edits.append("在允许范围内压缩停留时间")
                if self.problems & {"return", "transfer"}:
                    edits.append("为返程或进站增加缓冲")
                if any((i["start"], i["end"]) != (self.original(i)["start"], self.original(i)["end"])
                       for i in result):
                    edits.append("按实际交通耗时顺延相邻节点" if mode == "shift" else "重新安排到访时间")
                yield result, edits

    def candidates(self):
        if (not self.items or not (self.problems - {"poi"})
                or self.ctx.plan.get("feasible") is False or self.ctx.constraints.get("return_now")):
            return
        order = self.items[:]
        actions = []
        home = self.ctx.home_id()
        if home in self.places and (order[-1]["kind"] != "home" or order[-1]["place_id"] != home):
            if order[-1]["kind"] == "home" and len(order) > 1 and not frozen(order[-1]):
                order[-1] = dict(order[-1], place_id=home, leg=None)
            else:
                start = order[-1]["end"]
                order.append(dict(id="return_" + home, kind="home", place_id=home, leg=None,
                                  start=start, end=start, status="planned", locked=False, note=""))
            actions.append("补全指定返家地点和返程路段")
        missing = missing_must(self.ctx.plan, order)
        for pid in sorted(missing):
            if pid not in self.places:
                continue
            p = self.places[pid]
            start = order[0]["start"]
            item = dict(id="must_" + pid, place_id=pid, start=start,
                        end=iso(minute(start) + stay_bounds(p)[1]), status="planned",
                        locked=False, note="", leg=None,
                        kind="meal" if p.get("category") == "food" else "visit")
            order.insert(max(1, len(order) - 1), item)
            actions.append("补入必去点 " + p.get("name", pid))
        yield from self.trials(order, actions)
        for index, item in enumerate(order):
            if not self.movable(item) or item["kind"] != "meal" or item["place_id"] in self.must:
                continue
            p = self.places.get(item["place_id"], {})
            for pid in p.get("alternatives") or []:
                alt = self.places.get(pid, {})
                if alt.get("category") != "food" or not alt.get("amap_id"):
                    continue
                repl = dict(item, place_id=pid, leg=None,
                            end=iso(minute(item["start"]) + stay_bounds(alt)[1]))
                yield from self.trials(order[:index] + [repl] + order[index+1:],
                                       actions + ["更换备选餐厅 " + alt.get("name", pid)])
        for index, item in enumerate(order):
            if not self.movable(item):
                continue
            rest = order[:index] + order[index+1:]
            for j in range(max(1, self.prefix_len), len(rest)):
                if j != index:
                    yield from self.trials(rest[:j] + [item] + rest[j:],
                                           actions + ["重排参观和用餐顺序"])
        if not self.problems & {"return", "transfer", "budget", "hours", "timeline", "must"}:
            return
        optional = [i for i in order if self.movable(i) and i["kind"] != "meal"
                    and i["place_id"] not in self.must and not i.get("extended")]
        optional.sort(key=lambda i: self.places.get(i["place_id"], {}).get("utility") or 0)
        for item in optional:
            order.remove(item)
            pid = item["place_id"]
            actions.append("删除效用最低的非必去点 " + self.places.get(pid, {}).get("name", pid))
            yield from self.trials(order, actions)


def with_items(plan, result):
    skipped = [i for d in plan["days"] for i in d["items"] if i.get("status") == "skipped"]
    for item in skipped:
        pos = next((n for n, i in enumerate(result) if i["start"] > item["start"]), len(result))
        result.insert(pos, item)
    return {**plan, "days": days_of(result)}
