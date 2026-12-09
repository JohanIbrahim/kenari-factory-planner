"""Rehearse the live workflow on Practice 1 with practice controls disabled."""

import argparse
import json
import os
import secrets
import socket
import subprocess
import sys
import tempfile
import time
from contextlib import ExitStack, contextmanager
from pathlib import Path
from urllib.error import URLError
from urllib.request import Request, urlopen

from planner_client import PlannerAPIError, PlannerClient


ROOT = Path(__file__).resolve().parent.parent
SCENARIO = "practice1"


def _ports():
    with socket.socket() as first, socket.socket() as second:
        first.bind(("127.0.0.1", 0))
        second.bind(("127.0.0.1", 0))
        return first.getsockname()[1], second.getsockname()[1]


def _wait(read, predicate=lambda value: bool(value), timeout=15):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        try:
            result = read()
            if predicate(result):
                return result
        except (PlannerAPIError, URLError):
            pass
        time.sleep(.05)
    raise RuntimeError("Timed out waiting for the practice simulator or a current planner draft")


@contextmanager
def _process(python, entry, environment):
    with subprocess.Popen([python, "-B", entry], cwd=ROOT, env=environment, stdout=subprocess.DEVNULL,
                          stderr=subprocess.DEVNULL) as process:
        try:
            yield process
        finally:
            if process.poll() is None:
                process.terminate()


def rehearse(*, python=sys.executable, checkpoint=None):
    simulator_port, planner_port = _ports()
    simulator_url = f"http://127.0.0.1:{simulator_port}"
    planner_url = f"http://127.0.0.1:{planner_port}"
    simulator_env = dict(os.environ, PORT=str(simulator_port), ALLOW_RESET="0", MODE="manual",
                         SCENARIO=str(ROOT / "scenarios" / f"{SCENARIO}.json"), PYTHONUTF8="1")
    client = PlannerClient(simulator_url, timeout=3)
    planner_token, approver_token = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
    with tempfile.TemporaryDirectory() as state, ExitStack() as stack:
        planner_env = dict(os.environ, SIMULATOR_URL=simulator_url, PLANNER_BIND="127.0.0.1",
                           PLANNER_PORT=str(planner_port), PLANNER_STATE_DB=str(Path(state) / "planner.sqlite3"),
                           PLANNER_TOKEN=planner_token, APPROVER_TOKEN=approver_token, PLANNER_ENABLE_MODEL="0",
                           PYTHONUTF8="1")

        def call(route="/workspace", body=None, *, approve=False):
            token = approver_token if approve else planner_token
            headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
            data = json.dumps(body).encode() if body is not None else None
            with urlopen(Request(planner_url + route, data=data, headers=headers), timeout=5) as response:
                return json.load(response)

        stack.enter_context(_process(python, "app/server.py", simulator_env))
        initial = _wait(client.report, lambda report: report["scenario"] == SCENARIO and report["day"] == 1)
        blocked = {}
        for route, action in (
            ("/clock", lambda: client.configure_clock({"paused": True})),
            ("/clock/skip", client.skip_clock),
            ("/inject", lambda: client.inject({})),
            ("/reset", client.reset),
        ):
            try:
                action()
            except PlannerAPIError as exc:
                if exc.status != 403:
                    raise
                blocked[route] = exc.status
            else:
                raise RuntimeError(f"Practice control enabled unexpectedly: {route}")

        stack.enter_context(_process(python, "planner_service.py", planner_env))
        report = {
            "status": "practice_rehearsal_completed",
            "scenario": initial["scenario"],
            "unseen_run": "not_performed_by_this_rehearsal",
            "mode": "manual",
            "practice_controls": blocked,
            "approval_actor": "automated practice approver",
            "steps": [],
        }
        previous = None
        day = 1
        while True:
            view = _wait(call, lambda item: item["day"] == day and item["status"] in {"ready", "finished"}
                         and item["stream_connected"])
            if view["status"] == "finished":
                break
            briefing = client.briefing()
            if briefing["day"] != day:
                raise RuntimeError("The manual briefing advanced before approval")
            plan, revision = view["plan"], view["revision"]
            preview = client.dry_run(plan)
            if preview["day"] != day or preview["warnings"] or any(row["limited_by"] for row in preview["runs"]):
                raise RuntimeError("The published candidate did not match a clean dry run")
            row = dict(day=day, revision=revision, briefing_orders=len(briefing["orders"]),
                       messages=[message["id"] for message in briefing["inbox"]], runs=len(plan["runs"]),
                       purchase_lines=len(plan["purchases"]), overtime_minutes=sum(plan["overtime"].values()))
            if day in (1, 5, 6):
                report[f"day_{day}_draft"] = row | {"plan": plan}
            if day == 6:
                s2 = next(machine for machine in view["workspace"]["machines"] if machine["station"] == "S2")
                diff = [change for change in view["workspace"]["diff"]["rows"] if "S2" in change["item"]]
                if previous is None or not diff or s2["status"] != "down" or not briefing["inbox"]:
                    raise RuntimeError("The scheduled Day 6 disruption was not reflected in the draft")
                report["change_and_replan"] = dict(
                    before_day=previous["day"], after_day=day, station=s2, sources=briefing["inbox"],
                    station_diff=diff, reasons=view["explanation"]["changes"], reviewed_flags=view["explanation"]["approvals"],
                    late_risks=view["explanation"]["late_risks"],
                )
                if checkpoint is not None:
                    checkpoint(planner_url, approver_token, day)
            decision = call("/commit", {"revision": revision}, approve=True)
            if decision["outcome"] != "executed" or client.clock()["day"] != day + 1:
                raise RuntimeError("The approved manual revision did not advance exactly one day")
            row["simulator_outcome"] = decision["outcome"]
            report["steps"].append(row)
            if day == 6:
                accepted = _wait(call, lambda item: item["day"] == 7 and item["status"] == "ready")
                if accepted["accepted"]["actual"]["runs"] != preview["runs"]:
                    raise RuntimeError("The simulator's accepted runs differ from the approved preview")
                report["disrupted_day_approval"] = decision
            previous = view
            day += 1
        report["final_report"] = client.report()
        expected = json.loads((ROOT / "evaluation" / "final-results.json").read_text(encoding="utf-8"))
        if report["final_report"] != expected["cases"][SCENARIO]["planner"]:
            raise RuntimeError("The fresh practice rehearsal differs from the recorded evaluation")
        return report


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--output", type=Path, required=True)
    args = cli.parse_args()
    report = rehearse()
    args.output.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(json.dumps({key: report[key] for key in ("status", "scenario", "practice_controls", "final_report")}, indent=2))


if __name__ == "__main__":
    main()
