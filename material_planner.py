"""Rolling inventory projection and purchase drafts based on live planner data."""

import math
from collections import defaultdict
from dataclasses import dataclass, replace

from material_history import MaterialHistory, Reliability


EPSILON = 1e-8
EXPEDITED_SERVICE = Reliability(0, None, 0, "expedited")


@dataclass(frozen=True)
class StationRun:
    day: int
    order: str
    station: str
    qty: int
    good_qty: int | None = None


@dataclass(frozen=True)
class DraftPurchase:
    day: int
    material: str
    supplier: str
    qty: int
    expedite: bool = False

    @property
    def slot(self):
        return self.material, self.supplier, self.expedite

    def payload(self):
        return dict(material=self.material, supplier=self.supplier, qty=self.qty, expedite=self.expedite)


@dataclass(frozen=True)
class Receipt:
    id: str
    material: str
    supplier: str
    qty: int
    promised_day: int
    announced_day: int
    estimated_day: int
    reliability: Reliability
    delay_fact_ids: tuple[str, ...] = ()
    draft: bool = False
    overdue: bool = False


@dataclass(frozen=True)
class ConfirmedInventory:
    """Today's start-of-shift inventory events observed in the candidate dry run."""

    arrived_po_ids: frozenset[str]
    held_by_material: dict[str, float]


@dataclass(frozen=True)
class MaterialNeed:
    day: int
    product: str
    station: str
    material: str
    qty: float
    order: str | None
    due_day: int
    penalty_per_unit_day: float = 0.0
    planned: bool = False


@dataclass(frozen=True)
class InventoryDay:
    day: int
    opening_stock: float
    receipts: float
    hold_requested: float
    held: float
    firm_demand: float
    forecast_demand: float
    firm_shortage: float
    forecast_shortage: float
    firm_closing_stock: float
    closing_stock: float

    @property
    def available_before_demand(self):
        return self.opening_stock + self.receipts - self.held


@dataclass(frozen=True)
class MaterialProjection:
    days: tuple[InventoryDay, ...]
    firm_shortage_day: int | None
    forecast_shortage_day: int | None
    firm_exposure: float
    forecast_exposure: float
    holding_cost: float
    obsolescence_cost: float

    @property
    def risk_cost(self):
        return self.firm_exposure + self.forecast_exposure + self.holding_cost + self.obsolescence_cost


@dataclass(frozen=True)
class InventoryProjection:
    day: int
    through_day: int
    by_material: dict[str, MaterialProjection]
    receipts: tuple[Receipt, ...]
    needs: tuple[MaterialNeed, ...]
    review_fact_ids: tuple[str, ...]


@dataclass(frozen=True)
class PurchaseDecision:
    purchase: DraftPurchase
    receipt: Receipt
    landed_cost: float
    expedite_premium: float
    firm_exposure_avoided: float
    forecast_exposure_avoided: float
    extra_holding: float
    extra_obsolescence: float
    net_savings: float


@dataclass(frozen=True)
class PurchaseDraft:
    before: InventoryProjection
    after: InventoryProjection
    purchases: tuple[DraftPurchase, ...]
    decisions: tuple[PurchaseDecision, ...]

    def purchase_payload(self):
        """Return the complete purchase list for the current draft."""
        return [purchase.payload() for purchase in self.purchases]


