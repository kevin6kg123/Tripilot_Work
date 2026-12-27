from ..optimizer.common import valid_leg
from .common import check


def verify(ctx):
    for prev, item in zip(ctx.items, ctx.items[1:]):
        ids = [prev["id"], item["id"]]
        src, dst = ctx.endpoints(prev, item)
        leg = item.get("leg")
        if src == dst and src is not None and not leg:
            continue  # No trip is needed while waiting at the same place.
        if not valid_leg(leg):
            yield check("route", "FAIL", ids, "缺少有效交通路段", action="RECALCULATE_LEG")
            continue
        if leg.get("source") == "estimate":
            yield check("route", "WARNING", ids, "交通时间来自估算", {"minutes": leg["minutes"]})
        elif leg.get("fallback"):
            yield check("route", "WARNING", ids, "原交通方式不可用，已切换备选路线",
                        {"fallback": leg["fallback"], "mode": leg.get("mode")})
        elif not leg.get("source"):
            yield check("route", "UNKNOWN", ids, "交通来源不明")
        if leg.get("source") == "user_ticket":
            continue
        ref = ctx.lookup(prev, item, leg.get("mode"))
        if not ref:
            yield check("route", "UNKNOWN", ids, "矩阵无法复核该路段")
        elif abs(leg["minutes"] - ref["minutes"]) > .3 * ref["minutes"]:
            yield check("route", "FAIL", ids, "路段耗时与矩阵偏差超过 30%",
                        {"actual_min": leg["minutes"], "required_min": ref["minutes"]},
                        "RECALCULATE_LEG")
        elif ref.get("source") == "estimate" and leg.get("source") != "estimate":
            yield check("route", "WARNING", ids, "复核路段仅有估算值")
