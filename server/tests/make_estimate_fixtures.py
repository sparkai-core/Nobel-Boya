"""Writes server/tests/fixtures/estimate_cases.json: random bills priced by server/estimate.py.

app/src/lib/estimate.test.ts prices the same inputs in the browser code and must get the same
result to the cent; test_estimate_fixtures.py checks this file is current.

    python server/tests/make_estimate_fixtures.py
"""
import json
import random
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import estimate  # noqa: E402

OUT = Path(__file__).resolve().parent / "fixtures" / "estimate_cases.json"
SECTIONS = ["sub", "frame", "rebar", "steel", "masonry", "roof", "finish", "elec", "plumb", "ext", "other"]
SEED = 20261208
N_CASES = 500


def _num(rng: random.Random, lo: float, hi: float, dp: int) -> float:
    return round(rng.uniform(lo, hi), dp)


def _tie(rng: random.Random):
    """A quantity and rate whose product ends in exactly 5 at the third decimal (the case floats get wrong)."""
    q = rng.randint(1, 99999) / 100 + 0.005 * rng.choice([0, 1])
    q = round(q, 3)
    r = rng.choice([27.5, 12.5, 2.5, 0.5, 17.5, 1.5, 4.65, 3.35])
    return q, r


def make_case(rng: random.Random, n: int) -> dict:
    buildings = [{"id": f"B{i + 1}", "az": f"Bina {i + 1}", "en": f"Building {i + 1}", "short": f"B{i + 1}"} for i in range(rng.randint(1, 3))]
    sections = [{"id": s, "az": s, "en": s} for s in rng.sample(SECTIONS, rng.randint(3, len(SECTIONS)))]
    rates = {}
    items = []
    n_items = rng.randint(0 if n % 50 == 0 else 1, 20)
    for i in range(n_items):
        key = f"r{rng.randint(1, 12)}"
        if key not in rates and rng.random() < 0.9:
            dp = rng.choice([0, 1, 2, 2, 2, 3, 4])
            rates[key] = {"unit": "m³", "rate": 0.0 if rng.random() < 0.08 else _num(rng, 0, 5000, dp), "en": key, "group": "G"}
        if rng.random() < 0.15:
            qty, r = _tie(rng)
            rates[key] = {"unit": "m³", "rate": r, "en": key, "group": "G"}
        else:
            dp = rng.choice([0, 1, 2, 3, 3])
            qty = 0.0 if rng.random() < 0.04 else _num(rng, 0, rng.choice([10, 1000, 100000, 2_000_000]), dp)
        items.append({
            "id": f"it-{i:03d}",
            "building": rng.choice(buildings)["id"],
            "section": rng.choice(sections)["id"] if rng.random() < 0.92 else rng.choice(["unknown", "other"]),
            "az": f"Sətir {i}",
            "en": f"Line {i}",
            "unit": rng.choice(["m³", "m²", "kg", "m", "ədəd"]),
            "qty": qty,
            "rate": key,
            "method": rng.choice(["schedule", "schedule", "derived", "image"]),
            "line": f"L{rng.randint(1, 4)}" if rng.random() < 0.25 else None,
            "src": [{"sheet": f"S-{rng.randint(1, 9)}", "role": rng.choice([None, None, "repeat", "area"])}],
        })
    line_groups = {f"L{k}": {"az": f"Qrup {k}", "en": f"Group {k}"} for k in range(1, 5) if rng.random() < 0.7}
    checks = []
    for c in range(rng.randint(0, 4)):
        if not items:
            break
        it = rng.choice(items)
        check = {"id": f"C-{c + 1:02d}", "items": [it["id"]]}
        if rng.random() < 0.6:
            check["fix"] = {"item": it["id"], "qty": _num(rng, 0, 5000, rng.choice([1, 2, 3]))}
        checks.append(check)
    adjustments = []
    for it in items:
        roll = rng.random()
        if roll < 0.1:
            adjustments.append({"kind": "qty_override", "target": it["id"], "value": {"qty": _num(rng, 0, 100000, rng.choice([0, 2, 3]))}, "reason": "r"})
        elif roll < 0.2:
            adjustments.append({"kind": "count", "target": it["id"], "value": {"count": rng.randint(1, 50)}, "reason": "r"})
    for c in checks:
        if rng.random() < 0.6:
            adjustments.append({"kind": "fix_accepted", "target": c["id"], "value": {}})
    for m in range(rng.choice([0, 0, 1, 3])):
        adjustments.append({"kind": "manual_line", "target": f"M-{m}", "reason": "measured",
                            "value": {"en": f"Manual {m}", "unit": "m³", "qty": _num(rng, 0, 5000, rng.choice([0, 2, 3])),
                                      "rate": _num(rng, 0, 500, rng.choice([0, 2, 4])), "section": "other", "building": ""}})
    rng.shuffle(adjustments)
    if rng.random() < 0.3:
        markups = None
    else:
        markups = [{"key": f"m{k}", "label": f"M{k}", "rate": round(rng.uniform(0, 0.3), rng.choice([2, 3, 4])),
                    "base": rng.choice(["running", "running", "works"])} for k in range(rng.randint(0, 5))]
    rate_overrides = {}
    if rng.random() < 0.2 and rates:
        for key in rng.sample(list(rates), min(2, len(rates))):
            rate_overrides[key] = _num(rng, 0, 900, rng.choice([0, 2]))
    return {"buildings": buildings, "sections": sections, "items": items, "rates": rates, "checks": checks,
            "lineGroups": line_groups, "adjustments": adjustments, "markups": markups, "rateOverrides": rate_overrides}


def expected(case: dict) -> dict:
    ds = {k: case[k] for k in ("buildings", "sections", "items", "rates", "checks", "lineGroups")}
    res = estimate.compute(ds, case["adjustments"], case["markups"], case["rateOverrides"])
    return {
        "total": res["total"],
        "works": res["works"],
        "subtotal": res["subtotal"],
        "manual": res["manual"]["total"],
        "unpriced": res["unpriced"],
        "chain": [[c["key"], c["base"], c["amount"], c["running"]] for c in res["chain"]],
        "lines": [[l["code"], l["qty"], l["rate"], l["amount"], l["adjusted"]] for l in res["lines"] + res["manual"]["lines"]],
        "buildings": [[b["code"], b["total"], [s["total"] for s in b["sections"]]] for b in res["buildings"]],
    }


def build() -> list:
    rng = random.Random(SEED)
    cases = []
    for n in range(N_CASES):
        case = make_case(rng, n)
        cases.append({"input": case, "expected": expected(case)})
    return cases


if __name__ == "__main__":
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(build(), ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    print(f"Wrote {N_CASES} cases to {OUT}")
