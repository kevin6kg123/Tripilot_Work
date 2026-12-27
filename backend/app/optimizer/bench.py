"""Offline A/B/C/D experiment. Run with python -m backend.app.optimizer.bench."""
from __future__ import annotations

import argparse
from copy import deepcopy
import csv
import json
from math import ceil
from pathlib import Path
from statistics import fmean
from time import perf_counter

from ..harness import run_harness
from .common import (active, days_of, endpoint, iso, leg_minutes, meals_for, minute,
                     required_slack, route, stay_bounds)
from .solver import solve_one


def baseline(problem, estimate=True, speed_kmh=25, reference=None):
    """Keep supplied order and uncompressed stays, without optimizing windows."""
    start, end = problem["start"], problem["end"]
    clock = minute(start["time"])
    places = problem["places"]
    fixed = sorted(deepcopy(problem.get("fixed", [])), key=lambda i: i["start"])
    excluded = {start["place_id"], end["place_id"], *(i["place_id"] for i in fixed)}
    items = [dict(id="base_start", kind="home", place_id=start["place_id"], leg=None,
                  start=iso(clock), end=iso(clock), status="planned", locked=False, note="")]

    def append(item, duration=0):
        nonlocal clock
        src = endpoint(items[-1], "to", places)
        dst = endpoint(item, "from", places)
        leg = deepcopy(route(problem["matrix"], src, dst))
        if estimate and leg:
            if leg.get("meters") is None:
                leg = None
            else:
                mins = ceil(leg["meters"] * .06 / speed_kmh)
                leg.update(minutes=mins, source="estimate", summary=f"按均速 {speed_kmh} 公里/小时估算")
        item["leg"] = leg
        if item.get("locked"):
            clock = minute(item["end"])
        else:
            clock += leg_minutes(leg)
            item.update(start=iso(clock), end=iso(clock + duration), status="planned",
                        locked=False, note="")
            clock += duration
        items.append(item)

    if estimate:
        # Some pools list mandatory POIs separately from the optional ones.
        extra = [pid for pid in problem.get("must", []) if pid not in problem["candidates"]]
        for idx, pid in enumerate([*extra, *problem["candidates"]]):
            if pid in excluded or pid not in places:
                continue
            place = places[pid]
            stay = stay_bounds(place)[1]
            while fixed and minute(fixed[0]["start"]) < clock + stay:
                append(dict(fixed.pop(0), locked=True))
            append(dict(id=f"base_{idx}", place_id=pid,
                        kind="meal" if place.get("category") == "food" else "visit"), stay)
        for item in fixed:
            append(dict(item, locked=True))
        append(dict(id="base_home", kind="home", place_id=end["place_id"]))
    else:
        # Replay A's full order, even where a ticket now overlaps a visit.
        reference = reference or baseline(problem, True, speed_kmh)
        for item in active(reference)[1:]:
            append(dict(item), minute(item["end"]) - minute(item["start"]))
    windows = meals_for(problem.get("meal_windows", []), minute(start["time"]), minute(end["latest"]))
    return {"days": days_of(items), "constraints": {
        "must": list(problem.get("must", [])), "slack_min": required_slack(problem, items),
        "meal_windows": [[iso(a), iso(b)] for a, b in windows]}}


def as_plan(problem, fragment):
    request = {key: problem[key] for key in ("budget_cny", "tickets") if key in problem}
    request.update(earliest_depart=problem["start"]["time"], latest_home=problem["end"]["latest"],
                   home={"place_id": problem["end"]["place_id"]}, must_visit=problem.get("must", []))
    return {**fragment, "places": problem["places"], "request": request}


def failure_counts(checks):
    failures = [c for c in checks if c["status"] == "FAIL"]
    conflicts = {"timeline", "hours", "route", "transfer", "return"}
    return sum(c["checker"] in conflicts for c in failures), len(failures)


def measure(plan, case, method, elapsed):
    rounds = plan["harness"]["rounds"]
    conflicts, failures = failure_counts(rounds[-1]["checks"])
    _, before = failure_counts(rounds[0]["checks"])
    row = dict(case=case, method=method, feasible_rate=int(not failures),
               conflicts=conflicts, hard_violations=failures,
               repair_success_rate=int(not failures) if method in ("D", "E") and before and active(plan) else None,
               elapsed_ms=round(elapsed * 1000, 3))
    for key in ("total_travel_min", "walk_m", "must_coverage", "return_slack_min"):
        row[key] = plan["metrics"][key]
    return row


def benchmark(problems, speed_kmh=25):
    if speed_kmh <= 0:
        raise ValueError("speed_kmh must be positive")
    rows = []
    for number, problem in enumerate(problems, 1):
        case = problem.get("id", number)
        ids = {id(p): pid for pid, p in problem["places"].items()}

        def lookup(a, b, mode, depart):
            return route(problem["matrix"], ids[id(a)], ids[id(b)])

        for method in "ABCD":
            started = perf_counter()
            if method == "A":
                reference = baseline(problem, True, speed_kmh)
                fragment = reference
            elif method == "B":
                fragment = baseline(problem, False, speed_kmh, reference)
            elif method == "C":
                optimized = solve_one(problem)
                solve_seconds = perf_counter() - started
                fragment = deepcopy(optimized)
            else:
                fragment = deepcopy(optimized)
            plan = as_plan(problem, fragment)
            run_harness(plan, lookup, max_rounds=3 if method == "D" else 1)
            elapsed = perf_counter() - started + (solve_seconds if method == "D" else 0)
            rows.append(measure(plan, case, method, elapsed))
    summary = []
    for method in "ABCD":
        group = [row for row in rows if row["method"] == method]
        if not group:
            continue
        result = {"case": "mean", "method": method}
        for key in group[0]:
            if key in result:
                continue
            values = [row[key] for row in group if row[key] is not None]
            result[key] = fmean(values) if values else None
        summary.append(result)
    return {"rows": rows, "summary": summary}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path, help="problem or array of problems (JSON)")
    parser.add_argument("--speed-kmh", type=float, default=25)
    parser.add_argument("--json", type=Path, default=Path("bench.json"))
    parser.add_argument("--csv", type=Path, default=Path("bench.csv"))
    args = parser.parse_args(argv)
    data = json.loads(args.input.read_text(encoding="utf-8-sig"))
    if isinstance(data, dict):
        data = data.get("problems", [data])
    report = benchmark(data, args.speed_kmh)
    args.json.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    with args.csv.open("w", encoding="utf-8-sig", newline="") as stream:
        if report["rows"]:
            writer = csv.DictWriter(stream, fieldnames=report["rows"][0])
            writer.writeheader()
            writer.writerows(report["rows"] + report["summary"])
    print(json.dumps(report["summary"], ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
