"""HTTP interface for planners using the factory simulator.

Create a PlannerClient, load constraints with master(), then read briefing()
for the planning day. dry_run(plan) previews simulator execution and
commit(plan) submits it. Both require the day from that briefing.
"""

import json
from http.client import HTTPException
from urllib.error import HTTPError
from urllib.request import Request, urlopen


class PlannerAPIError(RuntimeError):
    """An HTTP, transport, or simulator error from a planner request."""

    def __init__(self, method, path, detail, status=None):
        self.status = status
        self.method = method
        self.path = path
        status_text = f" (HTTP {status})" if status is not None else ""
        super().__init__(f"{method} {path}{status_text}: {detail}")


class MasterData:
    """Station, product, purchasing, and calendar data from GET /master."""

    def __init__(self, payload):
        self.stations = payload["stations"]
        self.products = payload["products"]
        self.materials = payload["materials"]
        self.suppliers = payload["suppliers"]
        self.overtime = payload["overtime"]
        self.expedite = payload["expedite"]
        self.costs = payload["costs"]
        self.calendar = payload["calendar"]
        self.station_order = tuple(sorted(self.stations))

    def routing(self, product):
        """Return the product's station-to-minutes mapping in execution order."""
        routing = self.products[product]["routing_min_per_unit"]
        return {station: routing[station] for station in self.station_order if station in routing}

    def bom(self, product, station=None):
        """Return base BOM lines, optionally for a single consuming station."""
        return [
            line.copy() for line in self.products[product]["bom"]
            if station is None or line["station"] == station
        ]

    def supplier_options(self, material):
        """Return eligible suppliers with lead days, MOQ, multiple, and price factor."""
        return [option.copy() for option in self.materials[material]["supplier_options"]]


class PlannerClient:
    def __init__(self, base_url="http://localhost:8090", *, timeout=10):
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout

    def _request(self, method, path, body=None):
        headers = {"Accept": "application/json"}
        data = None
        if body is not None:
            headers["Content-Type"] = "application/json"
            data = json.dumps(body, allow_nan=False).encode("utf-8")
        request = Request(self.base_url + path, data=data, headers=headers, method=method)
        try:
            with urlopen(request, timeout=self.timeout) as response:
                status = response.status
                try:
                    payload = json.load(response)
                except ValueError as exc:
                    raise PlannerAPIError(method, path, "invalid JSON response", status) from exc
        except HTTPError as exc:
            with exc:
                try:
                    error = json.load(exc)
                except ValueError:
                    error = None
            detail = error.get("error", exc.reason) if isinstance(error, dict) else exc.reason
            raise PlannerAPIError(method, path, detail, exc.code) from exc
        except (OSError, HTTPException) as exc:
            raise PlannerAPIError(method, path, str(exc)) from exc

        if not isinstance(payload, dict):
            raise PlannerAPIError(method, path, "expected a JSON object", status)
        if "error" in payload:
            raise PlannerAPIError(method, path, payload["error"], status)
        return payload

    def master(self):
        return MasterData(self._request("GET", "/master"))

    def briefing(self):
        return self._request("GET", "/briefing")

    def report(self):
        return self._request("GET", "/report")

    def clock(self):
        return self._request("GET", "/clock")

    def configure_clock(self, settings):
        """Set mode, day_seconds, or paused through the practice clock control."""
        return self._request("POST", "/clock", settings)

    def skip_clock(self):
        return self._request("POST", "/clock/skip", {})

    def inject(self, event):
        return self._request("POST", "/inject", event)

    def reset(self, scenario=None):
        return self._request("POST", "/reset", {} if scenario is None else {"scenario": scenario})

    def events(self, *, timeout=20):
        """Read a single SSE connection. The caller decides when to reconnect."""
        path = "/events/stream"
        request = Request(self.base_url + path, headers={"Accept": "text/event-stream"})
        try:
            with urlopen(request, timeout=timeout) as response:
                if response.headers.get_content_type() != "text/event-stream":
                    raise PlannerAPIError("GET", path, "expected an event stream", response.status)
                event, data, size = "message", [], 0
                while line := response.readline(65_537):
                    size += len(line)
                    if size > 65_536:
                        raise PlannerAPIError("GET", path, "event frame exceeds limit")
                    line = line.decode("utf-8").rstrip("\r\n")
                    if not line:
                        if data:
                            payload = json.loads("\n".join(data))
                            if isinstance(payload, dict):
                                yield event, payload
                        event, data, size = "message", [], 0
                        continue
                    field, _, value = line.partition(":")
                    if field == "event":
                        event = value.removeprefix(" ")
                    elif field == "data":
                        data.append(value.removeprefix(" "))
        except HTTPError as exc:
            exc.close()
            raise PlannerAPIError("GET", path, "event stream was rejected", exc.code) from exc
        except (OSError, HTTPException, ValueError) as exc:
            raise PlannerAPIError("GET", path, "event stream interrupted") from exc

    def dry_run(self, plan):
        """Preview a plan's runs, purchases, warnings, and simulated costs."""
        return self._submit(plan, "/plan?dry_run=1")

    def commit(self, plan):
        """Execute in manual mode or queue in auto mode. A commit is never retried."""
        return self._submit(plan, "/plan")

    def _submit(self, plan, path):
        day = plan.get("day")
        if type(day) is not int or day < 1:
            raise ValueError("plan day must be a positive integer from the briefing")
        return self._request("POST", path, plan)
