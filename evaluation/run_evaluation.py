"""Fresh paired runs, a labeled audit, and offline model-cost estimates."""

import argparse
import json
import math
import re
import subprocess
import sys
from collections import Counter, defaultdict
from pathlib import Path

from evaluation.replan_benchmark import ROOT, simulator
from inbox_events import HOSTILE, InboxMessage
from inbox_harness import MAX_MESSAGE, InboxHarness, model_context, model_request
from inbox_rules import extract_rules
from joint_planner import JointPlanner


HERE = Path(__file__).resolve().parent
CASES = ("practice1", "practice2", "evaluation-custom")
COST_FIELDS = ("late_penalty", "overtime", "expedite", "holding", "waste", "obsolete")
MODEL = "gpt-4o-mini"
PRICES = dict(input=0.15, cached_input=0.075, output=0.60)
FX = 4.1616
FX_DATE = "2026-12-08"
PRICE_DATE = "2026-12-09"
RETRY_RATE = .05
MONTH_WORKDAYS = 22


def _money(value):
    return f"RM {value:,.2f}"


class ExplanationAudit:
    def __init__(self):
        self.statements = Counter()
        self.unsupported = Counter()
        self.examples = []

    def check(self, group, supported, summary, day):
        self.statements[group] += 1
        if not supported:
            self.unsupported[group] += 1
            if len(self.examples) < 12:
                self.examples.append(dict(day=day, group=group, statement=summary))

    def audit(self, candidate, master, briefing, facts, previous, previews):
        plan, preview, explanation = candidate.plan, candidate.dry_run, candidate.explanation
        day = plan["day"]
        orders = {order["id"]: order for order in briefing["orders"]}
        last = briefing["last_product_on_station"].copy()
        accepted = {(run["order"], run["station"]): run for run in preview["runs"]}
        for run, statement in zip(plan["runs"], explanation.runs, strict=False):
            key, station, qty = run["order"], run["station"], run["qty"]
            product = orders[key]["product"]
            route = list(master.routing(product))
            following = route[route.index(station) + 1:]
            setup = 0 if last[station] == product else master.stations[station]["setup_min"]
            expected = [f"Run {qty} units of {key} at {station}", f"Expect {accepted[key, station]['done']} good units",
                        "No product change is needed" if not setup else f"{setup:g} setup minutes",
                        f"to feed {following[0]}" if following else "at the final station"]
            self.check("runs", all(piece in statement for piece in expected), statement, day)
            last[station] = product
        overtime_lines = explanation.runs[len(plan["runs"]):]
        for station, minutes in plan["overtime"].items():
            charge = _money(minutes * master.overtime["cost_per_min"])
            expected = f"Use {minutes} overtime minutes at {station}"
            self.check("overtime", any(expected in line and charge in line for line in overtime_lines),
                       expected, day)
        committed = {(row["material"], row["supplier"], row["expedite"]): row for row in preview["purchases"]}
        for decision, statement in zip(candidate.material_draft.decisions, explanation.purchases, strict=True):
            emitted = committed[decision.purchase.slot]
            material, supplier, qty = emitted["material"], emitted["supplier"], emitted["qty"]
            option = next(row for row in master.supplier_options(material) if row["supplier"] == supplier)
            factor = master.expedite["price_factor"] if emitted["expedite"] else 1
            price = qty * master.materials[material]["unit_cost"] * option["price_factor"] * factor
            expected = [f"Buy {qty} units of {material} from {supplier}", _money(price),
                        f"promised arrival is Day {emitted['arrival_day']}",
                        f"estimated arrival is Day {decision.receipt.estimated_day}",
                        _money(decision.firm_exposure_avoided + decision.forecast_exposure_avoided)]
            self.check("purchases", all(piece in statement for piece in expected), statement, day)

        for risk in candidate.job_risks:
            order = orders[risk.order]
            final_station = list(master.routing(order["product"]))[-1]
            remaining = order["qty"] - order["wip"][final_station] - accepted.get(
                (order["id"], final_station), {}
            ).get("done", 0)
            expected_severity = ("overdue" if order["due"] < day else "due_today"
                                 if order["due"] == day else "at_risk")
            self.check("late_risk", remaining > 0 and risk.remaining == remaining and risk.severity == expected_severity
                       and f"due Day {order['due']}" in risk.summary
                       and _money(order["penalty_per_day"]) in risk.summary, risk.summary, day)
            for reason in risk.reasons:
                if reason.startswith("No capacity today at "):
                    stations = reason.removeprefix("No capacity today at ").rstrip(".").split(", ")
                    supported = all(preview["capacity_used"][station]["capacity"] == 0 for station in stations)
                elif "shortages" in reason:
                    material_ids = re.findall(r"(?<![\w-])[A-Z][A-Z0-9-]+(?![\w-])", reason)
                    projection = candidate.material_draft.after
                    required = {need.material for need in projection.needs if need.order == order["id"]}
                    # The ledger can establish exposure to a shared gap, but cannot attribute the shortage to an order.
                    supported = reason.startswith("The shared inventory projection") and bool(material_ids) and all(
                        material in required and projection.by_material[material].firm_shortage_day is not None
                        for material in material_ids
                    )
                else:
                    supported = reason == "The remaining route work needs another planning day." and remaining > 0
                self.check("risk_reasons", supported, reason, day)

        source_ids = {source["message_id"] for fact in facts["facts"] for source in fact["sources"]}
        transactions = [entry for _, entry in previews]
        previous_runs = {(r["order"], r["station"]): r["qty"] for r in previous.plan["runs"]} if previous else {}
        current_runs = {(r["order"], r["station"]): r["qty"] for r in plan["runs"]}
        for statement in explanation.changes:
            if "since the prior draft" in statement:
                match = re.match(r"(.+) at (S\d+) changed from (\d+) units to (\d+) units", statement)
                supported = bool(match and previous and previous_runs.get((match[1], match[2]), 0) == int(match[3])
                                 and current_runs.get((match[1], match[2]), 0) == int(match[4]))
            elif " purchase of " in statement and "changed from" in statement:
                match = re.match(r"The (standard|expedited) purchase of (\S+) from (\S+) changed from (\d+) to (\d+)", statement)
                if match and previous:
                    def quantity(payload):
                        return next((p["qty"] for p in payload["purchases"] if
                                     (p["material"], p["supplier"], p["expedite"]) ==
                                     (match[2], match[3], match[1] == "expedited")), 0)
                    supported = quantity(previous.plan) == int(match[4]) and quantity(plan) == int(match[5])
                else:
                    supported = False
            elif statement.startswith("The dry run") or "in the dry run" in statement or "was cut to" in statement:
                supported = _measurement_supported(statement, transactions)
            else:
                refs = re.findall(r"\bM\d+\b", statement)
                supported = bool(refs) and all(ref in source_ids for ref in refs)
                if statement.startswith("The order book shows"):
                    # Notice-day authority can differ from the final outstanding balance.
                    supported &= any(
                        f"shows {order['id']} at {order['qty']} units due Day {order['due']}" in statement
                        for fact in facts["facts"] if (order := fact.get("reconciliation", {}).get("order_at_notice"))
                    )
            self.check("changes", supported, statement, day)

    def result(self):
        return dict(statements=sum(self.statements.values()), statements_by_group=dict(self.statements),
                    unsupported=sum(self.unsupported.values()), unsupported_by_group=dict(self.unsupported),
                    examples=self.examples)


