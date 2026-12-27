"""Nine deterministic TripPlan checks and bounded, audited repair."""
from . import budget, data, hours, must, poi, return_home, route, timeline, transfer
from .common import Review, Routes, check
from .repair import Repair, suggestions, with_items


CHECKERS = {"poi": poi, "timeline": timeline, "route": route,
            "transfer": transfer, "return": return_home, "must": must,
            "budget": budget, "hours": hours, "data": data}


def inspect(ctx, unknown):
    results = []
    for name, checker in CHECKERS.items():
        findings = list(checker.verify(ctx))
        # A change of schedule is not evidence for an originally unknown fact.
        for previous in unknown.get(name, []):
            if not any(c["status"] == "UNKNOWN" and c["affected"] == previous["affected"]
                       and c["issue"] == previous["issue"] for c in findings):
                findings.append(previous)
        results.extend(findings or [check(name, "PASS")])
    return results


def run_harness(plan: dict, matrix_fn, max_rounds=3) -> dict:
    """Update plan in place. Round zero is the initial, unrepaired audit."""
    routes = Routes(matrix_fn)
    ctx = Review(plan, routes)
    rounds, unknown = [], {}
    before = ctx.metrics
    checks = inspect(ctx, unknown)
    limit = min(3, max(1, max_rounds))
    for number in range(limit):
        failures = [c for c in checks if c["status"] == "FAIL"]
        record = {"round": number, "checks": checks, "actions": []}
        rounds.append(record)
        if not failures:
            break
        for name in CHECKERS:
            unknown[name] = [c for c in checks if c["checker"] == name and c["status"] == "UNKNOWN"]
        if number + 1 < limit:
            for result, actions in Repair(ctx, failures).candidates():
                trial = Review(with_items(plan, result), routes)
                new = inspect(trial, unknown)
                # A smaller FAIL count can disguise a new violation under
                # the same checker (e.g. trading opening hours for a missed meal).
                # Commit the candidate only after the entire audit passes.
                if not any(c["status"] == "FAIL" for c in new):
                    record["actions"] = actions
                    ctx, checks = trial, new
                    plan["days"] = trial.plan["days"]
                    break
            else:
                record["actions"] = suggestions(failures)
                break
        else:
            record["actions"] = suggestions(failures)
    statuses = {c["status"] for c in checks}
    status = "FAIL" if "FAIL" in statuses else "WARNING" if statuses - {"PASS"} else "PASS"
    plan["harness"] = {"rounds": rounds, "final_status": status,
                       "before_metrics": before, "after_metrics": ctx.metrics}
    plan.setdefault("metrics", {}).update(ctx.metrics)
    return plan


__all__ = ["run_harness"]
