"""Station sequencing and local replay for one rolling planning day."""

import math
from collections import defaultdict
from dataclasses import dataclass


class PlanValidationError(ValueError):
    """The proposed plan cannot pass execution checks."""


@dataclass(frozen=True)
class RunOutcome:
    order: str
    product: str
    station: str
    qty: int
    good: int
    setup: float
    minutes: float


def first_station_limit(qty):
    # Use the same floating-point multiplication and ceiling as the simulator.
    return math.ceil(qty * 1.15)


def _applies(fact, day):
    return fact["start_day"] <= day and (fact["end_day"] is None or day <= fact["end_day"])


class ProductionDay:
    """Known resources for today's run, including optional observations from its preview."""

    def __init__(self, master, material_planner, briefing, inbox, *, inventory=None, loss=None, yields=None,
                 cut_limits=None):
        self.master = master
        self.day = briefing["day"]
        self.orders = {order["id"]: order for order in briefing["orders"]}
        self.routes = {product: master.routing(product) for product in master.products}
        facts = inbox["active"]
        self.bom = defaultdict(dict)
        for product, lines in material_planner.effective_boms(self.day, self.day, facts)[self.day].items():
            for (station, material), qty in lines.items():
                self.bom[product, station][material] = qty

        self.loss = {}
        self.closed = set()
        self.uncertain_loss = set()
        for station, data in master.stations.items():
            nominal = data["capacity_min_per_day"]
            status = briefing["station_status"][station]
            notices = [fact for fact in facts if fact["kind"] == "station_failure" and fact["station"] == station
                       and _applies(fact, self.day)]
            estimates = [
                nominal * (1 - fact["capacity_fraction"]) if fact.get("capacity_fraction") is not None
                else fact["lost_hours"] * 60
                for fact in notices
                if fact.get("capacity_fraction") is not None
                or fact.get("lost_hours") is not None and fact["start_day"] == fact["end_day"]
            ]
            if loss is not None:
                # A zero-capacity preview only establishes a lower bound on lost minutes.
                observed = loss[station]
                self.loss[station] = nominal if observed is None else observed
                if observed is None:
                    self.closed.add(station)
            elif status == "DOWN":
                self.loss[station] = max([nominal, *estimates])
                self.closed.add(station)
            elif estimates:
                self.loss[station] = max(estimates)
            else:
                self.loss[station] = nominal / 2 if status == "DEGRADED" else 0
                if status == "DEGRADED":
                    self.uncertain_loss.add(station)

        self.scrap = {
            (station, product): max([
                .01 if station == "S5" else .005,
                *(fact["scrap_fraction"] for fact in facts
                  if fact["kind"] == "yield_drop" and fact["station"] == station and _applies(fact, self.day)
                  and (fact["all_products"] or fact["product"] == product)),
            ])
            for product, route in self.routes.items() for station in route
        }
        self.yields = yields or {}
        self.cut_limits = cut_limits or {}
        self.last_product = briefing["last_product_on_station"]
        self.stock = dict(briefing["stock"])
        receipts = material_planner.estimate_receipts(self.day, briefing["purchase_orders"], facts, inventory)
        self.arrived = frozenset(receipt.id for receipt in receipts if receipt.estimated_day == self.day)
        for receipt in receipts:
            if receipt.id in self.arrived:
                self.stock[receipt.material] = self.stock.get(receipt.material, 0) + receipt.qty
        requested_holds = defaultdict(float)
        if inventory is not None:
            requested_holds.update(inventory.held_by_material)
        else:
            for fact in facts:
                if fact["kind"] == "quality_hold" and fact["start_day"] == self.day:
                    requested_holds[fact["material"]] += fact["qty"]
        self.holds = {}
        for material, qty in requested_holds.items():
            held = min(qty, self.stock.get(material, 0))
            if held:
                self.holds[material] = held
                self.stock[material] -= held

    def capacity(self, station, overtime=0):
        return max(0, self.master.stations[station]["capacity_min_per_day"] + overtime - self.loss[station])

    def good(self, product, station, qty):
        if not qty:
            return 0
        rate, samples = self.yields.get((station, product), (self.scrap[station, product], {}))
        if qty in samples:
            return samples[qty]
        predicted = int(round(qty * (1 - rate)))
        floor = max((good for tested, good in samples.items() if tested < qty), default=0)
        ceiling = min((good for tested, good in samples.items() if tested > qty), default=qty)
        return min(ceiling, max(predicted, floor))

    def _target_input(self, product, station, need, upper):
        if need <= 0 or upper == 0 or self.good(product, station, upper) == 0:
            return 0
        low = 1
        while low < upper:
            mid = (low + upper) // 2
            if self.good(product, station, mid) >= need:
                upper = mid
            else:
                low = mid + 1
        return low

    def _targets(self, order):
        product = order["product"]
        route = list(self.routes[product])
        wip = order["wip"]
        upper = max(wip[route[0]], first_station_limit(order["qty"]))
        target = order["qty"]
        gross_targets = {}
        for station in reversed(route):
            gross = self._target_input(product, station, target - wip[station], upper)
            gross_targets[station] = gross
            target = wip[station] + gross
        return gross_targets

    def _priority(self, order, station, state):
        product = order["product"]
        route = list(self.routes[product])
        index = route.index(station)
        due = order["due"]
        remaining = max(1, order["qty"] - state.wip[order["id"]][route[-1]])
        setup = state.setup(station, product)
        feeds = False
        if index + 1 < len(route):
            downstream = route[index + 1]
            wip = state.wip[order["id"]]
            feeds = (wip[station] - wip[downstream] < remaining and self.capacity(downstream) > 0
                     and all(state.stock.get(material, 0) >= qty
                             for material, qty in self.bom[product, downstream].items()))
        stage_credit = .9 if index == len(route) - 1 else .45 if feeds else 0
        continuity = .25 if not setup else 0
        pressure = order["penalty_per_day"] / remaining + stage_credit + continuity
        # Group orders due today or already late so rush and penalty can break that tie.
        return (max(0, due - self.day), not order["rush"], -pressure, setup, order["id"])

    def schedule(self, *, allow_overtime=True):
        """Compare regular and targeted overtime schedules on late exposure and progress."""
        overtime_targets = sorted(
            (order for order in self.orders.values()
             if order["due"] <= self.day + (3 if order["rush"] else 1)),
            key=lambda order: (max(0, order["due"] - self.day), not order["rush"],
                               -order["penalty_per_day"], order["id"]),
        )[:8]
        targets = {order["id"]: self._targets(order) for order in self.orders.values()}
        regular = self._schedule(frozenset(), targets)
        if not allow_overtime:
            return regular
        best = regular
        score = self._score(regular)
        eligible = [frozenset({order["id"]}) for order in overtime_targets]
        if len(eligible) > 1:
            eligible.append(frozenset(order["id"] for order in overtime_targets))
        for orders in eligible:
            trial = self._schedule(orders, targets)
            trial_score = self._score(trial)
            if trial_score < score - 1e-7:
                best, score = trial, trial_score
        return best

    def _schedule(self, eligible, targets):
        state = _Execution(self)
        maximum = self.master.overtime["max_min_per_station_per_day"]
        for station in self.master.station_order:
            pending = [order for order in self.orders.values() if targets[order["id"]].get(station, 0)]
            while pending:
                order = min(pending, key=lambda item: self._priority(item, station, state))
                pending.remove(order)
                key, product = order["id"], order["product"]
                bought = state.overtime.get(station, 0)
                budget = maximum if key in eligible and station not in self.closed else bought
                qty = min(targets[key][station], state.limit(key, station, budget),
                          self.cut_limits.get((key, station), math.inf))
                if not self.good(product, station, qty):
                    continue
                if state.limit(key, station, bought) < qty:
                    # The integer threshold must pass the simulator's floating-point floor division.
                    needed = next(extra for extra in range(bought + 1, budget + 1)
                                  if state.limit(key, station, extra) >= qty)
                    state.overtime[station] = needed
                state.run(key, station, qty)
        return state

    def _score(self, state):
        score = sum(state.overtime.values()) * self.master.overtime["cost_per_min"]
        for order in self.orders.values():
            route = list(self.routes[order["product"]])
            after = state.wip[order["id"]]
            remaining = max(0, order["qty"] - after[route[-1]])
            penalty = order["penalty_per_day"]
            slack = order["due"] - self.day
            if slack <= 0 and remaining:
                score += penalty
            if slack <= 3:
                weighted = sum(
                    min(order["qty"], after[station]) * (2 if station == route[-1] else 1)
                    for station in route
                )
                progress = weighted / (max(1, order["qty"]) * (len(route) + 1))
                score -= progress * penalty * (.6 if order["rush"] else .4) / max(1, slack + 1)
        return score

    def validate(self, plan):
        """Reject invalid structure or any cutback predicted by a full local replay."""
        if (not isinstance(plan, dict) or set(plan) != {"day", "runs", "overtime", "purchases"}
                or type(plan["day"]) is not int or plan["day"] != self.day
                or not isinstance(plan["runs"], list) or not isinstance(plan["purchases"], list)
                or not isinstance(plan["overtime"], dict)):
            raise PlanValidationError("Plan fields or planning day are invalid.")
        state = _Execution(self)
        for station, minutes in plan["overtime"].items():
            if (station not in self.master.stations or type(minutes) is not int
                    or not 0 <= minutes <= self.master.overtime["max_min_per_station_per_day"]
                    or minutes and station in self.closed):
                raise PlanValidationError(f"Overtime is invalid for {station}.")
        state.overtime.update(plan["overtime"])
        slots = set()
        for row in plan["purchases"]:
            if (not isinstance(row, dict) or set(row) != {"material", "supplier", "qty", "expedite"}
                    or not isinstance(row["material"], str) or not isinstance(row["supplier"], str)
                    or row["material"] not in self.master.materials or type(row["expedite"]) is not bool
                    or type(row["qty"]) is not int or row["qty"] <= 0):
                raise PlanValidationError("A purchase has invalid fields.")
            slot = row["material"], row["supplier"], row["expedite"]
            option = next((item for item in self.master.supplier_options(row["material"])
                           if item["supplier"] == row["supplier"]), None)
            if (option is None or row["qty"] < option["moq"] or row["qty"] % option["order_multiple"]
                    or slot in slots):
                raise PlanValidationError(f"Supplier, lot size or duplicate purchase is invalid for {row['material']}.")
            slots.add(slot)
        for run in plan["runs"]:
            if (not isinstance(run, dict) or set(run) != {"order", "station", "qty"}
                    or not isinstance(run["order"], str) or not isinstance(run["station"], str)
                    or run["order"] not in self.orders or type(run["qty"]) is not int or run["qty"] <= 0):
                raise PlanValidationError("A production run has invalid fields.")
            if run["station"] not in self.routes[self.orders[run["order"]]["product"]]:
                raise PlanValidationError(f"{run['station']} is outside the route for {run['order']}.")
        positions = {station: i for i, station in enumerate(self.master.station_order)}
        for run in sorted(plan["runs"], key=lambda row: positions[row["station"]]):
            order, station, qty = run["order"], run["station"], run["qty"]
            limit = state.limit(order, station, state.overtime.get(station, 0))
            if qty > limit:
                raise PlanValidationError(f"{order} at {station} requests {qty}; local availability allows {limit}.")
            state.run(order, station, qty)
        return state

    def replay_capped(self, plan, quantities):
        """Preserve sequence after cutbacks and replay the downstream WIP consequences."""
        state = _Execution(self)
        state.overtime.update({station: minutes for station, minutes in plan["overtime"].items()
                               if station not in self.closed})
        for run, accepted in zip(plan["runs"], quantities):
            order, station = run["order"], run["station"]
            qty = min(accepted, state.limit(order, station, state.overtime.get(station, 0)))
            product = self.orders[order]["product"]
            if self.good(product, station, qty):
                state.run(order, station, qty)
        original = state.overtime.copy()
        state.overtime = {
            station: min(minutes, math.ceil(state.used[station] + self.loss[station]
                                            - self.master.stations[station]["capacity_min_per_day"]))
            for station, minutes in original.items() if state.used[station] > self.capacity(station)
        }
        try:
            return self.validate(state.payload([]))
        except PlanValidationError:
            state.overtime = {station: minutes for station, minutes in original.items()
                              if state.used[station] > self.capacity(station)}
            return self.validate(state.payload([]))


