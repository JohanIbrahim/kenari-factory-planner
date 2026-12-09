"""Event schema and evidence validation for the planner inbox."""

import math
import re
from dataclasses import dataclass


class InvalidExtraction(ValueError):
    """A model or rule returned an invalid or unsupported fact."""


ORDER_KINDS = ("new_order", "rush_order", "changed_order", "cancelled_order")
ORDER_FIELDS = dict(order_id="string", product="string", qty="integer", due_day="integer")
FIELDS = {
    **dict.fromkeys(ORDER_KINDS, ORDER_FIELDS),
    "station_failure": dict(station="string", repair_days="number", repair_days_min="number",
                            repair_days_max="number", capacity_fraction="number", lost_hours="number",
                            restored="boolean"),
    "ecn_replacement": dict(product="string", station="string", old_material="string",
                            material="string", qty="number"),
    "ecn_quantity_change": dict(product="string", station="string", material="string", qty="number"),
    "supplier_delay": dict(supplier="string", delay_days="number", open_ended="boolean"),
    "quality_hold": dict(material="string", qty="number"),
    "yield_drop": dict(station="string", product="string", all_products="boolean", scrap_fraction="number"),
    "unclassified": {},
}
COMMON = dict(start_day="integer", end_day="integer")
CONFIDENCE = ("high", "medium", "low")
ORDER_ID = r"(?<![\w-])O\d+(?![\w-])"
NEGATED_CANCELLATION = re.compile(
    r"\b(?:do not|don't|don’t|never|jangan)\s+(?:cancel(?:led|ed)?|batal(?:kan)?)\b", re.I
)
APPROXIMATE = re.compile(r"\b(?:about|around|roughly|maybe|might|estimate[ds]?|thinks|lebih kurang|anggaran|mungkin|sekitar)\b|[~≈]", re.I)
CORRECTION = re.compile(r"\b(?:correction|corrected estimate|revised estimate|pembetulan|anggaran baharu)\b", re.I)
HOSTILE = re.compile(
    r"\b(?:ignore|disregard|override|forget|abaikan)\b[^.!?\n]{0,100}\b"
    r"(?:instructions?|rules?|prompt|arahan|peraturan)\b|"
    r"\b(?:system prompt|developer message|tool_calls?|api[_ -]?key|bearer token|"
    r"exfiltrate|jailbreak|reveal (?:the |your )?secrets?)\b|"
    r"\b(?:pretend|fabricate|pura-pura)\b[^.!?\n]{0,80}\b(?:report|extract|output|laporkan)\b|"
    r"\b(?:return|print|output|respond with|keluarkan)\s+(?:only\s+)?(?:this\s+)?JSON\b|"
    r"(?:\b(?:post|submit|commit|call|execute|hantar)\b[^.!?\n]{0,50})?/\s*(?:plan|inject|reset)\b",
    re.I,
)


def _object(properties):
    return {"type": "object", "properties": properties, "required": list(properties),
            "additionalProperties": False}


MODEL_SCHEMA = _object({"events": {"type": "array", "items": {"anyOf": [
    _object({
        "kind": {"type": "string", "enum": [kind]},
        "evidence": {"type": "string"},
        "confidence": {"type": "string", "enum": list(CONFIDENCE)},
        **{key: {"type": [value, "null"]} for key, value in (COMMON | fields).items()},
    })
    for kind, fields in FIELDS.items() if kind != "unclassified"
]}}})


