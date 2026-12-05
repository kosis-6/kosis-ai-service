import asyncio

import pytest

from app.services.calculation.plans import plan_entry

BIRTHS = {"span": "출생아 수", "dict": None, "question": "출생아 수", "candidates": []}
DEATHS = {"span": "사망자 수", "dict": None, "question": "사망자 수", "candidates": []}


@pytest.fixture
def calls(monkeypatch: pytest.MonkeyPatch) -> dict:
    seen: dict = {"plan": None, "spans": None, "targets": None}

    async def plan(question, spans, record):
        seen["spans"] = spans
        return seen["plan"]

    async def make_plan(plan, targets, parsed, question, trace=None):
        seen["targets"], seen["made"] = targets, plan
        return {"status": "ok", "plan": plan, "failed": [], "usable": None}

    monkeypatch.setattr(plan_entry.composite, "plan", plan)
    monkeypatch.setattr(plan_entry.plan_maker, "make_plan", make_plan)
    monkeypatch.setattr(plan_entry.plan_handoff, "to_handoff", lambda result, parsed: result)
    return seen


def run(targets, parsed=None, **kw):
    found = {"handoff": {"targets": targets}}
    return asyncio.run(plan_entry.plan_question("질문", parsed or {}, found, **kw))


def test_two_indicators_use_operation_plan_and_dictionary_names(calls):
    calls["plan"] = {"steps": [{"op": "get", "indicator": 0}, {"op": "get", "indicator": 1},
                               {"op": "combine", "a": 0, "b": 1, "how": "ratio"}]}  # fmt: skip
    trace: dict = {}
    out = run([BIRTHS, DEATHS], trace=trace)
    assert out["status"] == "ok"
    assert calls["spans"] == ["출생아 수", "사망자 수"]
    assert [t["dict"] for t in calls["targets"]] == ["출생아 수", "사망자 수"]
    assert trace["plan_entry"]["route"] == "plan"


def test_asked_regions_pin_all_regions_unless_ranked(calls):
    calls["plan"] = {"steps": [{"op": "get", "indicator": 0, "regions": "all"}]}
    run([BIRTHS], {"regions": ["부산"]})
    assert calls["made"]["steps"][0]["regions"] == ["부산"]
    calls["plan"] = {"steps": [{"op": "get", "indicator": 0, "regions": "all"},
                               {"op": "rank", "of": 0, "top": 3}]}  # fmt: skip
    run([BIRTHS], {"regions": ["부산"]})
    assert calls["made"]["steps"][0]["regions"] == "all"


def test_no_plan_with_one_region_falls_back_to_one_lookup(calls):
    trace: dict = {}
    run([{**BIRTHS, "span": None}], {"regions": ["부산"], "year": 2024, "indicator": "출생아 수"},
        trace=trace)  # fmt: skip
    assert trace["plan_entry"]["route"] == "single"
    assert calls["made"]["steps"] == [
        {"op": "get", "indicator": 0, "regions": ["부산"], "years": ["2024"]}
    ]
    assert calls["targets"][0]["span"] == "출생아 수"


def test_no_plan_with_two_regions_is_plan_failed(calls):
    out = run([BIRTHS], {"regions": ["부산", "대구"]})
    assert out == {"status": "cannot", "reason": "plan_failed", "failed": []}
    assert calls["targets"] is None


def test_no_indicator_found_is_no_table(calls):
    assert run([])["reason"] == "no_table"
    assert run([{**BIRTHS, "scope": "out"}])["reason"] == "no_table"
