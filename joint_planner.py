"""Build, explain, and verify a daily production and purchasing candidate."""

import json
import math
from collections import defaultdict
from dataclasses import dataclass

from material_planner import ConfirmedInventory, MaterialPlanner, PurchaseDraft, StationRun
from production_scheduler import PlanValidationError, ProductionDay


class ApprovalRequired(PlanValidationError):
    """The candidate has spending or uncertainty flags for a human decision."""


@dataclass(frozen=True)
class ApprovalThresholds:
    overtime_rm: float = 180
    expedite_premium_rm: float = 500
    purchases_rm: float = 10_000


@dataclass(frozen=True)
class PlanExplanation:
    runs: tuple[str, ...]
    purchases: tuple[str, ...]
    late_risks: tuple[str, ...]
    changes: tuple[str, ...]
    approvals: tuple[str, ...]


@dataclass(frozen=True)
class LateRisk:
    order: str
    severity: str
    remaining: int
    reasons: tuple[str, ...]
    summary: str


@dataclass(frozen=True)
class ValidatedCandidate:
    _plan_json: str
    _preview_json: str
    _briefing_json: str
    _facts_json: str
    explanation: PlanExplanation
    material_draft: PurchaseDraft
    advisory: bool = False
    job_risks: tuple[LateRisk, ...] = ()

    @property
    def plan(self):
        return json.loads(self._plan_json)

    @property
    def dry_run(self):
        return json.loads(self._preview_json)


@dataclass(frozen=True)
class _ObservedRun:
    gross: int
    good: int
    limited_by: str | None


@dataclass(frozen=True)
class _Observation:
    inventory: ConfirmedInventory
    loss: dict[str, float | None]
    runs: tuple[_ObservedRun, ...]


def _canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _briefing_key(briefing):
    stable = briefing.copy()
    stable["clock"] = {key: value for key, value in briefing.get("clock", {}).items()
                       if key != "seconds_left_in_day"}
    return _canonical(stable)


def _number(value):
    return type(value) in (int, float) and math.isfinite(value) and value >= 0