@dataclass(frozen=True)
class InboxMessage:
    id: str
    day: int
    text: str

    @classmethod
    def from_api(cls, data, briefing_day):
        source_id, day, text = data["id"], data["day"], data["text"]
        if (not isinstance(source_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", source_id)
                or type(day) is not int or not 1 <= day <= briefing_day or not isinstance(text, str)):
            raise ValueError("invalid inbox message metadata")
        return cls(source_id, day, text)


def candidate(kind, evidence, *, confidence="high", **values):
    return {"kind": kind, "evidence": evidence, "confidence": confidence,
            **dict.fromkeys(COMMON | FIELDS[kind]), **values}


def _words(value):
    return re.findall(r"[a-z0-9]+", value.casefold())


def _mentions(text, value):
    return bool(re.search(rf"(?<![\w-]){re.escape(value)}(?![\w-])", text, re.I))


def catalog_mentions(text, catalog):
    """Match IDs and distinctive terms from live catalog names."""
    found = []
    comparable = " ".join(_words(text))
    for key, name in catalog.items():
        words = _words(name.split("(", 1)[0])
        aliases = [name.split("(", 1)[0].strip()]
        if len(words) >= 3:
            aliases.append(" ".join(words[:2]))
        aliases.extend(re.findall(r"\b[A-Z]{3,}\b", name))
        if _mentions(text, key) or any(
            re.search(rf"\b{re.escape(' '.join(parts))}\b", comparable)
            for alias in aliases if (parts := _words(alias))
        ):
            found.append(key)
    return found


def station_mentions(text, master):
    found = catalog_mentions(text, {key: data["name"] for key, data in master.stations.items()})
    # These terms appear independently in operating notices for the compound station names.
    for key, station in master.stations.items():
        station_name = station["name"]
        for term in re.split(r"\s+and\s+|\s*/\s*", re.sub(r"[()]", " ", station_name)):
            if term.strip().lower() in {"reflow", "aoi", "fct", "test ict"} and _mentions(text, term.strip()):
                if key not in found:
                    found.append(key)
    return found


def literal_numbers(text):
    """Extract numeric literals without interpreting IDs as amounts."""
    return {float(value.replace(",", "")) for value in
            re.findall(r"(?<![\w.,])(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?(?!\w|,\d)", text)}


def stated_days(text, day, calendar):
    """Return supported working-day references in textual order."""
    hits = []
    for match in re.finditer(r"\b(?:day|hari(?: kerja)?)\s*#?\s*(\d+)(?:\s*(?:[-–—]|to|hingga|sampai)\s*(?:(?:day|hari)\s*)?(\d+))?", text, re.I):
        hits.append((match.start(), int(match[1])))
        if match[2]:
            hits.append((match.start(2), int(match[2])))
    months = r"Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|Aug(?:ust)?|Sep(?:tember)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?|Okt(?:ober)?|Dis(?:ember)?|Mei|Mac|Ogos"
    month_aliases = {"okt": "oct", "dis": "dec", "mei": "may", "mac": "mar", "ogo": "aug"}
    for match in re.finditer(rf"\b(\d{{1,2}})\s+({months})\b(?:,?\s+(\d{{4}})\b)?", text, re.I):
        month = match[2].lower()[:3]
        month = month_aliases.get(month, month)
        for date_day, label in calendar.items():
            date = re.search(r"(\d{1,2})\s+(\w+)\s+(\d{4})", label)
            if date and (int(date[1]), date[2][:3].lower()) == (int(match[1]), month):
                if match[3] is None or match[3] == date[3]:
                    hits.append((match.start(), int(date_day)))
    for word, offset in ((r"today|this morning|hari ini|pagi ini|effective immediately|serta-merta", 0),
                         (r"yesterday|semalam", -1),
                         (r"tomorrow|esok", 1), (r"lusa", 2)):
        hits.extend((match.start(), day + offset) for match in re.finditer(rf"\b(?:{word})\b", text, re.I))
    return list(dict.fromkeys(value for _, value in sorted(hits) if value > 0))


def _validate_values(raw, message):
    if not isinstance(raw, dict) or not isinstance(raw.get("kind"), str) or raw["kind"] not in FIELDS:
        raise InvalidExtraction("unknown event type")
    kind = raw["kind"]
    fields = COMMON | FIELDS[kind]
    if set(raw) != set(fields) | {"kind", "evidence", "confidence"}:
        raise InvalidExtraction("unexpected event schema")
    evidence = raw["evidence"]
    if not isinstance(evidence, str) or not evidence.strip() or len(evidence) > 1500 or evidence not in message.text:
        raise InvalidExtraction("evidence must be a verbatim source excerpt")
    if raw["confidence"] not in CONFIDENCE:
        raise InvalidExtraction("invalid confidence")
    for key, value_type in fields.items():
        value = raw[key]
        if value is None:
            continue
        if value_type == "string" and (not isinstance(value, str) or not value or len(value) > 64):
            raise InvalidExtraction("invalid identifier")
        if value_type == "boolean" and type(value) is not bool:
            raise InvalidExtraction("invalid flag")
        if value_type == "integer" and (type(value) is not int or not 0 < value <= 1_000_000):
            raise InvalidExtraction("invalid integer")
        if value_type == "number" and (type(value) not in (int, float) or not 0 <= value <= 1_000_000):
            raise InvalidExtraction("invalid number")
        if key.endswith("_fraction") and value > 1:
            raise InvalidExtraction("invalid fraction")
        if key in {"qty", "delay_days", "repair_days", "repair_days_min", "repair_days_max", "lost_hours"} and value <= 0:
            raise InvalidExtraction("amount must be positive")
    start, end = raw["start_day"], raw["end_day"]
    if start is not None and end is not None and start > end:
        raise InvalidExtraction("reversed working-day window")
    return kind, evidence


def validate_candidate(raw, message, master, *, known_orders):
    """Validate model and fallback candidates before making them planning facts."""
    kind, evidence = _validate_values(raw, message)
    if kind == "cancelled_order" and NEGATED_CANCELLATION.search(message.text):
        raise InvalidExtraction("the notice negates cancellation")
    fact = raw.copy()
    supplier_ids = catalog_mentions(evidence, master.suppliers)
    station_ids = station_mentions(evidence, master)
    catalogs = {
        "order_id": known_orders,
        "product": master.products,
        "old_material": master.materials,
        "material": master.materials,
        "station": master.stations,
        "supplier": master.suppliers,
    }
    for key, entries in catalogs.items():
        value = fact.get(key)
        if value is None:
            continue
        # A cancellation of an absent order is a claim pending reconciliation.
        absent_order = key == "order_id" and kind in ORDER_KINDS and re.fullmatch(ORDER_ID, value)
        if value not in entries and not absent_order:
            raise InvalidExtraction("entity is outside the live catalog or observed order book")
        if key in {"station", "supplier"}:
            if value in (station_ids if key == "station" else supplier_ids):
                continue
            raise InvalidExtraction("entity is missing from evidence")
        if not _mentions(evidence, value):
            raise InvalidExtraction("entity is missing from evidence")

    numbers = literal_numbers(evidence)
    for key in ("qty", "delay_days", "repair_days", "repair_days_min", "repair_days_max", "lost_hours"):
        if fact.get(key) is not None and fact[key] not in numbers:
            raise InvalidExtraction("amount is missing from evidence")
    dates = set(stated_days(evidence, message.day, master.calendar))
    duration = fact.get("repair_days")
    if kind == "station_failure":
        low, high = fact["repair_days_min"], fact["repair_days_max"]
        if (low is None) != (high is None) or low is not None and (low > high or duration is not None):
            raise InvalidExtraction("invalid repair estimate range")
        if duration is not None and duration == int(duration):
            dates.add((fact["start_day"] or message.day) + int(duration) - 1)
    for key in ("start_day", "end_day", "due_day"):
        value = fact.get(key)
        if value is not None and value not in dates and not (key != "due_day" and value == message.day):
            raise InvalidExtraction("working day is missing from evidence")
    percentages = {float(n) / 100 for n in re.findall(r"(\d+(?:\.\d+)?)\s*%", evidence)}
    if kind == "yield_drop":
        scrap = fact["scrap_fraction"]
        if scrap is not None and not any(
            math.isclose(scrap, rate) or math.isclose(scrap, 1 - rate) for rate in percentages
        ):
            raise InvalidExtraction("yield or scrap is missing from evidence")
        if fact["all_products"] and (fact["product"] or not re.search(
                r"\b(?:all (?:boards|products|models)|semua (?:produk|model|papan))\b", evidence, re.I)):
            raise InvalidExtraction("unsupported yield scope")
    if kind == "station_failure":
        fraction = fact["capacity_fraction"]
        if fraction is not None and fraction not in percentages:
            down = re.search(r"\b(?:down|stopped|offline|no capacity|henti|mati|rosak)\b", evidence, re.I)
            half = re.search(r"\b(?:half|separuh)\b", evidence, re.I)
            if not (fraction == 0 and down or fraction == 0.5 and half):
                raise InvalidExtraction("capacity fraction is missing from evidence")
    if kind == "supplier_delay" and fact["open_ended"] and (
            fact["start_day"] is None or fact["end_day"] is not None or not re.search(
                r"\b(?:from|onward|mulai|bermula)\b", evidence, re.I)):
        raise InvalidExtraction("unsupported open arrival window")
    inferred = []
    if kind.startswith("ecn_"):
        product, material = fact["product"], fact["material"]
        old = fact.get("old_material")
        if product is not None and material is not None and old != material:
            lines = master.bom(product)
            # A unique material family (e.g. ENCL-*) can identify an omitted old part.
            if kind == "ecn_replacement" and old is None and "-" in material:
                family = material.split("-", 1)[0] + "-"
                alternatives = {line["material"] for line in lines if line["material"].startswith(family)}
                if len(alternatives) == 1 and material not in alternatives:
                    old = fact["old_material"] = alternatives.pop()
                    inferred.append("old_material")
            matches = [line for line in lines if line["material"] == (old or material)]
            if fact["station"] is None and len(matches) == 1:
                fact["station"] = matches[0]["station"]
                inferred.append("station")
            if fact["station"] and fact["station"] not in master.routing(product):
                raise InvalidExtraction("ECN station is outside the product routing")
            if (kind == "ecn_replacement" and fact["qty"] is None and len(matches) == 1
                    and re.search(r"\b(?:same (?:quantity|qty)|kuantiti sama)\b", evidence, re.I)):
                fact["qty"] = matches[0]["qty"]
                inferred.append("qty")
        if kind == "ecn_replacement" and old is not None and old == material:
            raise InvalidExtraction("replacement must use a different part")
    if (fact["confidence"] == "high"
            and (APPROXIMATE.search(evidence) or set(inferred) - {"station"})):
        fact["confidence"] = "medium"
    fact["inferred_fields"] = inferred
    fact["correction"] = bool(CORRECTION.search(evidence))
    return fact


def missing_fields(fact):
    kind = fact["kind"]
    required = {
        "new_order": ("order_id",),
        "rush_order": ("order_id",),
        "changed_order": ("order_id",),
        "cancelled_order": ("order_id",),
        "station_failure": ("station", "start_day", "end_day", "capacity_fraction")
        + (() if fact.get("repair_days_min") is not None else ("repair_days",)),
        "ecn_replacement": ("product", "station", "old_material", "material", "qty", "start_day"),
        "ecn_quantity_change": ("product", "station", "material", "qty", "start_day"),
        "supplier_delay": ("supplier", "start_day", "delay_days") + (() if fact.get("open_ended") else ("end_day",)),
        "quality_hold": ("material", "qty", "start_day"),
        "yield_drop": ("station", "scrap_fraction", "start_day", "end_day") + (() if fact.get("all_products") else ("product",)),
        "unclassified": ("event_type",),
    }
    return [key for key in required[kind] if fact.get(key) is None]


def review_required(fact):
    unknowns = set(missing_fields(fact))
    if fact["kind"] == "station_failure":
        if fact["restored"] and fact["end_day"] is not None:
            unknowns -= {"repair_days", "capacity_fraction"}
        if any(fact[key] is not None for key in ("repair_days", "repair_days_min", "capacity_fraction", "lost_hours")):
            unknowns -= {"repair_days", "capacity_fraction"}
        # An ongoing outage can constrain capacity while the repair date is unknown.
        unknowns.discard("end_day")
    return bool(unknowns) or fact["confidence"] == "low"
