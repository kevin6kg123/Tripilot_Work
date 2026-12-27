from ..optimizer.common import endpoint, numeric
from .common import check


def verify(ctx):
    for item in ctx.items:
        pid = item.get("place_id")
        if not pid and item["kind"] == "buffer":
            continue
        ids = dict.fromkeys([pid, endpoint(item, "from", ctx.places), endpoint(item, "to", ctx.places)])
        for place_id in ids:
            p = ctx.places.get(place_id, {})
            missing = []
            if not str(p.get("amap_id") or "").strip():
                missing.append("amap_id")
            for field, limit in (("lng", 180), ("lat", 90)):
                if not numeric(p.get(field)) or abs(p[field]) > limit:
                    missing.append(field)
            if missing:
                yield check("poi", "FAIL", [item["id"]], "缺少高德地点 ID 或有效坐标",
                            {"place_id": place_id, "missing": missing}, "VERIFY_POI")
