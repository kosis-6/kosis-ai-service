"""답 쓰기: 상태 정하기 · 숫자 대조 · 정형 문장 (LLM 없이, 값은 지어낸 것)."""

import asyncio

import pytest

from app.askflow import llm
from app.askflow.nodes import answer as node


@pytest.fixture(autouse=True)
def no_table_db(monkeypatch):
    """표 안내 목록(_guide)은 DB를 읽으므로 시험에서는 빈 목록"""

    async def guide(state):
        return "", []

    monkeypatch.setattr(node, "_guide", guide)


SHOWN = [
    {
        "from": "s1",
        "label": "인구",
        "cells": [
            {"region": "가도", "period": 2025, "label": None, "value": 12345.0, "text": "12,345명"},
            {"region": "나도", "period": 202611, "label": None, "value": 2.391954, "text": "2.4%"},
        ],
    }
]


def state(**kw):
    base = {
        "route": {"route": "numeric", "question_full": "가도 인구"},
        "pick": {"tbl_id": "T"},
        "plan": {"status": "ready", "restated": "가도의 인구"},
        "plan_errors": [],
        "facts": {
            "shown": SHOWN,
            "values": {},
            "changed": ["v: 1965년 자료가 없어 1970 값"],
            "missing": [],
        },
    }
    return {**base, **kw}


def test_status_of_each_path():
    assert node.status_of(state()) == "answered"
    assert node.status_of(state(route={"route": "refuse_causal"})) == "refused"
    assert node.status_of(state(route={"route": "clarify", "ask": "어디?"})) == "clarify"
    assert node.status_of(state(pick={"tbl_id": None})) == "refused"
    assert node.status_of(state(plan={"status": "clarify"})) == "clarify"
    assert node.status_of(state(plan_errors=["x"])) == "failed"
    assert node.status_of(state(facts={"shown": []})) == "failed"


def test_mask_fill_and_josa():
    from app.askflow.nodes import answer_guard as g

    masked, slots = g.mask("가도 12,345명, 나도 2.4%, 2026년 11월, 표 DT_1B04006")
    assert "12,345" not in masked and "DT_1B04006" in masked  # 표 id 는 안 가림
    k = next(k for k, v in slots.items() if v == "12,345명")
    assert g.fill("인구는 {" + k + "}이다", slots) == "인구는 12,345명이다"
    assert g.fill("{" + k + "}가 많다", slots) == "12,345명이 많다"  # 받침 맞춤
    assert g.remask("12,345명입니다", slots) == "{" + k + "}입니다"
    assert g.slot_problems("{99} 그리고 777명, 3곳", slots)  # 없는 자리표시자 · 밖의 숫자
    assert g.slot_problems("{1} 1위 3곳", slots) == []


def test_direction_flip():
    from app.askflow.nodes import answer_guard as g

    st = {
        "plan": {"steps": [{"id": "s1", "op": "change"}]},
        "facts": {"shown": [{"from": "s1", "cells": [{"value": -5.0}]}]},
    }
    assert g.expected_direction(st) == "down"
    assert g.direction_problem("인구가 늘었습니다", "down")
    assert g.direction_problem("인구가 줄었습니다", "down") is None
    st["plan"]["steps"][0]["op"] = "subtract"  # 빼기는 순서가 정해지지 않아 보지 않음
    assert g.expected_direction(st) is None


def test_number_check_retry_then_template(monkeypatch):
    outs = [
        {"answer": "가도는 99,999명", "summary": "", "basis": [], "notes": [], "chart": None}
    ] * 2

    async def chat_json(system, user, schema, **kw):
        return llm.LLMResult(outs.pop(0), "fake", [])

    monkeypatch.setattr(node, "chat_json", chat_json)
    monkeypatch.setenv("ASKFLOW_SHOW_DRAFT", "0")
    got = asyncio.run(node.answer(state()))["answer"]
    assert got["status"] == "answered" and "12,345명" in got["text"]
    assert got["number_check"].startswith("template")


def test_show_draft_keeps_llm_answer_with_note(monkeypatch):
    outs = [
        {"answer": "가도는 99,999명", "summary": "", "basis": [], "notes": [], "chart": None}
    ] * 2

    async def chat_json(system, user, schema, **kw):
        return llm.LLMResult(outs.pop(0), "fake", [])

    monkeypatch.setattr(node, "chat_json", chat_json)
    monkeypatch.delenv("ASKFLOW_SHOW_DRAFT", raising=False)  # 기본: 시험 표시 켬
    got = asyncio.run(node.answer(state()))["answer"]
    assert got["text"] == "가도는 99,999명" and got["number_check"].startswith("draft")
    assert any(n.startswith("※ 답 검사") for n in got["notes"])


def test_clarify_uses_plan_ask_without_llm():
    st = state(
        plan={
            "status": "clarify",
            "clarify": {"kind": "metric_definition", "ask": "이렇게 계산할까요?"},
        }
    )
    got = asyncio.run(node.answer(st))["answer"]
    assert got["status"] == "clarify" and got["text"] == "이렇게 계산할까요?"


def test_facts_text_has_steps_and_original_words():
    st = state(
        question="응 그렇게",
        plan={
            "status": "ready",
            "restated": "r",
            "steps": [{"id": "s1", "op": "ratio", "in": ["a", "b"], "args": {"scale": 100}}],
        },
    )
    text = node.facts_text(st)
    assert "[계산 단계]" in text and "s1 = 비율(a, b)" in text
    assert "사용자가 이번에 한 말: 응 그렇게" in text


def test_negative_gets_size_slot_and_contract_checks():
    from app.askflow.nodes import answer_guard as guard

    masked, slots = guard.mask("증감 = -209,910명; 2021년 = 9,509,458명")
    assert masked.startswith("증감 = {1};")
    assert "{1} = -209,910명 (감소 말과 쓸 때는 {2})" in guard.slot_table(slots)
    assert slots["1"] == "-209,910명" and slots["2"] == "209,910명"
    # 감소 말과 음수 값을 한 문장에 쓰면 걸림, 크기 자리표시자는 통과
    assert guard.slot_problems("인구가 {1} 줄었습니다.", slots)
    assert not guard.slot_problems("인구가 {2} 줄었습니다.", slots)
    assert not guard.slot_problems("인구는 {2} 줄었고, 증감은 {1}입니다.", slots)
    # 단위가 든 값 뒤에 단위 · 세는 말을 또 붙이면 걸림 (고치지 않고 이유만)
    assert "2021년" in masked and guard.slot_problems("{3}명에서 늘었습니다.", slots)
    assert guard.fill("{2} 줄었습니다", slots) == "209,910명 줄었습니다"


def test_years_not_masked_but_must_come_from_facts():
    from app.askflow.nodes import answer_guard as guard

    facts = "2015년 = 1.24; 2024년 = 0.58"
    masked, slots = guard.mask(facts)
    assert masked == "2015년 = {1}; 2024년 = {2}"
    allowed = guard.fact_years(facts)
    assert not guard.slot_problems("2015년 {1}에서 2024년 {2}로 낮아졌습니다.", slots, allowed)
    assert guard.slot_problems("2013년 {1}에서 낮아졌습니다.", slots, allowed)  # 사실에 없는 연도


def test_foreign_words_are_flagged_but_ids_pass():
    from app.askflow.nodes import answer_guard as guard

    assert guard.foreign_problem("합계 기준으로matter 있습니다")
    assert guard.foreign_problem("2020년 当时 값")
    assert guard.foreign_problem("đây 값입니다")
    assert guard.foreign_problem("DT_1B04006 표 · KOSIS · F-6 기준, 0.4%p, 3.9kg") is None
