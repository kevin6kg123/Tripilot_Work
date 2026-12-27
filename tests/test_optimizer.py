import csv
from copy import deepcopy
from itertools import permutations
import json
from pathlib import Path
from random import Random
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from backend.app.harness import run_harness
from backend.app.optimizer import replan, solve
from backend.app.optimizer.bench import as_plan, baseline, main
from backend.app.optimizer.common import active, minute
from backend.app.optimizer.solver import solve_one


def at(clock):
    return "2026-12-28T" + clock


def problem(ids="abc", latest="17:00"):
    places = {}
    for n, pid in enumerate(["h", *ids]):
        places[pid] = dict(id=pid, name="地点" + pid, lng=113 + n * .01, lat=23,
                           category="home" if pid == "h" else "sight", amap_id="B" + pid,
                           open_hours=dict(status="verified", windows=[["00:00", "23:59"]]),
                           utility=1, stay_min=60, cost_cny=0, image={"url": "test"})
    matrix = {a + "|" + b: dict(mode="walking", source="amap", minutes=10,
                                cost_cny=0, meters=600, summary=a + b, polyline=[])
              for a in places for b in places if a != b}
    return dict(places=places, start=dict(place_id="h", time=at("09:00")),
                end=dict(place_id="h", latest=at(latest)), fixed=[], must=[],
                candidates=list(ids), meal_windows=[], pace="normal", budget_cny=500,
                preferences=[], matrix=matrix)


def lookup(p):
    return lambda a, b, mode, depart: p["matrix"].get(a["id"] + "|" + b["id"])


def duration(item):
    return minute(item["end"]) - minute(item["start"])


def by_place(plan, pid):
    return next(i for i in active(plan) if i["place_id"] == pid)


def overnight_problem():
    p = problem(["hotel", "out", "in", "food", *"abcdef"])
    p["candidates"] = [*"abcdef", "food"]
    p["places"]["hotel"].update(category="hotel", cost_cny=120, utility=0)
    p["places"]["food"].update(category="food", stay_min=45)
    p["end"]["latest"] = "2026-12-29T20:00"
    p["fixed"] = [
        dict(id="outward", kind="ticket", place_id="out", to_place_id="in",
             start=at("10:13"), end=at("11:33"), locked=True, exit_buffer_min=10),
        dict(id="night", kind="hotel", place_id="hotel", start=at("21:30"),
             end="2026-12-29T08:30", locked=True),
        dict(id="return", kind="ticket", place_id="in", to_place_id="out",
             start="2026-12-29T17:38", end="2026-12-29T18:08", locked=True, entry_buffer_min=45),
    ]
    p["meal_windows"] = [["11:30", "13:30"], ["17:30", "19:30"]]
    p["must"] = ["a", "f"]
    p["places"]["a"]["open_hours"]["windows"] = [[at("13:00"), at("16:00")]]
    p["places"]["f"]["open_hours"]["windows"] = [["2026-12-29T09:00", "2026-12-29T11:00"]]
    return p