class _Execution:
    def __init__(self, shift):
        self.shift = shift
        self.wip = {key: order["wip"].copy() for key, order in shift.orders.items()}
        self.stock = shift.stock.copy()
        self.last = dict(shift.last_product)
        self.used = defaultdict(float)
        self.overtime = {}
        self.outcomes = []

    def setup(self, station, product):
        return 0 if self.last.get(station) == product else self.shift.master.stations[station]["setup_min"]

    def limit(self, order_id, station, overtime):
        order = self.shift.orders[order_id]
        product = order["product"]
        route = list(self.shift.routes[product])
        index = route.index(station)
        wip = self.wip[order_id]
        upstream = first_station_limit(order["qty"]) if index == 0 else wip[route[index - 1]]
        minutes = self.shift.capacity(station, overtime) - self.used[station] - self.setup(station, product)
        cycle = self.shift.routes[product][station]
        capacity = int(minutes // cycle) if minutes > 0 else 0
        material = min((int(self.stock.get(key, 0) // qty) for key, qty in self.shift.bom[product, station].items()),
                       default=10 ** 9)
        return max(0, min(upstream - wip[station], capacity, material))

    def run(self, order_id, station, qty):
        product = self.shift.orders[order_id]["product"]
        setup = self.setup(station, product)
        minutes = setup + qty * self.shift.routes[product][station]
        good = self.shift.good(product, station, qty)
        self.used[station] += minutes
        self.last[station] = product
        self.wip[order_id][station] += good
        for material, per_unit in self.shift.bom[product, station].items():
            self.stock[material] -= qty * per_unit
        self.outcomes.append(RunOutcome(order_id, product, station, qty, good, setup, minutes))

    def payload(self, purchases):
        return {
            "day": self.shift.day,
            "runs": [dict(order=run.order, station=run.station, qty=run.qty) for run in self.outcomes],
            "overtime": dict(self.overtime),
            "purchases": purchases,
        }
