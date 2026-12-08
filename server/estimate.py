"""Bill of quantities calculation.

The browser runs the same rules in app/src/lib/estimate.ts so totals update while typing;
the shared fixtures in server/tests/fixtures/estimate_cases.json keep the two identical to the cent.

Numbers are exact decimals built from the shortest text form of each input, and every rounding
is half away from zero:
- a line amount is quantity x rate, rounded to 0.01;
- section, building and works totals add the rounded line amounts;
- each mark-up is its base x rate, rounded to 0.01, and is added to the running total.

Effective quantity of a drawing item: manual override, else an accepted correction from a check,
else count x printed, else printed.
"""
from __future__ import annotations

import math
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

CENT = Decimal("0.01")
MILLI = Decimal("0.001")

ADJUSTMENT_KINDS = ("qty_override", "count", "fix_accepted", "manual_line")

DEFAULT_MARKUPS: List[Dict[str, Any]] = [
    {"key": "overheads", "label": "Overheads", "rate": 0.08, "base": "running"},
    {"key": "profit", "label": "Profit", "rate": 0.06, "base": "running"},
    {"key": "contingency", "label": "Contingency", "rate": 0.05, "base": "running"},
    {"key": "vat", "label": "VAT", "rate": 0.18, "base": "running"},
]


def dec(v: Any) -> Decimal:
    """Exact decimal of a JSON number or numeric string. Floats use their shortest text form."""
    if v is None or v == "" or isinstance(v, bool):
        return Decimal(0)
    if isinstance(v, Decimal):
        return v
    if isinstance(v, int):
        return Decimal(v)
    if isinstance(v, float):
        if not math.isfinite(v):
            return Decimal(0)
        return Decimal(repr(v))
    try:
        d = Decimal(str(v).strip())
    except (InvalidOperation, ValueError):
        return Decimal(0)
    return d if d.is_finite() else Decimal(0)


def q2(d: Decimal) -> Decimal:
    return d.quantize(CENT, rounding=ROUND_HALF_UP)


def q3(d: Decimal) -> Decimal:
    return d.quantize(MILLI, rounding=ROUND_HALF_UP)


def num(d: Decimal) -> float:
    return float(d)


def _rate_of(rates: Dict[str, Any], key: str) -> Decimal:
    r = rates.get(key)
    if isinstance(r, dict):
        return dec(r.get("rate"))
    return dec(r)


def adjustment_maps(adjustments: Iterable[Dict[str, Any]]):
    overrides: Dict[str, Dict[str, Any]] = {}
    counts: Dict[str, Decimal] = {}
    fixes: set = set()
    manual: List[Dict[str, Any]] = []
    for a in adjustments or []:
        kind, target, value = a.get("kind"), str(a.get("target") or ""), a.get("value") or {}
        if kind == "qty_override":
            overrides[target] = value
        elif kind == "count":
            counts[target] = dec(value.get("count"))
        elif kind == "fix_accepted":
            fixes.add(target)
        elif kind == "manual_line":
            manual.append({**value, "id": target, "reason": a.get("reason") or ""})
    return overrides, counts, fixes, manual


def checks_by_item(checks: Sequence[Dict[str, Any]]) -> Dict[str, List[Dict[str, Any]]]:
    out: Dict[str, List[Dict[str, Any]]] = {}
    for c in checks or []:
        for iid in c.get("items") or []:
            out.setdefault(iid, []).append(c)
    return out


def effective_qty(item: Dict[str, Any], overrides, counts, fixes, cmap) -> Tuple[Decimal, Optional[str]]:
    iid = item["id"]
    if iid in overrides:
        return dec(overrides[iid].get("qty")), "override"
    for c in cmap.get(iid, []):
        fix = c.get("fix")
        if fix and fix.get("item") == iid and c.get("id") in fixes:
            return dec(fix.get("qty")), "fix"
    if iid in counts:
        return dec(item.get("qty")) * counts[iid], "count"
    return dec(item.get("qty")), None


