import asyncio

import pytest

from app.services.calculation.plans import (
    bound_answer,
    bound_lookup,
    plan_entry,
    plan_handoff,
    plan_ops,
    plan_search_binding,
)
from app.services.statistics import indicators, lookup
from app.services.table_binding.dynamic import dynamic_schema


def test_bound_plan_executes_named_ratio_steps_then_ranks(monkeypatch):
    parsed = {"type": "rank", "year": 2025, "level": "시군구"}
    bound = {
        "status": "ok",
        "plan": {
            "steps": [
                {
                    "op": "get",
                    "table": "DT_TEST",
                    "item": "Y",
                    "label": "청소년 인구",
                    "unit": "명",
                    "regions": "all",
                    "years": ["2025"],
                },
                {
                    "op": "get",
                    "table": "DT_TEST",
                    "item": "A",
                    "label": "전체 인구",
                    "unit": "명",
                    "regions": "all",
                    "years": ["2025"],
                },
                {"op": "combine", "how": "ratio", "numerator": 0, "denominator": 1, "scale": 100},
                {"op": "rank", "of": 2, "top": 2},
            ],
            "answer": {"step": 3},
        },
    }

    async def plan(question, actual, found, trace):
        return plan_handoff.to_handoff(bound, actual)

    dims = [
        dynamic_schema.Dim(0, "항목", {"Y": "청소년 인구", "A": "전체 인구"}),
        dynamic_schema.Dim(1, "시군구", {"1": "시 A", "2": "시 B"}),
    ]
    reads = []
    population = {"Y": [90, 40], "A": [1000, 200]}

    def rank(spec, year, **kw):
        item = spec["sources"][0]["item_id"]
        reads.append((item, year, kw["level"]))
        return {
            "status": "ok",
            "unit": "명",
            "tbl_id": "DT_TEST",
            "source": "청소년 인구 표",
            "basis": "인구총조사",
            "ranking": [
                {"region": name, "value": value}
                for name, value in zip(("시 A", "시 B"), population[item], strict=True)
            ],
        }

    monkeypatch.setattr(plan_entry, "plan_question", plan)
    monkeypatch.setattr(dynamic_schema, "schema", lambda tid: (dims, 1, "시군구"))
    monkeypatch.setattr(dynamic_schema, "_unit", lambda *args: ("명", True))
    monkeypatch.setattr(lookup, "rank", rank)
    out = asyncio.run(bound_answer.answer("2025년 청소년 인구 비율 시군구별 순위", parsed, {}, {}))

    assert out["status"] == "ok"
    assert reads == [("Y", 2025, "시군구"), ("A", 2025, "시군구")]
    assert out["result"]["unit"] == "%"
    assert [(r["region"], r["value"]) for r in out["result"]["ranking"]] == [
        ("시 B", 20.0),
        ("시 A", 9.0),
    ]
    assert out["sources"][0]["tbl_id"] == "DT_TEST"

    population["A"] = [0, 0]
    out = asyncio.run(bound_answer.answer("2025년 청소년 인구 비율 시군구별 순위", parsed, {}, {}))
    assert out["result"]["plan_reason"] == "zero_denominator"


def test_bound_lookup_uses_resolved_conditions_and_rejects_an_unselected_axis(monkeypatch):
    handoff = {
        "status": "ok",
        "steps": [{"op": "lookup", "id": "pop", "table_id": "DT_TEST", "item_id": "P"}],
        "common": {"region": "부산", "year": 2024},
        "answer_step": "pop",
    }
    parsed = {"type": "value", "year": 2023, "regions": ["서울"]}
    plan, _ = bound_answer.execution_plan(handoff, parsed)
    assert plan["steps"] == [{"op": "get", "indicator": 0, "regions": ["서울"], "years": ["2023"]}]

    async def chosen(*args):
        return handoff

    def no_lookup(*args, **kwargs):
        raise AssertionError("분류를 확정하지 못한 계획으로 수치를 조회했습니다")

    dims = [
        dynamic_schema.Dim(0, "항목", {"P": "출생아 수"}),
        dynamic_schema.Dim(1, "지역", {"11": "서울"}),
        dynamic_schema.Dim(2, "성별", {"0": "계", "1": "남자", "2": "여자"}),
    ]
    monkeypatch.setattr(plan_entry, "plan_question", chosen)
    monkeypatch.setattr(dynamic_schema, "schema", lambda tid: (dims, 1, "시도"))
    monkeypatch.setattr(lookup, "value", no_lookup)
    result = asyncio.run(bound_answer.answer("2023년 서울 출생아 수", parsed, {}, {}))
    assert result["status"] == "missing_data"
    assert result["result"]["plan_reason"] == "category_unsupported"


