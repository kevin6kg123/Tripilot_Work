from ..optimizer.common import charges, numeric
from .common import check


def verify(ctx):
    budget = ctx.request.get("budget_cny")
    cost = ctx.metrics["cost_cny"]
    missing = sorted({uid for uid, price in charges(ctx.plan, ctx.items) if not numeric(price)})
    if missing or not numeric(budget):
        yield check("budget", "UNKNOWN", missing, "部分费用未知" if missing else "未提供预算",
                    {"known_cny": cost, "budget_cny": budget})
    if numeric(budget) and cost > budget:
        yield check("budget", "FAIL", [], "已知费用超过预算",
                    {"known_cny": cost, "budget_cny": budget, "excess_cny": round(cost - budget, 2)},
                    "CHEAPER_OR_DROP")
