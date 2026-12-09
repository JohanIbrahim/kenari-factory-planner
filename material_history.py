"""Working-day demand and supplier estimates from historical CSV files."""

import csv
import math
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Reliability:
    samples: int
    on_time_rate: float | None
    buffer_days: int
    basis: str


class MaterialHistory:
    """Empirical product demand by requested lead and supplier lateness by cohort."""

    def __init__(self, order_rows, supplier_rows):
        orders = defaultdict(int)
        order_days = []
        for row in order_rows:
            day = int(row["order_day"])
            qty = int(row["qty"])
            lead = int(row["requested_lead_days"])
            if qty <= 0 or lead < 0:
                raise ValueError("invalid historical order quantity or lead")
            order_days.append(day)
            orders[row["product"], lead] += qty
        self.working_days = max(order_days) - min(order_days) + 1 if order_days else 0
        self.units_per_day = {
            key: qty / self.working_days for key, qty in sorted(orders.items())
        }

        self._supplier = defaultdict(list)
        self._lead = defaultdict(list)
        self._material = defaultdict(list)
        for row in supplier_rows:
            promised = int(row["promised_lead_days"])
            actual = int(row["actual_lead_days"])
            if promised < 0 or actual < 0:
                raise ValueError("invalid historical supplier lead")
            supplier, material = row["supplier"], row["material"]
            delay = actual - promised
            self._material[supplier, material, promised].append(delay)
            self._lead[supplier, promised].append(delay)
            self._supplier[supplier].append(delay)

    @classmethod
    def load(cls, directory=None):
        directory = Path(directory) if directory is not None else Path(__file__).with_name("history")
        with (directory / "orders_history.csv").open(encoding="utf-8-sig", newline="") as orders:
            with (directory / "supplier_history.csv").open(encoding="utf-8-sig", newline="") as suppliers:
                return cls(csv.DictReader(orders), csv.DictReader(suppliers))

    def reliability(self, supplier, material, lead):
        """Use the 75th percentile lateness, pooling cohorts with fewer than five rows."""
        exact = self._material.get((supplier, material, lead), ())
        same_lead = self._lead.get((supplier, lead), ())
        if len(exact) >= 5:
            cohort, basis = exact, "material_and_lead"
        elif len(same_lead) >= 5:
            cohort, basis = same_lead, "supplier_and_lead"
        else:
            cohort, basis = self._supplier.get(supplier, ()), "supplier"
        if not cohort:
            return Reliability(0, None, 0, "unavailable")
        delays = sorted(cohort)
        buffer_days = max(0, delays[math.ceil(.75 * len(delays)) - 1])
        return Reliability(len(delays), sum(delay <= 0 for delay in delays) / len(delays), buffer_days, basis)
