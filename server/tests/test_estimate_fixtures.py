"""The shared calculation fixtures are current, and cover the cases that matter."""
import json
from pathlib import Path

from make_estimate_fixtures import OUT, build


def test_fixture_file_is_current():
    assert OUT.exists(), "run: python server/tests/make_estimate_fixtures.py"
    stored = json.loads(OUT.read_text(encoding="utf-8"))
    fresh = build()
    assert len(stored) == len(fresh) == 500
    for i, (a, b) in enumerate(zip(stored, fresh)):
        assert a["expected"] == b["expected"], f"case {i} changed: regenerate the fixtures and review why"


def test_fixtures_cover_ties_markups_and_edits():
    cases = json.loads(OUT.read_text(encoding="utf-8"))
    kinds = {a["kind"] for c in cases for a in c["input"]["adjustments"]}
    assert kinds == {"qty_override", "count", "fix_accepted", "manual_line"}
    assert any(c["input"]["markups"] == [] for c in cases)
    assert any(m["base"] == "works" for c in cases for m in (c["input"]["markups"] or []))
    assert any(not c["input"]["items"] for c in cases)
    assert any(c["expected"]["unpriced"] for c in cases)
    # products that end in exactly 5 at the third decimal, where float rounding goes wrong
    ties = 0
    for c in cases:
        rates = c["input"]["rates"]
        for it in c["input"]["items"]:
            r = rates.get(it["rate"], {}).get("rate") if isinstance(rates.get(it["rate"]), dict) else None
            if r is not None:
                from decimal import Decimal
                p = Decimal(repr(it["qty"])) * Decimal(repr(r))
                if (p * 1000) % 10 == 5 and p == p.quantize(Decimal("0.001")):
                    ties += 1
    assert ties >= 20, ties
