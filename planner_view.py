"""Read models for the live planner workspace."""

from collections import defaultdict
from dataclasses import asdict


def _diff(previous, current, day):
    if previous is None:
        return None
    changes = []
    old, new = previous.plan, current.plan

    def compare(kind, before, after, unit):
        for key in sorted(before.keys() | after.keys()):
            first, second = before.get(key, 0), after.get(key, 0)
            if first != second:
                changes.append(dict(kind=kind, item=key, before=first, after=second, unit=unit))

    compare("Run", {f"{r['order']} · {r['station']}": r["qty"] for r in old["runs"]},
            {f"{r['order']} · {r['station']}": r["qty"] for r in new["runs"]}, "units")
    compare("Overtime", old["overtime"], new["overtime"], "min")

    def buys(plan):
        return {f"{p['material']} · {p['supplier']} · {'expedite' if p['expedite'] else 'standard'}": p["qty"]
                for p in plan["purchases"]}

    compare("Purchase", buys(old), buys(new), "units")
    for station in sorted({run["station"] for plan in (old, new) for run in plan["runs"]}):
        first, second = ([r["order"] for r in plan["runs"] if r["station"] == station] for plan in (old, new))
        if first != second and set(first) == set(second):
            changes.append(dict(kind="Sequence", item=station, before=" → ".join(first),
                                after=" → ".join(second), unit=""))
    return dict(from_day=old["day"], to_day=day, rows=changes)


def _machines(master, briefing, facts, plan, dry_run):
    day = briefing["day"]
    end = min(briefing["last_day"], day + 5)
    machines = []
    for station in master.station_order:
        meta = master.stations[station]
        nominal = meta["capacity_min_per_day"]
        live_status = briefing["station_status"][station].lower()
        capacity = dry_run["capacity_used"][station]
        overtime = plan["overtime"].get(station, 0)
        base = max(0, capacity["capacity"] - overtime)
        status = "down" if base == 0 else "degraded" if base < nominal else "up"
        notices = [row for row in facts if row["kind"] == "station_failure" and row["station"] == station]
        current = [row for row in notices if row["start_day"] <= day
                   and (row["end_day"] is None or day <= row["end_day"])]
        repair = max(row["end_day"] for row in current) + 1 if current and all(
            row["end_day"] is not None for row in current
        ) else None
        projections = [dict(day=day, minutes=capacity["capacity"], basis="dry_run")]
        for future in range(day + 1, end + 1):
            applicable = [row for row in notices if row["start_day"] <= future
                          and (row["end_day"] is None or future <= row["end_day"])]
            if applicable and all(row.get("capacity_fraction") is not None for row in applicable):
                minutes = nominal * min(row["capacity_fraction"] for row in applicable)
                basis = "notice"
            elif applicable or status != "up" and repair is None:
                minutes, basis = None, "unknown"
            else:
                minutes, basis = nominal, "nominal"
            projections.append(dict(day=future, minutes=minutes, basis=basis))
        machines.append(dict(
            station=station, name=meta["name"], nominal=nominal, status=status, briefing_status=live_status,
            return_day=repair if status != "up" else None, used=capacity["used"],
            remaining=round(max(0, capacity["capacity"] - capacity["used"]), 1), total=capacity["capacity"],
            overtime=overtime, projections=projections,
        ))
    return machines


def _materials(master, briefing, draft, preview):
    receipt_groups = defaultdict(list)
    preview_arrivals = {row["po"] for row in preview.get("arrivals", ())}
    for receipt in draft.before.receipts:
        if not receipt.draft:
            receipt_groups[receipt.material].append(dict(**asdict(receipt), in_preview=receipt.id in preview_arrivals))
    drivers = defaultdict(list)
    for need in draft.after.needs:
        drivers[need.material].append(dict(day=need.day, product=need.product, station=need.station,
                                           order=need.order, qty=need.qty, planned=need.planned))
    buys = defaultdict(list)
    for decision in draft.decisions:
        material = decision.purchase.material
        buys[material].append(dict(**decision.purchase.payload(), promised_day=decision.receipt.promised_day,
                                   estimated_day=decision.receipt.estimated_day, landed_cost=decision.landed_cost))
    rows = []
    for key, projection in draft.after.by_material.items():
        rows.append(dict(
            id=key, name=master.materials[key]["name"], stock=briefing["stock"].get(key, 0),
            first_firm_shortage=projection.firm_shortage_day,
            first_forecast_shortage=projection.forecast_shortage_day,
            first_firm_shortage_without_buys=draft.before.by_material[key].firm_shortage_day,
            days=[vars(row).copy() for row in projection.days], receipts=receipt_groups[key], buys=buys[key],
            drivers=drivers[key],
        ))
    return sorted(rows, key=lambda row: (row["first_firm_shortage"] is None,
                                         row["first_firm_shortage"] or 0, row["id"]))


def _jobs(master, briefing, candidate):
    runs = defaultdict(list)
    for run in candidate.dry_run["runs"]:
        runs[run["order"]].append(run)
    risks = {risk.order: asdict(risk) for risk in candidate.job_risks}
    jobs = []
    for order in sorted(briefing["orders"], key=lambda row: (row["due"], not row["rush"],
                                                             -row["penalty_per_day"], row["id"])):
        route = list(master.routing(order["product"]))
        ordered_runs = runs[order["id"]]
        by_station = {row["station"]: row for row in ordered_runs}
        jobs.append(dict(
            id=order["id"], product=order["product"], qty=order["qty"], due=order["due"],
            rush=order["rush"], penalty_per_day=order["penalty_per_day"], risk=risks.get(order["id"]),
            route=[dict(station=station, wip=order["wip"][station],
                        good=by_station.get(station, {}).get("done", 0)) for station in route],
        ))
    return jobs


def build_workspace(master, briefing, inbox, candidate, previous):
    plan, preview = candidate.plan, candidate.dry_run
    review = {fact["fact_id"] for fact in inbox["review"]}
    active = {fact["fact_id"] for fact in inbox["active"]}
    events = [
        dict(id=fact["fact_id"], kind=fact["kind"], confidence=fact["confidence"],
             start=fact["start_day"], end=fact["end_day"], unknowns=fact["unknowns"],
             status="review" if fact["fact_id"] in review else "active" if fact["fact_id"] in active else "recorded",
             sources=[dict(id=source["message_id"], day=source["notice_day"], evidence=source["evidence"])
                      for source in fact["sources"]])
        for fact in reversed(inbox["facts"])
    ]
    return dict(
        calendar=master.calendar, through_day=candidate.material_draft.after.through_day,
        materials=_materials(master, briefing, candidate.material_draft, preview),
        jobs=_jobs(master, briefing, candidate),
        machines=_machines(master, briefing, inbox["active"], plan, preview),
        events=events, diff=_diff(previous, candidate, briefing["day"]),
        runs=preview["runs"],
    )
