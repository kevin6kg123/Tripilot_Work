from __future__ import annotations

from ..optimizer.common import (active, day_windows, endpoint, meals_for, metrics,
                                minute, required_slack, valid_leg)


def check(checker, status, affected=(), issue="", detail=None, action=None):
    return {"checker": checker, "status": status,
            "severity": {"FAIL": "HIGH", "WARNING": "MEDIUM",
                         "UNKNOWN": "MEDIUM", "PASS": "LOW"}[status],
            "affected": list(affected), "issue": issue, "detail": detail or {},
            "repair_action": action}


class Routes:
    """Memoize only identical requests, including mode and departure minute."""
    def __init__(self, fn):
        self.fn = fn
        self.cache = {}

    def get(self, places, src, dst, mode, depart):
        if not self.fn or src not in places or dst not in places:
            return None
        key = src, dst, mode, depart
        if key not in self.cache:
            try:
                leg = self.fn(places[src], places[dst], mode, depart)
            except Exception:  # An unavailable provider is not evidence of a valid route.
                leg = None
            self.cache[key] = leg if valid_leg(leg) else None
        return self.cache[key]


class Review:
    def __init__(self, plan, routes):
        self.plan, self.routes = plan, routes
        self.places = plan["places"]
        self.request = plan.get("request", {})
        self.constraints = plan.get("constraints", {})
        self.items = active(plan)
        self.metrics = metrics(plan)
        self.slack = required_slack({**self.request, **self.constraints}, self.items)
        self.days, self.meals = [], []
        if self.items:
            start = minute(self.items[0]["start"])
            end = minute(self.request.get("latest_home") or self.items[-1]["end"])
            self.days = day_windows(start, end, self.items)
            windows = self.constraints.get("meal_windows", self.request.get("meal_windows", []))
            self.meals = meals_for(windows or [], start, end, self.days)

    def home_id(self):
        home = self.request.get("home") or {}
        if home.get("place_id") or home.get("id"):
            return home.get("place_id") or home["id"]
        for fields in (("lng", "lat"), ("name",)):
            if not all(home.get(key) is not None for key in fields):
                continue
            matches = [pid for pid, place in self.places.items()
                       if all(place.get(key) == home[key] for key in fields)]
            if len(matches) == 1:
                return matches[0]
        return None

    def endpoints(self, prev, item):
        return endpoint(prev, "to", self.places), endpoint(item, "from", self.places)

    def lookup(self, prev, item, mode=None):
        a, b = self.endpoints(prev, item)
        return self.routes.get(self.places, a, b, mode, prev["end"])
