"""Exercise the planner against fresh local simulators and print measured latencies."""

import json
import math
import os
import secrets
import socket
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from pathlib import Path
from urllib.request import Request, urlopen

from werkzeug.serving import WSGIRequestHandler, make_server

from commit_journal import CommitJournal
from planner_client import PlannerAPIError, PlannerClient
from planner_service import create_app
from replan_service import LATENCY_TARGET_MS, ReplanCoordinator


ROOT = Path(__file__).resolve().parent.parent


def wait_for(read, matches, timeout=8):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        result = read()
        if matches(result):
            return result
        time.sleep(.015)
    raise RuntimeError("Timed out waiting for the expected simulator or planner state")


class ReconnectClient(PlannerClient):
    def __init__(self, url):
        super().__init__(url, timeout=2)
        self.connections = 0
        self.drop_next_event = threading.Event()

    def events(self, *, timeout):
        self.connections += 1
        with closing(super().events(timeout=timeout)) as stream:
            for event, payload in stream:
                if event == "event_injected" and self.drop_next_event.is_set():
                    self.drop_next_event.clear()
                    return
                yield event, payload


class SlowFailedModel:
    def __init__(self):
        self.calls = 0

    def extract(self, context, *, timeout):
        self.calls += 1
        time.sleep(1)
        raise TimeoutError("benchmark provider failure")


class QuietHandler(WSGIRequestHandler):
    def log_request(self, code="-", size="-"):
        pass


