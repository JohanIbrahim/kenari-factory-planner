"""Deterministic English and mixed-Malay extraction when the model is unavailable."""

import re

from inbox_events import NEGATED_CANCELLATION, ORDER_ID, candidate, catalog_mentions, stated_days, station_mentions


NUMBER = r"(\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)"
DAY_COUNT = NUMBER + r"\s*(?:working\s+)?(?:days?|hari(?: kerja)?)\b"
DAY_RANGE = NUMBER + r"\s*(?:[-–—]|to|hingga|sampai|ke)\s*" + DAY_COUNT


def _find(pattern, text):
    match = re.search(pattern, text, re.I)
    return float(match[1].replace(",", "")) if match else None


def _single(values):
    return values[0] if len(values) == 1 else None


def _ids(text, catalog):
    return [key for key in catalog if re.search(rf"(?<![\w-]){re.escape(key)}(?![\w-])", text, re.I)]


def _order(text, order_id, product, days):
    if not NEGATED_CANCELLATION.search(text) and re.search(r"\b(?:cancel(?:led|ed|lation)?|batal(?:kan)?)\b", text, re.I):
        return candidate("cancelled_order", text, order_id=order_id, product=product)
    change = re.search(r"\b(?:reduce|increase|change[ds]?|amend(?:ed)?|revise[ds]?|reschedul\w*|"
                       r"push(?:ed)? (?:out|back)|bring forward|kurang(?:kan)?|tambah|ubah|tukar|tunda)\b", text, re.I)
    rush = re.search(r"\b(?:urgent|rush|priority\s+high|segera|kecemasan)\b", text, re.I)
    created = re.search(r"\b(?:new order|created|keyed in|pesanan baharu|order baru|diterima)\b", text, re.I)
    if not (change or rush or created):
        return None
    quantity = _find(r"\b(?:to|jadi|ke|kepada)\s+" + NUMBER + r"\s*(?:pcs|pieces?|units?|unit)\b", text)
    if quantity is None and (not change or not re.search(r"\b(?:from|daripada)\b", text, re.I)):
        quantity = _find(NUMBER + r"\s+(?:pcs|pieces?|units?|unit|" + re.escape(product or "∅") + r")\b", text)
        if quantity is None:
            quantity = _find(r"\b(?:qty|quantity|kuantiti)\s*[:=]?\s*(?:to\s+)?" + NUMBER, text)
    due = days[-1] if days and re.search(
        r"\b(?:by|due|ship|deadline|tarikh|sebelum|hantar|reschedul\w*|tunda|[dD]ay\s*\d+\s+to)\b", text, re.I
    ) else None
    kind = "changed_order" if change else "rush_order" if rush else "new_order"
    return candidate(kind, text, order_id=order_id, product=product,
                     qty=int(quantity) if quantity is not None and quantity.is_integer() else None, due_day=due)


def _ecn(text, master, product, days):
    start = days[-1] if days else None
    replace = re.search(r"\b(?:replace|switch|substitute|tukar|ganti)\b", text, re.I)
    if replace:
        materials = _ids(text[replace.end():], master.materials)
        # Catalog ordering is independent of the positions of the old and new part in the message.
        materials.sort(key=lambda key: re.search(rf"(?<![\w-]){re.escape(key)}(?![\w-])",
                                               text[replace.end():], re.I).start())
        if not 1 <= len(materials) <= 2:
            return candidate("ecn_replacement", text, product=product, start_day=start)
        old = materials[0] if len(materials) == 2 else None
        new = materials[-1]
        qty = _find(r"(?:use|at|with|guna)\s+" + NUMBER + r"\s*(?:x\s*)?" + re.escape(new) + r"(?![\w-])", text)
        if qty is None:
            qty = _find(re.escape(new) + r"(?![\w-])\s*\(?" + NUMBER + r"\s*(?:per unit|/unit|seunit)", text)
        return candidate("ecn_replacement", text, product=product, old_material=old, material=new,
                         qty=qty, start_day=start)
    material = _single(_ids(text, master.materials))
    qty = None
    if material:
        identifier = rf"(?<![\w-]){re.escape(material)}(?![\w-])"
        qty = _find(NUMBER + r"\s*(?:x\s+)?" + identifier + r"\s*(?:per unit|/unit|seunit)", text)
        if qty is None:
            qty = _find(identifier + r"[^.;]{0,55}?\b(?:to|ke|kepada|jadi)\s+" + NUMBER, text)
    return candidate("ecn_quantity_change", text, product=product, material=material, qty=qty, start_day=start)


def _supplier(text, supplier, message, calendar):
    arrivals = re.search(
        r"\b(?:arriv(?:e|ing|als?)|deliver(?:y|ies)\s+(?:for|from|on)|tiba|ketibaan)\b", text, re.I
    )
    days = stated_days(text[arrivals.start():] if arrivals else text, message.day, calendar)
    delay = _find(r"\b(?:delay(?:ed)?|pushed|slip|lewat|tunda)(?:\s+(?:by|about|roughly|sekitar|lebih kurang))*\s*\+?" + DAY_COUNT, text)
    if delay is None:
        delay = _find(r"\+\s*" + DAY_COUNT, text)
    if delay is None:
        delay = _find(r"\(" + DAY_COUNT + r"\)", text)
    if re.search(DAY_RANGE, text, re.I):
        delay = None
    open_ended = len(days) == 1 and bool(re.search(
        r"\b(?:arriving from|arrivals? from|deliver(?:y|ies) from|onward\w*|mulai|bermula)\b", text, re.I
    ))
    start = days[0] if days else None
    end = days[-1] if len(days) > 1 else None
    if start is not None and end is None and not open_ended and re.search(
            r"\b(?:scheduled (?:for|on)|due (?:on|hari)|deliver(?:y|ies) (?:for|on)|arriving on)\b", text, re.I):
        end = start
    return candidate("supplier_delay", text, supplier=supplier, start_day=start, end_day=end,
                     open_ended=open_ended, delay_days=delay)


