from ..optimizer.common import arrival_deadline, fits, iso, leg_minutes, minute, overnight, transfer_gap
from .common import check


def verify(ctx):
    if ctx.plan.get("feasible") is False:
        yield check("timeline", "FAIL", [], ctx.plan.get("reason", "没有可行行程"),
                    ctx.plan.get("conflicts", {}), "REVIEW_CONSTRAINTS")
    earliest = ctx.request.get("earliest_depart")
    for n, item in enumerate(ctx.items):
        a, b = minute(item["start"]), minute(item["end"])
        if a > b:
            yield check("timeline", "FAIL", [item["id"]], "结束早于开始",
                        {"duration_min": b - a}, "SHIFT_OR_REORDER")
        elif ctx.days and item["kind"] in ("visit", "meal") and not fits(ctx.days, a, b):
            yield check("timeline", "FAIL", [item["id"]], "到访超出当天的游览时段",
                        action="SHIFT_OR_REORDER")
        if not n:
            if earliest and a < minute(earliest):
                yield check("timeline", "FAIL", [item["id"]], "早于最早出发时间",
                            {"earliest_depart": earliest}, "SHIFT_OR_REORDER")
            continue
        prev = ctx.items[n-1]
        gap = a - minute(prev["end"])
        mins = leg_minutes(item.get("leg"))
        if overnight(item):
            deadline = arrival_deadline(item)
            arrival = minute(prev["end"]) + mins + transfer_gap(prev, item)
            if arrival > deadline:
                yield check("timeline", "FAIL", [prev["id"], item["id"]], "未能按时抵达酒店",
                            {"arrival": iso(arrival), "arrive_by": iso(deadline),
                             "shortfall_min": arrival - deadline}, "SHIFT_OR_REORDER")
            checkout = ctx.items[n+1] if n+1 < len(ctx.items) else None
            if not (item.get("locked") and checkout and checkout.get("locked")
                    and checkout["kind"] == "hotel" and checkout["place_id"] == item["place_id"]
                    and checkout["start"] == item["end"]):
                yield check("timeline", "FAIL", [item["id"]], "缺少锁定的入住或次日酒店出发节点",
                            action="REVIEW_CONSTRAINTS")
        if gap < mins:
            yield check("timeline", "FAIL", [prev["id"], item["id"]],
                        "相邻节点重叠或倒序" if gap < 0 else "相邻地点之间交通时间不足",
                        {"allocated_min": gap, "required_min": mins,
                         "shortfall_min": mins - gap}, "SHIFT_OR_REORDER")