@contextmanager
def simulator(*, practice, scenario="practice1"):
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
    env = dict(os.environ, PORT=str(port), MODE="manual", ALLOW_RESET="1" if practice else "0",
               SCENARIO=str(ROOT / "scenarios" / f"{scenario}.json"), PYTHONDONTWRITEBYTECODE="1")
    with subprocess.Popen([sys.executable, str(ROOT / "app" / "server.py")], cwd=ROOT, env=env,
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as process:
        client = ReconnectClient(f"http://127.0.0.1:{port}")

        def startup():
            if process.poll() is not None:
                raise RuntimeError("Simulator process exited")
            try:
                return client.clock()
            except PlannerAPIError:
                return {}

        try:
            wait_for(startup, lambda clock: clock.get("day") == 1)
            yield client
        finally:
            if process.poll() is None:
                process.terminate()


@contextmanager
def planner(client, *, model=None):
    with tempfile.TemporaryDirectory() as directory:
        journal = CommitJournal(str(Path(directory) / "commits.sqlite3"), client.base_url)
        coordinator = ReplanCoordinator(client, journal=journal, model=model)
        tokens = [secrets.token_urlsafe(32) for _ in range(2)]
        server = make_server("127.0.0.1", 0, create_app(coordinator, *tokens), threaded=True,
                             request_handler=QuietHandler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        coordinator.start()

        def call(path="/draft", *, body=None, approver=False):
            token = tokens[int(approver)]
            headers = {"Authorization": f"Bearer {token}"}
            data = None
            if body is not None:
                headers["Content-Type"] = "application/json"
                data = json.dumps(body).encode()
            request = Request(f"http://127.0.0.1:{server.server_port}{path}", headers=headers, data=data)
            with urlopen(request, timeout=3) as response:
                return json.load(response)

        try:
            yield call
        finally:
            coordinator.stop()
            server.shutdown()
            server.server_close()
            thread.join(timeout=1)


def change(client, qty):
    client.inject({"type": "change_order", "order_id": "O0001", "qty": qty,
                   "message": {"from": "Sales", "channel": "email",
                               "text": f"Reduce O0001 from 160 to {qty} pcs. Same due date."}})


def matches_edit(view, revision, qty, *, advisory=False):
    target = "advisory" if advisory else "ready"
    return (view["status"] == target and view["revision"] != revision
            and any(f"O0001 at {qty} units" in line for line in view["explanation"]["changes"]))


def measured(samples, **workload):
    p95 = sorted(samples)[math.ceil(.95 * len(samples)) - 1]
    if p95 > LATENCY_TARGET_MS:
        raise AssertionError(f"Latency target missed: {p95:.1f} ms")
    return dict(**workload, samples=len(samples), p95_ms=round(p95, 1), max_ms=round(max(samples), 1))


def audit():
    output = {"target_p95_ms": LATENCY_TARGET_MS}
    with simulator(practice=True) as client:
        with planner(client) as call:
            draft = wait_for(call, lambda view: view["status"] == "ready" and view["stream_connected"])
            qty = 160
            bursts = []
            for _ in range(10):
                start = time.monotonic()
                for _ in range(10):
                    qty -= 1
                    change(client, qty)
                draft = wait_for(call, lambda view: matches_edit(view, draft["revision"], qty))
                bursts.append((time.monotonic() - start) * 1000)
            output["bursts"] = measured(bursts, events_per_burst=10)
            output["queue"] = call("/metrics")
            if output["queue"]["coalesced_events"] == 0:
                raise AssertionError("No event bursts were coalesced")

            parallel = []
            with ThreadPoolExecutor(12) as readers:
                for _ in range(10):
                    revision = draft["revision"]
                    qty -= 1
                    start = time.monotonic()
                    change(client, qty)
                    futures = [readers.submit(wait_for, call, lambda view: matches_edit(view, revision, qty))
                               for _ in range(12)]
                    results = [future.result() for future in futures]
                    if len({view["revision"] for view in results}) != 1:
                        raise AssertionError("Concurrent readers saw different draft revisions")
                    draft = results[0]
                    parallel.append((time.monotonic() - start) * 1000)
            output["concurrent_planners"] = measured(parallel, readers=12)

            old_connections = client.connections
            client.drop_next_event.set()
            qty -= 1
            change(client, qty)
            draft = wait_for(call, lambda view: client.connections > old_connections and view["stream_connected"]
                             and matches_edit(view, draft["revision"], qty))
            output["reconnect_refreshed"] = True

            client.configure_clock({"mode": "auto", "paused": True, "day_seconds": 2})
            draft = wait_for(call, lambda view: view["status"] == "ready" and view["mode"] == "auto")
            accepted = call("/commit", body={"revision": draft["revision"]}, approver=True)
            assert accepted["outcome"] == "queued" and client.clock()["day"] == 1
            queued = wait_for(call, lambda view: view["status"] == "advisory")
            qty -= 1
            change(client, qty)
            advisory = wait_for(call, lambda view: matches_edit(view, queued["revision"], qty, advisory=True))
            assert not advisory["submit_allowed"]
            client.configure_clock({"paused": False})
            wait_for(call, lambda view: view["status"] == "ready" and view["day"] == 2)
            wait_for(call, lambda view: view["status"] == "ready" and view["day"] == 3 and view["missed_day"] == 2)
            client.configure_clock({"mode": "manual", "paused": True})
            wait_for(call, lambda view: view["status"] == "ready" and view["mode"] == "manual")
            client.skip_clock()
            wait_for(call, lambda view: view["status"] == "ready" and view["day"] == 4)
            client.reset("practice1.json")
            wait_for(call, lambda view: view["status"] == "ready" and view["day"] == 1)
            output["practice"] = dict(auto_closed_day=1, missed_day=2, skipped_day=3, reset_to_day=1)

        model = SlowFailedModel()
        with planner(client, model=model) as call:
            draft = wait_for(call, lambda view: view["status"] == "ready" and view["stream_connected"])
            failed = []
            for qty in range(140, 130, -1):
                start = time.monotonic()
                change(client, qty)
                draft = wait_for(call, lambda view: matches_edit(view, draft["revision"], qty))
                assert draft["model_fallback"]
                failed.append((time.monotonic() - start) * 1000)
            assert model.calls > 0
            output["model_failure"] = measured(failed, provider_calls=model.calls)

    denied = {}
    with simulator(practice=False) as client:
        for endpoint, call in {
            "/clock": lambda: client.configure_clock({"mode": "auto"}),
            "/clock/skip": client.skip_clock,
            "/inject": lambda: change(client, 20),
            "/reset": client.reset,
        }.items():
            try:
                call()
            except PlannerAPIError as exc:
                if exc.status != 403:
                    raise
                denied[endpoint] = exc.status
            else:
                raise AssertionError("Practice control was available with ALLOW_RESET=0")
        assert client.clock()["day"] == 1
        assert client.dry_run({"day": 1})["day"] == 1
    output["practice_disabled"] = denied
    return output


if __name__ == "__main__":
    print(json.dumps(audit(), indent=2, sort_keys=True))