def _measurement_supported(statement, transactions):
    runs = [run for result in transactions for run in result["runs"]]
    match = re.search(r"found (\d+) good units from (\d+) at (S\d+) for (\S+)\.", statement)
    if match:
        return any((r["done"], r["requested"], r["station"], r["order"]) ==
                   (int(match[1]), int(match[2]), match[3], match[4]) for r in runs)
    match = re.match(r"(.+) at (S\d+) was cut to (\d+) units", statement)
    if match:
        return any((r["order"], r["station"], r["done"] + r.get("scrapped", 0)) ==
                   (match[1], match[2], int(match[3])) and r["limited_by"] for r in runs)
    match = re.search(r"(PO\d+)", statement)
    if match:
        received = {receipt["po"] for result in transactions for receipt in result.get("arrivals", ())}
        return (match[1] in received) == ("confirmed receipt" in statement)
    match = re.search(r"confirmed a hold of ([\d.]+) units of (\S+)\.", statement)
    if match:
        return any(math.isclose(sum(hold["qty"] for hold in result.get("holds", ())
                                    if hold["material"] == match[2]), float(match[1])) for result in transactions)
    match = re.search(r"showed ([\d.]+) usable minutes at (S\d+) with (\d+) overtime minutes", statement)
    if match:
        return any(math.isclose(result["capacity_used"][match[2]]["capacity"], float(match[1]))
                   for result in transactions)
    return False


