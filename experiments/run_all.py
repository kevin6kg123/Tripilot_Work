"""Run the five Guangzhou experiments. See README.md for the snapshot and replay rules."""
from __future__ import annotations

import argparse
import csv
import json
import sys
from collections import Counter
from copy import deepcopy
from itertools import combinations
from pathlib import Path
from time import perf_counter

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

from backend.app.harness import run_harness
from backend.app.optimizer import replan
from backend.app.optimizer.bench import as_plan, failure_counts, measure
from backend.app.optimizer.common import VISITS, active, iso, leg_minutes, meals_for, minute
from backend.app.optimizer.solver import Search, solve_one
from experiments.amap_lite import AMap, CACHE, DataError, Matrix, save, stamp
from experiments.baselines import direct, retime
from experiments.cases import build_cases, load_places

FIELDS = ("case method repeat status baseline failure feasible_rate conflicts hard_violations "
          "total_travel_min walk_m must_coverage return_slack_min n_visits repair_rounds "
          "repair_success_rate elapsed_ms amap_calls amap_cache_hits a_claimed_travel_min "
          "a_amap_travel_min a_gap_min a_estimated_legs initial_failures warning_count "
          "unknown_count directed_edges llm_ms incremental_ms "
          "conflicts_before conflicts_after hard_violations_before hard_violations_after "
          "visits_before dropped_visits retained_visits return_slack_before_min "
          "return_slack_after_min return_slack_delta_min method_initial_failures "
          "method_repair_successes method_repair_success_rate").split()


