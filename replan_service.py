"""One shared event-driven planning coordinator per simulator."""

import logging
import math
import queue
import threading
import time
import uuid
from collections import deque
from dataclasses import asdict, dataclass

from inbox_harness import InboxHarness
from joint_planner import JointPlanner, ValidatedCandidate, _briefing_key
from model_budget import BudgetedModel
from planner_client import PlannerAPIError
from planner_view import build_workspace
from production_scheduler import PlanValidationError


LOGGER = logging.getLogger(__name__)
SIM_EVENTS = frozenset({"day_started", "event_injected", "plan_missed", "clock", "reset"})
LATENCY_TARGET_MS = 1500


class RequestRejected(RuntimeError):
    def __init__(self, code, status=409):
        super().__init__(code)
        self.code = code
        self.status = status


@dataclass(frozen=True)
class _VisibleDraft:
    revision: str
    generation: int
    candidate: ValidatedCandidate
    latency_ms: float
    fallback: bool
    model_fallback: bool
    workspace: dict


class ReplanCoordinator:
    def __init__(self, client, *, model=None, journal=None, debounce=.05, stream_timeout=20):
        self.client = client
        self.model = BudgetedModel(model) if model is not None else None
        self.journal = journal
        self.debounce = debounce
        self.stream_timeout = stream_timeout
        self._lock = threading.Lock()
        self._updates = threading.Condition(self._lock)
        self._version = 0
        self._commit_gate = threading.Lock()
        self._wake = queue.Queue(maxsize=1)
        self._stop = threading.Event()
        self._threads = ()
        self._generation = 0
        self._published_generation = None
        self._signals = set()
        self._pending_since = None
        self._draft = None
        self._finished = False
        self._failure = False
        self._connected = False
        self._submitting = False
        self._day = None
        self._mode = None
        self._missed_day = None
        self._uncertain = journal.pending() if journal is not None else None
        self._last_commit = (dict(self._uncertain, outcome="uncertain") if self._uncertain else None)
        self._accepted = None
        self._rejection = None
        self._decisions = deque(maxlen=32)
        self._latencies = deque(maxlen=256)
        self._event_count = self._coalesced = self._discarded = 0
        self._previous = None
        self._last_briefing = None
        self._scenario = None
        self._inbox = None
        self._joint = None

    def start(self):
        with self._lock:
            if self._threads:
                return
            self._threads = (
                threading.Thread(target=self._work, name="planner-replan", daemon=True),
                threading.Thread(target=self._listen, name="planner-events", daemon=True),
            )
            self._signal_locked("startup")
            for thread in self._threads:
                thread.start()

    def stop(self):
        self._stop.set()
        with self._updates:
            self._updates.notify_all()
        for thread in self._threads:
            thread.join(timeout=.5)

    def request_refresh(self):
        self._signal("requested")

    def _signal(self, kind, data=None):
        with self._lock:
            self._signal_locked(kind, data)

    def _signal_locked(self, kind, data=None):
        self._generation += 1
        if kind in SIM_EVENTS:
            self._event_count += 1
            self._coalesced += bool(self._signals & SIM_EVENTS)
        if kind == "reset":
            self._missed_day = None
        elif kind == "plan_missed" and data and type(data.get("day")) is int:
            self._missed_day = data["day"]
        if not self._signals:
            self._pending_since = time.monotonic()
            self._wake.put_nowait(None)
        self._signals.add(kind)
        self._notify_locked()

    def _notify_locked(self):
        self._version += 1
        self._updates.notify_all()

    def updates(self):
        """Yield only the latest workspace version and periodic keepalives."""
        seen = -1
        while not self._stop.is_set():
            with self._updates:
                self._updates.wait_for(lambda: seen != self._version or self._stop.is_set(), timeout=10)
                if self._stop.is_set():
                    return
                version = self._version if seen != self._version else None
                if version is not None:
                    seen = version
            yield version

    def _listen(self):
        delay = .15
        while not self._stop.is_set():
            try:
                for kind, data in self.client.events(timeout=self.stream_timeout):
                    if self._stop.is_set():
                        return
                    if kind == "hello":
                        delay = .15
                        with self._lock:
                            self._connected = True
                            self._signal_locked("reconnected")
                    elif kind in SIM_EVENTS:
                        self._signal(kind, data)
            except PlannerAPIError:
                LOGGER.info("simulator_event_stream_interrupted")
            if self._stop.is_set():
                return
            with self._lock:
                self._connected = False
                self._signal_locked("disconnected")
            self._stop.wait(delay)
            delay = min(delay * 2, 2)

    def _work(self):
        reset_pending = False
        backoff = .15
        while not self._stop.is_set():
            try:
                self._wake.get(timeout=.2)
            except queue.Empty:
                continue
            if self._stop.wait(self.debounce):
                return
            with self._lock:
                generation, signals, since = self._generation, self._signals, self._pending_since
                self._signals = set()
                self._pending_since = None
            reset_pending |= "reset" in signals
            try:
                briefing = self.client.briefing()
                reconnect = bool({"startup", "reconnected", "disconnected"} & signals)
                self._load_run(briefing, reset_pending, reconnect)
                reset_pending = False
                with self._lock:
                    if generation == self._generation and not self._submitting:
                        self._reconcile_commit(briefing)
                candidate, fallback, facts = self._build(briefing)
                if _briefing_key(self.client.briefing()) != _briefing_key(briefing):
                    self._signal("changed_during_refresh")
                with self._lock:
                    if self._discard_if_stale(generation, since):
                        continue
                workspace = (build_workspace(self._joint.master, briefing, facts, candidate, self._previous)
                             if candidate is not None else None)
                with self._lock:
                    if self._discard_if_stale(generation, since):
                        continue
                    self._failure = False
                    self._day = briefing["day"]
                    self._mode = briefing["clock"]["mode"]
                    self._finished = briefing["finished"]
                    self._published_generation = generation
                    self._previous = candidate
                    self._draft = None
                    if candidate is not None:
                        latency = round((time.monotonic() - since) * 1000, 2)
                        self._latencies.append(latency)
                        model_fallback = self.model is not None and self.model.used_fallback
                        rejection = self._rejection
                        revision = (rejection[2] if self._is_rejected(candidate) else uuid.uuid4().hex)
                        self._draft = _VisibleDraft(revision, generation, candidate, latency,
                                                    fallback, model_fallback, workspace)
                        LOGGER.info("draft_visible day=%s advisory=%s fallback=%s latency_ms=%.2f",
                                    self._day, candidate.advisory, fallback, latency)
                    self._notify_locked()
                backoff = .15
            except PlannerAPIError as exc:
                LOGGER.warning("draft_refresh_upstream_error status=%s", exc.status)
                backoff = self._retry(generation, since, backoff)
            except Exception as exc:
                LOGGER.error("draft_refresh_failed error_type=%s", type(exc).__name__)
                backoff = self._retry(generation, since, backoff)

    def _discard_if_stale(self, generation, since):
        if generation == self._generation and not self._submitting:
            return False
        self._discarded += 1
        if self._pending_since is not None:
            self._pending_since = min(since, self._pending_since)
        return True

    def _retry(self, generation, since, backoff):
        with self._lock:
            if generation == self._generation:
                self._failure = True
                self._notify_locked()
        if not self._stop.wait(backoff):
            with self._lock:
                if generation == self._generation:
                    self._signal_locked("retry")
                if self._pending_since is not None:
                    self._pending_since = min(since, self._pending_since)
        return min(backoff * 2, 2)

    def _load_run(self, briefing, reset, reconnect):
        old = self._last_briefing
        scenario = self._scenario
        if reset or reconnect or scenario is None:
            scenario = self.client.report()["scenario"]
        reset |= self._scenario is not None and self._scenario != scenario
        if old is not None:
            reset |= briefing["day"] < old["day"] or briefing["cost_so_far"] < old["cost_so_far"]
            if briefing["day"] == old["day"]:
                old_messages = {row["id"]: row for row in old["inbox"]}
                new_messages = {row["id"]: row for row in briefing["inbox"]}
                reset |= any(new_messages.get(key) != message for key, message in old_messages.items())
        if self._inbox is None or reset:
            master = self.client.master()
            inbox = InboxHarness(master, run_id=uuid.uuid4().hex, model=self.model, timeout=.45, retries=1)
            self._joint = JointPlanner(self.client, master=master)
            self._inbox = inbox
            self._previous = None
            if reset:
                with self._lock:
                    self._accepted = None
                    self._rejection = None
                    self._decisions.clear()
                    if self._uncertain:
                        self._finish_guard("reset")
        self._scenario, self._last_briefing = scenario, briefing

    def _build(self, briefing):
        if briefing["finished"]:
            return None, False, None
        if self.model is not None:
            self.model.begin_refresh()
        facts = self._inbox.ingest(briefing)
        options = dict(previous=self._previous, advisory=briefing["clock"]["plan_submitted_today"])
        fallback = False
        try:
            candidate = self._joint.prepare(briefing, facts, **options)
        except PlanValidationError:
            LOGGER.warning("draft_uses_conservative_rules")
            candidate = self._joint.prepare(briefing, facts, conservative=True, **options)
            fallback = True
        return candidate, fallback, facts

    def _finish_guard(self, outcome):
        record = self._uncertain
        if self.journal is not None:
            self.journal.clear(record)
        self._last_commit = dict(record, outcome=outcome)
        self._uncertain = None

    def _reconcile_commit(self, briefing):
        record = self._uncertain
        if record is None:
            return
        if record["scenario"] != self._scenario or briefing["day"] < record["day"]:
            self._finish_guard("reset")
        elif briefing["day"] > record["day"]:
            self._finish_guard("day_advanced_unconfirmed")
        elif briefing["clock"]["plan_submitted_today"]:
            self._finish_guard("slot_occupied_unconfirmed")

    def _is_rejected(self, candidate):
        return (self._rejection is not None
                and self._rejection[:2] == (candidate._briefing_json, candidate._plan_json))

    def view(self, *, workspace=False):
        with self._lock:
            draft = self._draft
            current = draft is not None and draft.generation == self._generation and not self._submitting
            if self._submitting:
                status = "submitting"
            elif self._uncertain:
                status = "commit_uncertain"
            elif current:
                if draft.candidate.advisory:
                    status = "advisory"
                else:
                    status = "rejected" if self._is_rejected(draft.candidate) else "ready"
            elif self._failure:
                status = "unavailable"
            elif self._finished and self._published_generation == self._generation:
                status = "finished"
            else:
                status = "refreshing"
            data = dict(status=status, day=self._day, mode=self._mode, stream_connected=self._connected,
                        missed_day=self._missed_day, last_commit=self._last_commit, submit_allowed=False,
                        scenario=self._scenario, version=self._version)
            if workspace:
                data.update(decisions=[decision.copy() for decision in self._decisions], accepted=self._accepted)
            if current:
                candidate = draft.candidate
                data.update(revision=draft.revision, fallback=draft.fallback, model_fallback=draft.model_fallback,
                            plan=candidate.plan,
                            explanation=asdict(candidate.explanation), latency_ms=draft.latency_ms,
                            submit_allowed=status == "ready")
                if workspace:
                    data["workspace"] = draft.workspace
                if candidate.advisory:
                    data["next_action"] = ("Today's plan is queued for close. Review this draft for changed "
                                           "requirements and use the next briefing to plan further action.")
            return data

    def metrics(self):
        with self._lock:
            samples = sorted(self._latencies)
            p95 = samples[math.ceil(.95 * len(samples)) - 1] if samples else None
            return dict(latency_target_ms=LATENCY_TARGET_MS, sample_count=len(samples), p95_ms=p95,
                        max_ms=max(samples, default=None), simulator_events=self._event_count,
                        coalesced_events=self._coalesced, stale_drafts_discarded=self._discarded,
                        queue_depth=self._wake.qsize(), queue_capacity=self._wake.maxsize)

    def commit(self, revision):
        if not self._commit_gate.acquire(blocking=False):
            raise RequestRejected("commit_in_progress")
        try:
            return self._commit(revision)
        finally:
            self._commit_gate.release()

    def _visible_for_action(self, revision):
        if self._uncertain is not None:
            raise RequestRejected("commit_uncertain")
        draft = self._draft
        if draft is None or draft.generation != self._generation or draft.revision != revision:
            raise RequestRejected("stale_revision")
        if draft.candidate.advisory:
            raise RequestRejected("auto_plan_already_submitted")
        if self._is_rejected(draft.candidate):
            raise RequestRejected("draft_rejected")
        return draft

    def reject(self, revision):
        if not self._commit_gate.acquire(blocking=False):
            raise RequestRejected("commit_in_progress")
        try:
            with self._lock:
                draft = self._visible_for_action(revision)
                self._rejection = (draft.candidate._briefing_json, draft.candidate._plan_json, revision)
                decision = dict(revision=revision, day=self._day, decision="rejected", simulator_outcome="not_sent")
                self._decisions.appendleft(decision)
                self._notify_locked()
                return decision.copy()
        finally:
            self._commit_gate.release()

    def _commit(self, revision):
        with self._lock:
            draft = self._visible_for_action(revision)
            record = dict(revision=revision, day=self._day, mode=self._mode, scenario=self._scenario)
            if self.journal is not None and not self.journal.reserve(record):
                self._uncertain = self.journal.pending()
                if self._uncertain:
                    self._last_commit = dict(self._uncertain, outcome="uncertain")
                self._signal_locked("commit_guard")
                raise RequestRejected("commit_in_progress")
            self._submitting = True
            joint = self._joint
            run = self._inbox
            decision = dict(revision=revision, day=self._day, decision="approved", simulator_outcome="pending")
            self._decisions.appendleft(decision)
            self._notify_locked()
        try:
            result = joint.submit(draft.candidate, approved=True)
            if record["mode"] == "auto":
                clock = result.get("clock", {})
                accepted = (result.get("accepted") is True and clock.get("day") == record["day"]
                            and clock.get("plan_submitted_today") is True)
                outcome, status = ("queued", 202) if accepted else ("uncertain", 503)
            else:
                outcome, status = ("executed", 200) if result == draft.candidate.dry_run else ("uncertain", 503)
        except PlanValidationError:
            outcome, status = "stale", 409
        except PlannerAPIError as exc:
            if exc.status == 400:
                outcome, status = "stale", 409
            elif exc.status == 409:
                outcome, status = "already_submitted", 409
            elif exc.method == "POST" and exc.path == "/plan" and (
                    exc.status is None or exc.status >= 500 or 200 <= exc.status < 300):
                outcome, status = "uncertain", 503
            else:
                outcome, status = "upstream_rejected", 503
        except Exception as exc:
            LOGGER.error("commit_result_unknown error_type=%s", type(exc).__name__)
            outcome, status = "uncertain", 503
        with self._lock:
            if outcome == "uncertain":
                self._uncertain = record
            elif self.journal is not None:
                try:
                    self.journal.clear(record)
                except Exception as exc:
                    LOGGER.error("commit_journal_error error_type=%s", type(exc).__name__)
                    self._uncertain = record
                    outcome, status = "uncertain", 503
            self._last_commit = dict(record, outcome=outcome)
            decision["simulator_outcome"] = outcome
            if outcome in {"executed", "queued"} and self._inbox is run:
                actual = ({key: result[key] for key in ("runs", "purchases", "capacity_used", "cost_so_far")}
                          if outcome == "executed" else None)
                self._accepted = dict(record, outcome=outcome, plan=draft.candidate.plan, actual=actual)
            self._submitting = False
            self._signal_locked("commit_outcome")
            LOGGER.info("commit_outcome day=%s mode=%s outcome=%s", record["day"], record["mode"], outcome)
            return self._last_commit, status

    def confirm_not_applied(self, revision):
        """Release an uncertain write only after independent operator verification."""
        if not self._commit_gate.acquire(blocking=False):
            raise RequestRejected("commit_in_progress")
        try:
            briefing = self.client.briefing()
            with self._lock:
                if self._uncertain is None or self._uncertain["revision"] != revision:
                    raise RequestRejected("no_matching_uncertain_commit")
                self._reconcile_commit(briefing)
                if self._uncertain is None:
                    self._signal_locked("commit_reconciled")
                    raise RequestRejected("day_or_slot_already_closed")
                self._finish_guard("operator_confirmed_not_applied")
                self._signal_locked("commit_reconciled")
                return self._last_commit
        finally:
            self._commit_gate.release()