class ParsingAudit:
    def __init__(self):
        self.counts = Counter()
        self.errors = []

    def check(self, name, expected, reported, source):
        self.counts["messages"] += 1
        self.counts["kind_correct"] += reported.get("kind") == expected["kind"]
        exact = True
        for field, value in expected.items():
            observed = source.get(field) if field == "method" else reported.get(field)
            matches = observed == value or (isinstance(value, float) and isinstance(observed, (int, float))
                                             and math.isclose(value, observed))
            self.counts["field_checks"] += 1
            if matches:
                self.counts["correct_fields"] += 1
            else:
                exact = False
                unsupported = observed is not None
                self.counts["unsupported_fields" if unsupported else "omissions"] += 1
                self.errors.append(dict(message=name, field=field, expected=value, observed=observed))
        self.counts["exact_messages"] += exact

    def result(self):
        return dict(messages=self.counts["messages"], exact_messages=self.counts["exact_messages"],
                    kind_correct=self.counts["kind_correct"], field_checks=self.counts["field_checks"],
                    correct_fields=self.counts["correct_fields"], unsupported_fields=self.counts["unsupported_fields"],
                    omissions=self.counts["omissions"], errors=self.errors)


class TokenReplay:
    def __init__(self, encoding):
        self.encoding = encoding
        self.rows = []

    def count(self, master, message):
        if HOSTILE.search(message.text) or len(message.text) > MAX_MESSAGE:
            self.rows.append(dict(day=message.day, id=message.id, excluded=True, input_tokens=0, output_tokens=0))
            return
        body = model_request(MODEL, model_context(master, message))
        encode = self.encoding.encode_ordinary
        compact = lambda obj: json.dumps(obj, ensure_ascii=False, separators=(",", ":"))
        input_tokens = sum(len(encode(item)) for item in (
            body["instructions"], body["input"], compact(body["text"]["format"])
        )) + 24
        mock_reply = compact({"events": extract_rules(message, master, ())})
        self.rows.append(dict(day=message.day, id=message.id, excluded=False, input_tokens=input_tokens,
                              output_tokens=len(encode(mock_reply))))


def run_case(name, labels, encoding):
    with simulator(practice=True, scenario=name) as client:
        called = subprocess.run([sys.executable, "-B", "baseline_client.py", client.base_url],
                                cwd=ROOT, capture_output=True, text=True, check=True, timeout=90)
        baseline = client.report()
        assert baseline == json.loads(called.stdout) and baseline["day"] == 26 and baseline["scenario"] == name
    with simulator(practice=True, scenario=name) as client:
        master = client.master()
        harness, planner = InboxHarness(master, run_id=name), JointPlanner(client, master=master)
        parsed, statements, tokens = ParsingAudit(), ExplanationAudit(), TokenReplay(encoding)
        seen, matched = set(), set()
        previous = None
        repeat_hits = 0
        dry_run = client.dry_run
        previews = []

        def record(plan):
            response = dry_run(plan)
            previews.append((plan, response))
            return response

        client.dry_run = record
        while not (briefing := client.briefing())["finished"]:
            facts = harness.ingest(briefing)
            assert harness.ingest(briefing) == facts
            repeat_hits += len(briefing["inbox"])
            for raw in briefing["inbox"]:
                if raw["id"] in seen:
                    continue
                seen.add(raw["id"])
                message = InboxMessage.from_api(raw, briefing["day"])
                matches = [(i, expected) for i, (day, marker, expected) in enumerate(labels)
                           if day == message.day and marker.casefold() in message.text.casefold()]
                assert len(matches) == 1, f"Expected one label for {name} {message.id}"
                index, expected = matches[0]
                matched.add(index)
                found = [(fact, source) for fact in facts["facts"] for source in fact["sources"]
                         if source["message_id"] == message.id]
                assert len(found) == 1, f"Expected one parsed record for {name} {message.id}"
                fact, source = found[0]
                parsed.check(message.id, expected, fact, source)
                tokens.count(master, message)
            previews.clear()
            candidate = planner.prepare(briefing, facts, previous=previous)
            statements.audit(candidate, master, briefing, facts, previous, previews)
            executed = planner.submit(candidate, approved=True)
            assert executed == candidate.dry_run and all(not row["limited_by"] for row in executed["runs"])
            previous = candidate
        report = client.report()
        assert len(matched) == len(labels) and report["day"] == 26
        return dict(baseline=baseline, planner=report, parsing=parsed.result(), explanations=statements.result(),
                    model_replay=tokens.rows, repeated_message_cache_hits=repeat_hits), master