def _failure(text, station, days, day):
    restored = bool(re.search(r"\b(?:already fixed|back online|restored|sudah (?:pulih|baik|dibaiki)|dibaiki pagi)\b", text, re.I))
    down = re.search(r"\b(?:down\b(?!\s+to\b)|offline|stopped|no capacity|rosak|mati|henti)\b", text, re.I)
    capacity = 0 if down else None
    if re.search(r"\b(?:half|separuh)\s+(?:capacity|kapasiti)", text, re.I):
        capacity = 0.5
    percent = _find(NUMBER + r"\s*%\s*(?:capacity|kapasiti)", text)
    if percent is not None:
        capacity = percent / 100
    repair_range = re.search(DAY_RANGE, text, re.I)
    repair = None if repair_range else _find(DAY_COUNT, text)
    low, high = (float(x.replace(",", "")) for x in repair_range.groups()) if repair_range else (None, None)
    hours = _find(NUMBER + r"\s*(?:hours?|hrs?|jam)\b", text)
    if not re.search(r"\b(?:lost|loss|hilang|kerugian|downtime)\b", text, re.I):
        hours = None
    if hours is not None and capacity == 0 and re.search(r"\btester\s*#\s*\d+", text, re.I):
        capacity = None
    if down and capacity not in (None, 0) and len(days) > 1:
        # One fallback fact cannot represent successive full and partial outage windows.
        return candidate("station_failure", text, station=station, start_day=days[0], confidence="low")
    start = days[0] if days and days[0] <= day else day
    if restored:
        end = start if start < day else day
    elif len(days) >= 2:
        start, end = days[0], days[-1]
    elif days == [day + 1] and re.search(r"\b(?:back|repair|fixed|pulih|baiki)\b", text, re.I):
        end = day
    elif days and re.search(r"\b(?:through|hingga|sampai)\s+(?:day|hari)\s+\d+", text, re.I):
        end = days[-1]
    elif days and days[0] > day:
        start = days[0]
        end = None
    else:
        end = start + int(repair) - 1 if repair and repair.is_integer() else None
    return candidate("station_failure", text, station=station, start_day=start, end_day=end,
                     repair_days=repair, repair_days_min=low, repair_days_max=high, lost_hours=hours,
                     capacity_fraction=capacity, restored=restored)


def extract_rules(message, master, known_orders):
    # Limit the candidate/evidence size. Oversized messages are sent to review by the harness.
    text = message.text.strip()
    if not text or len(text) > 1500:
        return []
    days = stated_days(text, message.day, master.calendar)
    product = _single(_ids(text, master.products))
    station = _single(station_mentions(text, master))
    supplier = _single(catalog_mentions(text, master.suppliers))
    material = _single(_ids(text, master.materials))
    observed_ids = _ids(text, known_orders)
    observed_upper = {key.upper() for key in observed_ids}
    order_id = _single(observed_ids + [
        match for match in dict.fromkeys(re.findall(ORDER_ID, text.upper())) if match not in observed_upper
    ])
    if order_id:
        order = _order(text, order_id, product, days)
        if order is not None:
            return [order]
    if re.search(r"\b(?:ECN|engineering change|perubahan BOM)\b", text, re.I):
        return [_ecn(text, master, product, days)]
    if supplier and re.search(r"\b(?:delay\w*|pushed|slip|lewat|tunda|customs)\b", text, re.I):
        return [_supplier(text, supplier, message, master.calendar)]
    if material and re.search(r"\b(?:quarantin\w*|quality hold|on hold|(?:di)?kuarantin\w*|tahan stok|ditahan)\b", text, re.I):
        quantities = {float(n.replace(",", "")) for n in
                      re.findall(NUMBER + r"\s*(?:pcs|pieces?|units?|unit|kg)\b", text, re.I)}
        qty = quantities.pop() if len(quantities) == 1 else None
        if qty is None:
            qty = _find(r"\b(?:qty|quantity|kuantiti)\s*[:=]?\s*" + NUMBER, text)
        start = days[0] if days else None
        return [candidate("quality_hold", text, material=material, qty=qty, start_day=start,
                          end_day=days[-1] if days else None)]
    if re.search(r"\b(?:yield|scrap|kadar lulus|kadar rosak)\b", text, re.I):
        rate = _find(NUMBER + r"\s*%", text)
        scrap = None if rate is None else (
            rate / 100 if re.search(r"\b(?:scrap|kadar rosak)\b", text, re.I) else (100 - rate) / 100
        )
        all_products = bool(re.search(r"\b(?:all (?:boards|products|models)|semua (?:produk|model|papan))\b", text, re.I))
        return [candidate("yield_drop", text, station=station, product=product, all_products=all_products,
                          scrap_fraction=scrap, start_day=days[0] if days else message.day,
                          end_day=days[-1] if len(days) > 1 else None)]
    if station and re.search(
            r"\b(?:fault|failed|down|offline|stopped|capacity|restored|fixed|rosak|mati|henti|kapasiti|pulih)\b", text, re.I):
        return [_failure(text, station, days, message.day)]
    return []
