from ..optimizer.common import VISITS, fits, intervals, minute, within_hours
from .common import check


def verify(ctx):
    meals = []
    for item in ctx.items:
        if item["kind"] not in VISITS:
            continue
        a, b = minute(item["start"]), minute(item["end"])
        p = ctx.places.get(item["place_id"], {})
        hours = p.get("open_hours") or {}
        if hours.get("status") != "verified" or not hours.get("windows"):
            yield check("hours", "UNKNOWN", [item["id"]], "营业时间未经核验")
        elif not within_hours(item, p, a, b):
            yield check("hours", "FAIL", [item["id"]], "停留不在营业时间内",
                        {"windows": hours["windows"]}, "SHIFT_OR_REPLACE")
        if item["kind"] == "meal" or p.get("category") == "food":
            meals.append((a, b))
            if item.get("meal_window") and not fits(intervals([item["meal_window"]], a, b), a, b):
                yield check("hours", "FAIL", [item["id"]], "用餐不在指定时段内",
                            {"window": item["meal_window"]}, "SHIFT_OR_REPLACE")
    for window in ctx.meals:
        match = next((pair for pair in meals if fits([window], *pair)), None)
        if match:
            meals.remove(match)
        else:
            yield check("hours", "FAIL", [], "指定用餐时段没有安排餐厅",
                        {"window_min": list(window)}, "SHIFT_OR_REPLACE")
