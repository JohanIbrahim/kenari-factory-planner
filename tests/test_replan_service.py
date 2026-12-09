import queue
import sys
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from commit_journal import CommitJournal
from planner_client import MasterData, PlannerAPIError
from planner_service import create_app
from replan_service import LATENCY_TARGET_MS, ReplanCoordinator


PLANNER = {"Authorization": "Bearer " + "p" * 32}
APPROVER = {"Authorization": "Bearer " + "a" * 32}


def wait_for(read, criteria, timeout=5):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        result = read()
        if criteria(result):
            return result
        time.sleep(.01)
    raise AssertionError(f"state did not converge: {result.get('status')}")


class FixtureClient:
    def __init__(self, app):
        self.app = app
        self.stream = queue.Queue()
        self.closed = threading.Event()
        self.master_calls = 0
        self.connections = 0
        self.commits = 0
        self.write = None
        self.warn_once = False

    def get(self, path):
        with self.app.test_client() as client:
            return client.get(path).get_json()

    def post(self, path, data):
        with self.app.test_client() as client:
            response = client.post(path, json=data)
            if response.status_code >= 400:
                raise PlannerAPIError("POST", path, "fixture rejection", response.status_code)
            return response.get_json()

    def master(self):
        self.master_calls += 1
        return MasterData(self.get("/master"))

    def briefing(self):
        return self.get("/briefing")

    def report(self):
        return self.get("/report")

    def dry_run(self, plan):
        result = self.post("/plan?dry_run=1", plan)
        if self.warn_once:
            self.warn_once = False
            result["warnings"].append("fixture warning")
        return result

    def commit(self, plan):
        self.commits += 1
        if self.write:
            return self.write(plan)
        return self.post("/plan", plan)

    def events(self, *, timeout):
        self.connections += 1
        yield "hello", {}
        while not self.closed.is_set():
            try:
                item = self.stream.get(timeout=.03)
            except queue.Empty:
                continue
            if item is None:
                return
            yield item

    def change(self, qty, *, notify=True):
        result = self.post("/inject", {
            "type": "change_order", "order_id": "O1000", "qty": qty,
            "message": {"from": "Sales", "channel": "email", "text": f"Reduce O1000 to {qty} units. Same due date."},
        })
        if notify:
            self.stream.put(("event_injected", {"id": result["id"], "day": self.briefing()["day"]}))


class ServiceTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
        try:
            import server
        finally:
            sys.path.pop(0)
        cls.server = server

    def setUp(self):
        original = self.server.state.copy()
        self.addCleanup(self.server.state.update, original)
        env = patch.dict("os.environ", {"ALLOW_RESET": "1"})
        env.start()
        self.addCleanup(env.stop)
        self.client = FixtureClient(self.server.app)
        self.addCleanup(self.client.closed.set)
        sim = self.server.Sim(dict(
            name="sse-fixture", days=5, stock=dict.fromkeys(self.server.M.MATERIALS, 2000), pos=[], events=[],
            orders=[dict(id="O1000", product="SA700", qty=70, due=2, penalty=300, received_day=0)],
        ))
        self.server.state.update(sim=sim, mode="manual", paused=False, submitted=False)
        self.server.state.pop("pending", None)

    def start(self, **settings):
        coordinator = ReplanCoordinator(self.client, debounce=.02, **settings)
        app = create_app(coordinator, "p" * 32, "a" * 32)
        self.addCleanup(coordinator.stop)
        coordinator.start()
        return coordinator, app

    @staticmethod
    def http(app, method, path, *, headers=PLANNER, body=None):
        with app.test_client() as client:
            response = client.open(path, method=method, headers=headers, json=body)
            return response.status_code, response.get_json()

    def ready(self, coordinator, *, day=None):
        return wait_for(coordinator.view, lambda view: view["status"] == "ready" and view["stream_connected"]
                        and (day is None or view["day"] == day))

    def test_access_controls_and_serial_manual_commit(self):
        coordinator, app = self.start()
        first = self.ready(coordinator)
        self.assertEqual(self.http(app, "GET", "/draft", headers={})[0], 401)
        self.assertEqual(self.http(app, "POST", "/commit", body={"revision": first["revision"]})[0], 403)
        self.assertEqual(self.http(app, "GET", "/draft")[1]["revision"], first["revision"])
        entered, release = threading.Event(), threading.Event()

        def write(plan):
            entered.set()
            if not release.wait(2):
                raise RuntimeError("fixture timed out")
            result = self.client.post("/plan", plan)
            self.client.stream.put(("day_started", {"day": 2}))
            return result

        self.client.write = write
        body = {"revision": first["revision"]}
        with ThreadPoolExecutor(2) as requests:
            pending = requests.submit(self.http, app, "POST", "/commit", headers=APPROVER, body=body)
            try:
                self.assertTrue(entered.wait(2))
                self.assertEqual(self.http(app, "POST", "/commit", headers=APPROVER, body=body),
                                 (409, {"error": "commit_in_progress"}))
            finally:
                release.set()
            self.assertEqual(pending.result()[1]["outcome"], "executed")
        self.assertEqual(self.client.commits, 1)
        self.ready(coordinator, day=2)
        self.assertEqual(self.http(app, "POST", "/commit", headers=APPROVER, body=body),
                         (409, {"error": "stale_revision"}))

    def test_auto_commit_and_same_day_events_become_read_only_advisories(self):
        self.client.post("/clock", {"mode": "auto", "paused": True, "day_seconds": 60})
        coordinator, app = self.start()
        first = self.ready(coordinator)
        status, result = self.http(app, "POST", "/commit", headers=APPROVER, body={"revision": first["revision"]})
        self.assertEqual((status, result["outcome"]), (202, "queued"))
        self.assertEqual(self.client.briefing()["day"], 1)
        advisory = wait_for(coordinator.view, lambda view: view["status"] == "advisory")
        self.client.change(20)
        revised = wait_for(coordinator.view, lambda view: view["status"] == "advisory"
                           and view["revision"] != advisory["revision"])
        self.assertFalse(revised["submit_allowed"])
        self.assertTrue(any("to 20 units" in line for line in revised["explanation"]["changes"]))
        self.assertEqual(self.http(app, "POST", "/commit", headers=APPROVER, body={"revision": revised["revision"]}),
                         (409, {"error": "auto_plan_already_submitted"}))
        self.client.post("/clock/skip", {})
        self.client.stream.put(("day_started", {"day": 2}))
        self.ready(coordinator, day=2)

    def test_upstream_stale_and_duplicate_are_not_retried(self):
        coordinator, app = self.start()
        first = self.ready(coordinator)

        def stale(plan):
            self.client.post("/clock/skip", {})
            return self.client.post("/plan", plan)

        self.client.write = stale
        self.assertEqual(self.http(app, "POST", "/commit", headers=APPROVER, body={"revision": first["revision"]})[1]["outcome"],
                         "stale")
        self.ready(coordinator, day=2)
        self.client.post("/clock", {"mode": "auto", "paused": True})
        self.client.stream.put(("clock", {}))
        auto = wait_for(coordinator.view, lambda view: view["status"] == "ready" and view["mode"] == "auto")

        def duplicate(plan):
            self.client.post("/plan", plan)
            return self.client.post("/plan", plan)

        self.client.write = duplicate
        self.assertEqual(self.http(app, "POST", "/commit", headers=APPROVER, body={"revision": auto["revision"]})[1]["outcome"],
                         "already_submitted")
        wait_for(coordinator.view, lambda view: view["status"] == "advisory")
        self.assertEqual(self.client.commits, 2)

    def test_timeout_guard_is_durable_until_operator_verification(self):
        with tempfile.TemporaryDirectory() as directory:
            path = str(Path(directory) / "commits.sqlite3")
            journal = CommitJournal(path, "fixture")
            coordinator, app = self.start(journal=journal)
            first = self.ready(coordinator)

            def lost(plan):
                raise PlannerAPIError("POST", "/plan", "untrusted detail secret-text")

            self.client.write = lost
            body = {"revision": first["revision"]}
            with self.assertLogs("replan_service", level="INFO") as captured:
                status, result = self.http(app, "POST", "/commit", headers=APPROVER, body=body)
            self.assertEqual((status, result["outcome"]), (503, "uncertain"))
            self.assertNotIn("secret-text", str(captured.output))
            other = CommitJournal(path, "fixture")
            self.assertEqual(other.pending()["revision"], first["revision"])
            self.assertFalse(other.reserve({"revision": "other"}))
            recovered = ReplanCoordinator(self.client, journal=other)
            self.assertEqual(recovered.view()["status"], "commit_uncertain")
            self.assertEqual(self.http(app, "POST", "/commit", headers=APPROVER, body=body),
                             (409, {"error": "commit_uncertain"}))
            self.assertEqual(self.client.commits, 1)
            resolved = self.http(app, "POST", "/resolve-commit", headers=APPROVER,
                                 body=dict(body, outcome="not_applied"))
            self.assertEqual(resolved[1]["outcome"], "operator_confirmed_not_applied")
            self.assertIsNone(journal.pending())
            self.assertNotEqual(self.ready(coordinator)["revision"], first["revision"])
            coordinator.stop()

    def test_lost_successful_response_reconciles_without_retrying(self):
        coordinator, app = self.start()
        first = self.ready(coordinator)

        def response_lost(plan):
            self.client.post("/plan", plan)
            raise PlannerAPIError("POST", "/plan", "response lost")

        self.client.write = response_lost
        result = self.http(app, "POST", "/commit", headers=APPROVER, body={"revision": first["revision"]})
        self.assertEqual(result[1]["outcome"], "uncertain")
        second = self.ready(coordinator, day=2)
        self.assertEqual(second["last_commit"]["outcome"], "day_advanced_unconfirmed")
        self.assertEqual(self.client.commits, 1)

    def test_lost_auto_response_reconciles_to_an_advisory(self):
        self.client.post("/clock", {"mode": "auto", "paused": True})
        coordinator, app = self.start()
        first = self.ready(coordinator)

        def response_lost(plan):
            self.client.post("/plan", plan)
            raise PlannerAPIError("POST", "/plan", "response lost")

        self.client.write = response_lost
        result = self.http(app, "POST", "/commit", headers=APPROVER, body={"revision": first["revision"]})
        self.assertEqual(result[1]["outcome"], "uncertain")
        advisory = wait_for(coordinator.view, lambda view: view["status"] == "advisory")
        self.assertEqual(advisory["day"], 1)
        self.assertEqual(advisory["last_commit"]["outcome"], "slot_occupied_unconfirmed")
        self.assertFalse(advisory["submit_allowed"])
        self.assertEqual(self.client.commits, 1)

    def test_coalesces_bursts_recovers_on_reconnect_and_caches_master(self):
        coordinator, _ = self.start()
        first = self.ready(coordinator)
        start = time.monotonic()
        for qty in range(60, 39, -1):
            self.client.change(qty, notify=False)
        for _ in range(60):
            self.client.stream.put(("event_injected", {"day": 1}))
        updated = wait_for(coordinator.view, lambda view: view["status"] == "ready"
                           and view["revision"] != first["revision"]
                           and any("at 40 units" in line for line in view["explanation"]["changes"]))
        self.assertLess((time.monotonic() - start) * 1000, LATENCY_TARGET_MS)
        self.assertEqual(coordinator.metrics()["queue_capacity"], 1)
        self.assertGreater(coordinator.metrics()["coalesced_events"], 0)
        self.assertEqual(self.client.master_calls, 1)
        self.client.change(35, notify=False)
        self.client.stream.put(None)
        wait_for(coordinator.view, lambda view: view["status"] == "ready" and self.client.connections >= 2
                 and view["revision"] != updated["revision"]
                 and any("at 35 units" in line for line in view["explanation"]["changes"]))
        self.client.stream.put(("plan_missed", {"day": 1}))
        wait_for(coordinator.view, lambda view: view["status"] == "ready" and view["missed_day"] == 1)
        self.client.post("/reset", {"scenario": "practice2.json"})
        self.client.stream.put(("reset", {"scenario": "practice2"}))
        wait_for(coordinator.view, lambda view: view["status"] == "ready" and self.client.master_calls == 2)
        self.assertIsNone(coordinator.view()["missed_day"])

    def test_model_failure_and_production_fallback_are_both_validated(self):
        class SlowModel:
            def extract(self, context, *, timeout):
                time.sleep(1.0)
                raise RuntimeError("private model diagnostics")

        self.client.change(20, notify=False)
        self.client.warn_once = True
        coordinator, _ = self.start(model=SlowModel())
        view = self.ready(coordinator)
        self.assertTrue(view["fallback"])
        self.assertTrue(view["model_fallback"])
        self.assertEqual(view["plan"]["purchases"], [])
        self.assertEqual(view["plan"]["overtime"], {})
        self.assertLess(view["latency_ms"], LATENCY_TARGET_MS)
        self.assertTrue(any("at 20 units" in line for line in view["explanation"]["changes"]))

    def test_workspace_evidence_diff_reject_and_approved_execution(self):
        coordinator, app = self.start()
        first = self.ready(coordinator)
        self.assertEqual(self.http(app, "GET", "/workspace", headers={})[0], 401)
        self.assertEqual(self.http(app, "GET", "/workspace")[1]["role"], "planner")
        evidence = "S2 DOWN from Day 1 through Day 2. Waiting for parts."
        self.client.post("/inject", dict(type="breakdown", station="S2", loss={"1": 480, "2": 480},
                                         message={"from": "Maintenance", "channel": "email", "text": evidence}))
        self.client.stream.put(("event_injected", {"day": 1}))
        changed = wait_for(coordinator.view, lambda view: view["status"] == "ready"
                           and view["revision"] != first["revision"])
        work = self.http(app, "GET", "/workspace")[1]["workspace"]
        self.assertEqual(work["events"][0]["sources"][0]["evidence"], evidence)
        station = next(item for item in work["machines"] if item["station"] == "S2")
        self.assertEqual((station["status"], station["return_day"], station["remaining"]), ("down", 3, 0))
        self.assertEqual(work["jobs"][0]["route"][-1]["good"], 0)
        self.assertTrue(any(item["item"] == "O1000 · S2" and item["after"] == 0 for item in work["diff"]["rows"]))
        self.assertTrue(any(item["drivers"] for item in work["materials"]))
        self.assertEqual(self.http(app, "POST", "/reject", headers=APPROVER, body={"revision": first["revision"]}),
                         (409, {"error": "stale_revision"}))
        decision = {"revision": changed["revision"]}
        self.assertEqual(self.http(app, "POST", "/reject", body=decision)[0], 403)
        self.assertEqual(self.http(app, "POST", "/reject", headers=APPROVER, body=decision)[1]["decision"], "rejected")
        self.assertEqual(coordinator.view()["status"], "rejected")
        self.assertEqual(self.client.commits, 0)
        coordinator.request_refresh()
        wait_for(coordinator.view, lambda view: view["status"] == "rejected")
        self.assertEqual(self.http(app, "POST", "/commit", headers=APPROVER, body=decision),
                         (409, {"error": "draft_rejected"}))
        self.client.change(30)
        latest = self.ready(coordinator)
        self.assertEqual(self.http(app, "POST", "/commit", headers=APPROVER,
                                   body={"revision": latest["revision"]})[1]["outcome"], "executed")
        self.ready(coordinator, day=2)
        audit = self.http(app, "GET", "/workspace")[1]
        self.assertEqual([item["decision"] for item in audit["decisions"]], ["approved", "rejected"])
        self.assertEqual(audit["accepted"]["outcome"], "executed")
        self.assertIsNotNone(audit["accepted"]["actual"])


if __name__ == "__main__":
    unittest.main()