def fixture_audit(master):
    rows = json.loads((ROOT / "tests" / "fixtures" / "inbox_events.json").read_text(encoding="utf-8"))
    audit = ParsingAudit()
    orders = [{"id": "O1001", "product": "SB100", "qty": 80, "due": 9, "rush": False},
              {"id": "RUSH1", "product": "SA700", "qty": 40, "due": 7, "rush": True}]
    for index, row in enumerate(rows, 1):
        day, label = row["day"], f"L{index:04}"
        state = InboxHarness(master, run_id=label).ingest(dict(
            day=day, orders=orders, purchase_orders=[], station_status={},
            inbox=[{"id": label, "day": day, "text": row["text"]}],
        ))
        expected = dict(row["expect"])
        if "method" in row:
            expected["method"] = row["method"]
        audit.check(row["name"], expected, state["facts"][0], state["facts"][0]["sources"][0])
    return audit.result()


def cost_summary(results):
    rows = [row for data in results.values() for row in data["model_replay"] if not row["excluded"]]
    prompt = sum(row["input_tokens"] for row in rows)
    output = sum(row["output_tokens"] for row in rows)

    def estimate(input_tokens, output_tokens, cached=0):
        usd = ((input_tokens - cached) * PRICES["input"] + cached * PRICES["cached_input"]
               + output_tokens * PRICES["output"]) / 1_000_000
        return dict(input_tokens=round(input_tokens, 2), output_tokens=round(output_tokens, 2),
                    cached_input_tokens=round(cached, 2), usd=round(usd, 8), rm=round(usd * FX, 8))

    per_day_input = prompt / (25 * len(results)) * (1 + RETRY_RATE)
    per_day_output = output / (25 * len(results)) * (1 + RETRY_RATE)
    per_case = {
        name: estimate(sum(row["input_tokens"] for row in case["model_replay"]) * (1 + RETRY_RATE),
                       sum(row["output_tokens"] for row in case["model_replay"]) * (1 + RETRY_RATE))
        for name, case in results.items()
    }
    return dict(
        model=MODEL, price_date=PRICE_DATE, usd_per_million_tokens=PRICES, myr_per_usd=FX, fx_date=FX_DATE,
        pricing_source="https://developers.openai.com/api/docs/models/gpt-4o-mini",
        fx_source="https://financialmarkets.bnm.gov.my/data-download-exchange-rates",
        actual_provider_calls=0, actual_input_tokens=0, actual_output_tokens=0, actual_cached_input_tokens=0,
        actual_retries=0, message_requests_replayed=len(rows), replay_input_tokens=prompt, replay_output_tokens=output,
        token_method="Local o200k_base on instructions, JSON input and schema plus 24 framing tokens; "
                     "output estimated from compact rule-generated response JSON.",
        assumed_completed_retry_rate=RETRY_RATE, assumed_provider_cache_hit_tokens=0,
        working_days_per_production_month=MONTH_WORKDAYS,
        typical_day=estimate(per_day_input, per_day_output),
        typical_run_25_days=estimate(per_day_input * 25, per_day_output * 25),
        by_case_25_days=per_case,
        production_month=estimate(per_day_input * MONTH_WORKDAYS, per_day_output * MONTH_WORKDAYS),
        production_month_if_half_input_cached=estimate(per_day_input * MONTH_WORKDAYS,
                                                        per_day_output * MONTH_WORKDAYS,
                                                        per_day_input * MONTH_WORKDAYS / 2),
        production_month_at_10_messages_per_day=estimate(
            prompt / len(rows) * 10 * MONTH_WORKDAYS * (1 + RETRY_RATE),
            output / len(rows) * 10 * MONTH_WORKDAYS * (1 + RETRY_RATE)),
    )


def main():
    import tiktoken

    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--output", type=Path, required=True)
    options = cli.parse_args()
    encoding = tiktoken.encoding_for_model(MODEL)
    labels = json.loads((HERE / "message_labels.json").read_text(encoding="utf-8"))
    results = {}
    for name in CASES:
        result, master = run_case(name, labels[name], encoding)
        results[name] = result
        print(name, result["baseline"]["total_cost"], result["planner"]["total_cost"],
              result["parsing"]["exact_messages"], result["parsing"]["unsupported_fields"],
              result["explanations"]["unsupported"], flush=True)
    payload = dict(cases=results, fixtures=fixture_audit(master), token_cost=cost_summary(results))
    options.output.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
