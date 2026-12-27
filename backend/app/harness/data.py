from ..optimizer.common import VISITS
from .common import check


def verify(ctx):
    for note in ctx.plan.get("unverified", []):
        yield check("data", "WARNING", [], str(note))
    tickets = {t.get("id"): t for t in ctx.request.get("tickets", [])}
    for item in ctx.items:
        if item["kind"] == "ticket":
            ticket = item.get("ticket") or tickets.get(item.get("ticket_id", item["id"]), item)
            if ticket.get("verified") is not True:
                yield check("data", "WARNING", [item["id"]], "车票尚未核验，请确认班次和余票")
        if item["kind"] not in VISITS:
            continue
        p = ctx.places.get(item["place_id"], {})
        if (p.get("photo") or {}).get("evidence") == "inferred":
            yield check("data", "WARNING", [item["id"]], "摄影建议为推断信息")
        if not (p.get("image") or {}).get("url"):
            yield check("data", "UNKNOWN", [item["id"]], "未取得地点图片")
    for uid, ticket in tickets.items():
        if ticket.get("verified") is not True and not any(
                i["kind"] == "ticket" and uid in (i["id"], i.get("ticket_id"),
                                                  (i.get("ticket") or {}).get("id"))
                for i in ctx.items):
            yield check("data", "WARNING", [uid], "导入车票没有核验记录")
