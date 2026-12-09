"""Bound the optional inbox model's share of event replan latency."""

import queue
import threading
import time

from inbox_harness import InvalidExtraction, ModelUnavailable


class BudgetedModel:
    """One in-flight call, a per-refresh deadline, and a cooldown on provider failure."""

    def __init__(self, model, *, budget=.45, cooldown=10):
        self.model = model
        self.budget = budget
        self.cooldown = cooldown
        self.deadline = 0
        self.retry_after = 0
        self.used_fallback = False
        self._slot = threading.Lock()

    def begin_refresh(self):
        self.deadline = time.monotonic() + self.budget
        self.used_fallback = False

    def extract(self, context, *, timeout):
        now = time.monotonic()
        wait = min(timeout, self.deadline - now)
        if wait <= 0 or now < self.retry_after or not self._slot.acquire(blocking=False):
            self.used_fallback = True
            raise ModelUnavailable("the inbox model is outside its latency budget")
        result = queue.Queue(maxsize=1)

        def run():
            try:
                result.put((True, self.model.extract(context, timeout=wait)))
            except InvalidExtraction:
                result.put((False, "invalid"))
            except Exception:
                result.put((False, "unavailable"))
            finally:
                self._slot.release()

        threading.Thread(target=run, name="inbox-model", daemon=True).start()
        try:
            ok, value = result.get(timeout=wait)
        except queue.Empty:
            ok, value = False, "unavailable"
        if ok:
            return value
        self.used_fallback = True
        if value == "invalid":
            raise InvalidExtraction("the inbox model returned invalid output")
        self.retry_after = time.monotonic() + self.cooldown
        raise ModelUnavailable("the inbox model is unavailable")