@dataclass(frozen=True)
class _MaterialInputs:
    day: int
    end: int
    stock: float
    unit_cost: float
    holding_rate: float
    forecast_rate: float
    last_use_day: int
    firm: dict
    forecast: dict
    holds: dict

    def simulate(self, receipts):
        arriving = defaultdict(float)
        for receipt in receipts:
            arriving[receipt.estimated_day] += receipt.qty
        days = []
        queue = []
        stock = firm_stock = self.stock
        combined_backlog = firm_cost = forecast_cost = holding_cost = 0.0
        firm_shortage_day = forecast_shortage_day = None
        for day in range(self.day, self.end + 1):
            opening = stock
            incoming = arriving.get(day, 0)
            hold = self.holds.get(day, 0)
            held = min(stock + incoming, hold)
            stock += incoming - held
            firm_stock = max(0.0, firm_stock + incoming - hold)

            new_firm = self.firm.get(day, ())
            firm_demand = sum(need.qty for need in new_firm)
            queue.extend((need, need.qty) for need in new_firm)
            queue.sort(key=lambda item: (item[0].due_day, -item[0].penalty_per_unit_day, item[0].order))
            unmet = []
            for need, remaining in queue:
                used = min(firm_stock, remaining)
                firm_stock -= used
                if remaining - used > EPSILON:
                    unmet.append((need, remaining - used))
            queue = unmet
            firm_shortage = sum(qty for _, qty in queue)
            # A pre-due material gap disrupts production but has lower exposure than a late order.
            firm_cost += sum(qty * need.penalty_per_unit_day * (1.0 if day >= need.due_day else .35)
                             for need, qty in queue)

            forecast_demand = self.forecast.get(day, 0)
            balance = stock - combined_backlog - firm_demand - forecast_demand
            stock = max(0.0, balance)
            combined_backlog = max(0.0, -balance)
            forecast_shortage = max(0.0, combined_backlog - firm_shortage)
            if firm_shortage > EPSILON and firm_shortage_day is None:
                firm_shortage_day = day
            if forecast_shortage > EPSILON and forecast_shortage_day is None:
                forecast_shortage_day = day
            forecast_cost += forecast_shortage * self.unit_cost * self.forecast_rate
            holding_cost += stock * self.unit_cost * self.holding_rate
            days.append(InventoryDay(day, opening, incoming, hold, held, firm_demand,
                                     forecast_demand, firm_shortage, forecast_shortage, firm_stock, stock))
        obsolete_cost = stock * self.unit_cost if days and self.last_use_day < self.end else 0.0
        return MaterialProjection(tuple(days), firm_shortage_day, forecast_shortage_day, firm_cost,
                                  forecast_cost, holding_cost, obsolete_cost)


