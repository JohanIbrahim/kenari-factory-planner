import unittest

from material_history import MaterialHistory
from material_planner import MaterialPlanner, StationRun
from planner_client import MasterData


def option(supplier, lead, moq, multiple, price):
    return dict(supplier=supplier, lead_days=lead, moq=moq, order_multiple=multiple, price_factor=price)


def catalog():
    offers = [option("LOCAL", 4, 10, 5, 1.2), option("OVERSEAS", 6, 40, 10, .8)]
    return MasterData({
        "stations": {"S1": {"capacity_min_per_day": 120}, "S2": {"capacity_min_per_day": 120}},
        "products": {"P": {
            "routing_min_per_unit": {"S1": 1, "S2": 1},
            "bom": [{"station": "S1", "material": "X", "qty": 1},
                    {"station": "S2", "material": "Y", "qty": 2}],
        }},
        "materials": {key: {"unit_cost": cost, "supplier_options": offers}
                      for key, cost in {"X": 1, "Y": 2, "Z": 1}.items()},
        "suppliers": {"LOCAL": "Local Parts", "OVERSEAS": "Overseas Components"},
        "overtime": {},
        "expedite": {"lead_days": 2, "price_factor": 1.5},
        "costs": {"holding_rate_per_day": .001},
        "calendar": {},
    })


def order(id, qty, due, *, s1=0, s2=0, penalty=200):
    return dict(id=id, product="P", qty=qty, due=due, penalty_per_day=penalty, wip={"S1": s1, "S2": s2})


def briefing(day=1, *, last_day=8, orders=(), stock=None, pos=(), submitted=False):
    return dict(day=day, last_day=last_day, orders=orders, stock={"Y": 999} if stock is None else stock,
                purchase_orders=pos, clock={"plan_submitted_today": submitted})


def snapshot(day=1, *active, review=()):
    return dict(day=day, active=active, review=review)


def purchase(id, qty, promised, *, material="X", supplier="LOCAL", ordered=0):
    return dict(id=id, qty=qty, material=material, supplier=supplier, ordered_day=ordered, promised_arrival=promised)


def delay(id, start, end, days, eligible, *, notice=1):
    return dict(kind="supplier_delay", fact_id=id, start_day=start, end_day=end, delay_days=days,
                eligible_po_ids=eligible, supplier="LOCAL", sources=[{"notice_day": notice}])


def ecn(start, *, end=None, qty=1):
    return dict(kind="ecn_replacement", fact_id="E1", start_day=start, end_day=end, product="P",
                station="S1", old_material="X", material="Z", qty=qty)


def hold(day, qty, *, end=None):
    return dict(kind="quality_hold", fact_id="H1", material="X", start_day=day, end_day=end, qty=qty)


def supplier_row(supplier, material, promised, actual):
    return dict(supplier=supplier, material=material, promised_lead_days=promised, actual_lead_days=actual)


