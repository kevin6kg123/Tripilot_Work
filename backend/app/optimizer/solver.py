"""TOPTW on a directed, static travel matrix. All clocks are integer minutes."""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
import re
from time import perf_counter

from .common import (VISITS, arrival_deadline, day_windows, days_of, endpoint, fits,
                     intervals, iso, leg_minutes, meals_for, metrics, minute, opening,
                     overnight, required_slack, route, stay_bounds, transfer_gap,
                     walking, within_hours)


VARIANTS = ("balanced", "photo", "relaxed", "max_coverage")
# The architecture caps the production pool at 14. A feasibility-only DP
# retains just the earliest time per state and can certify a failed beam here.
PROOF_LIMIT = 14
DEFAULTS = dict(utility=1., travel=.6, walk=.3, cost=.2, slack=.4, transfer=.1,
                backtrack=.15)
# Diminishing returns encourage two sights per day without making short
# arrival/departure days infeasible. Meals and hotel stops earn no bonus.
DAILY_BONUS = (.8, .45, .12)


def weights(problem, variant):
    w = {**DEFAULTS, **problem.get("weights", {})}
    factors = {
        "balanced": {},
        "photo": {"utility": 1.1, "travel": .9},
        "relaxed": {"travel": 1.35, "walk": 2.5, "transfer": 3, "slack": 1.5},
        "max_coverage": {"utility": 1.2, "travel": .4, "walk": .4, "cost": .5},
    }
    for key, factor in factors[variant].items():
        w[key] *= factor
    return w


def best_times(place, start, end):
    text = str((place.get("photo") or {}).get("best_time", ""))
    pairs = re.findall(r"(\d{1,2}:\d\d)\s*[-–—~～至]\s*(\d{1,2}:\d\d)", text)
    try:
        return intervals(pairs, start, end)
    except ValueError:
        return []


@dataclass(slots=True)
class Label:
    mask: int
    pos: str
    fixed: int
    meal: int
    time: int
    score: float
    prev: Label | None
    action: int       # index in candidates, or -(index + 1) in fixed
    start: int
    close: int
    photo_end: int
    day_sights: int = 0

    def path(self):
        path = []
        node = self
        while node.prev is not None:
            path.append(node)
            node = node.prev
        return path[::-1]


