import copy
import sys
import unittest
from pathlib import Path

from inbox_harness import InboxHarness
from joint_planner import ApprovalRequired, ApprovalThresholds, JointPlanner
from material_history import MaterialHistory
from material_planner import MaterialPlanner
from planner_client import MasterData
from production_scheduler import PlanValidationError, first_station_limit


def order(key, product, qty, due=1, *, penalty=1000, rush=False):
    return dict(id=key, product=product, qty=qty, due=due, penalty=penalty, rush=rush, received_day=0)


class SimulatorClient:
    def __init__(self, client):
        self.client = client
        self.dry_requests = []
        self.edit_preview = None

    def master(self):
        return MasterData(self.client.get("/master").get_json())

    def briefing(self):
        return self.client.get("/briefing").get_json()

    def dry_run(self, plan):
        self.dry_requests.append(copy.deepcopy(plan))
        response = self.client.post("/plan?dry_run=1", json=plan)
        assert response.status_code == 200, response.get_json()
        result = response.get_json()
        if self.edit_preview:
            self.edit_preview(result)
        return result

    def commit(self, plan):
        response = self.client.post("/plan", json=plan)
        assert response.status_code == 200, response.get_json()
        return response.get_json()


class JointPlannerTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
        try:
            import server
        finally:
            sys.path.pop(0)
        cls.server = server

    def setUp(self):
        previous = self.server.state.copy()
        self.addCleanup(self.server.state.update, previous)
        self.http = self.server.app.test_client()
        self.client = SimulatorClient(self.http)
        self.master = self.client.master()
        self.harness = InboxHarness(self.master, run_id="joint-fixture")

    def install(self, orders, *, stock=None, events=(), pos=(), approvals=None):
        available = dict.fromkeys(self.master.materials, 2000)
        available.update(stock or {})
        sim = self.server.Sim(dict(name="joint-fixture", days=12, orders=orders, stock=available,
                                   events=list(events), pos=list(pos)))
        self.server.state.update(sim=sim, mode="manual", paused=False, submitted=False)
        material = MaterialPlanner(self.master, MaterialHistory([], []), acquisition_weight=.02)
        self.planner = JointPlanner(self.client, master=self.master, material_planner=material, approvals=approvals)
        return sim

    def preview(self):
        return self.planner.prepare_current(self.harness)

    def test_short_full_and_skipped_station_routes_with_same_day_flow(self):
        sim = self.install([order("O1", "SA700", 40), order("O2", "GW300", 40), order("O3", "RC500", 25)])
        candidate = self.preview()
        actual = {
            key: [row["station"] for row in candidate.dry_run["runs"] if row["order"] == key]
            for key in ("O1", "O2", "O3")
        }
        self.assertEqual(actual, {"O1": ["S1", "S2"], "O2": ["S1", "S2", "S3", "S4", "S5", "S6"],
                                  "O3": ["S4", "S5", "S6"]})
        self.assertEqual(sim.day, 1)
        self.assertEqual(sim.orders["O2"]["done"]["S6"], 0)
        result = self.planner.submit(candidate)
        self.assertEqual(result, candidate.dry_run)
        self.assertEqual(sim.day, 2)
        self.assertEqual(sim.orders["O1"]["status"], "DONE")
        self.assertEqual(sim.orders["O2"]["status"], "DONE")
        self.assertEqual(sim.orders["O3"]["status"], "DONE")

    def test_shared_stock_goes_to_rush_order_and_sequence_reuses_setup(self):
        sim = self.install([order("O1", "SA700", 20), order("O2", "SB100", 20, rush=True)],
                           stock={"CAP-KIT": 28})
        sim.prev_product["S1"] = "SB100"
        candidate = self.preview()
        first = [row for row in candidate.plan["runs"] if row["station"] == "S1"]
        self.assertEqual(first, [{"order": "O2", "station": "S1", "qty": 20},
                                 {"order": "O1", "station": "S1", "qty": 8}])
        self.assertEqual(candidate.dry_run["capacity_used"]["S1"]["used"], 30.8)
        self.assertTrue(any("No product change" in line and "O2 at S1" in line for line in candidate.explanation.runs))
        invalid = candidate.plan
        invalid["runs"][1]["qty"] += 1
        with self.assertRaises(PlanValidationError):
            self.planner.validate_plan(invalid, self.client.briefing(), self.harness.ingest(self.client.briefing()))

    def test_degraded_capacity_and_overtime_replanned_and_requires_approval(self):
        self.install([order("O1", "SA700", 210, penalty=1800)], events=[
            dict(type="breakdown", announce_day=1, station="S2", loss={"1": 430}),
        ], approvals=ApprovalThresholds(overtime_rm=0))
        candidate = self.preview()
        plan = candidate.plan
        self.assertEqual(candidate.dry_run["capacity_used"]["S2"]["capacity"], 50 + plan["overtime"]["S2"])
        self.assertLessEqual(60, plan["overtime"]["S2"])
        self.assertLessEqual(plan["overtime"]["S2"], 120)
        self.assertTrue(any("usable minutes at S2" in change for change in candidate.explanation.changes))
        self.assertTrue(any(f"RM {plan['overtime']['S2'] * 3:,.2f}" in flag for flag in candidate.explanation.approvals))
        with self.assertRaises(ApprovalRequired):
            self.planner.submit(candidate)
        self.assertEqual(self.client.briefing()["day"], 1)
        self.assertEqual(self.planner.submit(candidate, approved=True), candidate.dry_run)
        self.assertEqual(self.client.briefing()["day"], 2)

    def test_unannounced_scrap_updates_same_day_flow_without_caching_feedback(self):
        self.install([order("O1", "SA700", 80)], events=[
            dict(type="yield_drop", announce_day=1, station="S1", product="SA700", scrap=.12, days=[1]),
        ])
        candidate = self.preview()
        first_attempt = self.client.dry_requests[0]
        self.assertEqual(first_attempt["runs"][0]["qty"], 80)
        upstream, downstream = candidate.dry_run["runs"]
        self.assertGreater(upstream["scrapped"], 0)
        self.assertEqual(downstream["requested"], 80)
        self.assertLessEqual(downstream["requested"], upstream["done"])
        self.assertTrue(all(row["limited_by"] is None for row in candidate.dry_run["runs"]))
        self.assertTrue(any("good units from" in change for change in candidate.explanation.changes))
        offset = len(self.client.dry_requests)
        repeat = self.preview()
        self.assertEqual(self.client.dry_requests[offset], first_attempt)
        self.assertEqual(repeat.plan, candidate.plan)

    def test_rounded_limit_at_first_station_counts_wip(self):
        sim = self.install([order("O1", "RC500", 21)], events=[
            dict(type="yield_drop", announce_day=1, station="S4", product="RC500", scrap=.4, days=[1],
                 message={"from": "Process", "channel": "email", "text": "RC500 wave solder scrap 40% Day 1-2."}),
        ])
        sim.orders["O1"]["done"]["S4"] = 10
        self.assertEqual(first_station_limit(21), 25)
        candidate = self.preview()
        first = candidate.plan["runs"][0]
        self.assertEqual((first["station"], first["qty"]), ("S4", 15))
        bad = candidate.plan
        bad["runs"][0]["qty"] = 16
        briefing = self.client.briefing()
        inbox = self.harness.ingest(briefing)
        with self.assertRaises(PlanValidationError):
            self.planner.validate_plan(bad, briefing, inbox)
        bad = candidate.plan
        bad["overtime"]["S4"] = 121
        with self.assertRaises(PlanValidationError):
            self.planner.validate_plan(bad, briefing, inbox)

    def test_confirmed_receipts_and_quality_holds_reach_material_projection(self):
        self.install([order("O1", "SA700", 20)], stock={"PCB-A": 0}, pos=[
            dict(id="PO9010", material="PCB-A", supplier="KLTRADE", qty=20, arrival=1),
        ], events=[
            dict(id="H1", type="quality_hold", announce_day=1, day=1, material="PCB-A", qty=5),
        ])
        candidate = self.preview()
        used = next(row for row in candidate.plan["runs"] if row["station"] == "S1")
        stock = candidate.material_draft.before.by_material["PCB-A"].days[0]
        self.assertEqual(used["qty"], 15)
        self.assertEqual((stock.receipts, stock.held, stock.firm_demand), (20, 5, 15))
        self.assertTrue(any("confirmed a hold of 5" in change for change in candidate.explanation.changes))

    def test_validated_ecn_limits_production_by_the_replacement_quantity(self):
        self.install([order("O1", "SA700", 10)], stock={"PCB-A": 100, "PCB-B": 12}, events=[
            dict(type="bom_change", announce_day=1, effective_day=1, product="SA700",
                 remove={"material": "PCB-A"}, add={"material": "PCB-B", "station": "S1", "qty": 2},
                 message={"from": "Engineering", "channel": "email",
                          "text": "ECN-111: SA700 replace PCB-A with 2 x PCB-B, effective Day 1."}),
        ])
        candidate = self.preview()
        first = candidate.plan["runs"][0]
        self.assertEqual((first["station"], first["qty"]), ("S1", 6))
        self.assertEqual(candidate.material_draft.before.by_material["PCB-B"].days[0].firm_demand, 12)
        self.assertTrue(any("uses PCB-B in place of PCB-A" in change for change in candidate.explanation.changes))

    def test_hidden_replacement_cutback_is_replayed_and_flagged(self):
        self.install([order("O1", "SA700", 10)], stock={"PCB-A": 100, "PCB-B": 0}, events=[
            dict(type="bom_change", announce_day=1, effective_day=1, product="SA700",
                 remove={"material": "PCB-A"}, add={"material": "PCB-B", "station": "S1", "qty": 2}),
        ])
        candidate = self.preview()
        self.assertEqual(candidate.plan["runs"], [])
        self.assertTrue(any("cut to 0 units" in change for change in candidate.explanation.changes))
        self.assertTrue(any("material cutbacks" in flag for flag in candidate.explanation.approvals))
        with self.assertRaises(ApprovalRequired):
            self.planner.submit(candidate)

    def test_preview_rejects_warnings_and_purchase_rounding(self):
        self.install([order("O1", "SA700", 100, due=3)], stock={"PCB-A": 0})
        candidate = self.preview()
        self.assertTrue(candidate.plan["purchases"])
        plan = candidate.plan
        briefing = self.client.briefing()
        inbox = self.harness.ingest(briefing)
        plan["purchases"][0]["qty"] -= 1
        with self.assertRaises(PlanValidationError):
            self.planner.validate_plan(plan, briefing, inbox)

        def change_quantity(response):
            response["purchases"][0]["qty"] += 100

        self.client.edit_preview = change_quantity
        with self.assertRaisesRegex(PlanValidationError, "rounded"):
            self.preview()
        self.client.edit_preview = lambda result: result["warnings"].append("rejected")
        with self.assertRaisesRegex(PlanValidationError, "warnings"):
            self.preview()
        self.assertEqual(self.client.briefing()["day"], 1)

    def test_detect_changed_briefing_and_explain_replan(self):
        self.install([order("O1", "SA700", 30)])
        first = self.preview()
        self.http.post("/inject", json={"type": "change_order", "order_id": "O1", "qty": 25,
                                        "message": {"from": "Sales", "channel": "email",
                                                    "text": "Reduce O1 to 25 units, same due date."}})
        with self.assertRaisesRegex(PlanValidationError, "briefing changed"):
            self.planner.submit(first)
        updated = self.planner.prepare_current(self.harness, previous=first)
        self.assertFalse(any(row["qty"] > 25 for row in updated.plan["runs"]))
        self.assertTrue(any("changed from 30 units to 25" in line for line in updated.explanation.changes))
        self.assertTrue(any("order book shows O1" in line for line in updated.explanation.changes))

    def test_submit_detects_new_dry_run_even_if_briefing_is_unchanged(self):
        sim = self.install([order("O1", "SA700", 10)], events=[
            dict(type="breakdown", announce_day=1, station="S2", loss={"1": 50}),
        ])
        candidate = self.preview()
        before = self.client.briefing()
        sim.loss["S2", 1] = 75
        self.assertEqual(self.client.briefing(), before)
        with self.assertRaisesRegex(PlanValidationError, "Execution conditions changed"):
            self.planner.submit(candidate)
        self.assertEqual(self.client.briefing()["day"], 1)


if __name__ == "__main__":
    unittest.main()