class MaterialPlanner:
    def __init__(self, master, history=None, *, horizon=21, forecast_shortage_rate=.10, acquisition_weight=1.0):
        if (type(horizon) is not int or horizon < 1 or not 0 <= forecast_shortage_rate <= 1
                or not 0 <= acquisition_weight <= 1):
            raise ValueError("invalid horizon, forecast shortage rate or acquisition weight")
        self.master = master
        self.history = history if history is not None else MaterialHistory.load()
        self.horizon = horizon
        self.forecast_shortage_rate = forecast_shortage_rate
        self.acquisition_weight = acquisition_weight

    def project(self, briefing, inbox, *, planned_runs=(), scheduled_through=None, draft_purchases=(),
                confirmed_today=None):
        """Project dated firm and forecast needs with any same-day purchase reservations."""
        projection, _, _, _ = self._prepare(
            briefing, inbox, planned_runs, scheduled_through, draft_purchases, confirmed_today
        )
        return projection

    def recommend(self, briefing, inbox, *, planned_runs=(), scheduled_through=None, draft_purchases=(),
                  confirmed_today=None, advisory=False):
        """Return the before/after projections and a complete, unsubmitted purchase draft."""
        before, inputs, receipts_by_material, purchases = self._prepare(
            briefing, inbox, planned_runs, scheduled_through, draft_purchases, confirmed_today
        )
        if briefing.get("clock", {}).get("plan_submitted_today") and not advisory:
            return PurchaseDraft(before, before, self._sort_purchases(purchases), ())
        after = dict(before.by_material)
        receipts = list(before.receipts)
        decisions = []
        for material, model in inputs.items():
            current = before.by_material[material]
            if current.firm_shortage_day is None and current.forecast_shortage_day is None:
                continue
            options = [
                (option, expedite)
                for option in self.master.supplier_options(material) for expedite in (False, True)
                if (material, option["supplier"], expedite) not in purchases
            ]
            incoming = receipts_by_material[material]
            while options:
                best = self._choose_purchase(model, material, incoming, current, options)
                if best is None:
                    break
                decision, current = best
                purchase = decision.purchase
                purchases[purchase.slot] = purchase
                incoming = [*incoming, decision.receipt]
                receipts.append(decision.receipt)
                decisions.append(decision)
                options = [(option, expedite) for option, expedite in options
                           if (option["supplier"], expedite) != (purchase.supplier, purchase.expedite)]
            after[material] = current
        updated = replace(before, by_material=after, receipts=self._sort_receipts(receipts))
        return PurchaseDraft(before, updated, self._sort_purchases(purchases), tuple(decisions))

    def _prepare(self, briefing, inbox, planned_runs, scheduled_through, draft_purchases, confirmed_today):
        day = briefing["day"]
        if inbox["day"] != day:
            raise ValueError("the inbox snapshot must match the briefing day")
        end = min(day + self.horizon - 1, briefing["last_day"])
        if scheduled_through is not None and (type(scheduled_through) is not int or not day <= scheduled_through <= end):
            raise ValueError("scheduled_through must be inside the projection window")
        facts = inbox["active"]
        boms = self.effective_boms(day, end, facts)
        needs = self._needs(briefing, day, end, boms, planned_runs, scheduled_through)
        purchases = self._reserve(day, draft_purchases)
        receipts = self.estimate_receipts(day, briefing["purchase_orders"], facts, confirmed_today)
        receipts.extend(self._draft_receipt(purchase) for purchase in purchases.values())
        receipt_groups = {material: [] for material in self.master.materials}
        for receipt in receipts:
            receipt_groups[receipt.material].append(receipt)

        firm = defaultdict(lambda: defaultdict(list))
        forecast = defaultdict(lambda: defaultdict(float))
        holds = defaultdict(lambda: defaultdict(float))
        for need in needs:
            if need.order is None:
                forecast[need.material][need.day] += need.qty
            else:
                firm[need.material][need.day].append(need)
        for fact in facts:
            if (fact["kind"] == "quality_hold" and day <= fact["start_day"] <= end
                    and (confirmed_today is None or fact["start_day"] != day)):
                holds[fact["material"]][fact["start_day"]] += fact["qty"]
        if confirmed_today is not None:
            for material, qty in confirmed_today.held_by_material.items():
                holds[material][day] = qty

        last_use = {}
        for workday, dated in boms.items():
            for bom in dated.values():
                for _, material in bom:
                    last_use[material] = workday
        inputs = {
            material: _MaterialInputs(
                day, end, briefing["stock"].get(material, 0), data["unit_cost"],
                self.master.costs["holding_rate_per_day"], self.forecast_shortage_rate,
                last_use.get(material, day - 1), firm[material], forecast[material], holds[material],
            )
            for material, data in self.master.materials.items()
        }
        projection = InventoryProjection(
            day, end, {material: model.simulate(receipt_groups[material]) for material, model in inputs.items()},
            self._sort_receipts(receipts), tuple(needs),
            tuple(fact["fact_id"] for fact in inbox["review"]),
        )
        return projection, inputs, receipt_groups, purchases

    def effective_boms(self, day, end, facts):
        """Return dated product BOMs indexed by consuming station and material."""
        base = {}
        for product in self.master.products:
            lines = defaultdict(float)
            for line in self.master.bom(product):
                lines[line["station"], line["material"]] += line["qty"]
            base[product] = dict(lines)
        changes = sorted(
            (fact for fact in facts if fact["kind"] in {"ecn_replacement", "ecn_quantity_change"}),
            key=lambda fact: fact["start_day"],
        )
        by_day = {}
        for workday in range(day, end + 1):
            boms = {product: lines.copy() for product, lines in base.items()}
            for fact in changes:
                if fact["start_day"] <= workday and (fact["end_day"] is None or workday <= fact["end_day"]):
                    lines = boms[fact["product"]]
                    if fact["kind"] == "ecn_replacement":
                        lines.pop((fact["station"], fact["old_material"]), None)
                    lines[fact["station"], fact["material"]] = fact["qty"]
            by_day[workday] = boms
        return by_day

    def _needs(self, briefing, day, end, boms, planned_runs, scheduled_through):
        needs = []
        orders = {order["id"]: order for order in briefing["orders"]}
        covered = defaultdict(int)

        def consume(workday, product, station, qty, due, *, order=None, planned=False):
            for (using_station, material), per_unit in boms[workday][product].items():
                if using_station == station:
                    penalty = (order["penalty_per_day"] / (max(1, order["qty"]) * per_unit)) if order else 0
                    needs.append(MaterialNeed(workday, product, station, material, qty * per_unit,
                                              order["id"] if order else None, due, penalty, planned))

        for run in planned_runs:
            order = orders.get(run.order)
            good = run.qty if run.good_qty is None else run.good_qty
            if (order is None or run.station not in self.master.routing(order["product"])
                    or type(run.day) is not int or not day <= run.day <= end
                    or type(run.qty) is not int or run.qty <= 0 or type(good) is not int or not 0 <= good <= run.qty):
                raise ValueError("invalid planned station run")
            consume(run.day, order["product"], run.station, run.qty, order["due"], order=order, planned=True)
            covered[run.order, run.station] += good

        earliest = day if scheduled_through is None else scheduled_through + 1
        for order in orders.values():
            product = order["product"]
            for station, minutes in self.master.routing(product).items():
                left = max(0, order["qty"] - order["wip"][station] - covered[order["id"], station])
                daily = max(1, math.floor(self.master.stations[station]["capacity_min_per_day"] / minutes))
                start = max(earliest, order["due"] - math.ceil(left / daily) + 1)
                for workday in range(start, end + 1):
                    if not left:
                        break
                    qty = min(daily, left)
                    consume(workday, product, station, qty, order["due"], order=order)
                    left -= qty

        for product in self.master.products:
            first_by_lead = sorted((lead, units) for (sku, lead), units in self.history.units_per_day.items()
                                   if sku == product and day + 1 + lead <= end)
            demand = cursor = 0
            for workday in range(day + 1, end + 1):
                while cursor < len(first_by_lead) and day + 1 + first_by_lead[cursor][0] <= workday:
                    demand += first_by_lead[cursor][1]
                    cursor += 1
                if demand > EPSILON:
                    for station in self.master.routing(product):
                        consume(workday, product, station, demand, workday)
        return sorted(needs, key=lambda need: (need.day, need.material, need.order or "", need.station, need.product))

    def estimate_receipts(self, day, pos, facts, confirmed_today=None):
        delays = sorted(
            (fact for fact in facts if fact["kind"] == "supplier_delay"),
            key=lambda fact: (fact["sources"][0]["notice_day"], fact["fact_id"]),
        )
        receipts = []
        for po in pos:
            promised = po["promised_arrival"]
            announced = promised
            applied = []
            for fact in delays:
                if (po["id"] in fact["eligible_po_ids"] and po["supplier"] == fact["supplier"]
                        and fact["start_day"] <= announced
                        and (fact["end_day"] is None or announced <= fact["end_day"])):
                    announced += math.ceil(fact["delay_days"])
                    applied.append(fact["fact_id"])
            supplier, material = po["supplier"], po["material"]
            lead = promised - po["ordered_day"]
            regular_leads = {option["lead_days"] for option in self.master.supplier_options(material)
                             if option["supplier"] == supplier}
            expedited = po["ordered_day"] > 0 and lead == self.master.expedite["lead_days"] and lead not in regular_leads
            reliability = EXPEDITED_SERVICE if expedited else self.history.reliability(supplier, material, lead)
            estimated = max(announced, promised + reliability.buffer_days)
            overdue = estimated < day
            if confirmed_today is not None:
                if po["id"] in confirmed_today.arrived_po_ids:
                    estimated, overdue = day, False
                elif estimated <= day:
                    estimated, overdue = day + 1, False
            receipts.append(Receipt(po["id"], material, supplier, po["qty"], promised, announced,
                                    day + 1 if overdue else estimated, reliability, tuple(applied), overdue=overdue))
        return receipts

    def _reserve(self, day, draft_purchases):
        reserved = {}
        for purchase in draft_purchases:
            if purchase.day != day:
                raise ValueError("purchase reservations must be for the current unsubmitted draft day")
            option = self._option(purchase.material, purchase.supplier)
            if (type(purchase.expedite) is not bool or type(purchase.qty) is not int
                    or purchase.qty < option["moq"] or purchase.qty % option["order_multiple"]):
                raise ValueError("draft quantity or expedite flag violates supplier constraints")
            if purchase.slot in reserved and reserved[purchase.slot] != purchase:
                raise ValueError("different quantities for the same purchase draft slot")
            reserved[purchase.slot] = purchase
        return reserved

    def _option(self, material, supplier):
        options = self.master.supplier_options(material) if material in self.master.materials else ()
        for option in options:
            if option["supplier"] == supplier:
                return option
        raise ValueError("supplier does not offer the draft material")

    def _draft_receipt(self, purchase, option=None):
        option = option if option is not None else self._option(purchase.material, purchase.supplier)
        lead = self.master.expedite["lead_days"] if purchase.expedite else option["lead_days"]
        reliability = EXPEDITED_SERVICE if purchase.expedite else self.history.reliability(
            purchase.supplier, purchase.material, lead
        )
        promised = purchase.day + lead
        service = "expedite" if purchase.expedite else "standard"
        key = f"draft:{purchase.day}:{purchase.material}:{purchase.supplier}:{service}"
        return Receipt(key, purchase.material, purchase.supplier, purchase.qty, promised, promised,
                       promised + reliability.buffer_days, reliability, draft=True)

    @staticmethod
    def _sort_receipts(receipts):
        return tuple(sorted(receipts, key=lambda receipt: (receipt.estimated_day, receipt.material, receipt.id)))

    @staticmethod
    def _sort_purchases(purchases):
        return tuple(purchases[key] for key in sorted(purchases))

    def _choose_purchase(self, model, material, receipts, current, options):
        best = None
        for option, expedited in options:
            supplier = option["supplier"]
            seed = DraftPurchase(model.day, material, supplier, option["moq"], expedited)
            eta = self._draft_receipt(seed, option)
            if eta.estimated_day > model.last_use_day:
                continue
            deficits = set()
            extra_hold = 0.0
            for row in current.days:
                if row.day < eta.estimated_day:
                    continue
                extra_hold += row.hold_requested - row.held
                combined = row.firm_shortage + row.forecast_shortage
                if combined > EPSILON:
                    deficits.update((combined, combined + extra_hold))
                if row.firm_shortage > EPSILON:
                    deficits.update((row.firm_shortage, row.firm_shortage + extra_hold))
            if not deficits:
                continue
            multiple = option["order_multiple"]
            # Test the minimum lot and each lot size implied by a dated shortage.
            lots = {math.ceil(max(qty - EPSILON, option["moq"]) / multiple) * multiple for qty in deficits | {0}}
            regular_unit_price = model.unit_cost * option["price_factor"]
            factor = self.master.expedite["price_factor"] if expedited else 1
            for qty in sorted(lots):
                receipt = replace(eta, qty=qty)
                projected = model.simulate((*receipts, receipt))
                acquisition = qty * regular_unit_price
                landed = acquisition * factor
                premium = acquisition * (factor - 1)
                model_cost = acquisition * self.acquisition_weight + premium
                savings = current.risk_cost - projected.risk_cost - model_cost
                if savings <= EPSILON or best is not None and savings <= best[0].net_savings + EPSILON:
                    continue
                # Defer if the same quantity ordered one working day later costs no more.
                tomorrow = replace(receipt, estimated_day=receipt.estimated_day + 1)
                if tomorrow.estimated_day <= model.last_use_day:
                    deferred = model.simulate((*receipts, tomorrow))
                    if deferred.risk_cost <= projected.risk_cost + EPSILON:
                        continue
                decision = PurchaseDecision(
                    replace(seed, qty=qty), receipt, landed, premium,
                    current.firm_exposure - projected.firm_exposure,
                    current.forecast_exposure - projected.forecast_exposure,
                    projected.holding_cost - current.holding_cost,
                    projected.obsolescence_cost - current.obsolescence_cost, savings,
                )
                best = decision, projected
        return best