class JointPlanner:
    def __init__(self, client, *, master=None, material_planner=None, approvals=None):
        self.client = client
        self.master = client.master() if master is None else master
        # Base acquisition is absent from the simulator's score. Preserve a price preference
        # between offers while charging the full expedite premium and projected holding cost.
        self.material_planner = (MaterialPlanner(self.master, acquisition_weight=.02, forecast_shortage_rate=.025)
                                 if material_planner is None else material_planner)
        self.approvals = ApprovalThresholds() if approvals is None else approvals

    def prepare_current(self, inbox_harness, *, previous=None):
        """Read a live briefing, reconcile its inbox, and build a verified candidate."""
        briefing = self.client.briefing()
        return self.prepare(briefing, inbox_harness.ingest(briefing), previous=previous)

    def validate_plan(self, plan, briefing, inbox):
        """Validate a proposed payload against the known resources before sending it."""
        self._check_day(briefing, inbox)
        return self._shift(briefing, inbox).validate(plan)

    def prepare(self, briefing, inbox, *, previous=None, advisory=False, conservative=False):
        self._check_day(briefing, inbox, allow_submitted=advisory)
        shift = self._shift(briefing, inbox)
        inventory = None
        adjustments = (["The fallback uses regular hours and leaves purchase decisions for review."]
                       if conservative else [])
        material_cut = False
        for attempt in range(3):
            if attempt < 2:
                schedule = shift.schedule(allow_overtime=not conservative)
            else:
                schedule = shift.replay_capped(plan, (run.gross for run in observation.runs))
            inputs = dict(scheduled_through=shift.day, confirmed_today=inventory, planned_runs=[
                StationRun(shift.day, run.order, run.station, run.qty, run.good) for run in schedule.outcomes
            ])
            if conservative:
                projected = self.material_planner.project(briefing, inbox, **inputs)
                draft = PurchaseDraft(projected, projected, (), ())
            else:
                draft = self.material_planner.recommend(briefing, inbox, advisory=advisory, **inputs)
            plan = schedule.payload(draft.purchase_payload())
            local = shift.validate(plan)
            response = self.client.dry_run(plan)
            observation = self._inspect(plan, briefing, response)
            material_cut |= any(run.limited_by == "material" for run in observation.runs)
            differences = self._adjustments(plan, shift, local, observation)
            if not differences:
                risks = tuple(self._late_risks(shift, local, draft))
                explanation = self._explain(plan, inbox, shift, local, draft, risks, adjustments, previous, material_cut)
                return ValidatedCandidate(_canonical(plan), _canonical(response), _briefing_key(briefing),
                                          _canonical(inbox), explanation, draft, advisory, risks)
            adjustments.extend(differences)
            inventory = observation.inventory
            shift = self._observed_shift(briefing, inbox, shift, local.outcomes, observation)
        raise PlanValidationError("Dry runs still disagree with the local plan after recalculating and trimming runs.")

    def submit(self, candidate, *, approved=False):
        """Recheck the exact candidate and commit only after required human approval."""
        if candidate.advisory:
            raise PlanValidationError("An advisory draft cannot be submitted.")
        if candidate.explanation.approvals and approved is not True:
            raise ApprovalRequired("Human approval is required for this candidate.")
        briefing = self.client.briefing()
        if _briefing_key(briefing) != candidate._briefing_json:
            raise PlanValidationError("The briefing changed. Prepare and review a new plan.")
        plan = candidate.plan
        inbox = json.loads(candidate._facts_json)
        self._check_day(briefing, inbox)
        # The exact candidate's receipt, loss and yield observations are sufficient for local replay.
        preview = candidate.dry_run
        prior = self._inspect(plan, briefing, preview)
        shift = self._shift(briefing, inbox, inventory=prior.inventory, loss=prior.loss)
        local_runs = [StationRun(plan["day"], row["order"], row["station"], row["qty"]) for row in plan["runs"]]
        shift = self._observed_shift(briefing, inbox, shift, local_runs, prior)
        shift.validate(plan)
        final_preview = self.client.dry_run(plan)
        self._inspect(plan, briefing, final_preview)
        if (_canonical(final_preview) != candidate._preview_json
                or _briefing_key(self.client.briefing()) != candidate._briefing_json):
            raise PlanValidationError("Execution conditions changed. Prepare and review a new plan.")
        return self.client.commit(plan)

    @staticmethod
    def _check_day(briefing, inbox, *, allow_submitted=False):
        if briefing.get("finished") or briefing["day"] > briefing["last_day"] or inbox["day"] != briefing["day"]:
            raise PlanValidationError("A matching inbox snapshot is required for the current planning day.")
        if briefing.get("clock", {}).get("plan_submitted_today") and not allow_submitted:
            raise PlanValidationError("The simulator already has a submitted plan for this day.")

    def _shift(self, briefing, inbox, **observations):
        return ProductionDay(self.master, self.material_planner, briefing, inbox, **observations)

    def _inspect(self, plan, briefing, response):
        """Read the simulator result defensively before using any candidate feedback."""
        try:
            if response["day"] != plan["day"] or response["warnings"] != []:
                raise PlanValidationError("The dry run reported warnings or returned a different planning day.")
            if len(response["runs"]) != len(plan["runs"]) or len(response["purchases"]) != len(plan["purchases"]):
                raise PlanValidationError("The dry run returned a different number of runs or purchases.")
            runs = []
            for requested, row in zip(plan["runs"], response["runs"]):
                if any(requested[key] != row[key] for key in ("order", "station")) or requested["qty"] != row["requested"]:
                    raise PlanValidationError("The dry run reordered or changed a requested run.")
                done, scrapped, reason = row["done"], row.get("scrapped", 0), row["limited_by"]
                if (type(done) is not int or type(scrapped) is not int or min(done, scrapped) < 0
                        or done + scrapped > requested["qty"]
                        or (done + scrapped == requested["qty"] and reason is not None)
                        or (done + scrapped < requested["qty"] and reason not in {"capacity", "material", "wip_or_order"})):
                    raise PlanValidationError("The dry run returned invalid unit counts or a run rejection.")
                runs.append(_ObservedRun(done + scrapped, done, reason))
            for expected, returned in zip(plan["purchases"], response["purchases"]):
                option = next(option for option in self.master.supplier_options(expected["material"])
                              if option["supplier"] == expected["supplier"])
                lead = self.master.expedite["lead_days"] if expected["expedite"] else option["lead_days"]
                if (any(returned[key] != value for key, value in expected.items())
                        or returned["arrival_day"] != plan["day"] + lead):
                    raise PlanValidationError(f"The dry run rounded or changed the purchase of {expected['material']}.")

            open_pos = {po["id"]: po for po in briefing["purchase_orders"]}
            arrived = set()
            for receipt in response.get("arrivals", ()):
                po = open_pos[receipt["po"]]
                if (receipt["po"] in arrived
                        or any(receipt[key] != po[key] for key in ("material", "qty"))):
                    raise PlanValidationError("The dry-run receipt did not match an open purchase order.")
                arrived.add(receipt["po"])
            holds = defaultdict(float)
            for hold in response.get("holds", ()):
                if hold["material"] not in self.master.materials or not _number(hold["qty"]):
                    raise PlanValidationError("The dry run reported an invalid stock hold.")
                if hold["qty"]:
                    holds[hold["material"]] += hold["qty"]
            losses = {}
            for station, data in self.master.stations.items():
                available = data["capacity_min_per_day"] + plan["overtime"].get(station, 0)
                used = response["capacity_used"][station]["used"]
                capacity = response["capacity_used"][station]["capacity"]
                if not _number(capacity) or not _number(used) or capacity > available or used > capacity + .0500001:
                    raise PlanValidationError("The dry run reported invalid station capacity.")
                losses[station] = available - capacity if capacity else None
            return _Observation(ConfirmedInventory(frozenset(arrived), dict(holds)), losses, tuple(runs))
        except (KeyError, TypeError, AttributeError, StopIteration) as exc:
            raise PlanValidationError("The dry-run result does not match the simulator contract.") from exc

    def _observed_shift(self, briefing, inbox, shift, local_runs, observation):
        yields = {key: (rate, samples.copy()) for key, (rate, samples) in shift.yields.items()}
        limits = shift.cut_limits.copy()
        for run, measured in zip(local_runs, observation.runs):
            product = shift.orders[run.order]["product"]
            predicted = shift.good(product, run.station, measured.gross)
            if measured.gross and (measured.good != predicted or (run.station, product) in yields):
                key = run.station, product
                rate, samples = yields.get(key, (shift.scrap[key], {}))
                if measured.good < predicted:
                    # Rounding hides the exact rate. Use the conservative endpoint at unobserved lot sizes.
                    rate = max(rate, min(1, (measured.gross - measured.good + .5) / measured.gross))
                samples[measured.gross] = measured.good
                yields[key] = rate, samples
            if measured.limited_by == "material":
                key = run.order, run.station
                limits[key] = min(limits.get(key, run.qty), measured.gross)
        return self._shift(briefing, inbox, inventory=observation.inventory, loss=observation.loss,
                           yields=yields, cut_limits=limits)

    def _adjustments(self, plan, shift, local, observation):
        messages = []
        if observation.inventory.arrived_po_ids != shift.arrived:
            confirmed = observation.inventory.arrived_po_ids
            for po in sorted(confirmed - shift.arrived):
                messages.append(f"The dry run confirmed receipt of {po} at the start of the day.")
            for po in sorted(shift.arrived - confirmed):
                messages.append(f"{po} had not arrived in the dry run. Its stock was removed from today's draft.")
        if observation.inventory.held_by_material != shift.holds:
            for material in sorted(shift.holds.keys() | observation.inventory.held_by_material.keys()):
                previous = shift.holds.get(material, 0)
                held = observation.inventory.held_by_material.get(material, 0)
                if previous != held:
                    messages.append(f"The dry run confirmed a hold of {held:g} units of {material}.")
        for station, loss in observation.loss.items():
            nominal = self.master.stations[station]["capacity_min_per_day"]
            overtime = plan["overtime"].get(station, 0)
            observed = 0 if loss is None else nominal + overtime - loss
            if not math.isclose(shift.capacity(station, overtime), observed, abs_tol=1e-7):
                messages.append(f"The dry run showed {observed:g} usable minutes at {station} with {overtime} overtime minutes.")
        reasons = {"wip_or_order": "available work in progress", "capacity": "station capacity",
                   "material": "available material"}
        for run, result in zip(local.outcomes, observation.runs):
            if result.gross != run.qty:
                messages.append(f"{run.order} at {run.station} was cut to {result.gross} units because of "
                                f"{reasons[result.limited_by]}.")
            elif result.good != run.good:
                messages.append(f"The dry run found {result.good} good units from {run.qty} at "
                                f"{run.station} for {run.order}.")
        return messages

    def _explain(self, plan, inbox, shift, local, draft, risks, adjustments, previous, material_cut):
        runs = []
        for run in local.outcomes:
            route = list(shift.routes[run.product])
            following = route[route.index(run.station) + 1:]
            destination = f" to feed {following[0]}" if following else " at the final station"
            setup = f" It reserves {run.setup:g} setup minutes." if run.setup else " No product change is needed."
            runs.append(f"Run {run.qty} units of {run.order} at {run.station}{destination}. "
                        f"Expect {run.good} good units.{setup}")
        for station, minutes in plan["overtime"].items():
            rate = self.master.overtime["cost_per_min"]
            runs.append(f"Use {minutes} overtime minutes at {station} for near-due work at RM {minutes * rate:,.2f}.")
        purchases = []
        for decision in draft.decisions:
            buy = decision.purchase
            service = "expedited" if buy.expedite else "standard"
            purchases.append(f"Buy {buy.qty} units of {buy.material} from {buy.supplier} by {service} service "
                             f"for RM {decision.landed_cost:,.2f}. The promised arrival is Day "
                             f"{decision.receipt.promised_day} and the estimated arrival is Day "
                             f"{decision.receipt.estimated_day}. The lot reduces projected shortage exposure by "
                             f"RM {decision.firm_exposure_avoided + decision.forecast_exposure_avoided:,.2f}.")
        changes = [*dict.fromkeys(adjustments), *self._notice_changes(inbox, shift.day)]
        if previous is not None:
            changes.extend(self._compare(previous.plan, plan))
        approval = self._approval_flags(plan, inbox, draft, shift.day, material_cut)
        return PlanExplanation(tuple(runs), tuple(purchases), tuple(risk.summary for risk in risks),
                               tuple(changes), tuple(approval))

    @staticmethod
    def _late_risks(shift, local, draft):
        risks = []
        for order in sorted(shift.orders.values(), key=lambda row: (row["due"], not row["rush"], row["id"])):
            product = order["product"]
            route = list(shift.routes[product])
            remaining = order["qty"] - local.wip[order["id"]][route[-1]]
            if remaining <= 0:
                continue
            material_gaps = sorted({
                need.material for need in draft.after.needs if need.order == order["id"]
                and draft.after.by_material[need.material].firm_shortage_day is not None
                and draft.after.by_material[need.material].firm_shortage_day <= max(order["due"], shift.day + 1)
            })
            unavailable = [station for station in route if shift.capacity(station, local.overtime.get(station, 0)) == 0
                           and local.wip[order["id"]][station] < order["qty"]]
            if order["due"] > shift.day + 2 and not material_gaps:
                continue
            reasons = []
            if material_gaps:
                reasons.append("The shared inventory projection shows firm shortages for "
                               + ", ".join(material_gaps) + ", which this order uses.")
            if unavailable:
                reasons.append("No capacity today at " + ", ".join(unavailable) + ".")
            if not reasons:
                reasons.append("The remaining route work needs another planning day.")
            if order["due"] < shift.day:
                severity, timing = "overdue", "is already overdue"
            elif order["due"] == shift.day:
                severity, timing = "due_today", "will miss today's due date"
            else:
                severity, timing = "at_risk", "is at risk of being late"
            summary = (f"{order['id']} {timing}. {remaining} units remain after today's plan, due Day "
                       f"{order['due']} with a late penalty of RM {order['penalty_per_day']:,.2f} per day. "
                       + " ".join(reasons))
            risks.append(LateRisk(order["id"], severity, remaining, tuple(reasons), summary))
        return risks

    @staticmethod
    def _notice_changes(inbox, day):
        for fact in inbox.get("facts", inbox["active"]):
            kind = fact["kind"]
            if fact.get("superseded_by") or not any(source["notice_day"] == day for source in fact["sources"]):
                continue
            ids = ", ".join(source["message_id"] for source in fact["sources"])
            if kind in {"new_order", "rush_order", "changed_order", "cancelled_order"}:
                book = fact["reconciliation"]
                order = book["order_at_notice"]
                if order is not None:
                    yield f"The order book shows {order['id']} at {order['qty']} units due Day {order['due']} ({ids})."
                elif book["status"] == "absent_after_open":
                    yield f"{fact['order_id']} is no longer open. The API does not confirm the reason ({ids})."
                continue
            if fact not in inbox["active"]:
                if kind == "station_failure" and fact["restored"]:
                    yield f"The notice says {fact['station']} was restored after an earlier outage ({ids})."
                continue
            start, end = fact["start_day"], fact["end_day"]
            if kind == "station_failure":
                duration = f"through Day {end}" if end is not None else "with an unknown return date"
                yield f"The {fact['station']} outage begins Day {start} and is reported {duration} ({ids})."
            elif kind == "yield_drop":
                yield_scope = "all products" if fact["all_products"] else fact["product"]
                yield (f"The notice estimates {fact['scrap_fraction']:.1%} scrap at {fact['station']} for "
                       f"{yield_scope} from Day {start} through Day {end} ({ids}).")
            elif kind == "supplier_delay":
                window = f"days {start}–{end}" if end is not None else f"Day {start} onward"
                yield f"{fact['supplier']} reports a delay of {fact['delay_days']:g} working days for arrivals in {window} ({ids})."
            elif kind == "quality_hold":
                yield f"The notice calls for a hold of {fact['qty']:g} units of {fact['material']} on Day {start} ({ids})."
            elif kind == "ecn_replacement":
                yield f"From Day {start}, {fact['product']} uses {fact['material']} in place of {fact['old_material']} ({ids})."
            elif kind == "ecn_quantity_change":
                yield f"From Day {start}, {fact['product']} uses {fact['qty']:g} units of {fact['material']} per unit ({ids})."

    @staticmethod
    def _compare(previous, current):
        before = {(run["order"], run["station"]): run["qty"] for run in previous["runs"]}
        after = {(run["order"], run["station"]): run["qty"] for run in current["runs"]}
        for order, station in sorted(before.keys() | after.keys()):
            first, second = before.get((order, station), 0), after.get((order, station), 0)
            if first != second:
                yield f"{order} at {station} changed from {first} units to {second} units since the prior draft."
        before = {(row["material"], row["supplier"], row["expedite"]): row["qty"] for row in previous["purchases"]}
        after = {(row["material"], row["supplier"], row["expedite"]): row["qty"] for row in current["purchases"]}
        for material, supplier, expedite in sorted(before.keys() | after.keys()):
            slot = material, supplier, expedite
            first, second = before.get(slot, 0), after.get(slot, 0)
            if first != second:
                service = "expedited" if expedite else "standard"
                yield f"The {service} purchase of {material} from {supplier} changed from {first} to {second} units."

    def _approval_flags(self, plan, inbox, draft, day, material_cut):
        overtime = sum(plan["overtime"].values()) * self.master.overtime["cost_per_min"]
        premium = sum(decision.expedite_premium for decision in draft.decisions)
        landed = sum(decision.landed_cost for decision in draft.decisions)
        for label, amount, maximum in (
            ("overtime", overtime, self.approvals.overtime_rm),
            ("expedite premium", premium, self.approvals.expedite_premium_rm),
            ("landed purchase cost", landed, self.approvals.purchases_rm),
        ):
            if amount > maximum:
                yield f"Approve RM {amount:,.2f} in {label}. It exceeds the RM {maximum:,.2f} review threshold."
        if material_cut:
            yield "Review the material cutbacks seen in an earlier dry run. Confirm the BOM and available stock."
        topics = {"station_failure": "station loss or repair", "yield_drop": "yield",
                  "supplier_delay": "supplier timing", "quality_hold": "stock hold",
                  "ecn_replacement": "component replacement", "ecn_quantity_change": "BOM quantity change"}
        for fact in inbox["review"]:
            if fact["kind"] in topics and (fact["start_day"] is None or fact["start_day"] <= draft.after.through_day):
                unknown = ", ".join(fact["unknowns"]).replace("_", " ")
                detail = f" Missing details include {unknown}." if unknown else ""
                if fact["conflicts"]:
                    detail = " It conflicts with another notice." + detail
                yield f"Review the {topics[fact['kind']]} in {fact['fact_id']} before approving the joint plan.{detail}"
        for fact in inbox["active"]:
            if (fact["kind"] == "station_failure" and fact["start_day"] <= day and fact["end_day"] is None):
                yield f"Confirm the repair outlook at {fact['station']}. The return date is unknown."
