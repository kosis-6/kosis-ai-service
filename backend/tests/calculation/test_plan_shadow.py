import asyncio

import pytest

from app.core.config import get_settings
from app.services.calculation.plans import plan_maker, plan_shadow
from app.services.table_binding import dynamic_indicator
from app.services.table_binding.dynamic import dynamic_schema
from app.services.table_binding.dynamic.candidates import dynamic_handoff

DIMS = [
    dynamic_schema.Dim(0, "항목", {"T1": "가구-계", "T2": "반려동물보유가구-계"}),
    dynamic_schema.Dim(1, "시도", {"00": "전국", "11": "서울특별시"}),
    dynamic_schema.Dim(2, "가구원수", {"0": "계", "1": "1인", "2": "2인"}),
]

TARGET = {
    "span": "반려동물 가구",
    "question": "강아지나 고양이 키우는 집이 얼마나 돼?",
    "candidates": [{"tbl_id": "DT_PET", "tbl_nm": "반려동물 가구", "score": 1.0}],
}

PARSED = {"regions": [], "year": 2020, "sex": "계"}


def _picked(item: str) -> dict:
    step = {
        "op": "get",
        "indicator": 0,
        "regions": "all",
        "years": ["2020"],
        "table": "DT_PET",
        "item": item,
        "filters": {"c2_id": "0"},
        "bind": {"route": "search_llm"},
    }
    return {"status": "ok", "plan": {"steps": [step]}, "failed": [], "usable": [0]}


@pytest.fixture
def schema(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(dynamic_schema, "schema", lambda tbl_id: (DIMS, 1, "시도"))


def _compare(monkeypatch: pytest.MonkeyPatch, picked: dict, rule_cells: str) -> dict:
    async def make_plan(plan, targets, parsed, question, trace):
        assert plan["steps"][0]["op"] == "get"
        assert targets[0]["candidates"] == TARGET["candidates"]
        return picked

    monkeypatch.setattr(plan_maker, "make_plan", make_plan)
    steps = [{"tbl_id": "DT_PET", "status": "ok", "cells": rule_cells}]
    res = {"status": "ok", "result": {"value": 20926710}}
    trace: dict = {}
    asyncio.run(plan_shadow.compare(TARGET["question"], PARSED, TARGET, res, steps, trace))
    return trace[plan_shadow.KEY][0]


def test_compare_records_both_sides_when_they_agree(monkeypatch, schema) -> None:
    rec = _compare(monkeypatch, _picked("T2"), "시도 전국, 항목 반려동물보유가구-계, 가구원수 계")

    assert rec["rule"] == {
        "status": "ok",
        "tbl_id": "DT_PET",
        "cells": "시도 전국, 항목 반려동물보유가구-계, 가구원수 계",
        "value": 20926710,
    }
    assert rec["b"]["cells"] == "항목 반려동물보유가구-계, 가구원수 계"
    assert rec["b"]["route"] == "search_llm"
    assert (rec["same_table"], rec["same_cells"]) == (True, True)


def test_compare_marks_a_different_cell_in_the_same_table(monkeypatch, schema) -> None:
    rec = _compare(monkeypatch, _picked("T2"), "항목 가구-계, 가구원수 계")

    assert rec["b"]["cells"] == "항목 반려동물보유가구-계, 가구원수 계"
    assert (rec["same_table"], rec["same_cells"]) == (True, False)


def test_compare_leaves_out_dimensions_b_did_not_pick(monkeypatch, schema) -> None:
    picked = _picked("T2")
    picked["plan"]["steps"][0]["filters"] = {}

    rec = _compare(monkeypatch, picked, "항목 반려동물보유가구-계, 가구원수 계")

    assert rec["b"]["cells"] == f"항목 반려동물보유가구-계, 가구원수 {plan_shadow.UNPICKED}"
    assert rec["same_cells"] is True
    assert rec["b_unpicked"] == ["가구원수"]


def test_compare_keeps_b_failure_reason(monkeypatch, schema) -> None:
    failed = {
        "status": "cannot",
        "reason": "no_table",
        "plan": {"steps": [{"op": "get", "bind": {"route": "search_llm", "cannot": "no_table"}}]},
        "failed": [{"step": 0, "reason": "no_table", "detail": {"error": "no_pick"}}],
    }

    rec = _compare(monkeypatch, failed, "항목 가구-계")

    assert rec["b"] == {
        "status": "cannot",
        "reason": "no_table",
        "detail": {"error": "no_pick"},
        "route": "search_llm",
    }
    assert (rec["same_table"], rec["same_cells"]) == (None, None)


def test_compare_never_breaks_the_answer(monkeypatch) -> None:
    async def broken(*args):
        raise RuntimeError("LLM 서버 없음")

    monkeypatch.setattr(plan_maker, "make_plan", broken)
    trace: dict = {}

    asyncio.run(plan_shadow.compare("질문", PARSED, TARGET, None, [{"skip": "칸 없음"}], trace))

    rec = trace[plan_shadow.KEY][0]
    assert rec["rule"] == {"status": None, "skip": "칸 없음"}
    assert rec["b"] == {"status": "error", "error": "RuntimeError"}


@pytest.mark.parametrize("setting, calls", [("off", 0), ("shadow", 1)])
def test_handoff_records_only_when_the_setting_is_on(monkeypatch, setting, calls) -> None:
    monkeypatch.setattr(get_settings(), "plan_binding", setting)
    res = {"status": "ok", "result": {"status": "ok", "value": 1}}

    async def compute_target(question, parsed, found, target, trace):
        trace["dynamic"].append({"tbl_id": "DT_PET", "status": "ok", "cells": "항목 가구-계"})
        return res

    seen = []

    async def compare(question, parsed, target, got, steps, trace):
        seen.append((target, got, steps))

    monkeypatch.setattr(dynamic_indicator, "_compute_target", compute_target)
    monkeypatch.setattr(plan_shadow, "compare", compare)
    trace = {"dynamic": [{"tbl_id": "OLD", "skip": "앞선 계산"}]}
    found = {"handoff": {"status": "ok", "targets": [TARGET], "understanding": {}}}

    out = asyncio.run(dynamic_handoff.compute_from_handoff("질문", dict(PARSED), found, trace))

    assert out is res
    assert len(seen) == calls
    if calls:
        assert seen[0] == (TARGET, res, [trace["dynamic"][-1]])