class MaterialPlannerTest(unittest.TestCase):
    def setUp(self):
        self.master = catalog()
        self.planner = MaterialPlanner(self.master, MaterialHistory([], []))

    def test_delayed_receipt_moves_shortage_and_triggers_expedite(self):
        current = briefing(orders=(order("O1", 20, 3), order("O2", 20, 8)),
                           pos=(purchase("PO1", 20, 3),))
        on_time = self.planner.recommend(current, snapshot())
        delayed = self.planner.recommend(current, snapshot(1, delay("D1", 3, 3, 5, ["PO1"])))
        self.assertEqual(on_time.before.by_material["X"].firm_shortage_day, 8)
        self.assertEqual(on_time.purchases, ())
        self.assertEqual(delayed.before.by_material["X"].firm_shortage_day, 3)
        eta = delayed.before.receipts[0]
        self.assertEqual((eta.promised_day, eta.announced_day, eta.estimated_day), (3, 8, 8))
        self.assertEqual(eta.delay_fact_ids, ("D1",))
        self.assertEqual(delayed.purchase_payload(), [
            dict(material="X", supplier="LOCAL", qty=20, expedite=True),
        ])
        self.assertEqual(delayed.after.by_material["X"].firm_shortage_day, None)
        self.assertEqual(delayed.decisions[0].receipt.estimated_day, 3)
        self.assertAlmostEqual(delayed.decisions[0].landed_cost, 36)
        self.assertAlmostEqual(delayed.decisions[0].expedite_premium, 12)

    def test_start_of_day_receipts_and_one_time_quality_hold(self):
        current = briefing(3, orders=(order("O1", 7, 3),), pos=(purchase("PO1", 10, 3),))
        projection = self.planner.project(current, snapshot(3, hold(3, 4, end=5)))
        rows = projection.by_material["X"].days
        self.assertEqual((rows[0].opening_stock, rows[0].receipts, rows[0].held), (0, 10, 4))
        self.assertEqual((rows[0].firm_demand, rows[0].firm_shortage), (7, 1))
        self.assertEqual([row.held for row in rows[1:]], [0] * (len(rows) - 1))
        self.assertEqual(rows[1].firm_shortage, 1)
        next_briefing = briefing(4, stock={"X": 7})
        self.assertEqual(self.planner.project(next_briefing, snapshot(4, hold(3, 4, end=5)))
                         .by_material["X"].days[0].closing_stock, 7)

    def test_effective_ecn_switches_material_and_then_updates_quantity(self):
        change = dict(kind="ecn_quantity_change", fact_id="E2", product="P", station="S1",
                      material="Z", qty=3, start_day=5, end_day=None)
        current = briefing(orders=(order("O1", 10, 3), order("O2", 10, 4), order("O3", 10, 5)),
                           stock={"X": 50})
        result = self.planner.project(current, snapshot(1, change, ecn(4, qty=2), review=[{"fact_id": "R1"}]))
        x = result.by_material["X"]
        self.assertEqual([row.firm_demand for row in x.days[2:5]], [10, 0, 0])
        self.assertEqual([row.firm_demand for row in result.by_material["Z"].days[2:5]], [0, 20, 30])
        self.assertEqual(x.obsolescence_cost, 40)
        self.assertEqual(result.review_fact_ids, ("R1",))

    def test_replacement_covers_forecast_and_leaves_firm_demand_separate(self):
        history = MaterialHistory([
            dict(order_day=-3, product="P", qty=8, requested_lead_days=2),
            dict(order_day=-1, product="P", qty=4, requested_lead_days=1),
        ], [])
        planner = MaterialPlanner(self.master, history)
        result = planner.project(briefing(orders=(order("O1", 3, 3),)), snapshot(1, ecn(4)))
        x, z = result.by_material["X"].days, result.by_material["Z"].days
        self.assertEqual(history.working_days, 3)
        self.assertEqual((x[2].firm_demand, x[2].forecast_demand), (3, 4 / 3))
        self.assertEqual((x[3].forecast_demand, z[3].forecast_demand), (0, 4))
        self.assertEqual(z[3].firm_demand, 0)

    def test_forecast_usage_does_not_create_firm_shortages(self):
        history = MaterialHistory([dict(order_day=0, product="P", qty=10, requested_lead_days=0)], [])
        planner = MaterialPlanner(self.master, history)
        result = planner.project(briefing(orders=(order("O1", 5, 3),), stock={"X": 5}), snapshot())
        x = result.by_material["X"]
        self.assertIsNone(x.firm_shortage_day)
        self.assertEqual(x.forecast_shortage_day, 2)
        self.assertEqual(x.days[2].forecast_shortage, 20)

    def test_station_wip_and_phase_four_runs_can_replace_due_date_buckets(self):
        current = briefing(orders=(order("O1", 100, 2, s1=90, s2=60),))
        result = self.planner.project(current, snapshot(), planned_runs=[StationRun(1, "O1", "S1", 7, 5)],
                                      scheduled_through=2)
        x, y = result.by_material["X"].days, result.by_material["Y"].days
        self.assertEqual([row.firm_demand for row in x[:3]], [7, 0, 5])
        self.assertEqual([row.firm_demand for row in y[:3]], [0, 0, 80])
        self.assertTrue(result.needs[0].planned)
        with self.assertRaises(ValueError):
            self.planner.project(current, snapshot(), planned_runs=[StationRun(1, "O1", "S1", 7, 8)])

    def test_draft_recompute_and_reservations_keep_one_purchase_per_slot(self):
        current = briefing(orders=(order("O1", 11, 3),))
        result = self.planner.recommend(current, snapshot())
        self.assertEqual(result.purchase_payload(), [
            dict(material="X", supplier="LOCAL", qty=15, expedite=True),
        ])
        self.assertEqual(self.planner.recommend(current, snapshot()), result)
        repeated = self.planner.recommend(current, snapshot(), draft_purchases=result.purchases * 2)
        self.assertEqual(repeated.purchases, result.purchases)
        self.assertEqual(repeated.decisions, ())
        self.assertEqual(repeated.before, result.after)
        with self.assertRaises(ValueError):
            self.planner.project(briefing(2), snapshot(2), draft_purchases=result.purchases)
        new_day = briefing(2, orders=current["orders"], pos=[purchase("PO1", 15, 3, ordered=1)])
        self.assertFalse(self.planner.recommend(new_day, snapshot(2)).purchases)

    def test_standard_service_when_lead_covers_urgent_date(self):
        result = self.planner.recommend(briefing(orders=(order("O1", 20, 5),)), snapshot())
        self.assertEqual(result.purchase_payload(), [
            dict(material="X", supplier="LOCAL", qty=20, expedite=False),
        ])
        self.assertEqual(result.decisions[0].receipt.estimated_day, 5)
        self.assertEqual(result.decisions[0].expedite_premium, 0)

    def test_obsolescence_discounts_excess_moq_and_blocks_post_ecn_receipts(self):
        current = briefing(orders=(order("O1", 1, 3, penalty=4),))
        without_ecn = self.planner.recommend(current, snapshot())
        with_ecn = self.planner.recommend(current, snapshot(1, ecn(5)))
        self.assertEqual(without_ecn.purchases[0].qty, 10)
        self.assertFalse(with_ecn.purchases)

    def test_supplier_reliability_buffers_but_does_not_double_count_announcements(self):
        history = MaterialHistory([], [
            supplier_row("LOCAL", "X", 4, 4 + added) for added in (0, 0, 2, 2, 4)
        ])
        planner = MaterialPlanner(self.master, history)
        current = briefing(3, pos=[purchase("PO1", 20, 5, ordered=1),
                                   purchase("PO2", 20, 4, ordered=2)])
        first = delay("D1", 5, 5, 3, ["PO1"])
        second = delay("D2", 8, 8, 1, ["PO1"], notice=2)
        dates = {po.id: po for po in planner.project(current, snapshot(3)).receipts}
        self.assertEqual((dates["PO1"].promised_day, dates["PO1"].estimated_day), (5, 7))
        self.assertEqual(dates["PO1"].reliability.on_time_rate, .4)
        self.assertEqual(dates["PO1"].reliability.basis, "material_and_lead")
        self.assertEqual(dates["PO2"].estimated_day, 4)
        revised = {po.id: po for po in planner.project(current, snapshot(3, second, first)).receipts}
        self.assertEqual((revised["PO1"].announced_day, revised["PO1"].estimated_day), (9, 9))
        self.assertEqual(revised["PO1"].delay_fact_ids, ("D1", "D2"))
        self.assertEqual(revised["PO2"].estimated_day, 4)

    def test_submitted_day_does_not_create_another_draft(self):
        result = self.planner.recommend(briefing(orders=(order("O1", 11, 3),), submitted=True), snapshot())
        self.assertEqual(result.purchases, ())
        self.assertEqual(result.before, result.after)


if __name__ == "__main__":
    unittest.main()
