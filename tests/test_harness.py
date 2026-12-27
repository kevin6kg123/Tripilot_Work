from copy import deepcopy
import unittest

from backend.app.harness import run_harness
from backend.app.optimizer.common import active, metrics, minute


def at(time):
    return "2026-12-28T" + time


def matrix(a, b, mode, depart):
    return dict(minutes=10, meters=500, mode="walking", source="amap", cost_cny=0,
                summary=a["id"] + b["id"], polyline=[])


def fixture():
    places = {pid: dict(id=pid, name=pid.upper(), lng=113.2, lat=23.1, amap_id="B" + pid,
                        open_hours={"status": "verified", "windows": [["09:00", "17:30"]]},
                        image={"url": "test"}, stay_min=60, category="sight",
                        utility=.5, cost_cny=10) for pid in "habc"}
    places["h"]["category"] = "home"
    items = []
    for i, (pid, a, b) in enumerate([("h", "09:00", "09:00"), ("a", "09:10", "10:10"),
                                     ("b", "10:20", "11:20"), ("h", "11:30", "11:30")]):
        leg = matrix(places[items[-1]["place_id"]], places[pid], None, at(a)) if i else None
        items.append(dict(id=str(i), kind="home" if pid == "h" else "visit", leg=leg,
                          place_id=pid, start=at(a), end=at(b), locked=False, status="planned"))
    return {"places": places, "days": [{"date": "2026-12-28", "items": items}],
            "request": {"earliest_depart": at("09:00"), "latest_home": at("13:00"),
                        "budget_cny": 100, "must_visit": ["A"]}}


def find(plan, checker, round_no=-1):
    return [c for c in plan["harness"]["rounds"][round_no]["checks"] if c["checker"] == checker]


