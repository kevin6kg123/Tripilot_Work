"""Offline invariants for the archived observations and the failure paths."""
import csv
from collections import Counter
from itertools import product
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from backend.app.harness import run_harness
from backend.app.optimizer.common import VISITS, active, minute, stay_bounds
from experiments.amap_lite import AMap, DataError
from experiments.baselines import direct, event_json
from experiments.cases import hours_for
from experiments.run_all import HERE, load, summarize_repairs


class ExperimentTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.run_data = load(HERE / "results.json")
        cls.cfg = cls.run_data["config"]
        cls.cases = {p["id"]: p for p in load(HERE / "test_cases.json")}
        cls.rows = {(r["case"], r["method"], r["repeat"]): r for r in cls.run_data["results"]}
        cls.edges = load(HERE / "route_snapshot.json")

    def test_all_observations_and_accounting(self):
        with (HERE / "metrics.csv").open(encoding="utf-8-sig", newline="") as stream:
            rows = list(csv.DictReader(stream))
        self.assertEqual(len(rows), 40)
        expected = set(product(self.cases, "ABE", (1, 2))) | set(product(self.cases, "CD", (1,)))
        self.assertEqual(set(self.rows), expected)
        self.assertEqual(self.run_data["amap"]["calls"], 0)
        self.assertGreater(self.run_data["amap"]["cache_hits"], 0)
        self.assertEqual(len(self.run_data["results"]), len(self.rows))
        for record, row in zip(self.run_data["results"], rows):
            self.assertEqual(row, {k: "" if v is None else str(v) for k, v in record["metrics"].items()})
            if row["status"] == "error":
                self.assertTrue(row["failure"])
                continue
            final = record["plan"]["harness"]["rounds"][-1]["checks"]
            failed = sum(c["status"] == "FAIL" for c in final)
            self.assertEqual(int(row["feasible_rate"]), int(not failed))
            self.assertEqual(int(row["hard_violations"]), failed)
        for field, key in (("amap_calls", "calls"), ("amap_cache_hits", "cache_hits")):
            measured = self.run_data["preparation"][field] + sum(int(r[field]) for r in rows)
            self.assertEqual(self.run_data["amap"][key], measured)

    def test_a_b_same_visits_directed_legs(self):
        for s, n in product(self.cases, (1, 2)):
            a, b = (self.rows[s, m, n] for m in "AB")
            items = active(a["plan"])
            replay = active(b["plan"])
            self.assertEqual([i["place_id"] for i in items], [i["place_id"] for i in replay])
            for i, j in zip(items, replay):
                self.assertEqual(minute(i["end"])-minute(i["start"]), minute(j["end"])-minute(j["start"]))
            for prev, item in zip(replay, replay[1:]):
                if prev["place_id"] != item["place_id"]:
                    key = prev["place_id"] + "|" + item["place_id"]
                    self.assertEqual(item["leg"], self.edges[key])
            t = a["metrics"]
            self.assertEqual(t["a_gap_min"], t["a_amap_travel_min"] - t["a_claimed_travel_min"])
            self.assertEqual(t["a_gap_min"], b["metrics"]["total_travel_min"] - t["total_travel_min"])
            self.assertTrue(all(i["leg"]["source"] == "estimate"
                                for i in items[a["llm"]["prefix_length"]:]))

    def test_two_model_draws_per_case(self):
        samples = load(HERE / "model_samples.json")
        for s in self.cases:
            first, second = samples[s]
            self.assertEqual(first["prompt_sha256"], second["prompt_sha256"])
            self.assertNotEqual(first["items"], second["items"])
            for n, sample in enumerate(samples[s], 1):
                record = self.rows[s, "A", n]["llm"]
                self.assertEqual(record["source"], "llm")
                self.assertEqual(record["items"], sample["items"])

    def test_e_is_paired_with_b_and_reaudits_all_constraints(self):
        def visits(plan):
            return Counter(i["place_id"] for i in active(plan) if i["kind"] in VISITS)

        def lookup(a, b, *args):
            return self.edges[a["id"] + "|" + b["id"]]

        for s, n in product(self.cases, (1, 2)):
            base, repaired = (self.rows[s, m, n] for m in "BE")
            b, e = base["plan"], repaired["plan"]
            row, initial = repaired["metrics"], base["metrics"]
            rounds = e["harness"]["rounds"]
            self.assertEqual(b["constraints"], e["constraints"])
            self.assertEqual(b["request"], e["request"])
            self.assertEqual(len(b["harness"]["rounds"]), 1)
            self.assertEqual(rounds[0]["checks"], b["harness"]["rounds"][0]["checks"])
            self.assertEqual(e["harness"]["before_metrics"], b["harness"]["after_metrics"])
            for key in ("conflicts", "hard_violations"):
                self.assertEqual(row[key+"_before"], initial[key])
                self.assertEqual(row[key+"_after"], row[key])
            self.assertEqual(row["repair_rounds"], len(rounds)-1)
            self.assertEqual(row["return_slack_before_min"], initial["return_slack_min"])
            self.assertEqual(row["return_slack_after_min"], row["return_slack_min"])
            self.assertEqual(row["return_slack_delta_min"], row["return_slack_min"]-initial["return_slack_min"])
            old, new = visits(b), visits(e)
            self.assertEqual(row["visits_before"], old.total())
            self.assertEqual(row["dropped_visits"], (old-new).total())
            self.assertEqual(row["retained_visits"], (old & new).total())
            self.assertEqual(Counter(repaired["visit_changes"]["dropped"]), old-new)
            self.assertEqual(Counter(repaired["visit_changes"]["retained"]), old & new)
            self.assertTrue(set(b["constraints"]["must"]) <= set(new))
            if not initial["hard_violations"]:
                self.assertIsNone(row["repair_success_rate"])
            else:
                self.assertEqual(row["repair_success_rate"], row["feasible_rate"])
            if not row["feasible_rate"]:
                self.assertEqual(b["days"], e["days"])
                continue
            for item in active(e):
                if item["kind"] in VISITS:
                    lo, _, hi = stay_bounds(e["places"][item["place_id"]])
                    self.assertIn(minute(item["end"])-minute(item["start"]), range(lo, hi+1))
            for prev, item in zip(active(e), active(e)[1:]):
                if prev["place_id"] != item["place_id"]:
                    self.assertEqual(item["leg"], self.edges[prev["place_id"]+"|"+item["place_id"]])
            audited = run_harness(dict(e), lookup, max_rounds=1)
            self.assertNotEqual(audited["harness"]["final_status"], "FAIL")

    def test_repair_denominators_include_failed_attempts_without_edits(self):
        for method in "DE":
            group = [r["metrics"] for r in self.rows.values() if r["method"] == method]
            bad = [x for x in group if x["hard_violations_before"] and x["status"] != "infeasible"]
            ok = sum(x["feasible_rate"] for x in bad)
            rate = ok / len(bad) if bad else None
            self.assertEqual(self.run_data["repair_summary"][method],
                             dict(initial_failures=len(bad), repair_successes=ok, repair_success_rate=rate))
            for x in group:
                self.assertEqual(x["method_initial_failures"], len(bad))
                self.assertEqual(x["method_repair_successes"], ok)
                self.assertEqual(x["method_repair_success_rate"], rate)
        for n in (1, 2):
            s5 = self.rows["S5", "E", n]["metrics"]
            self.assertEqual((s5["repair_success_rate"], s5["repair_rounds"]), (0, 0))
            self.assertEqual((s5["retained_visits"], s5["dropped_visits"]), (4, 0))
        mixed = [{"method": "E", "metrics": {"repair_success_rate": value}} for value in (None, 0, 1)]
        summary = summarize_repairs(mixed)
        self.assertEqual(summary["E"]["repair_success_rate"], .5)
        self.assertIsNone(summary["D"]["repair_success_rate"])

    def test_scenario_constraints(self):
        for m, n in [*product("ABCDE", (1,)), *product("ABE", (2,))]:
            s2 = self.rows["S2", m, n]["plan"]
            ticket = s2["constraints"]["departure_ticket"]
            self.assertTrue(ticket["locked"])
            self.assertTrue(ticket["depart"].endswith("T18:05"))
            self.assertEqual(minute(ticket["depart"])-minute(s2["request"]["latest_home"]), 35)
            self.assertEqual(active(s2)[-1]["place_id"], ticket["from_place_id"])
            delayed = active(self.rows["S4", m, n]["plan"])
            original = active(self.rows["S1", "C", 1]["plan"])
            prefix = [i for i in original[:-1] if i["start"] < self.cases["S4"]["now_iso"]]
            self.assertEqual(prefix, delayed[:len(prefix)])
            after = delayed[len(prefix):]
            self.assertTrue(after[0]["end"] >= self.cfg["date"]+"T12:00")
            self.assertEqual(self.rows["S3", m, n]["plan"]["constraints"]["meal_windows"],
                             [[self.cfg["date"]+"T"+x for x in w] for w in self.cases["S3"]["meal_windows"]])
        self.assertEqual(self.rows["S3", "C", 1]["plan"]["variant"], "photo")

    def test_all_subsets(self):
        r = self.rows["S5", "C", 1]
        proof = r["certificate"]
        self.assertEqual(len({frozenset(c["must"]) for c in proof["subsets"]}), 16)
        failing = {frozenset(x["must"]) for x in proof["subsets"] if not x["feasible"]}
        core = frozenset(r["plan"]["conflicts"]["must"])
        self.assertIn(core, failing)
        self.assertFalse(any(s < core for s in failing))
        self.assertEqual({frozenset(s) for s in proof["minimum_cardinality_sets"]},
                         {s for s in failing if len(s) == min(map(len, failing))})

    def test_church_calendar(self):
        text = self.cases["S5"]["places"]["church"]["open_hours"]["text"]
        self.assertEqual(hours_for(text, "2026-12-31")["windows"], [["09:00","11:00"],["15:00","17:00"]])
        self.assertEqual(hours_for(text, "2026-12-27")["status"], "closed")
        self.assertEqual(hours_for(text, "2026-12-29")["windows"], [["09:00","11:00"],["15:00","17:00"]])
        self.assertEqual(hours_for("", "2026-12-31")["status"], "unknown")

    def test_event_stream_and_marked_failure(self):
        events = [{"type": "text", "part": {"text": "ignored"}},
                  {"type": "text", "part": {"text": "~~~json\n{\"items\":[1,2]}\n~~~"}},
                  {"type": "step_finish"}]
        self.assertEqual(event_json("\n".join(json.dumps(e) for e in events)), [1, 2])
        with self.assertRaises(DataError):
            event_json('{"type":"error"}')
        p = self.cases["S1"]
        with patch("experiments.baselines.invoke", side_effect=DataError("LLM_TEST_FAILURE")):
            fragment, record = direct(p, self.cfg, None)
        self.assertEqual(record["source"], "fallback_25kmh")
        self.assertEqual(record["failure"], "LLM_TEST_FAILURE")
        self.assertEqual([i["place_id"] for i in active(fragment)[1:-1]], p["candidates"])

    def test_rate_limit_rotates_and_redacts(self):
        with tempfile.TemporaryDirectory() as directory, patch(
                "experiments.amap_lite.dotenv_values", return_value={"AMAP_WEB_KEYS": "test-one,test-two"}):
            api = AMap("test")
            self.addCleanup(api.http.close)
            api.root = Path(directory)
            api.http.get = Mock(side_effect=[
                Mock(text='{"status":"0","infocode":"10004","info":"test-one"}',
                     status_code=200, is_success=True),
                Mock(text='{"status":"1","info":"test-two"}', status_code=200, is_success=True)])
            api.call("/test", region="广州")
            api.call("/test", region="广州")
            self.assertEqual(api.counts(), (2, 1))
            self.assertEqual([c.kwargs["params"]["key"] for c in api.http.get.call_args_list], api.keys)
            files = list(api.root.rglob("*.json"))
            self.assertEqual(len(files), 2)
            self.assertTrue(all(token not in p.read_text(encoding="utf8")
                                for token in api.keys for p in files))


if __name__ == "__main__":
    unittest.main()