def load(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def prepare(p, fragment, cfg, method, created, repeat):
    plan = as_plan(p, fragment)
    plan.update(trip_id=f"gz-{p['id']}-{method}-{repeat}", title=p["title"], city=cfg["city"],
                subtitle=f"{p['travelers']}人 · 摄影与美食 · {method}", mode="demo",
                created_at=created[:16], tool_log=[], unverified=[])
    req = plan["request"]
    for field, pid in (("origin", p["start"]["place_id"]), ("home", p["end"]["place_id"])):
        req[field] = dict(place_id=pid, **{k: p["places"][pid][k] for k in ("name", "lng", "lat")})
    req.update(travelers=p["travelers"], preferences=p["preferences"], days=1,
               date_start=cfg["date"], pace="normal", raw_text=p["title"])
    windows = meals_for(p["meal_windows"], minute(p["start"]["time"]), minute(p["end"]["latest"]))
    constraints = plan.setdefault("constraints", {})
    constraints.setdefault("candidates", p["candidates"])
    constraints.update(must=p["must"], slack_min=p["slack_min"],
                       meal_windows=[[iso(a), iso(b)] for a, b in windows])
    if "departure_ticket" in p:
        # The experiment ends on arrival. The train is a deadline, not an invented journey.
        req["departure_ticket"] = constraints["departure_ticket"] = p["departure_ticket"]
        plan["unverified"].append("18:05 发车为场景输入，未查询车次与余票。")
    if p.get("event"):
        plan["replan_request"] = {k: p[k] for k in ("base_case", "base_method", "now_iso", "event")}
    return plan


def proof(p):
    """Enumerate all 16 subsets, retaining every candidate as an optional visit."""
    checks = []
    for size in range(len(p["must"])+1):
        for must in combinations(p["must"], size):
            search = Search(dict(p, must=list(must)), p["variant"], feasibility=True)
            if not search.exact:
                raise DataError("NON_EXACT_SUBSET")
            path = search.search()
            checks.append(dict(must=list(must), feasible=path is not None))
    failures = [c["must"] for c in checks if not c["feasible"]]
    minima = [s for s in failures if len(s) == len(failures[0])]
    return dict(subsets=checks, minimum_cardinality_sets=minima)


def compare_a(plan, matrix):
    pairs = []
    items = active(plan)
    for prev, dest in zip(items, items[1:]):
        estimate = dest.get("leg") or {}
        if estimate.get("source") != "estimate":
            continue
        src, dst = prev["place_id"], dest["place_id"]
        real = matrix.get(f"{src}|{dst}")
        if not real and src != dst:
            raise DataError("A_NO_REFERENCE")
        pairs.append(dict(origin=src, destination=dst, claimed_mode=estimate["mode"],
                          amap_mode=real["mode"] if real else None,
                          claimed_min=leg_minutes(estimate), amap_min=leg_minutes(real),
                          gap_min=leg_minutes(real) - leg_minutes(estimate)))
    return pairs


def visits(plan):
    # Count occurrences. An added must or a replacement restaurant cannot
    # cancel out a lost stop, even if the final itinerary has the same length.
    return Counter(i["place_id"] for i in active(plan) if i["kind"] in VISITS)


def score(result, plan, method, before_visits):
    row = result["metrics"]
    row.update(measure(plan, row["case"], method, row["elapsed_ms"]/1000))
    audit = plan["harness"]
    rounds = audit["rounds"]
    checks = rounds[-1]["checks"]
    conflicts, hard = failure_counts(rounds[0]["checks"])
    before, after = audit["before_metrics"]["return_slack_min"], row["return_slack_min"]
    kept = before_visits & visits(plan)
    if method in ("D", "E"):
        result["visit_changes"] = dict(dropped=list((before_visits - kept).elements()),
                                       retained=list(kept.elements()))
    row.update(initial_failures=hard, conflicts_before=conflicts, conflicts_after=row["conflicts"],
               hard_violations_before=hard, hard_violations_after=row["hard_violations"],
               visits_before=before_visits.total(), retained_visits=kept.total(),
               dropped_visits=before_visits.total()-kept.total(),
               return_slack_before_min=before, return_slack_after_min=after,
               return_slack_delta_min=after-before if None not in (before, after) else None,
               repair_rounds=len(rounds)-1, n_visits=plan["metrics"]["n_visits"],
               warning_count=sum(c["status"] == "WARNING" for c in checks),
               unknown_count=sum(c["status"] == "UNKNOWN" for c in checks))
    if not active(plan):
        # No route exists. The empty-list sums in TripPlan aren't observations.
        row.update(total_travel_min=None, walk_m=None, return_slack_min=None,
                   repair_success_rate=None)
    if method == "A":
        pairs = result["leg_comparison"]
        if row["baseline"] != "llm":
            row["walk_m"] = None
        row.update(a_claimed_travel_min=sum(x["claimed_min"] for x in pairs),
                   a_amap_travel_min=sum(x["amap_min"] for x in pairs),
                   a_gap_min=sum(x["gap_min"] for x in pairs), a_estimated_legs=len(pairs))


def summarize_repairs(results):
    summaries = {}
    for method in ("D", "E"):
        group = [r["metrics"] for r in results if r["method"] == method]
        failed = [x for x in group if x["repair_success_rate"] is not None]
        successes = sum(x["repair_success_rate"] for x in failed)
        rate = successes / len(failed) if failed else None
        summaries[method] = dict(initial_failures=len(failed), repair_successes=successes,
                                 repair_success_rate=rate)
        for x in group:
            x.update(method_initial_failures=len(failed), method_repair_successes=successes,
                     method_repair_success_rate=rate)
    return summaries


def evaluate(api, cfg, problem, method, prior, created, repeat=1, replay=None):
    cid = problem["id"]
    row = dict.fromkeys(FIELDS)
    row.update(case=cid, method=method, repeat=repeat, status="ok")
    result = dict(case=cid, method=method, repeat=repeat, plan=None, metrics=row)
    t0, (calls, hits) = perf_counter(), api.counts()
    matrix = Matrix(api, cfg, problem)
    p = dict(problem, matrix=matrix)
    shared_ms = 0
    try:
        base = None
        if p.get("base_case"):
            base = prior[p["base_case"], p["base_method"], 1]["plan"]
            if not base or not active(base):
                raise DataError("MISSING_BASE_PLAN")
        if method == "A":
            fragment, record = direct(p, cfg, base, replay)
            result["llm"] = record
            row.update(baseline=record["source"], failure=record.get("failure"), llm_ms=record["elapsed_ms"])
            result["generation_ms"] = round((perf_counter()-t0)*1000, 3)
            if row["failure"]:
                row.update(status="fallback")
        elif method in ("B", "E"):
            source = "A" if method == "B" else "B"
            ref = prior[cid, source, repeat]
            if not ref["plan"] or ref["metrics"]["status"] == "error":
                raise DataError(f"MISSING_{source}_PLAN")
            row.update({k: ref["metrics"][k] for k in ("baseline", "failure", "llm_ms", "status")})
            if method == "B":
                shared_ms = ref["generation_ms"]
                fragment = retime(ref["plan"], ref["llm"]["prefix_length"], matrix)
            else:
                # Re-audit an independent copy of this exact B. No new model
                # call, optimizer invocation or reuse of B's one-round audit.
                shared_ms = ref["metrics"]["elapsed_ms"]
                fragment = dict(days=deepcopy(ref["plan"]["days"]), variant="repaired",
                                constraints=deepcopy(ref["plan"]["constraints"]))
        elif base:
            fragment = replan(base, p["event"], p["now_iso"], matrix.lookup)
            if matrix.error:
                raise matrix.error
            # replan audits internally. Never pass a silently repaired result off as raw C.
            if len(fragment["harness"]["rounds"]) > 1 and method == "C":
                raise DataError("REPLAN_ALREADY_REPAIRED")
            fragment = {k: fragment[k] for k in ("days", "variant", "metrics", "constraints",
                        "feasible", "reason", "conflicts", "replan_log", "harness") if k in fragment}
        else:
            fragment = solve_one(p, p["variant"])
        plan = prepare(p, fragment, cfg, method, created, repeat)
        result["plan"] = plan
        if method == "A":
            result["leg_comparison"] = compare_a(plan, matrix)
        if method == "D" and not base:
            c = prior[cid, "C", 1]["plan"]
            if c and c["days"] != plan["days"]:
                raise DataError("C_D_INPUT_MISMATCH")
        before_visits = visits(plan)
        if "harness" not in plan:
            run_harness(plan, matrix.lookup, max_rounds=cfg["max_rounds"] if method in ("D", "E") else 1)
        if matrix.error:
            raise matrix.error
        if method == "E":
            initial, original = plan["harness"], ref["plan"]["harness"]
            if (initial["rounds"][0]["checks"] != original["rounds"][0]["checks"]
                    or initial["before_metrics"] != original["after_metrics"]):
                raise DataError("B_E_INPUT_MISMATCH")
        if not active(plan) and plan.get("feasible") is False:
            row["status"] = "infeasible"
        row["incremental_ms"] = round((perf_counter()-t0)*1000, 3)
        row["elapsed_ms"] = round(row["incremental_ms"] + shared_ms, 3)
        score(result, plan, method, before_visits)
        if cid == "S5" and method == "C":
            result["certificate"] = proof(p)
    except DataError as exc:
        row.update(status="error", failure=str(exc), feasible_rate=None,
                   incremental_ms=round((perf_counter()-t0)*1000, 3))
        row["elapsed_ms"] = round(row["incremental_ms"] + shared_ms, 3)
    row.update(amap_calls=api.calls-calls, amap_cache_hits=api.hits-hits, directed_edges=len(matrix))
    return result


def write_outputs(out, run):
    from experiments.reporting import report
    save(out / "results.json", run)
    with (out / "metrics.csv").open("w", newline="", encoding="utf-8-sig") as stream:
        writer = csv.DictWriter(stream, fieldnames=FIELDS)
        writer.writeheader()
        writer.writerows(r["metrics"] for r in run["results"])
    (out / "experiment_report.md").write_text(report(run, load(out / "route_snapshot.json")),
                                             encoding="utf-8")


def export_edges(out, api):
    # Only the compact derived leg records are shipped. Raw AMap payloads stay in cache/exp.
    path = out / "route_snapshot.json"
    temp = path.with_suffix(".tmp")
    with temp.open("w", encoding="utf-8") as stream:
        stream.write("{\n")
        for index, (name, leg) in enumerate(sorted(api.recorded_edges.items())):
            if index:
                stream.write(",\n")
            stream.write(f"  {json.dumps(name)}: ")
            json.dump(leg, stream, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
        stream.write("\n}\n")
    temp.replace(path)


def check_replay(saved, current):
    timing = {"amap_calls", "amap_cache_hits", "elapsed_ms", "incremental_ms", "llm_ms"}
    if saved["repair_summary"] != current["repair_summary"]:
        raise DataError("REPLAY_REPAIR_SUMMARY")
    if len(saved["results"]) != len(current["results"]):
        raise DataError("REPLAY_ROW_COUNT")
    for old, new in zip(saved["results"], current["results"]):
        match = all(new["metrics"][k] == old["metrics"][k] for k in FIELDS if k not in timing)
        for field in ("days", "harness", "conflicts", "replan_log", "constraints"):
            match &= (old["plan"] or {}).get(field) == (new["plan"] or {}).get(field)
        if (not match or old.get("visit_changes") != new.get("visit_changes")
                or old.get("certificate") != new.get("certificate")
                or old.get("leg_comparison") != new.get("leg_comparison")):
            raise DataError(f"REPLAY_MISMATCH_{old['case']}_{old['method']}_{old['repeat']}")


def observations(repeats):
    for repeat in range(1, repeats+1):
        for method in "ABCDE" if repeat == 1 else "ABE":
            yield method, repeat


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--replay", action="store_true",
                       help="Verify the included POIs, directed legs and model records offline.")
    modes.add_argument("--verify-cache", action="store_true",
                       help="Rebuild the snapshot from the raw cache and verify the historical run.")
    modes.add_argument("--resample", action="store_true",
                       help="Replace the saved model samples and refresh AMap data on cache misses.")
    args = parser.parse_args()
    cfg = load(HERE / "experiment_config.json")
    verify = args.replay or args.verify_cache
    frozen = not (args.verify_cache or args.resample)
    out = CACHE / ("verify-cache" if args.verify_cache else "replay") if verify else HERE
    run = dict(schema_version=2, created_at=stamp(), replay=not args.resample,
               route_source="snapshot" if frozen else "raw_cache", config=cfg, results=[])
    samples = {} if args.resample else load(HERE / "model_samples.json")
    if verify:
        saved = load(HERE / "results.json")
        if saved["config"] != cfg:
            raise DataError("REPLAY_CONFIG_MISMATCH")
    api = AMap(cfg["snapshot"], offline=not args.resample)
    try:
        t0 = perf_counter()
        if frozen:
            cases = load(HERE / "test_cases.json")
            api.frozen_edges = load(HERE / "route_snapshot.json")
        else:
            cases = build_cases(cfg, load_places(api, cfg))
            if args.verify_cache and cases != load(HERE / "test_cases.json"):
                raise DataError("REPLAY_CASES_MISMATCH")
        run.update(preparation=dict(amap_calls=api.calls, amap_cache_hits=api.hits,
                                   elapsed_ms=round((perf_counter()-t0)*1000, 3)))
        if verify or args.resample:
            save(out / "test_cases.json", cases)
        prior = {}
        for p in cases:
            cid = p["id"]
            if not args.resample and len(samples.get(cid, [])) != cfg["llm_repeats"]:
                raise DataError(f"REPLAY_MISSING_MODEL_RECORD_{cid}")
            for m, repeat in observations(cfg["llm_repeats"]):
                record = samples[cid][repeat-1] if m == "A" and not args.resample else None
                result = evaluate(api, cfg, p, m, prior, run["created_at"], repeat, record)
                run["results"].append(result)
                prior[cid, m, repeat] = result
                row = result["metrics"]
                print(cid, m, repeat, row["status"], row["failure"] or "", "calls", row["amap_calls"],
                      "hits", row["amap_cache_hits"], flush=True)
                if args.resample:
                    if m == "A" and "llm" in result:
                        samples.setdefault(cid, []).append(result["llm"])
                    save(CACHE / "progress.json", run)
        run["repair_summary"] = summarize_repairs(run["results"])
        run["completed_at"] = stamp()
        run["amap"] = dict(calls=api.calls, cache_hits=api.hits)
        if verify:
            check_replay(saved, run)
            if api.recorded_edges != load(HERE / "route_snapshot.json"):
                raise DataError("REPLAY_EDGE_MISMATCH")
            print("Verified", len(run["results"]), "rows and", len(api.recorded_edges), "directed legs.")
        if args.resample:
            save(out / "model_samples.json", samples)
        if verify or args.resample:
            export_edges(out, api)
        write_outputs(out, run)
    finally:
        api.http.close()
    if any(r["metrics"]["status"] == "error" for r in run["results"]):
        return 1
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except DataError as error:
        sys.exit(str(error))