@pytest.mark.parametrize("correct_on_retry", [True, False])
def test_overwide_age_pick_retries_before_calculation(monkeypatch, correct_on_retry):
    question = "2023년 서울 20대 1인 가구 수"
    parsed = {"type": "value", "year": 2023, "regions": ["서울"], "ages": [[20, 29]]}
    found = {
        "handoff": {
            "status": "ok",
            "targets": [{"span": "1인 가구 수", "candidates": [{"tbl_id": "DT_1PL1502"}]}],
        },
    }
    dims = [
        dynamic_schema.Dim(0, "항목", {"T00": "1인 가구 수"}),
        dynamic_schema.Dim(1, "지역", {"11": "서울"}),
        dynamic_schema.Dim(2, "연령별", {"025": "20~24세", "030": "25~29세", "035": "30~34세"}),
    ]
    prompts, queried, trace = [], [], {}

    async def plan(text):
        return {"steps": [{"op": "get", "indicator": 0, "years": ["2023"]}], "answer": {"step": 0}}

    async def pick(text):
        prompts.append(text)
        codes = ["025", "030"]
        if len(prompts) == 1 or not correct_on_retry:
            codes.append("035")
        return {"table": "DT_1PL1502", "item": "T00", "filters": {"c2_id": codes}}

    def value(spec, region, year, sex, ages):
        source = spec["sources"][0]
        codes = source["filters"]["c2_id"]
        queried.append(codes)
        assert source["complete_dims"] == [2]
        counts = {"025": 12, "030": 34, "035": 56}
        return {
            "status": "ok",
            "region": region,
            "value": sum(counts[c] for c in codes),
            "unit": "가구",
            "tbl_id": "DT_1PL1502",
            "source": "1인 가구",
            "basis": "인구총조사",
        }

    monkeypatch.setattr(indicators, "spec", lambda name: None)
    monkeypatch.setattr(indicators, "_region_names", lambda: ["서울"])
    monkeypatch.setattr(
        indicators,
        "resolve_region",
        lambda name, *args, **kwargs: {"status": "ok", "kind": "시도", "display": name},
    )
    monkeypatch.setattr(dynamic_schema, "schema", lambda tid: (dims, 1, "시도"))
    monkeypatch.setattr(dynamic_schema, "_unit", lambda *args: ("가구", True))
    monkeypatch.setattr(plan_ops, "_ask", plan)
    monkeypatch.setattr(plan_search_binding, "_ask", pick)
    monkeypatch.setattr(lookup, "value", value)
    monkeypatch.setattr(bound_lookup, "_selected_units", lambda *args: {"가구"})

    result = asyncio.run(bound_answer.answer(question, parsed, found, trace))
    assert len(prompts) == 2
    assert "코드 035" in prompts[1]
    if correct_on_retry:
        assert result["status"] == "ok"
        assert result["result"]["value"] == 46
        assert queried == [["025", "030"]]
    else:
        assert result["status"] == "missing_data"
        assert result["result"]["plan_reason"] == "category_unsupported"
        assert queried == []


def test_different_units_are_rejected_before_lookup(monkeypatch):
    dims = [dynamic_schema.Dim(0, "항목", {"A": "인구수", "B": "인구 비율"})]
    monkeypatch.setattr(dynamic_schema, "schema", lambda tid: (dims, None, "전국"))
    monkeypatch.setattr(bound_lookup, "_selected_units", lambda *args: {"명", "%"})

    def unexpected_lookup(*args):
        pytest.fail("단위가 다른 칸을 조회했습니다")

    monkeypatch.setattr(lookup, "value", unexpected_lookup)
    step = {"op": "lookup", "table_id": "T", "item_id": ["A", "B"]}
    with pytest.raises(bound_lookup.PlanError) as exc:
        bound_lookup.read(step, ["전국"], ["2023"], "계", {})
    assert exc.value.code == "unit_mismatch"


def test_rank_plan_with_latest_cannot_bypass_resolved_year(monkeypatch):
    async def plan(*args):
        return {
            "status": "ok",
            "answer_step": "rank",
            "steps": [
                {"id": "value", "op": "lookup", "years": ["latest"], "regions": "all"},
                {"id": "rank", "op": "rank", "of": "value", "top": 3},
            ],
        }

    monkeypatch.setattr(plan_entry, "plan_question", plan)
    result = asyncio.run(bound_answer.answer("2023년 출생아 수 순위", {"year": 2023}, {}, {}))
    assert result["result"]["plan_reason"] == "period_unsupported"
