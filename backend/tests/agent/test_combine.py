import json
from pathlib import Path

import pytest

from app.agent.combine import run

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "askflow_integration.json"
COMBINE = json.loads(FIXTURE.read_text(encoding="utf-8"))["combine"]


@pytest.mark.parametrize("case", COMBINE["cases"], ids=lambda case: case["name"])
def test_combine_integration_cases(case):
    expected = case["expected"]
    seen = set()
    for _ in range(case.get("attempts", 1)):
        result, reason = run(case["plan"], COMBINE["refs"], seen)
        if expected.get("rejected"):
            assert result is None
            assert expected["reason_contains"] in reason
        else:
            assert reason == ""
            assert result is not None
            assert result["value"] == expected["value"]
            assert result["unit"] == expected["unit"]


@pytest.mark.parametrize(
    ("changes", "reason_fragment"),
    [
        ({"period": None}, "시점"),
        ({"value": float("nan")}, "유한하지 않은"),
        ({"value": True}, "정수가 아닌"),
    ],
)
def test_incomplete_lookup_facts_are_rejected(changes, reason_fragment):
    refs = {
        **COMBINE["refs"],
        "S4#1": {**COMBINE["refs"]["S4#1"], **changes},
    }
    result, reason = run({"op": "sum", "inputs": ["S1#1", "S4#1"]}, refs)
    assert result is None
    assert reason_fragment in reason


def test_rates_per_thousand_can_use_different_units():
    result, reason = run({"op": "per_1000", "inputs": ["S2#1", "S1#1"]}, COMBINE["refs"])
    assert reason == ""
    assert result is not None
    assert result["value"] == 200