class OptimizerTests(unittest.TestCase):
    def test_two_day_sights_meals_and_locked_hotel(self):
        p = overnight_problem()
        initial = deepcopy(p)
        for result in solve(p):
            with self.subTest(variant=result["variant"]):
                self.assertTrue(result["feasible"], result.get("reason"))
                self.assertEqual([d["date"] for d in result["days"]], ["2026-12-28", "2026-12-29"])
                first, last = [day["items"] for day in result["days"]]
                sights = [[i["place_id"] for i in day if i["kind"] == "visit"]
                          for day in (first, last)]
                self.assertTrue(all(len(ids) >= 2 for ids in sights), sights)
                self.assertEqual(len(set(sights[0] + sights[1])), sum(map(len, sights)))
                self.assertIn("a", sights[0])
                self.assertIn("f", sights[1])
                self.assertEqual([sum(i["kind"] == "meal" for i in d) for d in (first, last)], [2, 1])
                self.assertEqual(first[1]["id"], "outward")
                self.assertEqual(last[-2]["id"], "return")
                self.assertGreaterEqual(minute(last[-2]["start"]) - minute(last[-3]["end"]),
                                        45 + last[-2]["leg"]["minutes"])
                for item in (first[-1], last[0]):
                    self.assertEqual((item["kind"], item["place_id"], item["locked"]),
                                     ("hotel", "hotel", True))
                self.assertLessEqual(minute(first[-2]["end"]) + first[-1]["leg"]["minutes"],
                                     minute(at("20:30")))
                self.assertEqual(first[-1]["start"], at("21:30"))
                self.assertEqual(first[-1]["end"], last[0]["start"])
                self.assertEqual(last[0]["end"], "2026-12-29T08:30")
                self.assertIsNone(last[0]["leg"])
                self.assertEqual(len({i["id"] for i in active(result)}), len(active(result)))
                plan = run_harness(as_plan(p, result), lookup(p), max_rounds=1)
                self.assertNotEqual(plan["harness"]["final_status"], "FAIL")
                self.assertEqual(plan["metrics"]["cost_cny"], 120)
                self.assertEqual(plan["metrics"]["n_visits"], sum(map(len, sights)) + 3 + 1)
        self.assertEqual(p, initial)

    def test_two_day_beam_balances_optional_sights_without_a_daily_must(self):
        p = overnight_problem()
        sights = [f"s{i}" for i in range(9)]
        foods = [f"m{i}" for i in range(5)]
        pool = problem(["out", "in", "hotel", *sights, *foods])
        pool["places"]["hotel"] = p["places"]["hotel"]
        for pid in foods:
            pool["places"][pid]["category"] = "food"
        p.update(places=pool["places"], matrix=pool["matrix"], must=[], candidates=sights + foods)
        p["meal_windows"] = [[at("11:30"), at("13:30")], [at("17:30"), at("19:30")],
                             ["2026-12-29T11:30", "2026-12-29T13:30"]]
        for result in solve(p):
            self.assertTrue(result["feasible"], result.get("reason"))
            self.assertEqual(len(result["days"]), 2)
            for day in result["days"]:
                self.assertGreaterEqual(sum(i["kind"] == "visit" for i in day["items"]), 2)
            self.assertEqual([i["meal_window"] for i in active(result) if i["kind"] == "meal"],
                             p["meal_windows"])

    def test_middle_day_round_trip_and_replan_keep_one_checkout_per_night(self):
        p = overnight_problem()
        p["end"]["latest"] = "2026-12-30T20:00"
        p["fixed"][-1].update(start="2026-12-30T17:38", end="2026-12-30T18:08")
        p["fixed"].insert(-1, dict(p["fixed"][1], id="night2", start="2026-12-29T21:30",
                                    end="2026-12-30T08:30"))
        plan = as_plan(p, solve_one(p))
        self.assertTrue(plan["feasible"])
        updated = replan(plan, {"type": "delay", "minutes": 5}, at("09:00"), lookup(p))
        self.assertTrue(updated["feasible"], updated.get("reason"))
        self.assertNotEqual(updated["harness"]["final_status"], "FAIL")
        for result in (plan, updated):
            middle = result["days"][1]["items"]
            self.assertEqual([middle[0]["kind"], middle[-1]["kind"]], ["hotel", "hotel"])
            self.assertEqual(sum(i["kind"] == "meal" for i in middle), 2)
            self.assertEqual(sum(i["kind"] == "visit" for i in middle), 2)
            self.assertEqual([i["checkout_of"] for i in active(result) if i.get("checkout_of")],
                             ["night", "night2"])
            self.assertEqual(result["metrics"]["cost_cny"], 240)
            self.assertEqual(result["metrics"]["must_coverage"], 1)

    def test_overnight_deadline_includes_travel_and_does_not_drop_must(self):
        p = overnight_problem()
        p["places"]["a"]["open_hours"]["windows"] = [[at("19:40"), at("20:30")]]
        p["matrix"]["a|hotel"]["minutes"] = 25
        result = solve_one(p)
        self.assertFalse(result["feasible"])
        self.assertFalse(result["days"])
        self.assertIn("a", result["conflicts"]["must"])
        self.assertIn("night", result["conflicts"]["fixed"])

    def test_windows_meal_locked_and_matrix(self):
        p = problem("abcd")
        p["places"]["a"]["open_hours"]["windows"] = [["10:15", "11:00"], ["19:00", "20:00"]]
        p["places"]["b"]["category"] = "food"
        p["places"]["c"]["open_hours"] = {"status": "unknown", "windows": [["00:00", "01:00"]]}
        p["meal_windows"] = [["11:30", "13:30"]]
        p["must"] = ["a", "c"]
        p["fixed"] = [dict(id="lock", kind="hotel", place_id="d", locked=True,
                           status="planned", start=at("14:00"), end=at("14:30"))]
        initial = deepcopy(p)
        result = solve(p)
        self.assertEqual(p, initial)
        self.assertEqual([r["variant"] for r in result], ["balanced", "photo", "relaxed", "max_coverage"])
        for r in result:
            self.assertTrue(r["feasible"])
            items = active(r)
            self.assertEqual(items[0]["start"], p["start"]["time"])
            self.assertEqual(items[-1]["kind"], "home")
            self.assertIsNone(items[0]["leg"])
            self.assertGreaterEqual(r["metrics"]["return_slack_min"], 20)
            self.assertEqual(r["metrics"]["must_coverage"], 1)
            self.assertGreater(r["metrics"]["states_expanded"], 0)
            self.assertIn("elapsed_ms", r["metrics"])
            self.assertEqual(r["metrics"]["solver"], "exact_dp")
            for prev, item in zip(items, items[1:]):
                key = prev["place_id"] + "|" + item["place_id"]
                self.assertEqual(item["leg"], p["matrix"][key])
                self.assertGreaterEqual(minute(item["start"]) - minute(prev["end"]), item["leg"]["minutes"])
            a, b, lock = [by_place(r, pid) for pid in "abd"]
            self.assertGreaterEqual(a["start"], at("10:15"))
            self.assertLessEqual(a["end"], at("11:00"))
            self.assertGreaterEqual(duration(a), 42)
            self.assertEqual(b["kind"], "meal")
            self.assertGreaterEqual(b["start"], at("11:30"))
            self.assertLessEqual(b["end"], at("13:30"))
            self.assertEqual((lock["start"], lock["end"]), (at("14:00"), at("14:30")))

    def test_exact_against_independent_exhaustive_oracle(self):
        rng = Random(4982)
        for _ in range(5):
            p = problem("abcde", "13:00")
            p["must"] = ["a"]
            p["weights"] = {"walk": 0, "cost": 0, "backtrack": 0, "slack": .4}
            for leg in p["matrix"].values():
                leg["minutes"] = rng.randint(1, 42)
            for pid in p["candidates"]:
                p["places"][pid]["utility"] = rng.random()
            p["places"]["a"]["open_hours"]["windows"] = [["09:45", "11:55"]]
            oracle = float("-inf")
            for n in range(1, 6):
                for order in permutations(p["candidates"], n):
                    if "a" not in order:
                        continue
                    time = travel = 0
                    prev = "h"
                    for pid in (*order, "h"):
                        leg = p["matrix"][prev + "|" + pid]["minutes"]
                        travel += leg
                        time += leg
                        if pid == "a":
                            time = max(45, time)
                            if time + 42 > 175:
                                break
                        if pid != "h":
                            time += 42
                        prev = pid
                    else:
                        if time <= 220:
                            utility = sum(p["places"][x]["utility"] for x in order)
                            oracle = max(oracle, utility / 5 - .6 * travel / 240
                                         - .4 * max(0, time - 180) / 60)
            result = solve(p)[0]
            self.assertAlmostEqual(result["metrics"]["objective"], oracle, places=8)

    def test_conflict_is_irreducible(self):
        p = problem("abc", "11:00")
        p["must"] = ["a", "b", "c"]
        p["places"]["c"]["stay_min"] = 1
        for r in solve(p):
            self.assertFalse(r["feasible"])
            self.assertEqual(r["days"], [])
            self.assertIn("必去点", r["reason"])
            self.assertEqual(set(r["conflicts"]["must"]), {"a", "b"})
        p["must"] = ["a"]
        del p["matrix"]["h|a"]
        p["candidates"] = ["a"]
        self.assertFalse(solve(p)[0]["feasible"])

    def test_photo_waits_and_relaxed_stays_longer(self):
        p = problem("a")
        p["places"]["a"].update(tags=["photography"], photo={"best_time": "14:30-15:00"})
        balanced, photo, relaxed, _ = solve(p)
        self.assertEqual(by_place(photo, "a")["start"], at("14:30"))
        self.assertEqual(duration(by_place(balanced, "a")), 60)
        self.assertEqual(duration(by_place(relaxed, "a")), 78)
        p["pace"] = "relaxed"
        self.assertEqual(duration(by_place(solve(p)[0], "a")), 78)

    def test_meals_and_overnight_hours(self):
        p = problem("ab")
        p["places"]["b"]["category"] = "food"
        p["meal_windows"] = [["11:30", "13:30"], ["15:00", "16:30"]]
        meals = [i for i in active(solve(p)[0]) if i["kind"] == "meal"]
        self.assertEqual(len(meals), 2)
        p["places"]["b"]["category"] = "sight"
        self.assertFalse(solve(p)[0]["feasible"])
        p["meal_windows"] = []
        p["must"] = ["a"]
        p["start"]["time"] = at("23:40")
        p["end"]["latest"] = "2026-12-29T02:30"
        p["places"]["a"]["open_hours"]["windows"] = [["22:00", "01:00"]]
        result = solve(p)[0]
        self.assertTrue(result["feasible"])
        self.assertEqual([d["date"] for d in result["days"]], ["2026-12-28", "2026-12-29"])

    def test_required_cafe_can_merge_with_a_meal_or_be_a_separate_visit(self):
        p = problem("ab")
        p["candidates"] = ["b"]
        p["must"] = ["a"]
        for pid in "ab":
            p["places"][pid]["category"] = "food"
        p["meal_windows"] = [["11:30", "13:30"]]
        p["places"]["a"]["open_hours"]["windows"] = [["09:00", "10:30"]]
        result = solve(p)[0]
        self.assertEqual(by_place(result, "a")["kind"], "visit")
        self.assertEqual(by_place(result, "b")["kind"], "meal")
        p["places"]["a"]["open_hours"]["windows"] = [["11:30", "13:30"]]
        p["candidates"] = []
        result = solve(p)[0]
        self.assertEqual(by_place(result, "a")["kind"], "meal")
        self.assertEqual(result["metrics"]["n_visits"], 1)

    def test_station_pair_and_ticket_slack(self):
        p = problem("ab", "12:00")
        p["candidates"] = []
        p["fixed"] = [dict(id="train", kind="ticket", place_id="b",
                           from_place_id="a", to_place_id="b", start=at("09:40"),
                           end=at("11:10"), locked=True)]
        result = solve(p)[0]
        self.assertTrue(result["feasible"])
        self.assertEqual(active(result)[1]["leg"], p["matrix"]["h|a"])
        self.assertEqual(result["metrics"]["return_slack_min"], 40)
        p["fixed"][0]["start"] = at("09:39")
        self.assertFalse(solve(p)[0]["feasible"])
        p["fixed"][0].update(start=at("09:40"), end=at("11:11"))
        self.assertFalse(solve(p)[0]["feasible"])

    def test_beam(self):
        ids = [f"s{i}" for i in range(13)]
        p = problem(ids)
        p["must"] = ["s12"]
        for result in solve(p):
            self.assertTrue(result["feasible"])
            self.assertEqual(result["metrics"]["solver"], "beam_2opt_oropt")
            self.assertIn("s12", [i["place_id"] for i in active(result)])

    def test_beam_preserves_time_before_dinner(self):
        p = problem([f"p{i}" for i in range(14)], "21:00")
        for pid in ("p12", "p13"):
            p["places"][pid]["category"] = "food"
        p["meal_windows"] = [["11:30", "13:30"], ["17:30", "19:30"]]
        p["must"] = ["p0", "p1"]
        p["places"]["p0"]["open_hours"]["windows"] = [["09:00", "11:00"]]
        p["places"]["p1"]["open_hours"]["windows"] = [["18:10", "20:00"]]
        for result in solve(p):
            self.assertTrue(result["feasible"])
            self.assertGreaterEqual(result["metrics"]["n_visits"], 10)
            self.assertEqual(len([i for i in active(result) if i["kind"] == "meal"]), 2)

    def test_infeasible_beam_shrinks_must_conflict(self):
        p = problem([f"p{i}" for i in range(13)], "11:00")
        p["must"] = ["p0", "p1", "p2"]
        p["places"]["p2"]["stay_min"] = 1
        result = solve(p)[0]
        self.assertFalse(result["feasible"])
        self.assertTrue(result["metrics"]["feasibility_dp"])
        self.assertEqual(set(result["conflicts"]["must"]), {"p0", "p1"})

    def test_delay_keeps_done_and_future_lock(self):
        p = problem("abcd", "14:00")
        p["must"] = ["a"]
        p["places"]["a"]["open_hours"]["windows"] = [["09:00", "10:10"]]
        p["fixed"] = [dict(id="fixed", kind="visit", place_id="d", start=at("12:10"),
                           end=at("12:50"), locked=True, status="planned", note="预约")]
        plan = as_plan(p, solve(p)[0])
        by_place(plan, "a")["status"] = "done"
        original = deepcopy(plan)
        updated = replan(plan, {"type": "delay", "minutes": 60}, at("10:10"), lookup(p))
        self.assertEqual(original, plan)
        self.assertTrue(updated["feasible"])
        for pid in "ad":
            self.assertEqual(by_place(updated, pid), by_place(plan, pid))
        self.assertIn("60 分钟", updated["replan_log"][-1])
        self.assertIn("→", updated["replan_log"][-1])
        self.assertGreaterEqual(updated["metrics"]["return_slack_min"], 20)
        self.assertNotEqual(updated["harness"]["final_status"], "FAIL")
        self.assertLess(updated["metrics"]["n_visits"], len(active(plan)) - 2)

    def test_replan_refreshes_ticket_access_at_new_predecessor_departure(self):
        p = problem("abxy")
        p["candidates"] = ["a", "b"]
        p["places"]["a"]["open_hours"]["windows"] = [["09:00", "10:20"]]
        p["places"]["b"]["open_hours"]["windows"] = [["10:30", "12:00"]]
        p["matrix"]["b|x"]["minutes"] = 25
        p["fixed"] = [dict(id="train", kind="ticket", place_id="y", locked=True,
                           from_place_id="x", to_place_id="y", start=at("13:00"), end=at("14:00"),
                           ticket={"verified": True, "cost_cny": 50}, note="已订票",
                           ride={"minutes": 60, "source": "user_ticket"})]
        plan = as_plan(p, solve_one(p))
        original = deepcopy(plan)
        ticket = by_place(plan, "y")
        self.assertEqual(ticket["leg"], p["matrix"]["b|x"])
        departure = by_place(plan, "a")["end"]
        access = dict(p["matrix"]["a|x"], minutes=6, summary="从 a 到出发站 x")

        def timed_route(a, b, mode, depart):
            if (a["id"], b["id"], depart) == ("a", "x", departure):
                return access
            return lookup(p)(a, b, mode, depart)

        event = {"type": "skip", "item_id": by_place(plan, "b")["id"]}
        updated = replan(plan, event, at("09:00"), timed_route)
        self.assertEqual(plan, original)
        self.assertTrue(updated["feasible"])
        self.assertEqual(by_place(updated, "y"), dict(ticket, leg=access))
        checks = updated["harness"]["rounds"][0]["checks"]
        self.assertEqual([c["status"] for c in checks if c["checker"] == "route"], ["PASS"])

    def test_replan_four_restaurants_keeps_a_visit_between_same_station_trains(self):
        p = problem("abcdesx")
        p["budget_cny"] = None
        p["fixed"] = [
            dict(id="out", kind="ticket", place_id="x", locked=True, from_place_id="x",
                 to_place_id="s", start=at("09:45"), end=at("10:45")),
            dict(id="back", kind="ticket", place_id="s", locked=True, from_place_id="s",
                 to_place_id="x", start=at("15:30"), end=at("16:00")),
        ]
        for pid in "bcde":
            p["places"][pid].update(category="food", cost_cny=800, utility=.5)
        for key in ("s|a", "a|s"):
            p["matrix"][key].update(minutes=30, meters=2500)
        # The round trip costs .225 in the objective. Adding a fourth unused
        # restaurant used to dilute the sight's reward from .25 to .20.
        p["candidates"] = list("abcd")
        plan = as_plan(p, solve_one(p))
        self.assertEqual(plan["metrics"]["n_visits"], 1)
        plan["request"]["meal_windows"] = [["11:30", "13:30"]]  # relaxed in constraints
        plan["constraints"]["candidates"].append("e")
        event = {"type": "delay", "minutes": 0}
        updated = replan(plan, event, at("09:00"), lookup(p))
        self.assertTrue(updated["feasible"])
        self.assertEqual(updated["constraints"]["candidates"], list("abcde"))
        self.assertEqual(updated["metrics"]["n_visits"], 1)
        self.assertAlmostEqual(updated["metrics"]["objective"], plan["metrics"]["objective"])
        self.assertEqual([i["place_id"] for i in active(updated)], list("hxash"))
        self.assertNotEqual(updated["harness"]["final_status"], "FAIL")

        # If nothing fits, waiting at the same station really is necessary.
        for pid in plan["constraints"]["candidates"]:
            plan["places"][pid]["open_hours"]["windows"] = [["17:30", "18:30"]]
        waiting = replan(plan, event, at("09:00"), lookup(p))
        self.assertTrue(waiting["feasible"])
        self.assertEqual(waiting["metrics"]["n_visits"], 0)
        self.assertIsNone(by_place(waiting, "s")["leg"])
        self.assertNotEqual(waiting["harness"]["final_status"], "FAIL")

    def test_shorten_preserves_positive_stay(self):
        p = problem()
        plan = as_plan(p, solve(p)[0])
        a = by_place(plan, "a")
        def change(delta):
            return replan(plan, dict(type="extend", item_id=a["id"], minutes=delta),
                          at("09:00"), lookup(p))
        self.assertEqual(duration(by_place(change(-15), "a")), duration(a)-15)
        self.assertFalse(change(-duration(a))["feasible"])
        self.assertEqual(duration(a), 60)

    def test_replan_other_events(self):
        p = problem()
        p["candidates"] = ["a", "b"]
        plan = as_plan(p, solve(p)[0])
        a = by_place(plan, "a")
        for kind in ("skip", "done", "extend", "add", "return_now"):
            with self.subTest(event=kind):
                event = dict(type=kind, item_id=a["id"], minutes=15, place_id="c")
                now = a["end"] if kind == "done" else at("09:00")
                result = replan(plan, event, now, lookup(p))
                self.assertTrue(result["feasible"])
                self.assertNotEqual(result["harness"]["final_status"], "FAIL")
                ids = [i["place_id"] for i in active(result)]
                if kind == "skip":
                    self.assertNotIn("a", ids)
                elif kind == "done":
                    self.assertEqual(by_place(result, "a")["status"], "done")
                elif kind == "extend":
                    self.assertEqual(duration(by_place(result, "a")), duration(a) + 15)
                elif kind == "add":
                    self.assertIn("c", ids)
                else:
                    self.assertEqual(ids, ["h", "h"])

    def test_repeated_replan_recovers_candidate_but_keeps_skip(self):
        p = problem("abcd")
        p["places"]["d"]["utility"] = 0
        plan = as_plan(p, solve(p)[0])
        self.assertNotIn("d", [i["place_id"] for i in active(plan)])
        plan["places"]["d"]["utility"] = 1
        event = {"type": "skip", "item_id": by_place(plan, "a")["id"]}
        result = replan(plan, event, at("09:00"), lookup(p))
        result = replan(result, {"type": "delay", "minutes": 5}, at("09:00"), lookup(p))
        ids = [i["id"] for i in active(result)]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertIn("d", [i["place_id"] for i in active(result)])
        self.assertNotIn("a", [i["place_id"] for i in active(result)])
        self.assertEqual(len(result["replan_log"]), 2)

    def test_late_immediate_return_keeps_the_real_shortfall(self):
        p = problem("a", "11:00")
        plan = as_plan(p, solve(p)[0])
        by_place(plan, "a")["status"] = "done"
        result = replan(plan, {"type": "return_now"}, at("10:55"), lookup(p))
        self.assertFalse(result["feasible"])
        self.assertEqual(result["harness"]["final_status"], "FAIL")
        self.assertEqual(active(result)[-1]["end"], at("11:05"))
        self.assertEqual(result["metrics"]["return_slack_min"], -5)

    def test_bench_keeps_same_fixed_order(self):
        p = problem("abc")
        p["fixed"] = [dict(id="lock", kind="visit", place_id="c", locked=True,
                           start=at("11:05"), end=at("11:30"))]
        a = baseline(p)
        b = baseline(p, estimate=False)
        self.assertEqual([i["id"] for i in active(a)], [i["id"] for i in active(b)])
        self.assertNotEqual(by_place(a, "b")["start"], by_place(b, "b")["start"])

    def test_bench_exports(self):
        p = problem("ab")
        p["budget_cny"] = 20
        p["places"]["b"]["cost_cny"] = 30
        with TemporaryDirectory() as folder, patch("builtins.print"):
            src, report, table = [Path(folder) / name for name in ("p.json", "r.json", "r.csv")]
            src.write_text(json.dumps([p]), encoding="utf-8")
            main([str(src), "--json", str(report), "--csv", str(table)])
            rows = json.loads(report.read_text(encoding="utf-8"))["rows"]
            self.assertEqual([r["method"] for r in rows], list("ABCD"))
            self.assertGreater(rows[0]["conflicts"], rows[1]["conflicts"])
            self.assertEqual(rows[3]["repair_success_rate"], 1)
            with table.open(encoding="utf-8-sig") as f:
                self.assertEqual(len(list(csv.DictReader(f))), 8)