def compute(dataset: Dict[str, Any], adjustments: Sequence[Dict[str, Any]] = (),
            markups: Optional[Sequence[Dict[str, Any]]] = None,
            rate_overrides: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Price the bill. Returns buildings > sections > lines, the manual lines, the mark-up chain and totals."""
    markups = DEFAULT_MARKUPS if markups is None else markups
    rates = dataset.get("rates") or {}
    overrides_rate = rate_overrides or {}
    overrides, counts, fixes, manual = adjustment_maps(adjustments)
    cmap = checks_by_item(dataset.get("checks") or [])
    sections = dataset.get("sections") or []
    section_order = {s["id"]: i for i, s in enumerate(sections)}
    section_by_id = {s["id"]: s for s in sections}
    line_groups = dataset.get("lineGroups") or {}
    items = dataset.get("items") or []

    method_value = {"schedule": Decimal(0), "image": Decimal(0), "derived": Decimal(0), "manual": Decimal(0)}
    method_count = {"schedule": 0, "image": 0, "derived": 0, "manual": 0}
    buildings_out: List[Dict[str, Any]] = []
    lines_out: List[Dict[str, Any]] = []
    unpriced = 0

    def rate_for(key: str) -> Tuple[Decimal, Decimal]:
        sample = _rate_of(rates, key)
        if key in overrides_rate and overrides_rate[key] is not None:
            return dec(overrides_rate[key]), sample
        return sample, sample

    for b in dataset.get("buildings") or []:
        b_items = [i for i in items if i.get("building") == b["id"]]
        by_section: Dict[str, List[Dict[str, Any]]] = {}
        for it in b_items:
            by_section.setdefault(it.get("section") or "other", []).append(it)
        sec_ids = sorted(by_section.keys(), key=lambda s: section_order.get(s, 0))
        b_code = str(len(buildings_out) + 1)
        secs_out = []
        for si, sid in enumerate(sec_ids):
            sec = section_by_id.get(sid) or {"id": sid, "az": sid, "en": sid}
            s_code = f"{b_code}.{si + 1}"
            groups: List[List[Dict[str, Any]]] = []
            seen_groups: Dict[str, List[Dict[str, Any]]] = {}
            for it in by_section[sid]:
                ln = it.get("line")
                if ln:
                    if ln in seen_groups:
                        seen_groups[ln].append(it)
                    else:
                        g = [it]
                        seen_groups[ln] = g
                        groups.append(g)
                else:
                    groups.append([it])
            sec_lines = []
            for li, group in enumerate(groups):
                first = group[0]
                desc = line_groups.get(first.get("line") or "") if first.get("line") else None
                if not desc:
                    desc = {"az": first.get("az") or first.get("en") or "", "en": first.get("en") or first.get("az") or ""}
                q = Decimal(0)
                printed = Decimal(0)
                adjusted: Optional[str] = None
                count_val: Optional[Decimal] = None
                for it in group:
                    value, how = effective_qty(it, overrides, counts, fixes, cmap)
                    q += value
                    printed += dec(it.get("qty"))
                    if how:
                        adjusted = "override" if adjusted == "override" else how
                    if how == "count":
                        count_val = counts[it["id"]]
                rate_key = first.get("rate") or ""
                rate, sample = rate_for(rate_key)
                methods = {g.get("method") for g in group}
                method = first.get("method") if len(methods) == 1 else ("image" if "image" in methods else "derived")
                amount = q2(q * rate)
                merged = []
                for it in group:
                    for s in it.get("src") or []:
                        if s.get("sheet") and s["sheet"] not in merged and (s.get("role") in (None, "repeat")):
                            merged.append(s["sheet"])
                check_ids: List[str] = []
                for it in group:
                    for c in cmap.get(it["id"], []):
                        if c["id"] not in check_ids:
                            check_ids.append(c["id"])
                if rate == 0:
                    unpriced += 1
                line = {
                    "id": first.get("line") or first["id"],
                    "code": f"{s_code}.{li + 1}",
                    "building": b["id"],
                    "section": sid,
                    "az": desc.get("az", ""),
                    "en": desc.get("en", ""),
                    "unit": first.get("unit") or "",
                    "qty": num(q3(q)),
                    "printedQty": num(q3(printed)),
                    "rateKey": rate_key,
                    "rate": num(rate),
                    "sampleRate": num(sample),
                    "amount": num(amount),
                    "itemIds": [it["id"] for it in group],
                    "method": method,
                    "adjusted": adjusted,
                    "count": num(count_val) if count_val is not None else None,
                    "sheets": merged,
                    "checkIds": check_ids,
                    "manual": False,
                    "_amount": amount,
                }
                method_value[method if method in method_value else "derived"] += amount
                method_count[method if method in method_count else "derived"] += 1
                lines_out.append(line)
                sec_lines.append(line)
            secs_out.append({"id": sid, "code": s_code, "az": sec.get("az", sid), "en": sec.get("en", sid), "lines": sec_lines,
                             "_total": sum((l["_amount"] for l in sec_lines), Decimal(0))})
        buildings_out.append({"id": b["id"], "code": b_code, "az": b.get("az", ""), "en": b.get("en", ""), "short": b.get("short", ""),
                              "sections": secs_out, "_total": sum((s["_total"] for s in secs_out), Decimal(0))})

    manual_lines = []
    for mi, m in enumerate(manual):
        q = dec(m.get("qty"))
        rate = dec(m.get("rate"))
        amount = q2(q * rate)
        if rate == 0:
            unpriced += 1
        line = {
            "id": m["id"],
            "code": f"M.{mi + 1}",
            "building": m.get("building") or "",
            "section": m.get("section") or "other",
            "az": m.get("az") or m.get("en") or "",
            "en": m.get("en") or m.get("az") or "",
            "unit": m.get("unit") or "",
            "qty": num(q3(q)),
            "printedQty": 0.0,
            "rateKey": "",
            "rate": num(rate),
            "sampleRate": num(rate),
            "amount": num(amount),
            "itemIds": [],
            "method": "manual",
            "adjusted": None,
            "count": None,
            "sheets": [],
            "checkIds": [],
            "manual": True,
            "reason": m.get("reason") or "",
            "_amount": amount,
        }
        method_value["manual"] += amount
        method_count["manual"] += 1
        manual_lines.append(line)

    works = sum((b["_total"] for b in buildings_out), Decimal(0))
    manual_total = sum((l["_amount"] for l in manual_lines), Decimal(0))
    subtotal = works + manual_total
    running = subtotal
    chain = [{"key": "works", "label": "Measured works", "rate": None, "base": num(works), "amount": num(works), "running": num(works)}]
    if manual_lines:
        chain.append({"key": "manual", "label": "Manual lines", "rate": None, "base": num(manual_total), "amount": num(manual_total), "running": num(subtotal)})
    for m in markups:
        r = dec(m.get("rate"))
        base = subtotal if m.get("base") == "works" else running
        amount = q2(base * r)
        running = q2(running + amount)
        chain.append({"key": m.get("key"), "label": m.get("label") or m.get("key"), "rate": num(r), "baseKind": m.get("base") or "running",
                      "base": num(base), "amount": num(amount), "running": num(running)})

    for b in buildings_out:
        for s in b["sections"]:
            s["total"] = num(s.pop("_total"))
            for l in s["lines"]:
                l.pop("_amount", None)
        b["total"] = num(b.pop("_total"))
    for l in manual_lines:
        l.pop("_amount", None)

    return {
        "buildings": buildings_out,
        "lines": lines_out,
        "manual": {"lines": manual_lines, "total": num(manual_total)},
        "works": num(works),
        "subtotal": num(subtotal),
        "chain": chain,
        "total": num(running),
        "unpriced": unpriced,
        "methodValue": {k: num(v) for k, v in method_value.items()},
        "methodCount": method_count,
    }


def effective_dataset(dataset: Dict[str, Any], adjustments: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    """A copy of the dataset whose items carry their effective quantities, plus manual lines as items.

    Used by the client bill comparison so it compares what the bill actually holds.
    """
    overrides, counts, fixes, manual = adjustment_maps(adjustments)
    cmap = checks_by_item(dataset.get("checks") or [])
    items = []
    for it in dataset.get("items") or []:
        value, _ = effective_qty(it, overrides, counts, fixes, cmap)
        items.append({**it, "qty": float(value)})
    rates = dict(dataset.get("rates") or {})
    for m in manual:
        key = f"manual:{m['id']}"
        rates[key] = {"unit": m.get("unit") or "", "rate": float(dec(m.get("rate"))), "en": m.get("en") or "", "group": "Manual lines"}
        items.append({"id": m["id"], "building": m.get("building") or "", "section": m.get("section") or "other",
                      "az": m.get("az") or m.get("en") or "", "en": m.get("en") or m.get("az") or "", "unit": m.get("unit") or "",
                      "qty": float(dec(m.get("qty"))), "rate": key, "src": [], "method": "manual"})
    return {**dataset, "items": items, "rates": rates}