class HarnessTests(unittest.TestCase):
    def test_overnight_checks_arrival_before_reservation_and_checkout_lock(self):
        plan = fixture()
        plan["request"]["latest_home"] = "2026-12-29T14:00"
        for pid in "bc":
            plan["places"][pid]["open_hours"]["windows"] = [["00:00", "23:59"]]
        plan["places"]["c"]["category"] = "hotel"
        first = plan["days"][0]["items"]
        home = first.pop()
        first[-1].update(start=at("19:21"), end=at("20:21"))
        night = dict(id="night", kind="hotel", place_id="c", locked=True, start=at("21:30"),
                     end="2026-12-29T08:30", leg=matrix({"id": "b"}, {"id": "c"}, None, None))
        checkout = dict(night, id="checkout", checkout_of="night", start=night["end"],
                        leg=None, cost_cny=0)
        first.append(night)
        home.update(start="2026-12-29T08:40", end="2026-12-29T08:40",
                    leg=matrix({"id": "c"}, {"id": "h"}, None, None))
        plan["days"].append({"date": "2026-12-29", "items": [checkout, home]})
        run_harness(plan, matrix, max_rounds=1)
        self.assertEqual(find(plan, "timeline")[0]["detail"]["shortfall_min"], 1)
        first[-2]["end"] = at("20:20")
        run_harness(plan, matrix, max_rounds=1)
        self.assertEqual(plan["harness"]["final_status"], "PASS")
        checkout["locked"] = False
        run_harness(plan, matrix, max_rounds=1)
        self.assertEqual(find(plan, "timeline")[0]["status"], "FAIL")

    def test_pass_reports_all_nine_and_all_metrics(self):
        plan = fixture()
        self.assertIs(run_harness(plan, matrix), plan)
        audit = plan["harness"]
        self.assertEqual(audit["final_status"], "PASS")
        self.assertEqual(len(audit["rounds"]), 1)
        self.assertEqual({c["checker"] for c in audit["rounds"][0]["checks"]},
                         {"poi", "hours", "timeline", "route", "transfer", "return",
                          "must", "budget", "data"})
        self.assertEqual(audit["before_metrics"], audit["after_metrics"])
        self.assertEqual(audit["before_metrics"]["walk_m"], 1500)
        self.assertEqual(audit["before_metrics"]["cost_cny"], 20)
        self.assertEqual(audit["before_metrics"]["total_travel_min"], 30)

    def test_overlap_and_unknown_preserved(self):
        plan = fixture()
        plan["places"]["a"].update(cost_cny=None, image=None,
                                    open_hours={"status": "unknown", "windows": []})
        active(plan)[2].update(start=at("09:50"), end=at("10:50"))
        before = metrics(plan)
        run_harness(plan, matrix)
        audit = plan["harness"]
        self.assertEqual(len(audit["rounds"]), 2)
        self.assertEqual(audit["final_status"], "WARNING")
        self.assertTrue(audit["rounds"][0]["actions"])
        self.assertEqual(before, audit["before_metrics"])
        self.assertEqual(metrics(plan), audit["after_metrics"])
        self.assertEqual(find(plan, "timeline", 0)[0]["status"], "FAIL")
        self.assertEqual(find(plan, "timeline")[0]["status"], "PASS")
        self.assertEqual(active(plan)[2]["start"], at("10:20"))
        for checker in ("data", "hours", "budget"):
            self.assertEqual(find(plan, checker)[0]["status"], "UNKNOWN")

    def test_estimate_route_threshold_and_repair(self):
        plan = fixture()
        active(plan)[1]["leg"].update(source="estimate", minutes=13)
        active(plan)[2]["leg"]["minutes"] = 6
        active(plan)[3]["leg"] = None
        run_harness(plan, matrix)
        self.assertEqual([c["status"] for c in find(plan, "route", 0)], ["WARNING", "FAIL", "FAIL"])
        self.assertEqual([c["status"] for c in find(plan, "route")], ["WARNING"])
        self.assertEqual(active(plan)[2]["leg"]["minutes"], 10)
        self.assertEqual(active(plan)[3]["leg"]["summary"], "bh")

    def test_done_locked_unrepairable_and_max_rounds(self):
        plan = fixture()
        items = active(plan)
        items[1]["status"] = "done"
        items[2].update(start=at("10:00"), locked=True)
        original = deepcopy(items)
        run_harness(plan, matrix)
        self.assertEqual(plan["harness"]["final_status"], "FAIL")
        self.assertTrue(plan["harness"]["rounds"][-1]["actions"])
        self.assertEqual(active(plan), original)
        plan = fixture()
        active(plan)[1]["end"] = at("10:30")
        run_harness(plan, matrix, max_rounds=1)
        self.assertEqual(len(plan["harness"]["rounds"]), 1)
        self.assertEqual(plan["harness"]["final_status"], "FAIL")

    def test_missing_poi_coordinates_unavailable_matrix_and_inferred(self):
        plan = fixture()
        plan["places"]["b"].update(amap_id=None, lng=None, photo={"evidence": "inferred"})

        def unavailable(*args):
            raise LookupError

        run_harness(plan, unavailable)
        self.assertEqual(find(plan, "poi")[0]["detail"]["missing"], ["amap_id", "lng"])
        self.assertEqual(find(plan, "route")[0]["status"], "UNKNOWN")
        self.assertEqual(find(plan, "data")[0]["status"], "WARNING")
        self.assertEqual(plan["harness"]["final_status"], "FAIL")

    def test_compression_protects_train_and_buffer(self):
        plan = fixture()
        items = active(plan)
        items[2].update(kind="ticket", start=at("10:35"), end=at("11:20"), locked=True,
                        ticket={"id": "train", "verified": False, "cost_cny": 50})
        ticket = deepcopy(items[2])
        run_harness(plan, matrix)
        self.assertEqual(find(plan, "transfer", 0)[0]["status"], "FAIL")
        self.assertEqual(find(plan, "transfer")[0]["status"], "PASS")
        self.assertEqual(active(plan)[2], ticket)
        self.assertEqual(find(plan, "data")[0]["status"], "WARNING")
        self.assertGreaterEqual(minute(ticket["start"]) - minute(active(plan)[1]["end"]), 40)
        self.assertEqual(plan["metrics"]["cost_cny"], 60)

    def test_return_deadline_and_drop(self):
        plan = fixture()
        plan["request"]["latest_home"] = at("10:50")
        run_harness(plan, matrix)
        self.assertEqual(find(plan, "return", 0)[0]["status"], "FAIL")
        self.assertEqual(plan["harness"]["final_status"], "PASS")
        self.assertEqual([i["place_id"] for i in active(plan)], list("hah"))
        self.assertGreaterEqual(plan["metrics"]["return_slack_min"], 20)

    def test_wait_for_request_meal_window_without_per_item_tag(self):
        plan = fixture()
        plan["request"]["meal_windows"] = [["11:00", "12:15"]]
        active(plan)[2]["kind"] = "meal"
        plan["places"]["b"]["category"] = "food"
        run_harness(plan, matrix)
        self.assertEqual(find(plan, "hours", 0)[0]["status"], "FAIL")
        self.assertEqual(plan["harness"]["final_status"], "PASS")
        self.assertEqual(active(plan)[2]["start"], at("11:00"))
        self.assertEqual(active(plan)[2]["end"], at("12:00"))

    def test_invalid_candidate_does_not_replace_original(self):
        plan = fixture()
        # Compression could fix the return but there is no restaurant.
        plan["request"].update(latest_home=at("11:20"), meal_windows=[["10:00", "11:00"]])
        original = deepcopy(plan["days"])
        run_harness(plan, matrix)
        self.assertEqual(plan["days"], original)
        self.assertEqual(plan["harness"]["final_status"], "FAIL")
        self.assertEqual(len(plan["harness"]["rounds"]), 1)

    def test_cannot_use_undersized_stay_or_remove_must_to_meet_deadline(self):
        plan = fixture()
        plan["request"].update(latest_home=at("11:00"), must_visit=["A", "B"])
        active(plan)[1]["end"] = at("09:15")
        original = deepcopy(plan["days"])
        run_harness(plan, matrix)
        self.assertEqual(plan["days"], original)
        self.assertEqual(plan["harness"]["final_status"], "FAIL")
        self.assertEqual(plan["metrics"]["must_coverage"], 1)

    def test_repair_cannot_shorten_history_before_completed_delay(self):
        plan = fixture()
        items = plan["days"][0]["items"]
        items.insert(2, dict(id="wait", kind="buffer", place_id="a", start=at("10:10"),
                             end=at("10:15"), leg=None, status="done", locked=True))
        prefix = deepcopy(items[:3])
        plan["request"].update(latest_home=at("11:40"))
        run_harness(plan, matrix)
        self.assertEqual(plan["harness"]["final_status"], "PASS")
        self.assertEqual(active(plan)[:3], prefix)
        self.assertEqual(active(plan)[3]["start"], at("10:25"))
        self.assertEqual(active(plan)[3]["end"], at("11:07"))

    def test_budget_and_unknown_never_promoted_after_deletion(self):
        plan = fixture()
        plan["places"]["b"].update(cost_cny=120, image=None, open_hours={"status": "unknown"})
        run_harness(plan, matrix)
        self.assertEqual(find(plan, "budget", 0)[0]["status"], "FAIL")
        self.assertEqual(find(plan, "budget")[0]["status"], "PASS")
        self.assertEqual(find(plan, "hours")[0]["status"], "UNKNOWN")
        self.assertEqual(find(plan, "data")[0]["status"], "UNKNOWN")
        self.assertEqual(plan["harness"]["final_status"], "WARNING")

    def test_alternative_meal_when_closed(self):
        plan = fixture()
        active(plan)[2]["kind"] = "meal"
        plan["places"]["b"].update(category="food", alternatives=["c"],
                                    open_hours={"status": "verified", "windows": [["17:00", "21:00"]]})
        plan["places"]["c"]["category"] = "food"
        run_harness(plan, matrix)
        self.assertEqual(plan["harness"]["final_status"], "PASS")
        self.assertEqual(active(plan)[2]["place_id"], "c")
        self.assertEqual(active(plan)[2]["leg"]["summary"], "ac")
        self.assertEqual(active(plan)[3]["leg"]["summary"], "ch")

    def test_reorder_to_meet_opening_hours(self):
        plan = fixture()
        plan["request"]["must_visit"].append("B")
        plan["places"]["b"]["open_hours"]["windows"] = [["09:00", "10:10"]]
        run_harness(plan, matrix)
        self.assertEqual(plan["harness"]["final_status"], "PASS")
        self.assertEqual([i["place_id"] for i in active(plan)], list("hbah"))

    def test_must_coverage_and_reinsertion(self):
        plan = fixture()
        plan["request"]["must_visit"].append("C")
        run_harness(plan, matrix)
        self.assertEqual(plan["harness"]["before_metrics"]["must_coverage"], .5)
        self.assertEqual(plan["metrics"]["must_coverage"], 1)
        self.assertIn("c", [i["place_id"] for i in active(plan)])
        self.assertEqual(plan["harness"]["final_status"], "PASS")

    def test_irreparable_missing_route(self):
        plan = fixture()
        active(plan)[1]["leg"] = None
        run_harness(plan, lambda *args: None)
        self.assertEqual(find(plan, "route")[0]["status"], "FAIL")
        self.assertTrue(plan["harness"]["rounds"][-1]["actions"])

    def test_fallback_on_an_amap_route_is_visible(self):
        plan = fixture()
        active(plan)[1]["leg"].update(mode="driving", fallback="transit_unavailable")
        run_harness(plan, matrix)
        self.assertEqual(find(plan, "route")[0]["status"], "WARNING")

    def test_verified_ticket_exit_buffer_and_return_slack(self):
        plan = fixture()
        ticket = dict(id="t", depart=at("10:50"), arrive=at("11:20"),
                      cost_cny=60, verified=True)
        plan["request"].update(tickets=[ticket], latest_home=at("12:00"))
        active(plan)[2].update(kind="ticket", ticket_id="t", locked=True, exit_buffer_min=5,
                               start=ticket["depart"], end=ticket["arrive"])
        run_harness(plan, matrix, max_rounds=1)
        self.assertEqual(find(plan, "transfer")[0]["detail"]["shortfall_min"], 5)
        self.assertEqual(find(plan, "return")[0]["detail"]["shortfall_min"], 10)
        self.assertEqual(find(plan, "data")[0]["status"], "PASS")

    def test_ticket_checks_both_stations(self):
        plan = fixture()
        plan["places"]["c"]["amap_id"] = ""
        active(plan)[2].update(kind="ticket", from_place_id="c", to_place_id="b",
                               locked=True, start=at("10:50"), end=at("11:20"))
        run_harness(plan, matrix)
        self.assertEqual(find(plan, "poi")[0]["detail"]["place_id"], "c")
        self.assertEqual(plan["harness"]["final_status"], "FAIL")

    def test_resolved_must_and_separate_railway_ride(self):
        plan = fixture()
        plan["places"]["a"].update(name_query="旧称", name="新地名")
        plan["request"].update(must_visit=["旧称"])
        active(plan)[2].update(kind="ticket", locked=True, start=at("10:50"), end=at("11:20"),
                               ride={"minutes": 30, "cost_cny": 55, "mode": "railway"})
        run_harness(plan, matrix)
        self.assertEqual(plan["metrics"]["must_coverage"], 1)
        self.assertEqual(plan["metrics"]["total_travel_min"], 60)
        self.assertEqual(plan["metrics"]["cost_cny"], 65)

    def test_missing_home_is_restored_using_the_request(self):
        plan = fixture()
        plan["request"]["home"] = {"name": "H", "lng": 113.2, "lat": 23.1}
        plan["days"][0]["items"].pop()
        run_harness(plan, matrix)
        self.assertEqual(find(plan, "return", 0)[0]["status"], "FAIL")
        self.assertEqual(plan["harness"]["final_status"], "PASS")
        self.assertEqual(active(plan)[-1]["place_id"], "h")
        self.assertEqual(active(plan)[-1]["leg"]["summary"], "bh")
