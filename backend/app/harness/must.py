from ..optimizer.common import missing_must
from .common import check


def verify(ctx):
    missing = sorted(missing_must(ctx.plan, ctx.items))
    if missing:
        yield check("must", "FAIL", [], "未覆盖必去点：" + "、".join(missing),
                    {"missing": missing, "coverage": ctx.metrics["must_coverage"]}, "INSERT_MUST")
