from ..optimizer.common import leg_minutes, minute, transfer_gap
from .common import check


def verify(ctx):
    tickets = [i for i in ctx.items if i["kind"] == "ticket"]
    for ticket in ctx.request.get("tickets", []):
        match = next((i for i in tickets if ticket.get("id") in
                      (i["id"], i.get("ticket_id"), (i.get("ticket") or {}).get("id"))
                      or (i["start"], i["end"]) == (ticket.get("depart"), ticket.get("arrive"))), None)
        if not match or (ticket.get("depart") and ticket.get("arrive")
                         and (match["start"], match["end"]) != (ticket["depart"], ticket["arrive"])):
            yield check("transfer", "FAIL", [ticket.get("id")], "车票节点缺失或时刻不符",
                        action="VERIFY_TICKET")
    if ctx.items and ctx.items[0]["kind"] == "ticket":
        yield check("transfer", "UNKNOWN", [ctx.items[0]["id"]], "缺少进站前的时间记录")
    for prev, item in zip(ctx.items, ctx.items[1:]):
        if "ticket" not in (prev["kind"], item["kind"]):
            continue
        actual = minute(item["start"]) - minute(prev["end"]) - leg_minutes(item.get("leg"))
        needed = transfer_gap(prev, item)
        if actual < needed:
            yield check("transfer", "FAIL", [prev["id"], item["id"]],
                        "进站或出站时间不足", {"allocated_min": actual, "required_min": needed,
                                        "shortfall_min": needed - actual}, "INCREASE_BUFFER")
