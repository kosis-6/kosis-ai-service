"""통합판 자기 점검 (agent/integrated_reflect.py).
LLM · 조회 · 엔진 표 이름은 가짜로 바꿔 흐름만 본다."""

import asyncio

import pytest

from app.agent import integrated, integrated_reflect
from app.agent.router import Route
from app.askflow import reflect
from app.askflow.llm import LLMResult

SID = "T_reflect"
ROUTE = Route(route="numeric", relation="new", by="jev")
OBS = [
    {"id": "R1", "tool": "resolve_region", "input": "서울", "official": ["서울특별시"]},
    {
        "id": "S2",
        "tool": "query_statistics",
        "input": "서울특별시의 연도별 출생아 수",
        "status": "answered",
        "restated": "서울특별시의 연도별 출생아 수",
        "results": [
            {
                "label": "출생아 수",
                "cells": [
                    {"where": "서울특별시 1990", "text": "1"},
                    {"where": "서울특별시 2013", "text": "2"},
                ],
                "more": 12,
            }
        ],
    },
    {"id": "C3", "tool": "combine", "label": "차이", "op": "sub", "text": "1", "how": "a-b"},
]


def _got(status="ok", answer="첫 답"):
    return {
        "session_id": SID,
        "question": "서울 출생아 수 알려줘",
        "route": "numeric",
        "relation": "new",
        "status": status,
        "answer": answer,
        "trace": {"agent_tools": OBS, "writer": {"model": "w", "checks": []}},
        "_reflect": {
            "route": ROUTE,
            "writer_input": "근거 글 2025 45516",
            "engine_states": {"S2": {"pick": {"tbl_id": "T1"}}},
            "done": None,
            "sources": ["출처A"],
            "asked": False,
            "screen": True,
        },
    }


@pytest.fixture
def fake(monkeypatch):
    calls = {"check": None, "evidence": [], "writes": [], "hints": []}
    integrated._sessions.pop(SID, None)  # noqa: SLF001
    sid, state = integrated._session(SID)  # noqa: SLF001
    state["history"].append({"user": "서울 출생아 수 알려줘", "answer": "첫 답", "asked": False})

    async def chat(system, user, schema, **kw):
        calls["evidence"].append(user)
        return LLMResult(dict(calls["check"]), "fake-qwen")

    async def write(user, qwen_first=False):
        calls["writes"].append(user)
        return "고친 답 45516", "fake-writer"

    async def answer(sid, question, route, pick, state, screen, start, hint=None):
        calls["hints"].append(hint)
        state["next_id"] += 5
        return {**_got(status=calls.get("rerun_status", "ok"), answer="다시 조회한 답")}, {
            "user": question,
            "answer": "다시 조회한 답",
            "asked": False,
        }

    monkeypatch.setattr(integrated_reflect, "chat_json", chat)
    monkeypatch.setattr(reflect, "engine_lines", lambda st: [f"[고른 표] {st['pick']['tbl_id']}"])
    monkeypatch.setattr(integrated, "_write", write)
    monkeypatch.setattr(integrated, "_answer", answer)
    yield calls
    integrated._sessions.pop(SID, None)  # noqa: SLF001


def _review(got=None, say=None):
    return asyncio.run(integrated_reflect.review(SID, got or _got(), 0, say=say))


WRONG = {
    "verdict": "wrong",
    "problems": [{"stage": "lookup", "call": "S2", "what": "말하지 않은 연도별을 붙임"}],
    "retry": "lookup",
    "hint": "보는 방식을 붙이지 말고 최신 값을 조회",
    "user_note": "앗, 묻지 않은 연도별로 봤네요. 다시 계산해 볼게요.",
}


def test_evidence_has_engine_question_passed_cells_and_combine(fake):
    fake["check"] = {"verdict": "ok", "problems": [], "retry": "none", "hint": "", "user_note": ""}
    assert _review()["status"] == "same"
    ev = fake["evidence"][0]
    assert "넘긴 질문 「서울특별시의 연도별 출생아 수」" in ev
    assert "답 쓰기에 넘긴 칸 2 / 전체 14" in ev and "나머지는 넘기지 않음" in ev
    assert "C3 combine" in ev and "[고른 표] T1" in ev
    assert "[지금 사용자 말] 서울 출생아 수 알려줘" in ev


def test_wrong_without_hint_does_not_retry(fake):
    fake["check"] = {**WRONG, "hint": ""}
    assert _review()["status"] == "same"
    assert fake["hints"] == [] and fake["writes"] == []


def test_retry_lookup_reruns_with_hint_and_replaces_turn(fake):
    fake["check"] = WRONG
    said = []
    res = _review(say=said.append)
    assert res["status"] == "revised" and res["applied"] is True
    assert said == [WRONG["user_note"]]
    hint = fake["hints"][0]
    assert "서울특별시의 연도별 출생아 수" in hint and WRONG["hint"] in hint
    state = integrated._sessions[SID]  # noqa: SLF001
    assert state["history"][0]["answer"] == "다시 조회한 답"
    assert state["next_id"] == 5  # 사본에서 늘린 번호를 옮김


def test_retry_answer_rewrites_only(fake):
    fake["check"] = {
        **WRONG,
        "retry": "answer",
        "problems": [{"stage": "answer", "call": "", "what": "x"}],
    }
    res = _review()
    assert res["status"] == "revised" and fake["hints"] == []
    assert "점검에서 찾은 앞 답의 문제" in fake["writes"][0]
    assert res["out"]["answer"] == "고친 답 45516"  # 화면(screen)이라 출처를 붙이지 않음
    assert integrated._sessions[SID]["history"][0]["answer"] == "고친 답 45516"  # noqa: SLF001


def test_kept_when_rerun_loses_value(fake):
    fake["check"] = WRONG
    fake["rerun_status"] = "failed"
    res = _review()
    assert res["status"] == "kept"
    assert integrated._sessions[SID]["history"][0]["answer"] == "첫 답"  # noqa: SLF001


def test_next_turn_arrived_session_untouched(fake):
    fake["check"] = WRONG
    integrated._sessions[SID]["history"].append({"user": "부산은?", "answer": "부산 답"})  # noqa: SLF001
    res = _review()
    assert res["status"] == "revised" and res["applied"] is False
    assert integrated._sessions[SID]["history"][0]["answer"] == "첫 답"  # noqa: SLF001


def test_note_with_digits_replaced(fake):
    fake["check"] = {**WRONG, "user_note": "앗, 2013년을 최신으로 봤네요."}
    said = []
    _review(say=said.append)
    assert said == [reflect.DEFAULT_NOTE]


@pytest.mark.parametrize(
    "got",
    [
        {**_got(), "status": "clarify"},
        {**_got(), "status": "chart"},
        {**_got(), "route": "concept"},
        {k: v for k, v in _got().items() if k != "_reflect"},
    ],
)
def test_not_due(got):
    assert integrated_reflect.due(got) is False


def test_start_off_when_disabled(monkeypatch):
    monkeypatch.setattr(integrated_reflect, "ENABLED", False)
    assert integrated_reflect.start(_got(), lambda o: o) is None
