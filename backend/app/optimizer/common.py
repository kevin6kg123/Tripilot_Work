"""Shared local-time, route and accounting rules for the solver and checkers."""
from __future__ import annotations

from datetime import datetime, timedelta
from math import ceil, isfinite
from numbers import Real


EPOCH = datetime(1970, 1, 1)
VISITS = {"visit", "meal", "hotel"}
HOTEL_ARRIVAL = 20 * 60 + 30
HOTEL_DEPARTURE = 8 * 60 + 30


def minute(value: str) -> int:
    return (datetime.fromisoformat(value) - EPOCH) // timedelta(minutes=1)


def iso(value: int) -> str:
    return (EPOCH + timedelta(minutes=value)).isoformat(timespec="minutes")


def clock(value: str) -> int:
    hour, mins = map(int, value.split(":")[:2])
    if not (0 <= hour <= 24 and 0 <= mins < 60 and hour * 60 + mins <= 1440):
        raise ValueError(value)
    return hour * 60 + mins


def intervals(windows, start, end):
    """Intersect recurring local or absolute windows with a planning horizon."""
    result = []
    for left, right in windows:
        if "T" in left:
            pairs = [(minute(left), minute(right))]
        else:
            a, b = clock(left), clock(right)
            if b < a:
                b += 1440
            pairs = [(d * 1440 + a, d * 1440 + b)
                     for d in range(start // 1440 - 1, end // 1440 + 1)]
        for a, b in pairs:
            if b >= start and a <= end:
                result.append((max(start, a), min(end, b)))
    return sorted(result)


def opening(place, start, end):
    hours = place.get("open_hours") or {}
    if hours.get("status") != "verified" or not hours.get("windows"):
        return [(start, end)]
    return intervals(hours["windows"], start, end)


def fits(windows, start, end):
    return any(a <= start <= end <= b for a, b in windows)


def overnight(item):
    return item["kind"] == "hotel" and item["start"][:10] < item["end"][:10]


def within_hours(item, place, start, end):
    slots = opening(place, start, end)
    if overnight(item):
        # Reception hours apply to check-in and checkout, not sleeping hours.
        return fits(slots, start, start) and fits(slots, end, end)
    return fits(slots, start, end)


def arrival_deadline(item):
    """Arrive before the evening cutoff even if the reservation starts later."""
    start = minute(item["start"])
    return min(start, start // 1440 * 1440 + HOTEL_ARRIVAL) if overnight(item) else start


def day_windows(start, end, fixed):
    """Playable local days. A short outing crossing midnight stays continuous."""
    first, last = start // 1440, end // 1440
    if first >= last or (last == first + 1 and end % 1440 < HOTEL_DEPARTURE
                         and not any(overnight(i) for i in fixed)):
        return []
    bounds = {day: [start if day == first else day * 1440 + HOTEL_DEPARTURE,
                    end if day == last else day * 1440 + HOTEL_ARRIVAL]
              for day in range(first, last + 1)}
    for item in fixed:
        if overnight(item):
            a, b = arrival_deadline(item), minute(item["end"])
            if a // 1440 in bounds:
                bounds[a // 1440][1] = min(bounds[a // 1440][1], a)
            if b // 1440 in bounds:
                bounds[b // 1440][0] = max(start, b)
    for item in fixed:
        if item["kind"] != "ticket":
            continue
        a, b = minute(item["start"]), minute(item["end"])
        direction = (item.get("ticket") or {}).get("leg")
        if a // 1440 == first and direction != "return":
            bounds[first][0] = max(bounds[first][0], b + item.get("exit_buffer_min", 0))
        if b // 1440 == last and direction != "outbound":
            bounds[last][1] = min(bounds[last][1], a - transfer_gap({"kind": "visit"}, item))
    return [tuple(pair) for pair in bounds.values()]


def meals_for(windows, start, end, days=None):
    """Clock windows recur on playable days. Absolute windows stay mandatory."""
    result = []
    if days is None:
        days = day_windows(start, end, ())
    for left, right in windows:
        if "T" in left:
            a, b = minute(left), minute(right)
        elif days:
            for begin, finish in days:
                if begin < finish:
                    result.extend((a, b) for a, b in intervals([(left, right)], begin, finish)
                                  if a < b)
            continue
        else:
            midnight = start // 1440 * 1440
            a, b = midnight + clock(left), midnight + clock(right)
            if b < a:
                b += 1440
            if b < start and a + 1440 <= end:
                a, b = a + 1440, b + 1440
        result.append((a, b))
    return sorted(result)


def stay_bounds(place):
    base = max(0, int(place.get("stay_min", 60)))
    return (base * 7 + 9) // 10, base, base * 13 // 10


def active(plan):
    return [item for day in plan.get("days", []) for item in day["items"]
            if item.get("status") != "skipped"]


def days_of(items):
    days = []
    for item in items:
        date = item["start"][:10]
        if not days or days[-1]["date"] != date:
            days.append({"date": date, "items": []})
        days[-1]["items"].append(item)
    return days


def frozen(item):
    return item.get("locked") or item.get("status") == "done" or item["kind"] == "ticket"


def endpoint(item, side, places):
    """A ticket may have two stations even though it occupies a single Item."""
    if item["kind"] == "ticket":
        ticket = item.get("ticket") or {}
        key = side + "_place_id"
        pid = item.get(key) or ticket.get(key) or item.get(side + "_id")
        if pid:
            return pid
        name = ticket.get(side) or item.get(side)
        if name:
            for pid, place in places.items():
                if place.get("name") == name:
                    return pid
    return item.get("place_id")


def transfer_gap(prev, item):
    entry = max(30, item.get("entry_buffer_min", 30)) if item["kind"] == "ticket" else 0
    exit_time = prev.get("exit_buffer_min", 0) if prev["kind"] == "ticket" else 0
    return entry + exit_time


def required_slack(options, items):
    ticket = options.get("tickets") or any(i["kind"] == "ticket" for i in items)
    return int(options.get("slack_min", 40 if ticket else 20))


def numeric(value):
    return isinstance(value, Real) and not isinstance(value, bool) and isfinite(value)


def valid_leg(leg):
    return isinstance(leg, dict) and numeric(leg.get("minutes")) and leg["minutes"] >= 0


def walking(leg):
    return (leg.get("walk_m", leg.get("walking_distance",
            leg.get("meters", 0) if leg.get("mode") == "walking" else 0)) or 0)


def route(matrix, source, target):
    leg = matrix.get(f"{source}|{target}")
    return leg if valid_leg(leg) else None


def leg_minutes(leg):
    return ceil(leg["minutes"]) if valid_leg(leg) else 0


def must_ids(plan):
    request = plan.get("request", {})
    places = plan["places"]
    ids = set(plan.get("constraints", {}).get("must", [])) | set(plan.get("must", []))
    for name in request.get("must_visit", []):
        if name in places:
            ids.add(name)
            continue
        matches = [pid for pid, p in places.items() if name == p.get("name_query")]
        if not matches:
            matches = [pid for pid, p in places.items() if name == p.get("name")]
        if not matches:
            matches = [pid for pid, p in places.items() if name and name in p.get("name", "")]
        ids.add(matches[0] if len(matches) == 1 else name)
    return ids


def missing_must(plan, items):
    return must_ids(plan) - {i.get("place_id") for i in items}


def charges(plan, items):
    """Yield every applicable fee, keeping missing prices distinct from zero."""
    tickets = {t.get("id"): t for t in plan.get("request", {}).get("tickets", [])}
    for index, item in enumerate(items):
        if index and (item.get("leg") or
                      endpoint(items[index - 1], "to", plan["places"]) !=
                      endpoint(item, "from", plan["places"])):
            yield item["id"], (item.get("leg") or {}).get("cost_cny")
        if item["kind"] in VISITS:
            place = plan["places"].get(item.get("place_id"), {})
            yield item["id"], item.get("cost_cny", place.get("cost_cny"))
        elif item["kind"] == "ticket":
            ticket = item.get("ticket") or tickets.get(item.get("ticket_id", item["id"]), {})
            ride = item.get("ride") or {}
            yield item["id"], item.get("cost_cny", ticket.get("cost_cny", ride.get("cost_cny")))
        elif "cost_cny" in item:
            yield item["id"], item["cost_cny"]


def metrics(plan):
    items = active(plan)
    request = plan.get("request", {})
    latest = request.get("latest_home")
    slack = minute(latest) - minute(items[-1]["end"]) if latest and items else None
    visits = [plan["places"].get(i.get("place_id"), {}) for i in items
              if i["kind"] in VISITS and not i.get("checkout_of")]
    must = must_ids(plan)
    legs = [i.get("leg") or {} for i in items[1:]]
    # A ticket's incoming leg is access to the station, its ride is separate.
    legs.extend(i["ride"] for i in items if i["kind"] == "ticket" and valid_leg(i.get("ride")))
    return {
        "total_travel_min": sum(leg_minutes(leg) for leg in legs),
        "walk_m": sum(walking(leg) for leg in legs),
        "cost_cny": round(sum(v for _, v in charges(plan, items) if numeric(v)), 2),
        "return_slack_min": slack,
        "n_visits": len(visits),
        "must_coverage": 1 - len(missing_must(plan, items)) / len(must) if must else 1.0,
        "utility": round(sum(p.get("utility") or 0 for p in visits), 6),
    }
