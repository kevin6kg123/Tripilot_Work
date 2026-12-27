from ..optimizer.common import minute
from .common import check


def verify(ctx):
    if not ctx.items or ctx.items[-1]["kind"] != "home":
        yield check("return", "FAIL", [], "缺少返家节点", action="ADD_HOME")
        return
    last = ctx.items[-1]
    pid = ctx.home_id()
    if pid and last.get("place_id") != pid:
        yield check("return", "FAIL", [last["id"]], "返程终点与指定地点不符",
                    {"expected": pid}, "ADD_HOME")
    elif not pid and ctx.request.get("home"):
        actual = ctx.places.get(last.get("place_id"), {})
        expected = ctx.request["home"]
        if not (expected.get("name") and expected["name"] == actual.get("name")):
            yield check("return", "UNKNOWN", [last["id"]], "无法确认实际终点是否为指定住址")
    latest = ctx.request.get("latest_home")
    if not latest:
        yield check("return", "UNKNOWN", [last["id"]], "未提供最晚到家时间")
        return
    slack = minute(latest) - minute(last["end"])
    if slack < ctx.slack:
        yield check("return", "FAIL", [last["id"]], "超过最晚到家时间" if slack < 0 else "返程缓冲不足",
                    {"allocated_min": slack, "required_min": ctx.slack,
                     "shortfall_min": ctx.slack - slack}, "INCREASE_BUFFER")