def insert(frontier, node):
    # Waiting is free. An earlier, no-worse label can realize every continuation
    # of the later one if it has the same remaining daily bonuses.
    key = node.mask, node.pos, node.fixed, node.meal, node.action < 0, node.day_sights
    if node.day_sights:
        key += (node.time // 1440,)
    labels = frontier.setdefault(key, [])
    for old in labels:
        if old.time <= node.time and old.score >= node.score:
            return
    labels[:] = [old for old in labels if old.time < node.time or old.score > node.score]
    labels.append(node)


class Search:
    def __init__(self, problem, variant, *, feasibility=False):
        self.places = problem["places"]
        self.origin, self.home = problem["start"]["place_id"], problem["end"]["place_id"]
        self.start = minute(problem["start"]["time"])
        self.latest = minute(problem["end"]["latest"])
        self.fixed = sorted(problem.get("fixed", []), key=lambda i: i["start"])
        self.slack = required_slack(problem, self.fixed)
        self.limit = self.latest - self.slack
        self.feasibility = feasibility
        self.checked_feasibility = False
        self.w = w = weights(problem, variant)
        self.expanded = 0
        self.error = None
        self.days = day_windows(self.start, self.latest, self.fixed)
        self.all_meals = meals_for(problem.get("meal_windows", []), self.start, self.latest, self.days)
        self.meals = self.all_meals[:]
        self.anchors = []
        occupied = {self.origin, self.home}
        for item in self.fixed:
            a, b = minute(item["start"]), minute(item["end"])
            pid = item["place_id"]
            occupied.add(pid)
            place = self.places.get(pid, {})
            if b < a or a < self.start or b > self.limit:
                self.error = f"锁定项 {item['id']} 超出可用时间或时间倒序"
            if self.days and item["kind"] in ("visit", "meal") and not fits(self.days, a, b):
                self.error = f"锁定项 {item['id']} 超出当天的游览时段"
            if item["kind"] in VISITS and not within_hours(item, place, a, b):
                self.error = f"锁定项 {item['id']} 不在营业时间内"
            if item["kind"] == "meal" or place.get("category") == "food":
                for slot in self.meals:
                    if fits([slot], a, b):
                        self.meals.remove(slot)
                        break
            self.anchors.append((endpoint(item, "from", self.places),
                                 endpoint(item, "to", self.places), arrival_deadline(item), b))
        must = set(problem.get("must", [])) - occupied
        self.ids = [pid for pid in dict.fromkeys([*problem["candidates"], *sorted(must)])
                    if pid not in occupied or
                    (self.meals and self.places.get(pid, {}).get("category") == "food")]
        self.n = len(self.ids)
        self.exact = (self.n <= PROOF_LIMIT if feasibility else
                      max(self.n, len(set(problem["candidates"]))) <= 12)
        self.must = sum(1 << i for i, pid in enumerate(self.ids) if pid in must)
        self.root = Label(0, self.origin, 0, 0, self.start, 0., None, 0,
                          self.start, self.start, self.start)
        self.meal_only = bool(problem.get("meal_windows"))
        self.food = {i for i, pid in enumerate(self.ids)
                     if self.places.get(pid, {}).get("category") == "food"}
        self.required_food = set()
        self.slots, self.duration, self.reward = [], [], []
        prefs = set(problem.get("preferences", []))
        scale = max(1, self.n)
        # With no required meals, extra restaurant options must not dilute
        # sightseeing rewards until waiting at the station wins. Keep the
        # original scale for dining so adding options doesn't boost meals.
        sight_scale = scale if self.meal_only else max(1, self.n - len(self.food))
        budget = problem.get("budget_cny") or 600
        self.cost_factor = w["cost"] / max(budget, 1)
        for i, pid in enumerate(self.ids):
            place = self.places.get(pid, {})
            lo, base, hi = stay_bounds(place)
            target = hi if variant == "relaxed" or problem.get("pace") == "relaxed" else base
            if pid in problem.get("_durations", {}):
                lo = target = problem["_durations"][pid]
            self.duration.append((lo, target))
            tags = set(place.get("tags") or [])
            tags.add(place.get("category"))
            u = (place.get("utility") or 0.) * (1 + .25 * len(tags & prefs))
            photo = variant == "photo" and ("photography" in tags or place.get("photo"))
            if photo:
                u *= 1.5
            if variant == "max_coverage":
                u += 1
            reward_scale = scale if i in self.food else sight_scale
            self.reward.append((w["utility"] * u / reward_scale,
                                self.cost_factor * (place.get("cost_cny") or 0)))
            hours = opening(place, self.start, self.limit) if place else []
            if self.days:
                hours = [(max(a, left), min(b, right)) for left, right in self.days
                         for a, b in hours if max(a, left) <= min(b, right)]
            best = best_times(place, self.start, self.limit) if photo else []
            groups = [(self.start, self.limit)]
            if i in self.food and self.meal_only:
                groups = self.meals[:]
                if pid in must:
                    # A mandatory cafe can be visited outside lunch/dinner.
                    # It may alternatively fulfill a meal in one visit.
                    self.required_food.add(i)
                    groups.append((self.start, self.limit))
            windows = []
            for left, right in groups:
                ordinary, optimal = [], []
                for a, b in hours:
                    a, b = max(a, left), min(b, right)
                    if a + lo > b:
                        continue
                    ordinary.append((a, b - lo, b))
                    for c, d in best:
                        if max(a, c) <= min(b - lo, d):
                            optimal.append((max(a, c), min(b - lo, d), b))
                windows.append((ordinary, optimal))
            self.slots.append(windows)
            if pid in must and not any(slot[0] for slot in windows):
                self.error = f"必去点 {pid} 没有可容纳最短停留的时间窗"
        for index, (a, b) in enumerate(self.meals):
            if not any(self.slots[i][index][0] for i in self.food):
                self.error = f"{iso(a)} 至 {iso(b)} 没有可用餐厅"
        mandatory_time = sum(self.duration[i][0] for i in range(self.n) if self.must & (1 << i))
        mandatory_time += sum(b - a for _, _, a, b in self.anchors)
        if mandatory_time > self.limit - self.start:
            self.error = f"必去和锁定节点至少需要 {mandatory_time} 分钟，超过可用时间"
        self.beam_width = 64
        self.edges = {}
        matrix = problem["matrix"]
        horizon = max(1, self.latest - self.start)
        positions = {self.origin, self.home, *self.ids}
        for src, dst, _, _ in self.anchors:
            positions.update([src, dst])
        # Penalty for retracing radial progress towards the origin before the
        # final return. This depends only on the directed edge, not on history.
        radii = {p: (route(matrix, self.origin, p) or {}).get("meters") or 0
                 for p in positions}
        for a in positions:
            for b in positions:
                leg = route(matrix, a, b)
                if leg is None and a != b:
                    continue
                mins = leg_minutes(leg)
                data = leg or {}
                transfers = data.get("transfers", int(data.get("mode") == "transit")) or 0
                retraced = max(0, radii[a] - radii[b]) if b != self.home else 0
                penalty = (w["travel"] * mins / horizon + w["walk"] * walking(data) / 10000
                           + self.cost_factor * (data.get("cost_cny") or 0)
                           + w["transfer"] * transfers / scale
                           + w["backtrack"] * retraced / 30000)
                self.edges[a, b] = (mins, 0. if feasibility else penalty, leg)

    def gap(self, node, item):
        prev = self.fixed[node.fixed - 1] if node.action < 0 else {"kind": "visit"}
        return transfer_gap(prev, item)

    def daily_credit(self, node, time, sight):
        count = node.day_sights if node.time // 1440 == time // 1440 else 0
        if sight and count < len(DAILY_BONUS):
            credit = DAILY_BONUS[count]
            if not count:
                # Prefer using the morning to waiting at the hotel until lunch.
                begin, finish = self.days[time // 1440 - self.start // 1440]
                if begin <= time < finish:
                    credit += .1 * (finish - time) / (finish - begin)
            return count + 1, credit
        return count, 0.

    def successors(self, node, action, standalone=False):
        if action < 0:
            if node.fixed != -action - 1:
                return
            src, dst, a, b = self.anchors[node.fixed]
            edge = self.edges.get((node.pos, src))
            item = self.fixed[node.fixed]
            if edge and node.time + edge[0] + self.gap(node, item) <= a:
                count, credit = 0, 0.
                if self.days and not self.feasibility:
                    count, credit = self.daily_credit(node, b, item["kind"] == "visit")
                yield Label(node.mask, dst, node.fixed + 1, node.meal, b,
                            node.score - edge[1] + credit, node, action, a, b, a, count)
            return
        bit = 1 << action
        if action in self.required_food and not standalone and not node.mask & bit:
            yield from self.successors(node, action, standalone=True)
        meal = self.meal_only and action in self.food and not standalone
        if meal and node.meal >= len(self.meals):
            return
        repeat = node.mask & bit
        if repeat and not meal:
            return
        pid = self.ids[action]
        edge = self.edges.get((node.pos, pid))
        if not edge:
            return
        earliest = node.time + edge[0]
        if node.action < 0:
            earliest += self.gap(node, {"kind": "visit"})
        duration = self.duration[action][0]
        deadline = self.limit
        if node.fixed < len(self.fixed):
            deadline = min(deadline, self.anchors[node.fixed][2])
        if not meal and node.meal < len(self.meals):
            deadline = min(deadline, self.meals[node.meal][1])
        if earliest + duration > deadline:
            return
        reward, fee = self.reward[action]
        slot = -1 if standalone else node.meal if meal else 0
        groups = self.slots[action][slot]
        for bonus, windows in enumerate(groups):
            if bonus and (self.feasibility or repeat):
                break
            previous_day = None
            for left, last, close in windows:
                start = max(left, earliest)
                if start > last or start + duration > deadline:
                    continue
                if start // 1440 == previous_day:
                    continue
                gain = 0 if repeat else reward * (1 + .5 * bonus)
                count = 0
                if self.days and not self.feasibility:
                    count, credit = self.daily_credit(node, start, action not in self.food)
                    gain += credit
                score = 0. if self.feasibility else node.score + gain - fee - edge[1]
                yield Label(node.mask | bit, pid, node.fixed, node.meal + int(meal),
                            start + duration, score, node, action, start, close, last, count)
                if not self.days or self.feasibility:
                    break
                # With no overnight anchor, waiting until tomorrow can earn
                # a new daily bonus. Keep the earliest start on each day.
                previous_day = start // 1440

    def finish(self, node):
        if (node.mask & self.must != self.must or node.fixed != len(self.fixed)
                or node.meal != len(self.meals)):
            return None
        edge = self.edges.get((node.pos, self.home))
        if not edge:
            return None
        arrival = node.time + edge[0] + self.gap(node, {"kind": "home"})
        if arrival > self.limit:
            return None
        penalty = self.w["slack"] * max(0, 60 - (self.latest - arrival)) / 60
        return node.score - edge[1] - penalty, -arrival

    def rank(self, node):
        fraction = (node.time - self.start) / max(1, self.latest - self.start)
        progress = (node.mask & self.must).bit_count() + node.fixed + node.meal
        return node.score + .25 * progress - .35 * fraction

    def beam(self, layer):
        # Retain alternatives on both sides of a meal or reservation. Otherwise
        # earning its progress bonus early can evict every route that fills the
        # hours before dinner. Within each group use the objective-based rank.
        groups = {}
        for node in sorted(layer, key=self.rank, reverse=True):
            key = node.fixed, node.meal, node.mask & self.must
            groups.setdefault(key, []).append(node)
        kept = []
        depth = 0
        while len(kept) < self.beam_width:
            for group in groups.values():
                if depth < len(group):
                    kept.append(group[depth])
                    if len(kept) == self.beam_width:
                        break
            depth += 1
        return kept

    def search(self):
        if self.error or self.start > self.limit:
            return None
        layer = [self.root]
        best = key = None
        while layer:
            frontier = {}
            for node in layer:
                self.expanded += 1
                value = self.finish(node)
                if value is not None and (key is None or value > key):
                    best, key = node, value
                    if self.feasibility:
                        return best
                if node.meal < len(self.meals) and node.time > self.meals[node.meal][1]:
                    continue
                if node.fixed < len(self.fixed):
                    if node.time > self.anchors[node.fixed][2]:
                        continue
                    for nxt in self.successors(node, -node.fixed - 1):
                        insert(frontier, nxt)
                for action in range(self.n):
                    if node.mask & (1 << action) and not (self.meal_only and action in self.food):
                        continue
                    for nxt in self.successors(node, action):
                        insert(frontier, nxt)
            layer = [node for labels in frontier.values() for node in labels]
            if not self.exact and len(layer) > self.beam_width:
                layer = self.beam(layer)
        if best and not self.exact and not self.feasibility:
            best = self.improve(best)
        return best

    def evaluate(self, path):
        layer = [self.root]
        for action in path:
            frontier = {}
            for node in layer:
                self.expanded += 1
                for nxt in self.successors(node, action):
                    insert(frontier, nxt)
            layer = [node for labels in frontier.values() for node in labels]
            if not layer:
                return None
        feasible = [n for n in layer if self.finish(n) is not None]
        return max(feasible, key=self.finish, default=None)

    def improve(self, best):
        # Re-evaluate complete asymmetric routes, including time windows, after
        # each reversal (2-opt), relocation (Or-opt) or cross-day exchange.
        for _ in range(3):
            nodes = best.path()
            path = [n.action for n in nodes]
            old = best
            for action in range(self.n):
                if action in path or (self.meal_only and action in self.food):
                    continue
                for i in range(len(path) + 1):
                    candidate = self.evaluate(path[:i] + [action] + path[i:])
                    if candidate and self.finish(candidate) > self.finish(best):
                        best = candidate
            for i in range(len(path)):
                for j in range(i + 1, len(path)):
                    moves = [path[i:j+1][::-1], path[i+1:j+1] + [path[i]], [path[j]] + path[i:j]]
                    if (self.days and path[i] >= 0 and path[j] >= 0
                            and nodes[i].start // 1440 != nodes[j].start // 1440):
                        moves.append([path[j], *path[i+1:j], path[i]])
                    for middle in moves:
                        candidate = self.evaluate(path[:i] + middle + path[j+1:])
                        if candidate and self.finish(candidate) > self.finish(best):
                            best = candidate
            if best is old:
                break
        return best

    def items(self, best):
        """Spend spare time on stays without losing score or moving anchors.

        Service length is absent from J. Minimizing it during DP is exact:
        waiting can always replace a longer stay. A backward pass now bounds
        each departure so that forward stretching preserves all later windows.
        """
        path = best.path()
        earliest_home = -self.finish(best)[1]
        bound = self.limit
        if self.w["slack"] > 0:
            bound = min(bound, max(earliest_home, self.latest - 60))
        dest, next_item = self.home, {"kind": "home"}
        deadlines = []
        for node in reversed(path):
            close = min(node.close, bound - self.edges[node.pos, dest][0] - self.gap(node, next_item))
            deadlines.append(close)
            bound = min(node.photo_end, close - (node.time - node.start))
            if node.action < 0:
                dest = self.anchors[-node.action - 1][0]
                next_item = self.fixed[-node.action - 1]
            else:
                dest, next_item = node.pos, {"kind": "visit"}

        used = {item["id"] for item in self.fixed}
        checkouts = {(item["place_id"], item["start"]) for item in self.fixed
                     if item["kind"] == "hotel"}
        items = []

        def append(kind, pid, a, b, leg=None):
            number = len(items) + 1
            day = a // 1440 - self.start // 1440 + 1
            while f"d{day}_{number:02}" in used:
                number += 1
            uid = f"d{day}_{number:02}"
            used.add(uid)
            item = dict(id=uid, kind=kind, place_id=pid, start=iso(a), end=iso(b),
                        locked=False, status="planned", leg=deepcopy(leg), note="")
            items.append(item)
            return item

        append("home", self.origin, self.start, self.start)
        time = self.start
        for node, close in zip(path, reversed(deadlines)):
            i = node.action
            src = self.anchors[-i-1][0] if i < 0 else node.pos
            mins, _, leg = self.edges[node.prev.pos, src]
            if i < 0:
                item = deepcopy(self.fixed[-i-1])
                item["locked"] = True
                item.setdefault("status", "planned")
                item.setdefault("note", "")
                item["leg"] = deepcopy(leg)
                items.append(item)
                time = node.time
                if overnight(item):
                    item["arrive_by"] = iso(node.start)
                    if (item["place_id"], item["end"]) not in checkouts:
                        checkout = append("hotel", item["place_id"], time, time)
                        checkout.update(locked=True, checkout_of=item["id"], cost_cny=0,
                                        note="退房，从酒店出发")
            else:
                a = max(node.start, time + mins + self.gap(node.prev, {"kind": "visit"}))
                time = min(a + self.duration[i][1], close)
                dining = i in self.food and (not self.meal_only or node.meal > node.prev.meal)
                item = append("meal" if dining else "visit", node.pos, a, time, leg)
                if node.meal > node.prev.meal:
                    item["meal_window"] = [iso(t) for t in self.meals[node.meal - 1]]
        mins, _, leg = self.edges[best.pos, self.home]
        time += mins + self.gap(best, {"kind": "home"})
        append("home", self.home, time, time, leg)
        return items


def conflict(problem, run):
    """Shrink the unsatisfiable set by deletion, keeping the endpoints fixed."""
    reduced = dict(problem, slack_min=run.slack)
    for field in ("must", "fixed", "meal_windows"):
        reduced[field] = list(problem.get(field, []))
    if run.days:
        # Dropping a train for diagnosis must not introduce another dinner.
        reduced["meal_windows"] = [[iso(a), iso(b)] for a, b in run.all_meals]
    reduced["candidates"] = list(dict.fromkeys([*problem["candidates"], *reduced["must"]]))
    certified = run.exact or run.checked_feasibility or run.error
    if certified:
        for field in ("must", "fixed", "meal_windows"):
            for value in reduced[field][:]:
                trial = {**reduced, field: reduced[field][:]}
                trial[field].remove(value)
                test = Search(trial, "balanced", feasibility=True)
                if test.error or (test.exact and test.search() is None):
                    reduced = trial
                run.expanded += test.expanded
    core = {"must": reduced["must"], "fixed": [item["id"] for item in reduced["fixed"]],
            "meal_windows": reduced["meal_windows"]}
    parts = []
    for pid in core["must"]:
        p = problem["places"].get(pid, {})
        name = p.get("name", pid)
        parts.append(f"必去点 {name}（{pid}，至少停留 {stay_bounds(p)[0]} 分钟）" if p
                     else f"必去点 {pid} 缺少地点数据")
    if core["fixed"]:
        parts.append("锁定项 " + "、".join(core["fixed"]))
    if core["meal_windows"]:
        parts.append("用餐 " + "、".join("-".join(w) for w in core["meal_windows"]))
    details = "、".join(parts) or "起终点和出发时间"
    prefix = "不可行" if certified else "束搜索未找到可行方案"
    message = (f"{prefix}：{details} 与可用路段、营业时间或返程期限冲突，"
               f"须在 {iso(run.limit)} 前抵达终点（预留 {run.slack} 分钟）")
    error = Search(reduced, "balanced", feasibility=True).error
    if error:
        message += "。" + error
    return message, core


def solve_one(problem, variant="balanced", diagnosis=None):
    start = perf_counter()
    run = Search(problem, variant)
    best = run.search()
    if best is None and not run.exact and not run.error and run.n <= PROOF_LIMIT:
        proof = Search(problem, variant, feasibility=True)
        path = proof.search()
        run.expanded += proof.expanded
        run.checked_feasibility = True
        if path is not None:
            best = run.improve(run.evaluate([n.action for n in path.path()]))
    result = {"variant": variant, "feasible": best is not None, "days": [],
              "constraints": {"must": list(problem.get("must", [])), "slack_min": run.slack,
                              "candidates": list(problem["candidates"]),
                              "weights": dict(problem.get("weights", {})),
                              "meal_windows": [[iso(a), iso(b)] for a, b in run.all_meals]}}
    if best is None:
        result["reason"], result["conflicts"] = diagnosis or conflict(problem, run)
    else:
        result["days"] = days_of(run.items(best))
    info = metrics({**result, "places": problem["places"],
                    "request": {"latest_home": problem["end"]["latest"],
                                "tickets": problem.get("tickets", [])}})
    info.update(solver="exact_dp" if run.exact else "beam_2opt_oropt",
                states_expanded=run.expanded, elapsed_ms=round((perf_counter() - start) * 1000, 3),
                objective=round(run.finish(best)[0], 9) if best else None,
                weights=run.w, feasible=result["feasible"],
                feasibility_dp=run.checked_feasibility)
    result["metrics"] = info
    return result


def solve(problem: dict) -> list[dict]:
    """Return one independently optimized TripPlan fragment per travel style."""
    plans = []
    diagnosis = None
    for variant in VARIANTS:
        fragment = solve_one(problem, variant, diagnosis)
        if not fragment["feasible"] and fragment["metrics"]["solver"] == "exact_dp":
            diagnosis = (fragment["reason"], deepcopy(fragment["conflicts"]))
        plans.append(fragment)
    return plans
